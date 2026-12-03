import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import update
from sqlalchemy.orm import Session

from database import get_db
from models import RenderJob
from queue_manager import schedule_jobs

router = APIRouter()


@router.post("/internal/worker/claim")
def worker_claim(
    job_id: str,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")

    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")

    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    try:
        parsed_id = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "Job ID tidak valid.")

    now = datetime.now(timezone.utc)
    lease_token = secrets.token_urlsafe(32)

    statement = (
        update(RenderJob)
        .where(
            RenderJob.id == parsed_id,
            RenderJob.status == "dispatching",
            RenderJob.attempt < RenderJob.max_attempts,
        )
        .values(
            status="extracting",
            progress=1,
            message="Worker berhasil mengklaim job.",
            attempt=RenderJob.attempt + 1,
            started_at=now,
            lease_expires_at=now + timedelta(minutes=30),
            lease_token=lease_token,
        )
        .returning(RenderJob.attempt)
    )

    result = db.execute(statement).scalar_one_or_none()

    if result is None:
        job = db.get(RenderJob, parsed_id)

        if not job:
            raise HTTPException(404, "Job tidak ditemukan.")

        raise HTTPException(409, "Job tidak tersedia atau sudah diklaim worker lain.")

    db.commit()

    return {
        "ok": True,
        "job_id": str(parsed_id),
        "attempt": result,
        "lease_token": lease_token,
        "lease_minutes": 30,
    }


def verify_worker_lease(job: RenderJob, supplied: str | None):
    if (
        not supplied
        or not job.lease_token
        or not secrets.compare_digest(supplied, job.lease_token)
    ):
        raise HTTPException(401, "Worker lease tidak valid.")

    now = datetime.now(timezone.utc)
    if not job.lease_expires_at or job.lease_expires_at <= now:
        raise HTTPException(409, "Worker lease sudah kedaluwarsa.")


class WorkerUpdate(BaseModel):
    job_id: str
    status: str
    progress: int = Field(default=0, ge=0, le=100)
    message: str = Field(default="", max_length=255)
    video_key: str | None = None
    error: str | None = None


@router.post("/internal/worker/update")
async def worker_update(
    data: WorkerUpdate,
    authorization: str | None = Header(default=None),
    x_worker_lease: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")

    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")

    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    try:
        job_id = uuid.UUID(data.job_id)
    except ValueError:
        raise HTTPException(400, "Job ID tidak valid.")

    if data.status not in {
        "queued",
        "extracting",
        "installing",
        "in-progress",
        "completed",
        "failed",
    }:
        raise HTTPException(400, "Status tidak valid.")

    job = db.get(RenderJob, job_id)

    if not job:
        raise HTTPException(404, "Job tidak ditemukan.")

    verify_worker_lease(job, x_worker_lease)

    if job.status in {"completed", "failed"}:
        return {"ok": True, "status": job.status}

    allowed_transitions = {
        "queued": {"extracting", "failed"},
        "extracting": {"extracting", "installing", "failed"},
        "installing": {"installing", "in-progress", "failed"},
        "in-progress": {"in-progress", "completed", "failed"},
    }

    if data.status not in allowed_transitions.get(job.status, set()):
        raise HTTPException(409, "Transisi status job tidak valid.")

    if data.status == "failed":
        failure = (data.error or data.message or "Render gagal.")[:2000]

        permanent_error = any(
            marker in failure.lower()
            for marker in (
                "composition tidak ditemukan",
                "entry point remotion tidak ditemukan",
                "tidak ditemukan composition remotion",
            )
        )

        if job.attempt < job.max_attempts and not permanent_error:
            job.status = "queued"
            job.progress = 0
            job.message = f"Render gagal; menunggu antrean percobaan {job.attempt + 1}."
            job.error = failure
            job.lease_token = None
            job.lease_expires_at = None
            db.commit()

            result = await schedule_jobs(db)

            return {
                "ok": True,
                "status": "queued",
                "retry_dispatched": result["dispatched"] > 0,
            }

        job.status = "failed"
        job.progress = max(job.progress, data.progress)
        job.message = data.message or "Render gagal setelah seluruh percobaan."
        job.error = failure
        job.lease_token = None
        job.lease_expires_at = None
        db.commit()

        await schedule_jobs(db)

        return {"ok": True, "status": "failed"}

    job.status = data.status
    job.progress = max(job.progress, data.progress)
    job.message = data.message

    if data.status == "completed":
        expected_video_key = f"jobs/{job.id}/output.mp4"

        if data.video_key != expected_video_key:
            raise HTTPException(400, "video_key tidak valid.")

        job.video_key = expected_video_key
        job.progress = 100
        job.completed_at = datetime.now(timezone.utc)
        job.error = None
        job.lease_token = None
        job.lease_expires_at = None
    else:
        job.lease_expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)

    db.commit()

    if data.status == "completed":
        await schedule_jobs(db)

    return {"ok": True, "status": job.status}


from storage import create_upload_url
from fastapi.responses import JSONResponse


@router.post("/internal/worker/upload-url")
def worker_upload_url(
    job_id: str,
    authorization: str | None = Header(default=None),
    x_worker_lease: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")

    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")

    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    try:
        parsed_id = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "Job ID tidak valid.")

    job = db.get(RenderJob, parsed_id)

    if not job:
        raise HTTPException(404, "Job tidak ditemukan.")

    verify_worker_lease(job, x_worker_lease)

    if job.status != "in-progress":
        raise HTTPException(409, "Job belum siap untuk upload.")

    video_key = f"jobs/{job.id}/output.mp4"

    try:
        upload_url = create_upload_url(video_key)
    except Exception:
        raise HTTPException(502, "Gagal membuat URL upload.")

    return JSONResponse({
        "upload_url": upload_url,
        "video_key": video_key,
    })


from storage import create_download_url


@router.post("/internal/worker/download-url")
def worker_download_url(
    job_id: str,
    authorization: str | None = Header(default=None),
    x_worker_lease: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")

    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")

    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    try:
        parsed_id = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "Job ID tidak valid.")

    job = db.get(RenderJob, parsed_id)

    if not job:
        raise HTTPException(404, "Job tidak ditemukan.")

    verify_worker_lease(job, x_worker_lease)

    if job.status != "extracting":
        raise HTTPException(409, "Job belum siap untuk download.")

    try:
        download_url = create_download_url(job.zip_key, expires_in=900)
    except Exception:
        raise HTTPException(502, "Gagal membuat URL download.")

    return {"download_url": download_url}


@router.post("/internal/worker/recover")
async def recover_expired_jobs(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")
    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    now = datetime.now(timezone.utc)
    dispatch_cutoff = now - timedelta(minutes=30)

    jobs = db.query(RenderJob).filter(
        RenderJob.status.in_(["extracting", "installing", "in-progress"]),
        RenderJob.lease_expires_at <= now,
    ).with_for_update(skip_locked=True).all()

    recovered = 0
    failed = 0

    for job in jobs:
        job.lease_token = None
        job.lease_expires_at = None
        job.error = "Worker lease kedaluwarsa."

        if job.attempt < job.max_attempts:
            job.status = "queued"
            job.progress = 0
            job.message = "Worker gagal. Job dikembalikan ke antrean."
            recovered += 1
        else:
            job.status = "failed"
            job.progress = 0
            job.message = "Percobaan render habis."
            failed += 1

    stuck_dispatches = db.query(RenderJob).filter(
        RenderJob.status == "dispatching",
        RenderJob.started_at <= dispatch_cutoff,
    ).with_for_update(skip_locked=True).all()

    for job in stuck_dispatches:
        job.started_at = None
        job.progress = 0
        job.error = "Dispatch reservation expired."
        job.attempt += 1

        if job.attempt < job.max_attempts:
            job.status = "queued"
            job.message = "Dispatch gagal. Job dikembalikan ke antrean."
            recovered += 1
        else:
            job.status = "failed"
            job.message = "Percobaan dispatch habis."
            failed += 1

    exhausted_jobs = db.query(RenderJob).filter(
        RenderJob.status == "queued",
        RenderJob.attempt >= RenderJob.max_attempts,
    ).with_for_update(skip_locked=True).all()

    for job in exhausted_jobs:
        job.status = "failed"
        job.progress = 0
        job.message = "Percobaan render habis."
        job.error = job.error or "Seluruh percobaan render telah habis."
        job.lease_token = None
        job.lease_expires_at = None
        failed += 1

    db.commit()

    result = await schedule_jobs(db)

    return {
        "ok": True,
        "recovered": recovered,
        "failed": failed,
        "dispatched": result["dispatched"],
        "dispatch_errors": result["dispatch_errors"],
        "active": result["active"],
        "limit": result["limit"],
    }




@router.post("/internal/worker/delete-user-jobs")
def delete_user_jobs(
    payload: dict,
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    from storage import delete_file

    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")
    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    raw_ids = payload.get("job_ids", [])
    if not isinstance(raw_ids, list) or len(raw_ids) > 200:
        raise HTTPException(400, "Daftar job tidak valid.")

    try:
        ids = list(dict.fromkeys(uuid.UUID(str(x)) for x in raw_ids))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(400, "Job ID tidak valid.")

    if not ids:
        return {"ok": True, "deleted_jobs": 0, "deleted_files": 0}

    jobs = db.query(RenderJob).filter(
        RenderJob.id.in_(ids)
    ).with_for_update().all()

    active = {"queued", "dispatching", "extracting", "installing", "in-progress"}
    if any(job.status in active for job in jobs):
        raise HTTPException(409, "Masih ada render aktif.")

    deleted_files = 0
    try:
        for job in jobs:
            for key in (job.zip_key, job.video_key):
                if key:
                    delete_file(key)
                    deleted_files += 1
    except Exception as exc:
        raise HTTPException(502, "Gagal menghapus file R2.") from exc

    try:
        for job in jobs:
            db.delete(job)
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(500, "Gagal menghapus data job.")

    return {
        "ok": True,
        "deleted_jobs": len(jobs),
        "deleted_files": deleted_files,
    }

@router.post("/internal/worker/cleanup")
def cleanup_completed_files(
    authorization: str | None = Header(default=None),
    db: Session = Depends(get_db),
):
    from storage import delete_file

    expected = os.environ.get("WORKER_CALLBACK_SECRET", "")
    if not expected or not authorization:
        raise HTTPException(401, "Unauthorized")

    supplied = authorization.removeprefix("Bearer ")
    if not secrets.compare_digest(supplied, expected):
        raise HTTPException(401, "Unauthorized")

    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    jobs = db.query(RenderJob).filter(
        RenderJob.status == "completed",
        RenderJob.completed_at <= cutoff,
    ).all()

    deleted = 0
    errors = 0

    for job in jobs:
        for field in ("zip_key", "video_key"):
            object_key = getattr(job, field)
            if not object_key:
                continue
            try:
                delete_file(object_key)
                setattr(job, field, "" if field == "zip_key" else None)
                deleted += 1
            except Exception:
                errors += 1

    db.commit()

    return {
        "ok": True,
        "eligible_jobs": len(jobs),
        "deleted_files": deleted,
        "errors": errors,
    }

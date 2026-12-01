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
from github_dispatch import dispatch_render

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
            RenderJob.status == "queued",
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

        if job.attempt < job.max_attempts:
            job.status = "queued"
            job.progress = 0
            job.message = f"Render gagal; menjadwalkan percobaan {job.attempt + 1}."
            job.error = failure
            job.lease_token = None
            job.lease_expires_at = None
            db.commit()

            try:
                await dispatch_render(str(job.id), job.zip_key, job.composition_id)
            except Exception as exc:
                job.error = f"{failure}; dispatch retry gagal: {str(exc)[:1500]}"
                db.commit()
                return {"ok": True, "status": "queued", "retry_dispatched": False}

            return {"ok": True, "status": "queued", "retry_dispatched": True}

        job.status = "failed"
        job.progress = max(job.progress, data.progress)
        job.message = data.message or "Render gagal setelah seluruh percobaan."
        job.error = failure
        job.lease_token = None
        job.lease_expires_at = None
        db.commit()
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
    jobs = db.query(RenderJob).filter(
        RenderJob.status.in_(["extracting", "installing", "in-progress"]),
        RenderJob.lease_expires_at <= now,
    ).with_for_update(skip_locked=True).all()

    pending = []
    failed = 0

    for job in jobs:
        job.lease_token = None
        job.lease_expires_at = None
        job.error = "Worker lease kedaluwarsa."
        if job.attempt < job.max_attempts:
            job.status = "queued"
            job.progress = 0
            job.message = "Job dikembalikan ke antrean."
            pending.append((str(job.id), job.zip_key, job.composition_id))
        else:
            job.status = "failed"
            job.message = "Percobaan render habis."
            failed += 1

    db.commit()

    dispatched = 0
    dispatch_errors = 0
    for job_id, zip_key, composition_id in pending:
        try:
            await dispatch_render(job_id, zip_key, composition_id)
            dispatched += 1
        except Exception as exc:
            dispatch_errors += 1
            job = db.query(RenderJob).filter(RenderJob.id == uuid.UUID(job_id)).first()
            if job:
                job.error = f"Dispatch recovery gagal: {str(exc)[:500]}"
                db.commit()

    return {
        "ok": True,
        "dispatched": dispatched,
        "dispatch_errors": dispatch_errors,
        "failed": failed,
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

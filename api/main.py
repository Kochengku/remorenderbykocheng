import os
import tempfile
import uuid
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from database import Base, engine, get_db
from queue_manager import schedule_jobs, get_queue_info
from models import RenderJob
from storage import create_download_url, delete_file, upload_file

app = FastAPI(title="RemoRender API")


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/api/renders", status_code=202)
async def create_render(
    project: UploadFile = File(...),
    compositionId: str | None = Form(None),
    db: Session = Depends(get_db),
):
    if not project.filename or not project.filename.lower().endswith(".zip"):
        raise HTTPException(400, "File proyek harus berformat ZIP.")

    if compositionId and len(compositionId) > 128:
        raise HTTPException(400, "compositionId terlalu panjang.")

    job_id = uuid.uuid4()
    zip_key = f"jobs/{job_id}/project.zip"

    try:
        with tempfile.NamedTemporaryFile(suffix=".zip") as temp:
            size = 0

            while chunk := await project.read(1024 * 1024):
                size += len(chunk)
                if size > 100 * 1024 * 1024:
                    raise HTTPException(413, "Ukuran ZIP maksimal 100 MB.")
                temp.write(chunk)

            if size == 0:
                raise HTTPException(400, "File ZIP kosong.")

            temp.flush()
            upload_file(temp.name, zip_key, "application/zip")

        job = RenderJob(
            id=job_id,
            status="queued",
            progress=0,
            message="Proyek masuk antrean render.",
            composition_id=compositionId,
            zip_key=zip_key,
        )

        db.add(job)
        db.commit()

        try:
            await schedule_jobs(db)
        except Exception:
            db.rollback()

        return {
            "message": "Proyek masuk antrean render.",
            "jobId": str(job_id),
            "status": "queued",
        }

    except HTTPException:
        raise
    except Exception as exc:
        db.rollback()
        job = db.get(RenderJob, job_id)

        if job:
            # Job sudah tersimpan; pertahankan ZIP untuk pemulihan/retry.
            job.status = "failed"
            job.message = "Gagal menjalankan antrean render."
            job.error = str(exc)[:2000]
            db.commit()
        else:
            # Job belum tersimpan; hapus ZIP agar tidak menjadi file yatim.
            try:
                delete_file(zip_key)
            except Exception:
                pass

        raise HTTPException(502, f"Gagal memulai render: {str(exc)[:500]}")


@app.get("/api/renders/{job_id}")
def get_render(job_id: str, db: Session = Depends(get_db)):
    try:
        parsed_id = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "ID render tidak valid.")

    job = db.get(RenderJob, parsed_id)

    if not job:
        raise HTTPException(404, "Job render tidak ditemukan.")

    queue = get_queue_info(db, job)

    return {
        "jobId": str(job.id),
        "status": job.status,
        **queue,
        "progress": job.progress,
        "message": job.message,
        "videoUrl": f"/api/renders/{job.id}/video" if job.status == "completed" and job.video_key else None,
        "error": job.error,
        "compositionId": job.composition_id,
        "createdAt": job.created_at.isoformat() if job.created_at else None,
        "completedAt": job.completed_at.isoformat() if job.completed_at else None,
    }


@app.get("/api/renders/{job_id}/video")
def get_video(job_id: str, db: Session = Depends(get_db)):
    try:
        parsed_id = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(400, "ID render tidak valid.")

    job = db.get(RenderJob, parsed_id)

    if not job:
        raise HTTPException(404, "Job render tidak ditemukan.")

    if job.status != "completed" or not job.video_key:
        raise HTTPException(404, "Video belum tersedia.")

    try:
        url = create_download_url(job.video_key)
        return RedirectResponse(url=url, status_code=302)
    except Exception:
        raise HTTPException(502, "Gagal membuat tautan video.")


from callback import router as callback_router

app.include_router(callback_router)

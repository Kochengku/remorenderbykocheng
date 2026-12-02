import os
import uuid
import uuid

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from models import RenderJob
from github_dispatch import dispatch_render


MAX_CONCURRENT_RENDERS = max(
    1, int(os.environ.get("MAX_CONCURRENT_RENDERS", "5"))
)

ACTIVE_STATUSES = (
    "dispatching",
    "extracting",
    "installing",
    "in-progress",
)

QUEUE_LOCK_KEY = 724202612


async def schedule_jobs(db: Session):
    """
    Reserve available global render slots atomically, then dispatch
    the reserved jobs to GitHub Actions.
    """
    db.rollback()

    try:
        db.execute(
            text("SELECT pg_advisory_xact_lock(:lock_key)"),
            {"lock_key": QUEUE_LOCK_KEY},
        )

        active_count = (
            db.query(func.count(RenderJob.id))
            .filter(RenderJob.status.in_(ACTIVE_STATUSES))
            .scalar()
            or 0
        )

        available = MAX_CONCURRENT_RENDERS - active_count

        if available <= 0:
            db.commit()
            return {
                "reserved": 0,
                "dispatched": 0,
                "dispatch_errors": 0,
                "active": active_count,
                "limit": MAX_CONCURRENT_RENDERS,
            }

        jobs = db.execute(
            select(RenderJob)
            .where(
                RenderJob.status == "queued",
                RenderJob.attempt < RenderJob.max_attempts,
            )
            .order_by(RenderJob.created_at.asc(), RenderJob.id.asc())
            .limit(available)
            .with_for_update(skip_locked=True)
        ).scalars().all()

        now_jobs = []

        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)

        for job in jobs:
            job.status = "dispatching"
            job.started_at = now
            job.message = "Slot render tersedia. Menjalankan worker..."
            now_jobs.append(
                (str(job.id), job.zip_key, job.composition_id)
            )

        db.commit()

    except Exception:
        db.rollback()
        raise

    dispatched = 0
    dispatch_errors = 0

    for job_id, zip_key, composition_id in now_jobs:
        try:
            await dispatch_render(job_id, zip_key, composition_id)
            dispatched += 1

        except Exception as exc:
            dispatch_errors += 1
            db.rollback()

            job = db.get(RenderJob, uuid.UUID(job_id))

            if job and job.status == "dispatching":
                job.status = "queued"
                job.started_at = None
                job.message = "Menunggu percobaan dispatch berikutnya."
                job.error = f"Dispatch gagal: {str(exc)[:1500]}"
                db.commit()

    return {
        "reserved": len(now_jobs),
        "dispatched": dispatched,
        "dispatch_errors": dispatch_errors,
        "active": active_count,
        "limit": MAX_CONCURRENT_RENDERS,
    }


def get_queue_info(db: Session, job: RenderJob):
    active = (
        db.query(func.count(RenderJob.id))
        .filter(RenderJob.status.in_(ACTIVE_STATUSES))
        .scalar()
        or 0
    )

    position = None

    if job.status == "queued":
        position = (
            db.query(func.count(RenderJob.id))
            .filter(
                RenderJob.status == "queued",
                (
                    (RenderJob.created_at < job.created_at)
                    | (
                        (RenderJob.created_at == job.created_at)
                        & (RenderJob.id < job.id)
                    )
                ),
            )
            .scalar()
            or 0
        ) + 1

    return {
        "queuePosition": position,
        "activeRenders": active,
        "maxConcurrentRenders": MAX_CONCURRENT_RENDERS,
    }

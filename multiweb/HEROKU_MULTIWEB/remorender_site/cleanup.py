import os
from datetime import datetime, timezone
from .extensions import db
from .models import RenderJob
from .services import r2_client

def run_cleanup():
    bucket=os.getenv("R2_BUCKET") or os.getenv("R2_BUCKET_NAME"); client=r2_client(); now=datetime.now(timezone.utc)
    expired=RenderJob.query.filter(RenderJob.expires_at<=now,RenderJob.video_key.isnot(None)).all()
    for job in expired:
        try:
            client.delete_object(Bucket=bucket,Key=job.video_key)
            job.video_key=None; job.video_url=None; job.video_expired=True
            db.session.commit()
        except Exception as exc:
            db.session.rollback()
            print(f"Cleanup failed for {job.job_id}: {exc}")

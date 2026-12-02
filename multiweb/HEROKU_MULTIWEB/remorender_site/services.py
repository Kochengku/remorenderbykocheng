import os, requests, boto3
from datetime import datetime, timezone
from botocore.client import Config as BotoConfig
from sqlalchemy import func
from .extensions import db
from .models import RenderJob, AuditLog, JobLog

def r2_client():
    required = ["R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY"]
    bucket = os.getenv("R2_BUCKET") or os.getenv("R2_BUCKET_NAME")
    if not all(os.getenv(k) for k in required) or not bucket:
        raise RuntimeError("Konfigurasi Cloudflare R2 belum lengkap.")
    endpoint = os.getenv("R2_ENDPOINT_URL") or f"https://{os.environ['R2_ACCOUNT_ID']}.r2.cloudflarestorage.com"
    return boto3.client("s3", endpoint_url=endpoint, aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"],
        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"],
        config=BotoConfig(signature_version="s3v4"), region_name="auto")

def upload_zip(file_storage, key):
    r2_client().upload_fileobj(file_storage, (os.getenv("R2_BUCKET") or os.environ["R2_BUCKET_NAME"]), key, ExtraArgs={"ContentType": "application/zip"})

def dispatch_github(job_id, zip_key, composition_id):
    token, repo = os.getenv("GITHUB_TOKEN"), os.getenv("GITHUB_REPOSITORY")
    workflow = os.getenv("GITHUB_WORKFLOW", "render.yml")
    if not token or not repo: raise RuntimeError("GITHUB_TOKEN atau GITHUB_REPOSITORY belum dikonfigurasi.")
    url = f"https://api.github.com/repos/{repo}/actions/workflows/{workflow}/dispatches"
    response = requests.post(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28"}, json={"ref": os.getenv("GITHUB_REF", "main"),
        "inputs": {"job_id": job_id, "zip_key": zip_key, "composition_id": composition_id}}, timeout=20)
    if response.status_code != 204:
        raise RuntimeError(f"GitHub dispatch gagal: HTTP {response.status_code} {response.text[:300]}")

def add_log(job, message):
    job.logs.append(JobLog(message=str(message)[:1000]))
    db.session.flush()

def queue_position(job_id):
    job = RenderJob.query.filter_by(job_id=job_id).first()
    if not job: return None
    waiting = RenderJob.query.filter(RenderJob.status.in_(["queued", "dispatching"]),
        RenderJob.created_at <= job.created_at).order_by(RenderJob.created_at.asc()).all()
    active = RenderJob.query.filter(RenderJob.status.in_(["extracting", "installing", "in-progress"])).count()
    return {"position": next((i+1 for i, x in enumerate(waiting) if x.job_id == job_id), 0), "active": active, "limit": 5}

def audit(actor, action, target=None, detail=None):
    db.session.add(AuditLog(actor=actor, action=action, target=target, detail=detail))
    db.session.commit()

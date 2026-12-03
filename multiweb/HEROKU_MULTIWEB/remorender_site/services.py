import os, requests, boto3
from datetime import datetime, timezone, timedelta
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


# RemoRender API integration
def api_base_url():
    return (
        os.getenv("RENDER_API_URL")
        or "https://render.kocheng.biz.id"
    ).rstrip("/")


def create_api_render(file_storage, composition_id):
    file_storage.stream.seek(0)
    response = requests.post(
        f"{api_base_url()}/api/renders",
        files={
            "project": (
                file_storage.filename,
                file_storage.stream,
                file_storage.mimetype or "application/zip",
            )
        },
        data={"compositionId": composition_id},
        timeout=300,
    )

    if response.status_code != 202:
        raise RuntimeError(
            f"API render gagal: HTTP {response.status_code} "
            f"{response.text[:400]}"
        )

    data = response.json()
    if not data.get("jobId"):
        raise RuntimeError("API tidak mengembalikan jobId.")

    return data


def get_api_render(job_id):
    response = requests.get(
        f"{api_base_url()}/api/renders/{job_id}",
        timeout=20,
    )
    response.raise_for_status()
    return response.json()


def refresh_render_job(job):
    try:
        data = get_api_render(job.job_id)
        job.status = data.get("status", job.status)
        job.progress = int(data.get("progress") or 0)
        job.error = data.get("error")
        completed_raw = data.get("completedAt")
        if completed_raw:
            completed_at = datetime.fromisoformat(completed_raw.replace("Z", "+00:00"))
            if completed_at.tzinfo is None:
                completed_at = completed_at.replace(tzinfo=timezone.utc)
            job.completed_at = completed_at
            job.expires_at = completed_at + timedelta(hours=24)

        video_url = data.get("videoUrl")
        job.video_url = (
            api_base_url() + video_url
            if video_url and video_url.startswith("/")
            else video_url
        )

        if job.expires_at:
            expiry = job.expires_at
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)
            now = datetime.now(timezone.utc)
            if now >= expiry:
                job.video_expired = True
                job.video_key = None
                job.video_url = None

        if job.status == "failed":
            job.quota_charged = False

        message = data.get("message")
        if message and (
            not job.logs or job.logs[-1].message != message
        ):
            add_log(job, message)

        job.updated_at = datetime.now(timezone.utc)
        db.session.commit()
        return data
    except Exception:
        db.session.rollback()
        return None


def queue_position(job_id):
    try:
        data = get_api_render(job_id)
        return {
            "position": data.get("queuePosition"),
            "active": data.get("activeRenders", 0),
            "limit": data.get("maxConcurrentRenders", 5),
        }
    except Exception:
        return {
            "position": None,
            "active": 0,
            "limit": 5,
        }

import os, requests, boto3
from datetime import datetime, timezone, timedelta
from botocore.client import Config as BotoConfig
from sqlalchemy import func
from .extensions import db
from .models import RenderJob, AuditLog, JobLog, User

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


def api_headers():
    secret = os.getenv("RENDER_WORKER_SECRET", "")
    if len(secret) < 32:
        raise RuntimeError("RENDER_WORKER_SECRET belum dikonfigurasi.")
    return {"Authorization": f"Bearer {secret}"}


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
        headers=api_headers(),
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
        headers=api_headers(),
        timeout=20,
    )
    response.raise_for_status()
    return response.json()


def submit_api_font_choice(job_id, mode, fallback=None):
    payload = {"mode": mode}
    if mode == "system":
        payload["fallback"] = fallback

    response = requests.post(
        f"{api_base_url()}/api/renders/{job_id}/font-choice",
        json=payload,
        headers=api_headers(),
        timeout=20,
    )
    response.raise_for_status()
    return response.json()


def refresh_render_job(job):
    try:
        job_pk = job.id
        job_id = job.job_id

        # Panggil API sebelum mengambil kunci database.
        data = get_api_render(job_id)

        # Kunci baris agar refund tidak diproses dua kali.
        locked_job = (
            RenderJob.query
            .filter_by(id=job_pk)
            .with_for_update()
            .populate_existing()
            .first()
        )

        if locked_job is None:
            db.session.rollback()
            return None

        locked_job.status = data.get("status", locked_job.status)
        locked_job.progress = int(data.get("progress") or 0)
        locked_job.error = data.get("error")

        completed_raw = data.get("completedAt")
        if completed_raw:
            completed_at = datetime.fromisoformat(
                completed_raw.replace("Z", "+00:00")
            )
            if completed_at.tzinfo is None:
                completed_at = completed_at.replace(tzinfo=timezone.utc)
            locked_job.completed_at = completed_at
            locked_job.expires_at = completed_at + timedelta(hours=24)

        video_url = data.get("videoUrl")
        locked_job.video_url = (
            api_base_url() + video_url
            if video_url and video_url.startswith("/")
            else video_url
        )

        if locked_job.expires_at:
            expiry = locked_job.expires_at
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone.utc)

            if datetime.now(timezone.utc) >= expiry:
                locked_job.video_expired = True
                locked_job.video_key = None
                locked_job.video_url = None

        # Periksa kembali status quota setelah baris terkunci.
        if locked_job.status == "failed" and locked_job.quota_charged:
            if locked_job.quota_source == "credit":
                account = (
                    User.query
                    .filter_by(id=locked_job.user_id)
                    .with_for_update()
                    .first()
                )

                if account is None:
                    db.session.rollback()
                    return None

                account.render_credits = (
                    account.render_credits or 0
                ) + 1
                add_log(
                    locked_job,
                    "Limit tambahan dikembalikan karena render gagal."
                )

            locked_job.quota_charged = False

        message = data.get("message")
        if message and (
            not locked_job.logs
            or locked_job.logs[-1].message != message
        ):
            add_log(locked_job, message)

        locked_job.updated_at = datetime.now(timezone.utc)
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

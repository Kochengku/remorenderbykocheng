import os, secrets
from datetime import datetime, timezone, timedelta
from flask import Blueprint, request, jsonify
from .extensions import db
from .models import RenderJob, JobLog

worker_bp=Blueprint("worker",__name__)
@worker_bp.before_request
def authenticate_worker():
    expected=os.getenv("WORKER_CALLBACK_SECRET",""); supplied=request.headers.get("X-Worker-Secret","")
    if not expected or not secrets.compare_digest(expected,supplied): return jsonify({"error":"unauthorized"}),401

@worker_bp.route("/callback",methods=["POST"])
def callback():
    data=request.get_json(silent=True) or {}; job_id=data.get("job_id"); status=data.get("status")
    if not job_id or status not in ["extracting","installing","in-progress","completed","failed"]:
        return jsonify({"error":"invalid payload"}),400
    job=RenderJob.query.filter_by(job_id=job_id).first()
    if not job: return jsonify({"error":"job not found"}),404
    now=datetime.now(timezone.utc); job.status=status; job.updated_at=now
    if "progress" in data: job.progress=max(0,min(100,int(data["progress"])))
    if data.get("message"): job.logs.append(JobLog(message=str(data["message"])[:1000]))
    if status=="completed":
        job.progress=100; job.completed_at=now
        job.expires_at=now+timedelta(hours=int(os.getenv("VIDEO_RETENTION_HOURS",24)))
        if data.get("video_key"): job.video_key=data["video_key"]
        if data.get("video_url"): job.video_url=data["video_url"]
    if status=="failed": job.error=str(data.get("error","Render gagal"))[:1000]
    db.session.commit()
    return jsonify({"ok":True})

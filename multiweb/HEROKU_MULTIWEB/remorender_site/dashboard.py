import os, uuid
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from flask_login import login_required, current_user
from .extensions import db
from .models import User, RenderJob, JobLog
from .services import create_api_render, refresh_render_job, queue_position, audit

dashboard_bp=Blueprint("dashboard",__name__)
def day_key(): return datetime.now(ZoneInfo(os.getenv("TIMEZONE","Asia/Jakarta"))).date().isoformat()

@dashboard_bp.route("/")
def index():
    if not current_user.is_authenticated:
        return render_template("landing.html")
    if current_user.must_change_password:
        return redirect(url_for("auth.change_password"))

    today = day_key()
    used = RenderJob.query.filter_by(
        user_id=current_user.id,
        quota_day=today,
        quota_charged=True,
        quota_source="daily",
    ).count()

    quota = current_user.daily_quota + current_user.bonus_quota
    jobs = RenderJob.query.filter_by(
        user_id=current_user.id
    ).order_by(RenderJob.created_at.desc()).limit(20).all()

    return render_template(
        "dashboard.html",
        jobs=jobs,
        used=used,
        quota=quota,
    )


@dashboard_bp.route("/renders", methods=["POST"])
@login_required
def create_render():
    if current_user.must_change_password:
        abort(403)

    f = request.files.get("project")
    composition_id = (request.form.get("compositionId") or "").strip()

    if not f or not f.filename.lower().endswith(".zip"):
        flash("Upload file ZIP project Remotion.", "danger")
        return redirect(url_for("dashboard.index"))

    try:
        # Kunci baris pengguna agar dua permintaan bersamaan tidak
        # memakai saldo kredit yang sama.
        account = (
            User.query.filter_by(id=current_user.id)
            .with_for_update()
            .first()
        )
        if account is None:
            abort(404)

        today = day_key()
        used = RenderJob.query.filter_by(
            user_id=account.id,
            quota_day=today,
            quota_charged=True,
            quota_source="daily",
        ).count()

        daily_available = used < (
            account.daily_quota + account.bonus_quota
        )

        if daily_available:
            quota_source = "daily"
        elif account.render_credits > 0:
            quota_source = "credit"
        else:
            db.session.rollback()
            flash("Kuota harian habis dan limit tambahan tidak tersedia.", "warning")
            return redirect(url_for("dashboard.index"))

        # Pertahankan alur API render yang sudah berjalan.
        result = create_api_render(f, composition_id)
        job_id = result["jobId"]

        job = RenderJob(
            job_id=job_id,
            user_id=account.id,
            user_email=account.email,
            zip_key=f"jobs/{job_id}/project.zip",
            composition_id=composition_id,
            status=result.get("status", "queued"),
            progress=0,
            quota_day=today,
            quota_charged=True,
            quota_source=quota_source,
            retry_count=0,
            expires_at=None,
        )

        if quota_source == "credit":
            account.render_credits -= 1

        job.logs.append(
            JobLog(message="Job berhasil didaftarkan ke antrean API render.")
        )
        db.session.add(job)
        db.session.commit()

        refresh_render_job(job)
        audit(current_user.email, "render.create", job_id)

        if quota_source == "credit":
            flash("Render masuk antrean menggunakan 1 limit tambahan.", "success")
        else:
            flash("Render berhasil masuk ke antrean.", "success")

        return redirect(url_for("dashboard.job_detail", job_id=job_id))

    except Exception as e:
        db.session.rollback()
        flash(f"Render gagal dikirim: {str(e)[:300]}", "danger")
        return redirect(url_for("dashboard.index"))


@dashboard_bp.route("/renders/<job_id>")
@login_required
def job_detail(job_id):
    job=RenderJob.query.filter_by(job_id=job_id).first()
    if not job or (job.user_id!=current_user.id and not current_user.is_admin): abort(404)
    refresh_render_job(job)
    return render_template("job.html",job=job,queue=queue_position(job_id))

@dashboard_bp.route("/api/renders/<job_id>")
@login_required
def job_status(job_id):
    job = RenderJob.query.filter_by(job_id=job_id).first()
    if not job or (job.user_id != current_user.id and not current_user.is_admin):
        abort(404)

    refresh_render_job(job)

    logs = [
        {"at": x.created_at.isoformat(), "message": x.message}
        for x in job.logs[-50:]
    ]

    return jsonify({
        "job_id": job_id,
        "status": job.status,
        "progress": job.progress,
        "logs": logs,
        "video_url": job.video_url,
        "video_expired": job.video_expired,
        "expires_at": job.expires_at.isoformat() if job.expires_at else None,
        "error": job.error,
    })

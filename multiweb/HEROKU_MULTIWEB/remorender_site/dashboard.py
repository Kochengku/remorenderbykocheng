import os, uuid, json, stat, zipfile, re
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from flask import Blueprint, render_template, request, redirect, url_for, flash, jsonify, abort
from flask_login import login_required, current_user
from .extensions import db
from .models import User, RenderJob, JobLog
from .services import create_api_render, refresh_render_job, queue_position, audit, submit_api_font_choice
import io
from pathlib import Path

dashboard_bp=Blueprint("dashboard",__name__)
def day_key(): return datetime.now(ZoneInfo(os.getenv("TIMEZONE","Asia/Jakarta"))).date().isoformat()


def validate_remotion_zip(file_storage):
    MAX_FILES = 3000
    MAX_FILE_SIZE = 100 * 1024 * 1024
    MAX_TOTAL_SIZE = 500 * 1024 * 1024

    original_stream = file_storage.stream

    try:
        original_stream.seek(0)
        stream = io.BytesIO(original_stream.read())
        stream.seek(0)

        with zipfile.ZipFile(stream, "r") as archive:
            entries = archive.infolist()

            if not entries or len(entries) > MAX_FILES:
                raise ValueError("Jumlah file ZIP tidak valid.")

            total_size = 0
            package_entries = []

            for info in entries:
                name = info.filename

                if (
                    not name
                    or name.startswith("/")
                    or "\\" in name
                    or any(
                        part in ("", ".", "..")
                        for part in name.rstrip("/").split("/")
                    )
                ):
                    raise ValueError("ZIP memiliki path file yang tidak aman.")

                if info.flag_bits & 0x1:
                    raise ValueError("ZIP terenkripsi tidak didukung.")

                mode = info.external_attr >> 16
                file_type = stat.S_IFMT(mode)

                if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
                    raise ValueError("ZIP mengandung tipe file yang tidak diizinkan.")

                if info.is_dir():
                    continue

                parts = name.split("/")

                if parts[-1] == "package.json" and len(parts) <= 2:
                    package_entries.append((info, parts))

                if info.file_size > MAX_FILE_SIZE:
                    raise ValueError("Ada file ZIP yang melebihi batas 100 MB.")

                total_size += info.file_size
                if total_size > MAX_TOTAL_SIZE:
                    raise ValueError("Ukuran total proyek melebihi 500 MB.")

                if (
                    info.file_size > 10 * 1024 * 1024
                    and info.file_size / max(info.compress_size, 1) > 250
                ):
                    raise ValueError("ZIP memiliki rasio kompresi yang mencurigakan.")

            if len(package_entries) != 1:
                raise ValueError(
                    "ZIP harus memiliki tepat satu package.json di root proyek atau satu folder pembungkus."
                )

            package_info, package_parts = package_entries[0]

            if len(package_parts) > 2:
                raise ValueError(
                    "package.json harus berada di root ZIP atau langsung di dalam satu folder pembungkus."
                )

            if len(package_parts) == 2:
                wrapper = package_parts[0]

                for info in entries:
                    parts = info.filename.rstrip("/").split("/")

                    if parts[0] != wrapper:
                        raise ValueError(
                            "ZIP memiliki file di luar folder proyek."
                        )

            try:
                package_raw = archive.read(package_info)
                package_text = package_raw.decode("utf-8-sig")
                package_data = json.loads(package_text)
            except Exception as e:
                raise ValueError(
                    f"Gagal membaca package.json: {type(e).__name__}: {str(e)[:180]}"
                )

            if not isinstance(package_data, dict):
                raise ValueError("Isi package.json harus berupa JSON object.")

            dependencies = package_data.get("dependencies", {})
            dev_dependencies = package_data.get("devDependencies", {})

            if not isinstance(dependencies, dict):
                raise ValueError("Bagian dependencies package.json tidak valid.")

            if not isinstance(dev_dependencies, dict):
                raise ValueError("Bagian devDependencies package.json tidak valid.")

            if not (
                dependencies.get("remotion")
                or dev_dependencies.get("remotion")
            ):
                raise ValueError(
                    "Proyek harus memiliki dependency remotion di package.json."
                )

            damaged_member = archive.testzip()
            if damaged_member:
                raise ValueError(
                    f"Isi ZIP rusak atau tidak utuh: {damaged_member[:180]}"
                )

        return True

    except zipfile.BadZipFile:
        raise ValueError("File bukan ZIP yang valid atau arsip rusak.")
    finally:
        original_stream.seek(0)



def detect_google_font_risks(file_storage):
    extensions = {
        ".css", ".scss", ".sass", ".less",
        ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".html",
    }
    excluded = {"node_modules", "dist", "build", "coverage", ".git", ".next"}
    patterns = [
        ("URL Google Fonts", re.compile(
            r"https?://fonts\.(?:googleapis|gstatic)\.com", re.I
        )),
        ("Package @remotion/google-fonts", re.compile(
            r"@remotion/google-fonts(?:/[\w-]+)?", re.I
        )),
    ]
    original = file_storage.stream
    matches = []
    scanned = 0

    try:
        original.seek(0)
        data = io.BytesIO(original.read())
        with zipfile.ZipFile(data, "r") as archive:
            for info in archive.infolist():
                if info.is_dir() or info.file_size > 2 * 1024 * 1024:
                    continue
                parts = info.filename.replace("\\", "/").split("/")
                if any(part.lower() in excluded for part in parts):
                    continue
                if Path(parts[-1]).suffix.lower() not in extensions:
                    continue
                if scanned + info.file_size > 20 * 1024 * 1024:
                    break

                raw = archive.read(info)
                scanned += len(raw)
                source = raw.decode("utf-8", errors="ignore")
                found = [label for label, pattern in patterns if pattern.search(source)]
                if found:
                    matches.append({"file": info.filename[:220], "types": found})
                if len(matches) >= 20:
                    break
        return matches
    finally:
        original.seek(0)


@dashboard_bp.route("/renders/preflight", methods=["POST"])
@login_required
def preflight_render():
    if current_user.must_change_password:
        abort(403)

    f = request.files.get("project")
    if not f or not f.filename.lower().endswith(".zip"):
        return jsonify({"valid": False, "message": "Pilih file ZIP project Remotion."}), 400

    try:
        validate_remotion_zip(f)
        return jsonify({
            "valid": True,
            "font_warnings": detect_google_font_risks(f),
        })
    except ValueError as error:
        return jsonify({"valid": False, "message": str(error)}), 400
    except Exception as error:
        return jsonify({
            "valid": False,
            "message": f"Gagal memeriksa ZIP: {type(error).__name__}",
        }), 400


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
        validate_remotion_zip(f)
        font_risks = detect_google_font_risks(f)
        if font_risks and request.form.get("font_warning_confirmed") != "1":
            flash(
                "Project memakai Google Fonts eksternal. Periksa peringatannya "
                "sebelum melanjutkan render.",
                "warning",
            )
            return redirect(url_for("dashboard.index"))
    except ValueError as validation_error:
        flash(str(validation_error), "danger")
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


@dashboard_bp.route("/renders/<job_id>/font-choice", methods=["POST"])
@login_required
def submit_font_choice(job_id):
    job = RenderJob.query.filter_by(job_id=job_id).first()
    if not job or (job.user_id != current_user.id and not current_user.is_admin):
        abort(404)

    body = request.get_json(silent=True) or {}
    mode = body.get("mode")
    fallback = body.get("fallback")

    if mode not in ("download", "system"):
        return jsonify({"message": "Pilihan font tidak valid."}), 400

    if mode == "system" and not isinstance(fallback, str):
        return jsonify({"message": "Font pengganti tidak valid."}), 400

    try:
        result = submit_api_font_choice(job_id, mode, fallback)
        return jsonify(result), 202
    except Exception as error:
        return jsonify({
            "message": "Gagal mengirim pilihan font ke server render.",
            "detail": str(error)[:250],
        }), 502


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

    refresh_data = refresh_render_job(job) or {}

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
        "font_error": (refresh_data or {}).get("fontError"),
        "font_choices": (refresh_data or {}).get("fontChoices"),
    })

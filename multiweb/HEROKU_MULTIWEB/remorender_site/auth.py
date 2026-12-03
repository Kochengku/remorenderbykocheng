from datetime import datetime, timezone
import os
import secrets
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app
from flask_login import login_user, logout_user, login_required, current_user
import requests
from werkzeug.security import generate_password_hash, check_password_hash
from .extensions import db, login_manager, limiter, oauth
from .models import User, RenderJob, AuditLog, Notification, get_user

auth_bp = Blueprint("auth", __name__)

@login_manager.user_loader
def load_user(user_id): return get_user(user_id)

@auth_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def register():
    if current_user.is_authenticated: return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        name=request.form.get("name","").strip(); email=request.form.get("email","").strip().lower()
        password=request.form.get("password","")
        if not name or len(name)>80 or "@" not in email or len(password)<10:
            flash("Lengkapi data. Password minimal 10 karakter.", "danger")
        elif User.query.filter_by(email=email).first():
            flash("Email sudah terdaftar.", "warning")
        else:
            user=User(name=name,email=email,password_hash=generate_password_hash(password),
                role="user",status="active",daily_quota=3,bonus_quota=0)
            db.session.add(user)
            try:
                db.session.commit(); login_user(user)
                flash("Akun berhasil dibuat.", "success")
                return redirect(url_for("dashboard.index"))
            except Exception:
                db.session.rollback(); flash("Gagal membuat akun. Coba lagi.", "danger")
    return render_template("auth.html", mode="register")

@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("15 per hour")
def login():
    if current_user.is_authenticated: return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        email=request.form.get("email","").strip().lower()
        user=User.query.filter_by(email=email).first()
        if user and user.status=="active" and check_password_hash(user.password_hash,request.form.get("password","")):
            login_user(user)
            return redirect(url_for("auth.change_password") if user.must_change_password else url_for("dashboard.index"))
        flash("Email atau password salah, atau akun dinonaktifkan.", "danger")
    return render_template("auth.html", mode="login")

@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user(); flash("Kamu sudah keluar.", "success"); return redirect(url_for("auth.login"))

@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method=="POST":
        old=request.form.get("old_password",""); new=request.form.get("new_password","")
        if not check_password_hash(current_user.password_hash,old):
            flash("Password lama tidak cocok.","danger")
        elif len(new)<12: flash("Password baru minimal 12 karakter.","danger")
        else:
            current_user.password_hash=generate_password_hash(new)
            current_user.must_change_password=False
            current_user.updated_at=datetime.now(timezone.utc)
            db.session.commit(); flash("Password berhasil diperbarui.","success")
            return redirect(url_for("dashboard.index"))
    return render_template("change_password.html")


@auth_bp.route("/google")
@limiter.limit("15 per hour")
def google_login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))
    if not current_app.config.get("GOOGLE_OAUTH_ENABLED"):
        flash("Google Login belum dikonfigurasi oleh administrator.", "warning")
        return redirect(url_for("auth.login"))
    redirect_uri = url_for("auth.google_callback", _external=True)
    return oauth.google.authorize_redirect(redirect_uri)


@auth_bp.route("/google/callback")
def google_callback():
    if not current_app.config.get("GOOGLE_OAUTH_ENABLED"):
        flash("Google Login belum dikonfigurasi.", "warning")
        return redirect(url_for("auth.login"))

    try:
        token = oauth.google.authorize_access_token()
        info = token.get("userinfo")
        if not info:
            response = oauth.google.get("userinfo")
            response.raise_for_status()
            info = response.json()

        email = (info.get("email") or "").strip().lower()
        verified = info.get("email_verified") in (True, "true", "True", 1)

        if not email or not verified:
            flash("Google tidak memberikan email yang terverifikasi.", "danger")
            return redirect(url_for("auth.login"))

        user = User.query.filter_by(email=email).first()

        if user:
            if user.status != "active":
                flash("Akun ini sedang dinonaktifkan.", "danger")
                return redirect(url_for("auth.login"))
        else:
            name = (info.get("name") or email.split("@")[0]).strip()[:80]
            user = User(
                name=name,
                email=email,
                password_hash=generate_password_hash(secrets.token_urlsafe(48)),
                role="user",
                status="active",
                daily_quota=3,
                bonus_quota=0,
            )
            db.session.add(user)
            db.session.commit()

        login_user(user)
        flash("Berhasil masuk menggunakan Google.", "success")
        return redirect(
            url_for("auth.change_password")
            if user.must_change_password
            else url_for("dashboard.index")
        )

    except Exception:
        db.session.rollback()
        current_app.logger.exception("Google OAuth login failed")
        flash("Login Google gagal. Silakan coba lagi.", "danger")
        return redirect(url_for("auth.login"))


@auth_bp.route("/account/delete", methods=["GET", "POST"])
@login_required
def delete_account():
    if current_user.is_admin:
        flash("Akun admin tidak dapat dihapus melalui halaman ini.", "danger")
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        if request.form.get("confirmation", "").strip() != "DELETE":
            flash("Ketik DELETE untuk mengonfirmasi.", "warning")
            return render_template("account_delete.html")

        jobs = RenderJob.query.filter_by(user_id=current_user.id).all()
        active = {"queued", "dispatching", "extracting", "installing", "in-progress"}

        if any(j.status in active for j in jobs):
            flash("Selesaikan render aktif sebelum menghapus akun.", "warning")
            return render_template("account_delete.html")

        secret = os.getenv("WORKER_CALLBACK_SECRET", "")
        if not secret:
            flash("WORKER_CALLBACK_SECRET belum dikonfigurasi.", "danger")
            return render_template("account_delete.html")

        if jobs:
            try:
                base = (os.getenv("RENDER_API_URL") or
                        "https://render.kocheng.biz.id").rstrip("/")
                response = requests.post(
                    base + "/internal/worker/delete-user-jobs",
                    headers={"Authorization": "Bearer " + secret},
                    json={"job_ids": [j.job_id for j in jobs]},
                    timeout=90,
                )
                if response.status_code != 200:
                    try:
                        message = response.json().get("detail", "")
                    except Exception:
                        message = ""
                    flash(message or "Penghapusan job API gagal. Akun belum dihapus.", "danger")
                    return render_template("account_delete.html")
            except requests.RequestException:
                current_app.logger.exception("Account deletion API failed")
                flash("API render tidak dapat dihubungi. Akun belum dihapus.", "danger")
                return render_template("account_delete.html")

        user = db.session.get(User, current_user.id)
        email = user.email

        try:
            for job in jobs:
                db.session.delete(job)

            Notification.query.filter_by(
                user_id=user.id
            ).delete(synchronize_session=False)

            AuditLog.query.filter(
                (AuditLog.actor == email) |
                (AuditLog.target == email)
            ).delete(synchronize_session=False)

            db.session.delete(user)
            db.session.commit()
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Local account deletion failed")
            flash("Penghapusan database gagal. Hubungi administrator.", "danger")
            return render_template("account_delete.html")

        logout_user()
        flash("Akun dan data terkait berhasil dihapus.", "success")
        return redirect(url_for("auth.login"))

    return render_template("account_delete.html")

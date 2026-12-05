from datetime import datetime, timezone, timedelta
import base64, hashlib, hmac, json, struct, time
import os
import secrets
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, session
from flask_login import login_user, logout_user, login_required, current_user
import requests
from werkzeug.security import generate_password_hash, check_password_hash
from .extensions import db, login_manager, limiter, oauth
from .models import User, RenderJob, AuditLog, Notification, EmailVerification, get_user
from .coin_backup import sync_user_coin_from_github

auth_bp = Blueprint("auth", __name__)

@login_manager.user_loader
def load_user(user_id): return get_user(user_id)


def _primary_admin_email():
    return (os.getenv("PRIMARY_ADMIN_EMAIL") or os.getenv("ADMIN_EMAIL")
            or "adminrender@kocheng.biz.id").strip().lower()


def _is_primary_admin(user):
    return bool(user and user.email.strip().lower() == _primary_admin_email())


def _totp_code(secret, timestamp=None):
    timestamp = int(timestamp or time.time())
    key = base64.b32decode(secret.upper() + "=" * ((8 - len(secret) % 8) % 8))
    counter = struct.pack(">Q", timestamp // 30)
    digest = hmac.new(key, counter, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff
    return str(number % 1000000).zfill(6)


def _verify_totp(secret, code):
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != 6:
        return False
    now = time.time()
    return any(hmac.compare_digest(_totp_code(secret, now + shift * 30), code)
               for shift in (-1, 0, 1))


def _admin_security():
    from .models import AdminSecurity
    return AdminSecurity.query.filter_by(user_id=current_user.id).first()


def _utc_datetime(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def send_verification_email(email_penerima, kode):
    api_key = os.getenv("RESEND_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("RESEND_API_KEY belum dikonfigurasi.")

    url = "https://api.resend.com/emails"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    data = {
        "from": "Kocheng App <noreply@kocheng.biz.id>",
        "to": [email_penerima],
        "subject": "Kode Verifikasi RemoRender",
        "html": f"""
        <div style="font-family:Arial,sans-serif;max-width:520px;margin:auto;
                    padding:28px;background:#111322;color:#f5f5ff;border-radius:14px">
          <h2 style="color:#b9a1ff">Verifikasi Email RemoRender</h2>
          <p>Gunakan kode berikut untuk menyelesaikan pendaftaran akun kamu.</p>
          <div style="font-size:34px;font-weight:bold;letter-spacing:9px;
                      padding:18px;background:#202039;text-align:center;
                      border-radius:10px">{kode}</div>
          <p>Kode berlaku selama <b>10 menit</b>.</p>
          <p style="color:#a5a5b8;font-size:12px">
            Jangan berikan kode ini kepada siapa pun. Jika kamu tidak merasa
            mendaftar RemoRender, abaikan email ini.
          </p>
        </div>
        """,
    }

    response = requests.post(url, headers=headers, json=data, timeout=20)
    if response.status_code not in (200, 201, 202):
        current_app.logger.error(
            "Resend email failed: HTTP %s - %s",
            response.status_code,
            response.text[:300],
        )
        raise RuntimeError("Resend gagal mengirim email verifikasi.")
    return True


@auth_bp.before_app_request
def enforce_primary_admin_2fa():
    if not current_user.is_authenticated or not _is_primary_admin(current_user):
        return None

    allowed = {
        "auth.twofa_setup", "auth.twofa_verify", "auth.logout",
        "auth.change_password", "static",
    }
    if request.endpoint in allowed or request.endpoint is None:
        return None

    security = _admin_security()
    if not security or not security.totp_enabled or not security.totp_secret:
        return redirect(url_for("auth.twofa_setup"))
    if not session.get("primary_admin_2fa_verified"):
        return redirect(url_for("auth.twofa_verify"))
    return None


@auth_bp.route("/2fa/setup", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per hour")
def twofa_setup():
    if not _is_primary_admin(current_user):
        return redirect(url_for("dashboard.index"))

    from .models import AdminSecurity
    security = _admin_security()
    if security and security.totp_enabled:
        return redirect(url_for("auth.twofa_verify"))

    if not security:
        security = AdminSecurity(user_id=current_user.id, totp_secret="")
        db.session.add(security)
        db.session.commit()

    if not security.totp_secret:
        security.totp_secret = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        db.session.commit()

    uri = (
        "otpauth://totp/RemoRender:"
        + current_user.email
        + "?secret=" + security.totp_secret
        + "&issuer=RemoRender&algorithm=SHA1&digits=6&period=30"
    )
    qr_svg = ""
    try:
        import qrcode
        import qrcode.image.svg
        qr = qrcode.QRCode(box_size=6, border=3)
        qr.add_data(uri)
        qr.make(fit=True)
        image = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
        import io
        output = io.BytesIO()
        image.save(output)
        qr_svg = base64.b64encode(output.getvalue()).decode("ascii")
    except Exception:
        current_app.logger.exception("Local 2FA QR generation failed")

    if request.method == "POST":
        current_password = request.form.get("current_password", "")
        if not check_password_hash(current_user.password_hash, current_password):
            flash("Password RemoRender tidak cocok. Aktivasi 2FA dibatalkan.", "danger")
        elif not _verify_totp(security.totp_secret, request.form.get("code")):
            flash("Kode authenticator tidak valid. Periksa waktu perangkat.", "danger")
        else:
            recovery = [secrets.token_hex(5).upper() for _ in range(10)]
            security.totp_enabled = True
            security.recovery_codes = json.dumps(
                [generate_password_hash(code) for code in recovery]
            )
            db.session.commit()
            session["primary_admin_2fa_verified"] = True
            flash("2FA aktif. Simpan kode pemulihan di tempat aman.", "success")
            return render_template("twofa_recovery.html", codes=recovery)

    return render_template(
        "twofa_setup.html",
        secret=security.totp_secret,
        qr_svg=qr_svg,
        uri=uri,
    )


@auth_bp.route("/2fa/recovery", methods=["GET"])
@login_required
def twofa_recovery():
    if not _is_primary_admin(current_user):
        return redirect(url_for("dashboard.index"))
    codes = session.pop("primary_admin_recovery_codes", None)
    if not codes:
        return redirect(url_for("dashboard.index"))
    return render_template("twofa_recovery.html", codes=codes)


@auth_bp.route("/2fa/verify", methods=["GET", "POST"])
@login_required
@limiter.limit("5 per minute")
def twofa_verify():
    if not _is_primary_admin(current_user):
        return redirect(url_for("dashboard.index"))

    security = _admin_security()
    if not security or not security.totp_enabled:
        return redirect(url_for("auth.twofa_setup"))

    if request.method == "POST":
        code = request.form.get("code", "").strip()
        if _verify_totp(security.totp_secret, code):
            session["primary_admin_2fa_verified"] = True
            return redirect(url_for("dashboard.index"))

        hashes = json.loads(security.recovery_codes or "[]")
        matched = next((i for i, hashed in enumerate(hashes)
                        if check_password_hash(hashed, code)), None)
        if matched is not None:
            hashes.pop(matched)
            security.recovery_codes = json.dumps(hashes)
            db.session.commit()
            session["primary_admin_2fa_verified"] = True
            flash("Kode pemulihan diterima. Sisa kode: " + str(len(hashes)), "warning")
            return redirect(url_for("dashboard.index"))

        flash("Kode salah atau sudah digunakan.", "danger")

    return render_template("twofa_verify.html")


@auth_bp.route("/register", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def register():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not name or len(name) > 80 or "@" not in email or len(password) < 10:
            flash("Lengkapi data. Password minimal 10 karakter.", "danger")
            return render_template("auth.html", mode="register")

        if User.query.filter_by(email=email).first():
            flash("Email sudah terdaftar. Silakan login.", "warning")
            return redirect(url_for("auth.login"))

        pending = EmailVerification.query.filter_by(email=email).first()
        now = datetime.now(timezone.utc)

        if pending and (now - _utc_datetime(pending.last_sent_at)).total_seconds() < 60:
            session["pending_verification_email"] = email
            flash("Kode verifikasi sudah dikirim. Periksa email kamu.", "info")
            return redirect(url_for("auth.verify_email"))

        code = str(secrets.randbelow(1000000)).zfill(6)

        if pending is None:
            pending = EmailVerification(email=email)

        pending.name = name
        pending.password_hash = generate_password_hash(password)
        pending.code_hash = generate_password_hash(code)
        pending.expires_at = now + timedelta(minutes=10)
        pending.attempts = 0
        pending.last_sent_at = now

        db.session.add(pending)

        try:
            send_verification_email(email, code)
            db.session.commit()
            session["pending_verification_email"] = email
            flash("Kode verifikasi telah dikirim ke email kamu.", "success")
            return redirect(url_for("auth.verify_email"))
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Registration verification email failed")
            flash(
                "Email verifikasi gagal dikirim. Periksa konfigurasi Resend atau coba lagi.",
                "danger",
            )

    return render_template("auth.html", mode="register")


@auth_bp.route("/verify-email", methods=["GET", "POST"])
@limiter.limit("10 per hour")
def verify_email():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    email = session.get("pending_verification_email")
    if not email:
        flash("Silakan mulai pendaftaran terlebih dahulu.", "warning")
        return redirect(url_for("auth.register"))

    pending_query = EmailVerification.query.filter_by(email=email)
    if request.method == "POST":
        pending_query = pending_query.with_for_update().populate_existing()

    pending = pending_query.first()
    if not pending:
        session.pop("pending_verification_email", None)
        flash("Data verifikasi tidak ditemukan. Silakan daftar kembali.", "warning")
        return redirect(url_for("auth.register"))

    if request.method == "POST":
        now = datetime.now(timezone.utc)

        if _utc_datetime(pending.expires_at) <= now:
            flash("Kode sudah kedaluwarsa. Kirim kode baru.", "warning")
            return render_template("auth.html", mode="verify", email=email)

        if pending.attempts >= 5:
            flash("Batas percobaan habis. Kirim kode baru.", "danger")
            return render_template("auth.html", mode="verify", email=email)

        code = request.form.get("code", "").strip()

        if not code.isdigit() or len(code) != 6 or not check_password_hash(
            pending.code_hash, code
        ):
            pending.attempts += 1
            db.session.commit()
            flash("Kode verifikasi salah.", "danger")
            return render_template("auth.html", mode="verify", email=email)

        if User.query.filter_by(email=email).first():
            db.session.delete(pending)
            db.session.commit()
            session.pop("pending_verification_email", None)
            flash("Email sudah terdaftar. Silakan login.", "warning")
            return redirect(url_for("auth.login"))

        user = User(
            name=pending.name,
            email=pending.email,
            password_hash=pending.password_hash,
            role="user",
            status="active",
            daily_quota=3,
            bonus_quota=0,
        )

        try:
            db.session.add(user)
            db.session.delete(pending)
            db.session.commit()
            session.pop("pending_verification_email", None)
            login_user(user)
            session.permanent = True
            sync_user_coin_from_github(user.id)
            flash("Email berhasil diverifikasi. Akun berhasil dibuat.", "success")
            return redirect(url_for("dashboard.index"))
        except Exception:
            db.session.rollback()
            current_app.logger.exception("Verified account creation failed")
            flash("Pembuatan akun gagal. Silakan coba lagi.", "danger")

    return render_template("auth.html", mode="verify", email=email)


@auth_bp.route("/register/resend-code", methods=["POST"])
@limiter.limit("5 per hour")
def resend_verification_code():
    email = session.get("pending_verification_email")
    if not email:
        flash("Sesi pendaftaran tidak ditemukan.", "warning")
        return redirect(url_for("auth.register"))

    pending = EmailVerification.query.filter_by(email=email).first()
    if not pending:
        session.pop("pending_verification_email", None)
        flash("Data pendaftaran tidak ditemukan.", "warning")
        return redirect(url_for("auth.register"))

    now = datetime.now(timezone.utc)
    elapsed = (now - _utc_datetime(pending.last_sent_at)).total_seconds()

    if elapsed < 60:
        flash("Tunggu 60 detik sebelum meminta kode baru.", "warning")
        return redirect(url_for("auth.verify_email"))

    code = str(secrets.randbelow(1000000)).zfill(6)
    pending.code_hash = generate_password_hash(code)
    pending.expires_at = now + timedelta(minutes=10)
    pending.attempts = 0
    pending.last_sent_at = now

    try:
        send_verification_email(email, code)
        db.session.commit()
        flash("Kode verifikasi baru berhasil dikirim.", "success")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Resend verification email failed")
        flash("Gagal mengirim kode baru. Coba lagi nanti.", "danger")

    return redirect(url_for("auth.verify_email"))


@auth_bp.route("/login", methods=["GET", "POST"])
@limiter.limit("15 per hour")
def login():
    if current_user.is_authenticated: return redirect(url_for("dashboard.index"))
    if request.method == "POST":
        email=request.form.get("email","").strip().lower()
        user=User.query.filter_by(email=email).first()
        if user and user.status=="active" and check_password_hash(user.password_hash,request.form.get("password","")):
            login_user(user)
            session.permanent = True
            sync_user_coin_from_github(user.id)
            session.pop("primary_admin_2fa_verified", None)
            return redirect(url_for("auth.change_password") if user.must_change_password else (url_for("auth.twofa_setup") if _is_primary_admin(user) else url_for("dashboard.index")))
        flash("Email atau password salah, atau akun dinonaktifkan.", "danger")
    return render_template("auth.html", mode="login")

@auth_bp.route("/logout", methods=["POST"])
@login_required
def logout():
    logout_user(); session.clear(); flash("Kamu sudah keluar.", "success"); return redirect(url_for("auth.login"))

@auth_bp.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method=="POST":
        old=request.form.get("old_password",""); new=request.form.get("new_password","")
        if current_user.has_local_password and not check_password_hash(current_user.password_hash,old):
            flash("Password lama tidak cocok.","danger")
        elif len(new)<12: flash("Password baru minimal 12 karakter.","danger")
        else:
            current_user.password_hash=generate_password_hash(new)
            current_user.has_local_password=True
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
                has_local_password=False,
                role="user",
                status="active",
                daily_quota=3,
                bonus_quota=0,
            )
            db.session.add(user)
            db.session.commit()

        login_user(user)
        session.permanent = True
        sync_user_coin_from_github(user.id)
        session.pop("primary_admin_2fa_verified", None)
        flash("Berhasil masuk menggunakan Google.", "success")
        return redirect(
            url_for("auth.change_password")
            if user.must_change_password
            else (url_for("auth.twofa_setup") if _is_primary_admin(user) else url_for("dashboard.index"))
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

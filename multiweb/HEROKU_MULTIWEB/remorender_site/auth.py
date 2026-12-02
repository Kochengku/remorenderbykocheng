from datetime import datetime, timezone
from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from .extensions import db, login_manager, limiter
from .models import User, get_user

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

from datetime import datetime, timezone
from functools import wraps
from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user
from werkzeug.security import generate_password_hash
from .extensions import db
from .models import User, RenderJob
from .services import audit

admin_bp=Blueprint("admin",__name__,url_prefix="/admin")
def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*a,**kw):
        if not current_user.is_admin: abort(403)
        return fn(*a,**kw)
    return wrapped

@admin_bp.route("/")
@admin_required
def index():
    users=User.query.order_by(User.created_at.desc()).limit(200).all()
    jobs=RenderJob.query.order_by(RenderJob.created_at.desc()).limit(100).all()
    statuses=["queued","dispatching","extracting","installing","in-progress","completed","failed"]
    counts={s:RenderJob.query.filter_by(status=s).count() for s in statuses}
    return render_template("admin.html",users=users,jobs=jobs,counts=counts)

@admin_bp.route("/users/<int:user_id>/update",methods=["POST"])
@admin_required
def update_user(user_id):
    target=db.session.get(User,user_id)
    if not target: abort(404)
    if target.role=="superadmin" and current_user.role!="superadmin": abort(403)
    target.daily_quota=max(0,min(100,int(request.form.get("daily_quota",3))))
    target.bonus_quota=max(0,min(1000,int(request.form.get("bonus_quota",0))))
    status=request.form.get("status","active")
    target.status=status if status in ("active","banned") else "active"
    target.updated_at=datetime.now(timezone.utc); db.session.commit()
    audit(current_user.email,"user.update",str(user_id),{"quota":target.daily_quota,"bonus":target.bonus_quota,"status":target.status})
    flash("Pengaturan user diperbarui.","success"); return redirect(url_for("admin.index"))

@admin_bp.route("/users/create-admin",methods=["POST"])
@admin_required
def create_admin():
    if current_user.role!="superadmin": abort(403)
    email=request.form.get("email","").strip().lower(); password=request.form.get("password","")
    if "@" not in email or len(password)<12 or User.query.filter_by(email=email).first():
        flash("Email tidak valid, password minimal 12 karakter, atau email sudah digunakan.","danger")
    else:
        db.session.add(User(email=email,name=email.split("@")[0],password_hash=generate_password_hash(password),
            role="admin",status="active",daily_quota=3,bonus_quota=0,must_change_password=True))
        db.session.commit(); audit(current_user.email,"admin.create",email)
        flash("Admin dibuat. Wajib mengganti password saat login pertama.","success")
    return redirect(url_for("admin.index"))

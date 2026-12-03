from datetime import datetime, timezone
import os
from functools import wraps

from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user

from .extensions import db
from .models import User, RenderJob, CoinTransaction
from .services import audit

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def primary_admin_email():
    return (
        os.getenv("PRIMARY_ADMIN_EMAIL")
        or os.getenv("ADMIN_EMAIL")
        or "adminrender@kocheng.biz.id"
    ).strip().lower()


def admin_required(fn):
    @wraps(fn)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return fn(*args, **kwargs)
    return wrapped


@admin_bp.route("/")
@admin_required
def index():
    users = User.query.order_by(User.created_at.desc()).limit(200).all()
    jobs = RenderJob.query.order_by(RenderJob.created_at.desc()).limit(100).all()
    statuses = ["queued", "dispatching", "extracting", "installing",
                "in-progress", "completed", "failed"]
    counts = {status: RenderJob.query.filter_by(status=status).count()
              for status in statuses}
    return render_template("admin.html", users=users, jobs=jobs, counts=counts,
                           primary_email=primary_admin_email())


@admin_bp.route("/users/<int:user_id>/update", methods=["POST"])
@admin_required
def update_user(user_id):
    target = db.session.get(User, user_id)
    if target is None:
        abort(404)

    if target.email.strip().lower() == primary_admin_email():
        abort(403)

    if target.is_admin and current_user.role != "superadmin":
        abort(403)

    try:
        daily = int(request.form.get("daily_quota", target.daily_quota))
        bonus = int(request.form.get("bonus_quota", target.bonus_quota))
    except (TypeError, ValueError):
        flash("Nilai kuota tidak valid.", "danger")
        return redirect(url_for("admin.index"))

    target.daily_quota = max(0, min(100, daily))
    target.bonus_quota = max(0, min(1000, bonus))
    status = request.form.get("status", "active")
    target.status = status if status in ("active", "banned") else "active"
    target.updated_at = datetime.now(timezone.utc)
    db.session.commit()

    audit(current_user.email, "user.update", str(user_id), {
        "quota": target.daily_quota,
        "bonus": target.bonus_quota,
        "status": target.status,
    })
    flash("Pengaturan pengguna diperbarui.", "success")
    return redirect(url_for("admin.index"))


@admin_bp.route("/users/<int:user_id>/economy", methods=["POST"])
@admin_required
def update_user_economy(user_id):
    target = (
        User.query.filter_by(id=user_id)
        .with_for_update()
        .first()
    )
    if target is None:
        abort(404)

    if target.email.strip().lower() == primary_admin_email():
        abort(403)

    if target.is_admin and current_user.role != "superadmin":
        abort(403)

    try:
        coin_delta = int(request.form.get("coin_delta", "0"))
        credit_delta = int(request.form.get("credit_delta", "0"))
    except (TypeError, ValueError):
        db.session.rollback()
        flash("Perubahan saldo harus berupa angka bulat.", "danger")
        return redirect(url_for("admin.index"))

    if abs(coin_delta) > 100000 or abs(credit_delta) > 100000:
        db.session.rollback()
        flash("Perubahan saldo maksimal 100.000 per transaksi.", "danger")
        return redirect(url_for("admin.index"))

    new_coins = (target.coin_balance or 0) + coin_delta
    new_credits = (target.render_credits or 0) + credit_delta

    if not (0 <= new_coins <= 1000000):
        db.session.rollback()
        flash("Saldo koin harus berada antara 0 dan 1.000.000.", "danger")
        return redirect(url_for("admin.index"))

    if not (0 <= new_credits <= 1000000):
        db.session.rollback()
        flash("Limit kredit harus berada antara 0 dan 1.000.000.", "danger")
        return redirect(url_for("admin.index"))

    target.coin_balance = new_coins
    target.render_credits = new_credits
    target.updated_at = datetime.now(timezone.utc)

    if coin_delta:
        db.session.add(CoinTransaction(
            user_id=target.id,
            amount=coin_delta,
            reason="Penyesuaian saldo oleh Admin",
            actor=current_user.email,
        ))

    db.session.commit()

    audit(current_user.email, "user.economy.update", str(user_id), {
        "coin_delta": coin_delta,
        "credit_delta": credit_delta,
        "coin_balance": new_coins,
        "render_credits": new_credits,
    })

    flash("Saldo koin dan limit kredit berhasil diperbarui.", "success")
    return redirect(url_for("admin.index"))


@admin_bp.route("/users/create-admin", methods=["POST"])
@admin_required
def create_admin():
    if current_user.role != "superadmin":
        abort(403)

    email = request.form.get("email", "").strip().lower()
    if not email or "@" not in email:
        flash("Masukkan alamat email yang valid.", "danger")
        return redirect(url_for("admin.index"))

    target = User.query.filter_by(email=email).first()
    if target is None:
        flash("Email belum terdaftar. Minta pengguna membuat akun terlebih dahulu.", "warning")
    elif target.email.strip().lower() == primary_admin_email():
        flash("Akun utama sudah menjadi Super Admin dan dilindungi.", "warning")
    elif target.role == "superadmin":
        flash("Akun tersebut sudah menjadi Super Admin.", "warning")
    elif target.role == "admin":
        flash("Akun tersebut sudah menjadi Admin.", "info")
    elif target.status != "active":
        flash("Akun tersebut tidak aktif. Aktifkan akunnya terlebih dahulu.", "danger")
    else:
        target.role = "admin"
        target.updated_at = datetime.now(timezone.utc)
        db.session.commit()
        audit(current_user.email, "admin.promote", email)
        flash("Akun berhasil dipromosikan menjadi Admin.", "success")

    return redirect(url_for("admin.index"))

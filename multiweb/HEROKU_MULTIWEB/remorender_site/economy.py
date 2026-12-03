import random
from datetime import datetime, timezone, timedelta

from flask import Blueprint, render_template, request, redirect, url_for, flash, abort
from flask_login import login_required, current_user

from .extensions import db
from .models import User, CoinSession, CoinTransaction

economy_bp = Blueprint("economy", __name__)

AFK_SECONDS = 60
SESSION_MAX_AGE = 15 * 60

REDEEM_PRICES = {
    1: 10,
    2: 19,
    3: 27,
    4: 34,
    5: 40,
    6: 47,
    7: 54,
    8: 61,
    9: 68,
    10: 75,
}


def utcnow():
    return datetime.now(timezone.utc)


def aware(value):
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


@economy_bp.route("/profile", methods=["GET", "POST"])
@login_required
def profile():
    if request.method == "POST":
        name = (request.form.get("name") or "").strip()
        bio = (request.form.get("bio") or "").strip()

        if not name or len(name) > 80:
            flash("Nama wajib diisi dan maksimal 80 karakter.", "danger")
        elif len(bio) > 500:
            flash("Bio maksimal 500 karakter.", "danger")
        else:
            current_user.name = name
            current_user.bio = bio
            current_user.updated_at = utcnow()
            db.session.commit()
            flash("Profil berhasil diperbarui.", "success")
            return redirect(url_for("economy.profile"))

    return render_template("profile.html")


@economy_bp.route("/coins")
@login_required
def coins():
    active_session = CoinSession.query.filter_by(
        user_id=current_user.id,
        status="active",
        claimed_at=None,
    ).order_by(CoinSession.started_at.desc()).first()

    if active_session:
        started = aware(active_session.started_at)
        if (utcnow() - started).total_seconds() > SESSION_MAX_AGE:
            active_session.status = "expired"
            db.session.commit()
            active_session = None

    transactions = CoinTransaction.query.filter_by(
        user_id=current_user.id
    ).order_by(CoinTransaction.created_at.desc()).limit(20).all()

    return render_template(
        "coins.html",
        active_session=active_session,
        afk_seconds=AFK_SECONDS,
        prices=REDEEM_PRICES,
        transactions=transactions,
    )


@economy_bp.route("/coins/afk/start", methods=["POST"])
@login_required
def start_afk():
    account = (
        User.query.filter_by(id=current_user.id)
        .with_for_update()
        .first()
    )
    if account is None:
        abort(404)

    active = CoinSession.query.filter_by(
        user_id=account.id,
        status="active",
        claimed_at=None,
    ).order_by(CoinSession.started_at.desc()).first()

    if active:
        age = (utcnow() - aware(active.started_at)).total_seconds()
        if age <= SESSION_MAX_AGE:
            db.session.rollback()
            flash("Sesi AFK sebelumnya masih aktif. Selesaikan sesi tersebut dahulu.", "warning")
            return redirect(url_for("economy.coins"))
        active.status = "expired"

    session = CoinSession(
        user_id=current_user.id,
        started_at=utcnow(),
        status="active",
    )
    db.session.add(session)
    db.session.commit()

    flash("Sesi AFK dimulai. Tunggu 60 detik untuk klaim koin.", "success")
    return redirect(url_for("economy.coins"))


@economy_bp.route("/coins/afk/cancel", methods=["POST"])
@login_required
def cancel_afk():
    session_id = request.form.get("session_id", type=int)
    if not session_id:
        return "", 204

    account = User.query.filter_by(id=current_user.id).with_for_update().first()
    if account is None:
        db.session.rollback()
        return "", 204

    session = CoinSession.query.filter_by(
        id=session_id, user_id=account.id,
        status="active", claimed_at=None
    ).with_for_update().first()

    if session is not None:
        session.status = "cancelled"
        db.session.commit()
    else:
        db.session.rollback()
    return "", 204


@economy_bp.route("/coins/afk/claim", methods=["POST"])
@login_required
def claim_afk():
    session_id = request.form.get("session_id", type=int)
    if not session_id:
        abort(400)

    # Gunakan urutan lock yang konsisten: User lalu CoinSession.
    account = (
        User.query.filter_by(id=current_user.id)
        .with_for_update()
        .first()
    )
    if account is None:
        db.session.rollback()
        abort(404)

    session = CoinSession.query.filter_by(
        id=session_id,
        user_id=current_user.id,
    ).with_for_update().first()

    if not session or session.status != "active" or session.claimed_at is not None:
        db.session.rollback()
        flash("Sesi AFK tidak valid atau sudah digunakan.", "danger")
        return redirect(url_for("economy.coins"))

    elapsed = (utcnow() - aware(session.started_at)).total_seconds()
    if elapsed < AFK_SECONDS:
        db.session.rollback()
        flash("Waktu AFK belum mencapai 60 detik.", "warning")
        return redirect(url_for("economy.coins"))

    if elapsed > SESSION_MAX_AGE:
        session.status = "expired"
        db.session.commit()
        flash("Sesi AFK kedaluwarsa. Mulai sesi baru.", "warning")
        return redirect(url_for("economy.coins"))

    reward = random.choices(
        [1, 2, 3, 5, 8],
        weights=[70, 20, 7, 2.5, 0.5],
        k=1,
    )[0]

    session.status = "claimed"
    session.claimed_at = utcnow()
    session.reward = reward
    account.coin_balance = (account.coin_balance or 0) + reward

    db.session.add(CoinTransaction(
        user_id=current_user.id,
        amount=reward,
        reason="Hadiah AFK 60 detik",
        actor="system",
    ))
    db.session.commit()

    flash(f"Berhasil! Kamu mendapatkan {reward} koin.", "success")
    return redirect(url_for("economy.coins"))


@economy_bp.route("/coins/redeem", methods=["POST"])
@login_required
def redeem():
    amount = request.form.get("amount", type=int)
    if amount not in REDEEM_PRICES:
        flash("Pilihan penukaran tidak valid.", "danger")
        return redirect(url_for("economy.coins"))

    price = REDEEM_PRICES[amount]
    user = User.query.filter_by(id=current_user.id).with_for_update().first()

    if user is None:
        db.session.rollback()
        abort(404)

    if (user.coin_balance or 0) < price:
        db.session.rollback()
        flash("Koin kamu belum mencukupi.", "warning")
        return redirect(url_for("economy.coins"))

    user.coin_balance = (user.coin_balance or 0) - price
    user.render_credits = (user.render_credits or 0) + amount

    db.session.add(CoinTransaction(
        user_id=user.id,
        amount=-price,
        reason=f"Penukaran {amount} limit render",
        actor="system",
    ))
    db.session.commit()

    flash(f"Berhasil menukar {price} koin menjadi {amount} limit render.", "success")
    return redirect(url_for("economy.coins"))

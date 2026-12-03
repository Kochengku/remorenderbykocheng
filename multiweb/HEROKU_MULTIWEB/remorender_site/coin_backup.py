import os
import json
import base64
import hmac
import requests

from datetime import datetime, timezone
from flask import Blueprint, request, jsonify, current_app

from sqlalchemy import func

from .extensions import db
from .models import User, CoinTransaction

coin_backup_bp = Blueprint("coin_backup", __name__)

BACKUP_PATH = "backups/remorender-coins.json"


def _github_config():
    token = os.getenv("GITHUB_TOKEN")
    repo = os.getenv("COIN_BACKUP_GITHUB_REPOSITORY")
    branch = os.getenv("COIN_BACKUP_GITHUB_BRANCH", "main")

    if not token or not repo:
        raise RuntimeError(
            "GITHUB_TOKEN dan COIN_BACKUP_GITHUB_REPOSITORY harus dikonfigurasi."
        )

    return token, repo, branch


def _headers(token):
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _file_url(repo):
    return f"https://api.github.com/repos/{repo}/contents/{BACKUP_PATH}"


def _utc(value):
    if value is None:
        return datetime.min.replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value):
    return _utc(value).isoformat()


def _parse_time(value):
    if not value:
        return datetime.min.replace(tzinfo=timezone.utc)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return _utc(parsed)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)


def _read_backup(token, repo, branch):
    response = requests.get(
        _file_url(repo),
        headers=_headers(token),
        params={"ref": branch},
        timeout=30,
    )

    if response.status_code == 404:
        return {"users": {}}, None

    response.raise_for_status()
    payload = response.json()

    raw = base64.b64decode(payload["content"])
    data = json.loads(raw.decode("utf-8"))

    if not isinstance(data, dict) or not isinstance(data.get("users"), dict):
        raise RuntimeError("Format JSON backup koin tidak valid.")

    return data, payload.get("sha")


def _latest_coin_times(user_ids=None):
    query = db.session.query(
        CoinTransaction.user_id,
        func.max(CoinTransaction.created_at),
    )

    if user_ids is not None:
        query = query.filter(CoinTransaction.user_id.in_(user_ids))

    return dict(query.group_by(CoinTransaction.user_id).all())


def _make_snapshot():
    users = User.query.order_by(User.id.asc()).all()
    latest_times = _latest_coin_times([u.id for u in users])

    records = {}

    for user in users:
        last_change = latest_times.get(user.id) or user.created_at
        records[str(user.id)] = {
            "balance": max(0, int(user.coin_balance or 0)),
            "coin_updated_at": _iso(last_change),
        }

    return {
        "version": 1,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "users": records,
    }


def _write_backup(data, sha, token, repo, branch):
    content = base64.b64encode(
        json.dumps(
            data,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        ).encode("utf-8")
    ).decode("ascii")

    payload = {
        "message": "Daily RemoRender coin balance backup",
        "content": content,
        "branch": branch,
    }

    if sha:
        payload["sha"] = sha

    response = requests.put(
        _file_url(repo),
        headers=_headers(token),
        json=payload,
        timeout=45,
    )

    if response.status_code not in (200, 201):
        raise RuntimeError(
            f"GitHub backup gagal: HTTP {response.status_code} "
            f"{response.text[:300]}"
        )

    return response.json()


def create_coin_backup():
    token, repo, branch = _github_config()
    snapshot = _make_snapshot()

    # Ambil SHA terbaru agar file yang sudah ada dapat diperbarui.
    _, sha = _read_backup(token, repo, branch)

    result = _write_backup(
        snapshot, sha, token, repo, branch
    )

    return {
        "users": len(snapshot["users"]),
        "captured_at": snapshot["captured_at"],
        "commit": result.get("commit", {}).get("sha"),
    }


def sync_user_coin_from_github(user_id):
    try:
        token, repo, branch = _github_config()
        backup, _ = _read_backup(token, repo, branch)

        record = backup["users"].get(str(user_id))
        if not isinstance(record, dict):
            return False

        backup_balance = record.get("balance")
        if (
            not isinstance(backup_balance, int)
            or isinstance(backup_balance, bool)
            or backup_balance < 0
        ):
            current_app.logger.warning(
                "Coin backup invalid for user id %s", user_id
            )
            return False

        backup_time = _parse_time(record.get("coin_updated_at"))

        account = (
            User.query.filter_by(id=user_id)
            .with_for_update()
            .first()
        )

        if account is None:
            return False

        local_time = _latest_coin_times([user_id]).get(user_id)
        local_time = _utc(local_time or account.created_at)

        local_balance = max(0, int(account.coin_balance or 0))

        # Saldo database yang lebih besar selalu dipertahankan.
        if backup_balance <= local_balance:
            return False

        # Jangan pulihkan snapshot yang lebih lama daripada transaksi lokal.
        if backup_time < local_time:
            current_app.logger.info(
                "Coin backup lama dilewati untuk user id %s", user_id
            )
            return False

        difference = backup_balance - local_balance
        account.coin_balance = backup_balance

        db.session.add(CoinTransaction(
            user_id=user_id,
            amount=difference,
            reason="Pemulihan saldo dari backup GitHub",
            actor="github-backup",
        ))

        db.session.commit()

        current_app.logger.info(
            "Coin balance restored for user id %s", user_id
        )
        return True

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Coin backup sync failed for user id %s", user_id
        )
        return False


@coin_backup_bp.route("/internal/sync-coin-github", methods=["POST"])
def sync_coin_github_endpoint():
    expected = os.getenv("COIN_BACKUP_SECRET", "")
    supplied = request.headers.get("X-Coin-Backup-Secret", "")

    if not expected:
        return jsonify(error="COIN_BACKUP_SECRET belum dikonfigurasi"), 503

    if not supplied or not hmac.compare_digest(supplied, expected):
        return jsonify(error="Unauthorized"), 401

    try:
        result = create_coin_backup()
        return jsonify(ok=True, **result), 200
    except Exception:
        current_app.logger.exception("Daily coin backup failed")
        return jsonify(error="Backup koin gagal. Periksa log server."), 502

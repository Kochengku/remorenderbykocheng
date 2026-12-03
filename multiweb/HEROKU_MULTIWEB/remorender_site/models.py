from datetime import datetime, timezone
from flask_login import UserMixin
from werkzeug.security import check_password_hash
from .extensions import db

class User(UserMixin, db.Model):
    __tablename__ = "remorender_users"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), nullable=False)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    has_local_password = db.Column(db.Boolean, nullable=False, default=True)
    role = db.Column(db.String(20), nullable=False, default="user")
    status = db.Column(db.String(20), nullable=False, default="active")
    daily_quota = db.Column(db.Integer, nullable=False, default=3)
    bonus_quota = db.Column(db.Integer, nullable=False, default=0)
    bio = db.Column(db.Text, nullable=False, default="")
    coin_balance = db.Column(db.Integer, nullable=False, default=0)
    render_credits = db.Column(db.Integer, nullable=False, default=0)
    must_change_password = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    @property
    def is_admin(self): return self.role in ("admin", "superadmin")
    @property
    def is_active(self): return self.status == "active"
    def get_id(self): return str(self.id)
    @property
    def _id(self): return self.id
    def get(self, key, default=None):
        aliases = {"_id": "id"}
        return getattr(self, aliases.get(key, key), default)

class RenderJob(db.Model):
    __tablename__ = "remorender_jobs"
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.String(36), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("remorender_users.id"), nullable=False, index=True)
    user_email = db.Column(db.String(255), nullable=False)
    zip_key = db.Column(db.String(500), nullable=False)
    composition_id = db.Column(db.String(255), nullable=False, default="")
    status = db.Column(db.String(30), nullable=False, default="queued", index=True)
    progress = db.Column(db.Integer, nullable=False, default=0)
    error = db.Column(db.Text)
    video_key = db.Column(db.String(500))
    video_url = db.Column(db.Text)
    video_expired = db.Column(db.Boolean, nullable=False, default=False)
    quota_day = db.Column(db.String(10), nullable=False, index=True)
    quota_charged = db.Column(db.Boolean, nullable=False, default=True)
    quota_source = db.Column(db.String(20), nullable=False, default="daily")
    retry_count = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True)
    updated_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    completed_at = db.Column(db.DateTime(timezone=True))
    expires_at = db.Column(db.DateTime(timezone=True), index=True)
    logs = db.relationship("JobLog", backref="job", cascade="all, delete-orphan", order_by="JobLog.created_at")
    def get(self, key, default=None):
        return getattr(self, key, default)

class JobLog(db.Model):
    __tablename__ = "remorender_job_logs"
    id = db.Column(db.Integer, primary_key=True)
    job_pk = db.Column(db.Integer, db.ForeignKey("remorender_jobs.id", ondelete="CASCADE"), nullable=False, index=True)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    @property
    def at(self): return self.created_at

class AuditLog(db.Model):
    __tablename__ = "remorender_audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor = db.Column(db.String(255), nullable=False)
    action = db.Column(db.String(100), nullable=False)
    target = db.Column(db.String(255))
    detail = db.Column(db.JSON)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc), index=True)

class Notification(db.Model):
    __tablename__ = "remorender_notifications"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("remorender_users.id", ondelete="CASCADE"), nullable=False, index=True)
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

class AppSetting(db.Model):
    __tablename__ = "remorender_app_settings"
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True, nullable=False)
    value = db.Column(db.Text, nullable=False)


class EmailVerification(db.Model):
    __tablename__ = "remorender_email_verifications"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    name = db.Column(db.String(80), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    code_hash = db.Column(db.String(255), nullable=False)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    last_sent_at = db.Column(db.DateTime(timezone=True), nullable=False)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )


def get_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


class AdminSecurity(db.Model):
    """Pengaturan 2FA untuk admin utama."""
    __tablename__ = "remorender_admin_security"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("remorender_users.id", ondelete="CASCADE"),
        unique=True,
        nullable=False,
        index=True,
    )
    totp_secret = db.Column(db.String(64), nullable=False, default="")
    totp_enabled = db.Column(db.Boolean, nullable=False, default=False)
    recovery_codes = db.Column(db.Text, nullable=False, default="[]")
    created_at = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc)
    )
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc)
    )


class CoinSession(db.Model):
    __tablename__ = "remorender_coin_sessions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("remorender_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    started_at = db.Column(db.DateTime(timezone=True), nullable=False)
    claimed_at = db.Column(db.DateTime(timezone=True))
    reward = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default="active", index=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )


class CoinTransaction(db.Model):
    __tablename__ = "remorender_coin_transactions"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey("remorender_users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    amount = db.Column(db.Integer, nullable=False)
    reason = db.Column(db.String(120), nullable=False)
    actor = db.Column(db.String(255), nullable=False, default="system")
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        index=True,
    )

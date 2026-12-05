import os
from datetime import datetime, timezone
from dotenv import load_dotenv
from sqlalchemy import inspect, text
load_dotenv("/var/www/remo/.env", override=False)
from flask import Flask, render_template, send_from_directory
from .config import Config
from .extensions import db, login_manager, csrf, limiter, oauth

def utcnow(): return datetime.now(timezone.utc)


def ensure_schema_extensions():
    """Tambah kolom baru secara idempotent tanpa menghapus data lama."""
    additions = {
        "remorender_users": {
            "bio": "TEXT NOT NULL DEFAULT ''",
            "coin_balance": "INTEGER NOT NULL DEFAULT 0",
            "render_credits": "INTEGER NOT NULL DEFAULT 0",
            "has_local_password": "BOOLEAN NOT NULL DEFAULT TRUE",
        },
        "remorender_jobs": {
            "quota_source": "VARCHAR(20) NOT NULL DEFAULT 'daily'",
        },
    }

    inspector = inspect(db.engine)
    existing_tables = set(inspector.get_table_names())

    for table, columns in additions.items():
        if table not in existing_tables:
            continue

        existing_columns = {
            column["name"] for column in inspector.get_columns(table)
        }

        for column, definition in columns.items():
            if column not in existing_columns:
                db.session.execute(text(
                    f'ALTER TABLE "{table}" ADD COLUMN "{column}" {definition}'
                ))

    db.session.commit()


def create_app():
    app=Flask(__name__); app.config.from_object(Config)
    if not app.config["SQLALCHEMY_DATABASE_URI"]:
        raise RuntimeError("DATABASE_URL belum diatur. Isi URL Heroku Postgres di .env.")
    db.init_app(app); login_manager.init_app(app); csrf.init_app(app); limiter.init_app(app)
    if app.config["GOOGLE_OAUTH_ENABLED"]:
        oauth.init_app(app)
        oauth.register(
            name="google",
            server_metadata_url="https://accounts.google.com/.well-known/openid-configuration",
            client_id=app.config["GOOGLE_CLIENT_ID"],
            client_secret=app.config["GOOGLE_CLIENT_SECRET"],
            client_kwargs={"scope": "openid email profile"},
        )
    login_manager.login_view="auth.login"; login_manager.login_message_category="warning"
    from .auth import auth_bp
    from .dashboard import dashboard_bp
    from .admin import admin_bp
    from .worker import worker_bp
    from .economy import economy_bp
    from .coin_backup import coin_backup_bp
    app.register_blueprint(auth_bp); app.register_blueprint(dashboard_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(economy_bp)
    csrf.exempt(coin_backup_bp)
    app.register_blueprint(coin_backup_bp)
    csrf.exempt(worker_bp)
    app.register_blueprint(worker_bp,url_prefix="/api/worker")
    @app.get("/sw.js")
    def monetag_service_worker():
        return send_from_directory(
            os.path.join(app.root_path, "static"),
            "sw.js",
            mimetype="application/javascript",
            max_age=0,
        )

    @app.context_processor
    def inject_globals(): return {"utcnow":utcnow, "google_oauth_enabled": app.config["GOOGLE_OAUTH_ENABLED"]}
    @app.errorhandler(413)
    def too_large(_): return render_template("error.html",code=413,message="File ZIP melebihi batas 100 MB."),413
    @app.errorhandler(404)
    def not_found(_): return render_template("error.html",code=404,message="Halaman tidak ditemukan."),404
    with app.app_context():
        db.create_all()  # Membuat tabel baru tanpa menghapus tabel lama.
        ensure_schema_extensions()
        bootstrap_admin()
    return app

def bootstrap_admin():
    from werkzeug.security import generate_password_hash
    from .models import User

    email = (
        os.getenv("PRIMARY_ADMIN_EMAIL")
        or os.getenv("ADMIN_EMAIL")
        or "adminrender@kocheng.biz.id"
    ).strip().lower()
    password = os.getenv("ADMIN_INITIAL_PASSWORD", "")

    if not email or "@" not in email:
        raise RuntimeError("PRIMARY_ADMIN_EMAIL tidak valid.")

    user = User.query.filter_by(email=email).first()

    if user is None:
        if not password:
            return
        user = User(
            email=email,
            name="Super Admin",
            password_hash=generate_password_hash(password),
            role="superadmin",
            status="active",
            daily_quota=3,
            bonus_quota=0,
            must_change_password=True,
        )
        db.session.add(user)
        db.session.commit()
        return

    # Pertahankan password akun lama.
    changed = False
    if user.role != "superadmin":
        user.role = "superadmin"
        changed = True
    if user.status != "active":
        user.status = "active"
        changed = True
    if changed:
        db.session.commit()



app = create_app()

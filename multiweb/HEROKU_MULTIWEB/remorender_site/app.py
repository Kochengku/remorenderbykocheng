import os
from datetime import datetime, timezone
from dotenv import load_dotenv
load_dotenv("/var/www/remo/.env", override=False)
from flask import Flask, render_template
from .config import Config
from .extensions import db, login_manager, csrf, limiter, oauth

def utcnow(): return datetime.now(timezone.utc)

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
    app.register_blueprint(auth_bp); app.register_blueprint(dashboard_bp)
    app.register_blueprint(admin_bp)
    csrf.exempt(worker_bp)
    app.register_blueprint(worker_bp,url_prefix="/api/worker")
    @app.context_processor
    def inject_globals(): return {"utcnow":utcnow, "google_oauth_enabled": app.config["GOOGLE_OAUTH_ENABLED"]}
    @app.errorhandler(413)
    def too_large(_): return render_template("error.html",code=413,message="File ZIP melebihi batas 100 MB."),413
    @app.errorhandler(404)
    def not_found(_): return render_template("error.html",code=404,message="Halaman tidak ditemukan."),404
    with app.app_context():
        db.create_all()  # Semua model memakai prefix remorender_; tabel lama tidak disentuh.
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

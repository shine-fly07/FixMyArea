import hmac
import logging
import os
import secrets
import tempfile
from datetime import timedelta
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix

from models.database import get_db, init_db, unread_notification_count
from routes.admin import admin_bp
from routes.auth import auth_bp
from routes.complaints import complaints_bp
from routes.main import main_bp


BASE_DIR = Path(__file__).resolve().parent


def _load_dotenv(dotenv_path):
    """Load key=value pairs from a local .env file without overriding existing env vars."""
    if not dotenv_path.is_file():
        return
    for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _env_bool(name, default=False):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


def create_app(test_config=None):
    """Application factory configured for local development and production WSGI hosting."""
    _load_dotenv(BASE_DIR / ".env")

    app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
        static_folder=str(BASE_DIR / "static"),
    )
    is_vercel = bool(os.environ.get("VERCEL") or os.environ.get("VERCEL_ENV"))
    is_https_paas = is_vercel or bool(
        os.environ.get("RENDER") or os.environ.get("RAILWAY_ENVIRONMENT") or os.environ.get("FLY_APP_NAME")
    )
    is_production = os.environ.get("FLASK_ENV", "").strip().lower() == "production" or is_https_paas

    secret_key = os.environ.get("SECRET_KEY", "").strip()
    if not secret_key:
        if is_production:
            app.logger.warning(
                "SECRET_KEY is not set in production; generating an ephemeral key. "
                "Set SECRET_KEY in your environment for persistent sessions."
            )
            secret_key = secrets.token_hex(32)
        else:
            secret_key = "dev-only-secret-key-change-in-production"

    default_data_dir = Path(tempfile.gettempdir()) / "fixmyarea" if is_vercel else BASE_DIR
    data_dir = Path(os.environ.get("DATA_DIR") or default_data_dir)
    database_path = Path(os.environ.get("DATABASE_PATH", data_dir / "database" / "fixmyarea.db"))
    upload_folder = Path(os.environ.get("UPLOAD_FOLDER", data_dir / "uploads"))
    env_database_url = (
        os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_URL")
        or os.environ.get("POSTGRES_PRISMA_URL")
        or ""
    ).strip()
    if test_config and "DATABASE" in test_config and "DATABASE_URL" not in test_config:
        env_database_url = ""

    app.config.from_mapping(
        SECRET_KEY=secret_key,
        DATABASE=database_path,
        DATABASE_URL=env_database_url,
        UPLOAD_FOLDER=upload_folder,
        STORE_UPLOADS_IN_DB=_env_bool("STORE_UPLOADS_IN_DB", default=bool(env_database_url) or is_vercel),
        MAX_CONTENT_LENGTH=int(os.environ.get("MAX_CONTENT_LENGTH_BYTES", str(5 * 1024 * 1024))),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=_env_bool("SESSION_COOKIE_SECURE", default=is_https_paas),
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        CSRF_ENABLED=True,
        IS_PRODUCTION=is_production,
        SHOW_DEMO_CREDENTIALS=_env_bool("SHOW_DEMO_CREDENTIALS", default=not is_production),
        ADMIN_NAME=os.environ.get("ADMIN_NAME", "System Administrator"),
        ADMIN_EMAIL=os.environ.get("ADMIN_EMAIL", "admin@fixmyarea.local"),
        ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD", "Admin@123"),
    )

    if test_config:
        app.config.update(test_config)
        if "STORE_UPLOADS_IN_DB" not in test_config:
            app.config["STORE_UPLOADS_IN_DB"] = bool(app.config.get("DATABASE_URL")) or is_vercel

    if not app.debug and not app.testing:
        logging.basicConfig(
            level=os.environ.get("LOG_LEVEL", "INFO"),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

    Path(app.config["UPLOAD_FOLDER"]).mkdir(parents=True, exist_ok=True)
    Path(app.config["DATABASE"]).parent.mkdir(parents=True, exist_ok=True)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

    init_db(app)

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(complaints_bp)
    app.register_blueprint(admin_bp)

    def get_csrf_token():
        token = session.get("_csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["_csrf_token"] = token
        return token

    @app.before_request
    def verify_csrf():
        if not app.config.get("CSRF_ENABLED", True):
            return
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            session_token = session.get("_csrf_token")
            submitted_token = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token")
            if not session_token or not submitted_token or not hmac.compare_digest(session_token, submitted_token):
                abort(403)

    @app.after_request
    def add_security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    @app.context_processor
    def inject_globals():
        count = 0
        if session.get("user_id") and session.get("role") != "admin":
            count = unread_notification_count(session["user_id"])

        def page_url(page):
            if not request.endpoint:
                return "#"
            args = request.args.to_dict(flat=True)
            args["page"] = page
            return url_for(request.endpoint, **(request.view_args or {}), **args)

        return {
            "unread_count": count,
            "page_url": page_url,
            "csrf_token": get_csrf_token,
            "show_demo_credentials": app.config.get("SHOW_DEMO_CREDENTIALS", False),
        }

    @app.route("/health")
    def health():
        try:
            db = get_db()
            db.execute("SELECT 1").fetchone()
            return jsonify({"status": "ok", "database": db.backend}), 200
        except Exception:
            app.logger.exception("Health check failed")
            return jsonify({"status": "error"}), 503

    @app.errorhandler(403)
    def forbidden(_error):
        return render_template(
            "error.html",
            code=403,
            title="Forbidden",
            message="Your session or security token could not be verified. Please refresh and try again.",
        ), 403

    @app.errorhandler(404)
    def not_found(_error):
        return render_template(
            "error.html",
            code=404,
            title="Page Not Found",
            message="The requested page could not be found.",
        ), 404

    @app.errorhandler(413)
    def payload_too_large(_error):
        return render_template(
            "error.html",
            code=413,
            title="File Too Large",
            message="Uploaded files must be 5 MB or smaller.",
        ), 413

    @app.errorhandler(500)
    def server_error(_error):
        return render_template(
            "error.html",
            code=500,
            title="Server Error",
            message="An unexpected error occurred. Please try again later.",
        ), 500

    return app


app = create_app()


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    port = int(os.environ.get("PORT", "5000"))
    app.run(host=host, port=port, debug=_env_bool("FLASK_DEBUG", default=False))

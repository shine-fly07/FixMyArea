import sqlite3
from functools import wraps
from pathlib import Path

from flask import current_app, flash, g, redirect, session, url_for
from werkzeug.security import generate_password_hash


STATUSES = ["Pending", "Under Review", "In Progress", "Resolved", "Rejected"]
PRIORITIES = ["Low", "Medium", "High", "Critical"]
CATEGORIES = [
    "Potholes",
    "Garbage accumulation",
    "Water leakage",
    "Broken streetlights",
    "Drainage problems",
    "Other civic complaints",
]


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"], timeout=30.0)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.execute("PRAGMA journal_mode = WAL")
        g.db.execute("PRAGMA busy_timeout = 30000")
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        db = get_db()
        schema_path = Path(app.root_path) / "database" / "schema.sql"
        existing = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='users'"
        ).fetchone()
        if existing:
            return
        with open(schema_path, "r", encoding="utf-8") as schema_file:
            db.executescript(schema_file.read())

        admin_name = app.config.get("ADMIN_NAME", "System Administrator")
        admin_email = app.config.get("ADMIN_EMAIL", "admin@fixmyarea.local").strip().lower()
        admin_password = app.config.get("ADMIN_PASSWORD", "Admin@123")
        if app.config.get("IS_PRODUCTION") and admin_password == "Admin@123":
            app.logger.warning(
                "Default admin password is in use in production. "
                "Set ADMIN_PASSWORD before deploying or rotate the admin password immediately."
            )

        db.execute(
            "INSERT INTO users (name, email, password_hash, role) VALUES (?, ?, ?, ?)",
            (
                admin_name,
                admin_email,
                generate_password_hash(admin_password),
                "admin",
            ),
        )
        db.commit()


def login_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("auth.login"))
        return view(**kwargs)

    return wrapped_view


def admin_required(view):
    @wraps(view)
    def wrapped_view(**kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("auth.login"))
        if session.get("role") != "admin":
            flash("Admin access is required.", "danger")
            return redirect(url_for("main.dashboard"))
        return view(**kwargs)

    return wrapped_view


def current_user():
    if "user_id" not in session:
        return None
    return get_db().execute("SELECT * FROM users WHERE id = ?", (session["user_id"],)).fetchone()


def unread_notification_count(user_id):
    return get_db().execute(
        "SELECT COUNT(*) AS total FROM notifications WHERE user_id = ? AND is_read = 0",
        (user_id,),
    ).fetchone()["total"]

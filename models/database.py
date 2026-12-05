import sqlite3
from datetime import date, datetime
from functools import wraps
from pathlib import Path
from urllib.parse import urlparse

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


def normalize_postgres_url(raw_url):
    """Normalize Postgres connection URLs and require TLS for non-local hosts."""
    url = raw_url.strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host and host not in {"localhost", "127.0.0.1", "::1"} and "sslmode=" not in url:
        separator = "&" if "?" in url else "?"
        url = f"{url}{separator}sslmode=require"
    return url


def convert_qmark_to_pyformat(sql):
    """Convert SQLite-style '?' placeholders to psycopg '%s' outside string literals."""
    out = []
    in_single = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_single and i + 1 < len(sql) and sql[i + 1] == "'":
                out.append("'")
                i += 2
                continue
            in_single = not in_single
        elif ch == "?" and not in_single:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def _normalize_row(row):
    if row is None:
        return None
    normalized = {}
    for key, value in dict(row).items():
        if isinstance(value, datetime):
            normalized[key] = value.strftime("%Y-%m-%d %H:%M:%S")
        elif isinstance(value, date):
            normalized[key] = value.strftime("%Y-%m-%d")
        elif isinstance(value, (memoryview, bytearray)):
            normalized[key] = bytes(value)
        else:
            normalized[key] = value
    return normalized


class _CursorWrapper:
    def __init__(self, cursor, backend):
        self._cursor = cursor
        self._backend = backend

    @property
    def lastrowid(self):
        return getattr(self._cursor, "lastrowid", None)

    def fetchone(self):
        row = self._cursor.fetchone()
        return _normalize_row(row) if self._backend == "postgres" else row

    def fetchall(self):
        rows = self._cursor.fetchall()
        if self._backend == "postgres":
            return [_normalize_row(row) for row in rows]
        return rows


class DBConnection:
    """Thin database adapter supporting both SQLite and PostgreSQL backends."""

    def __init__(self, conn, backend):
        self.conn = conn
        self.backend = backend

    def execute(self, sql, params=()):
        if self.backend == "postgres":
            pg_sql = convert_qmark_to_pyformat(sql)
            cur = self.conn.execute(pg_sql, tuple(params) if params is not None else ())
            return _CursorWrapper(cur, "postgres")
        return _CursorWrapper(self.conn.execute(sql, params), "sqlite")

    def insert_and_get_id(self, sql, params=()):
        if self.backend == "postgres":
            pg_sql = convert_qmark_to_pyformat(sql.rstrip().rstrip(";"))
            if "returning " not in pg_sql.lower():
                pg_sql = f"{pg_sql} RETURNING id"
            row = self.conn.execute(pg_sql, tuple(params)).fetchone()
            return row["id"]
        cur = self.conn.execute(sql, params)
        return cur.lastrowid

    def executescript(self, sql):
        if self.backend == "postgres":
            self.conn.execute(sql)
        else:
            self.conn.executescript(sql)

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()

    def date_expr(self, col):
        return f"TO_CHAR({col}, 'YYYY-MM-DD')" if self.backend == "postgres" else f"date({col})"

    def month_expr(self, col):
        return f"TO_CHAR({col}, 'YYYY-MM')" if self.backend == "postgres" else f"strftime('%Y-%m', {col})"

    def date_ge_clause(self, col):
        return f"{col}::date >= CAST(? AS DATE)" if self.backend == "postgres" else f"date({col}) >= date(?)"

    def date_le_clause(self, col):
        return f"{col}::date <= CAST(? AS DATE)" if self.backend == "postgres" else f"date({col}) <= date(?)"

    def ilike_expr(self, col):
        return f"{col} ILIKE ?" if self.backend == "postgres" else f"{col} LIKE ?"


def _connect_for_app(app_config):
    database_url = (app_config.get("DATABASE_URL") or "").strip()
    if database_url:
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(normalize_postgres_url(database_url), row_factory=dict_row, connect_timeout=10)
        return DBConnection(conn, "postgres")

    conn = sqlite3.connect(app_config["DATABASE"], timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return DBConnection(conn, "sqlite")


def get_db():
    if "db" not in g:
        g.db = _connect_for_app(current_app.config)
    return g.db


def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db(app):
    app.teardown_appcontext(close_db)
    with app.app_context():
        db = get_db()
        if db.backend == "postgres":
            has_schema = db.execute("SELECT to_regclass('public.complaint_images') AS name").fetchone()["name"] is not None
        else:
            has_schema = (
                db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='complaint_images'"
                ).fetchone()
                is not None
            )

        if not has_schema:
            schema_filename = "schema_postgres.sql" if db.backend == "postgres" else "schema.sql"
            schema_path = Path(app.root_path) / "database" / schema_filename
            with open(schema_path, "r", encoding="utf-8") as schema_file:
                db.executescript(schema_file.read())

        user_count = db.execute("SELECT COUNT(*) AS total FROM users").fetchone()["total"]
        if user_count == 0:
            admin_name = app.config.get("ADMIN_NAME", "System Administrator")
            admin_email = app.config.get("ADMIN_EMAIL", "admin@fixmyarea.local").strip().lower()
            admin_password = app.config.get("ADMIN_PASSWORD", "Admin@123")
            if app.config.get("IS_PRODUCTION") and admin_password == "Admin@123":
                app.logger.warning(
                    "Default admin password is in use in production. "
                    "Set ADMIN_PASSWORD before deploying or rotate the admin password immediately."
                )

            db.execute(
                """
                INSERT INTO users (name, email, password_hash, role)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (email) DO NOTHING
                """,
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

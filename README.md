# FixMyArea

FixMyArea is a production-ready Civic Issue Tracker built with Flask, SQLite, Bootstrap 5, Chart.js, and vanilla JavaScript.

## Features

- Citizen registration, login, logout, complaint filing, validated image upload, editing before assignment, tracking timeline, and notifications.
- Admin login, analytics dashboard, filtering, searching, pagination, status updates, priority assignment, remarks, user management, spam deletion, CSV export, and statistics.
- Responsive Bootstrap 5 UI with sidebar navigation, top navbar, data tables, charts, image preview, notification badge, and dark mode.
- SQLite database (WAL mode) with automatic initialization, CSRF protection, security headers, reverse-proxy support (`ProxyFix`), and a `/health` endpoint.

## Run Locally

```bash
git clone https://github.com/shine-fly07/FixMyArea.git
cd FixMyArea
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open [http://127.0.0.1:5000](http://127.0.0.1:5000).

To run with a production WSGI server on Windows:

```bash
waitress-serve --host=127.0.0.1 --port=5000 app:app
```

## Production Deployment

1. Copy `.env.example` to `.env` (or configure environment variables in your hosting provider) and set a strong `SECRET_KEY` and `ADMIN_PASSWORD`.
2. Mount persistent storage and point `DATA_DIR` (or `DATABASE_PATH` and `UPLOAD_FOLDER`) to it so the SQLite database and uploaded images persist across restarts.
3. Because SQLite is single-writer, keep `WEB_CONCURRENCY=1` and scale concurrency with threads (`GUNICORN_THREADS=4`).

### Gunicorn (Linux / PaaS / Procfile)

```bash
gunicorn app:app --config gunicorn.conf.py
```

### Docker

```bash
docker build -t fixmyarea .
docker run -d -p 5000:5000 \
  -e SECRET_KEY="replace-with-random-secret" \
  -e ADMIN_PASSWORD="replace-with-strong-password" \
  -e SESSION_COOKIE_SECURE="false" \
  -v fixmyarea_data:/data \
  fixmyarea
```

### Render

`render.yaml` is included for Blueprint deployment with `/health` health checks (note: Render persistent disks require a paid plan rather than `free`).

### Vercel

[vercel.json](vercel.json) and [api/index.py](api/index.py) route requests to the Flask app as a serverless function.

- Set `SECRET_KEY` (and `ADMIN_PASSWORD`) in **Vercel Project Settings -> Environment Variables** so sessions and CSRF tokens remain valid across serverless instances.
- Because Vercel's deployment filesystem is read-only, when `VERCEL` is detected the app automatically stores SQLite and uploads in `/tmp/fixmyarea`. Note that `/tmp` on Vercel is ephemeral and resets between cold starts; for permanent storage use a stateful host (Docker, Render with disk, Railway) or an external database and object store.

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `SECRET_KEY` | Dev fallback | Required random secret key in production |
| `FLASK_ENV` | unset | Set to `production` for production defaults |
| `SESSION_COOKIE_SECURE` | `true` in production | Send session cookies only over HTTPS |
| `DATA_DIR` | Project root | Base directory for `database/fixmyarea.db` and `uploads/` |
| `DATABASE_PATH` | `<DATA_DIR>/database/fixmyarea.db` | Explicit SQLite file path |
| `UPLOAD_FOLDER` | `<DATA_DIR>/uploads` | Explicit upload directory path |
| `ADMIN_NAME` | `System Administrator` | Initial seeded admin display name |
| `ADMIN_EMAIL` | `admin@fixmyarea.local` | Initial seeded admin email |
| `ADMIN_PASSWORD` | `Admin@123` | Initial seeded admin password |
| `SHOW_DEMO_CREDENTIALS` | `false` in production | Show default admin hint on `/login` |
| `PORT` | `5000` | HTTP port to bind |

## Health Check

`GET /health` verifies SQLite connectivity and returns `{"status": "ok"}` with HTTP `200`.

## Default Local Admin Credentials

- Email: `admin@fixmyarea.local`
- Password: `Admin@123`

## Database

The app creates `database/fixmyarea.db` automatically on first run. To recreate the schema manually, run:

```bash
sqlite3 database/fixmyarea.db < database/schema.sql
```

Uploaded complaint images are stored in `uploads/`.

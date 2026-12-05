import io
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import create_app
from models.database import DBConnection, _normalize_row, convert_qmark_to_pyformat, normalize_postgres_url


PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
    b"\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01H\xaf\xa4q\x00\x00\x00\x00IEND\xaeB`\x82"
)


class FixMyAreaDeployReadinessTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.base_path = Path(self.temp_dir.name)
        self.app = create_app(
            {
                "TESTING": True,
                "DATABASE": self.base_path / "test.db",
                "UPLOAD_FOLDER": self.base_path / "uploads",
                "SECRET_KEY": "test-secret-key",
                "SESSION_COOKIE_SECURE": False,
                "ADMIN_EMAIL": "admin@example.com",
                "ADMIN_PASSWORD": "StrongPassword123!",
                "SHOW_DEMO_CREDENTIALS": False,
            }
        )
        self.client = self.app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _get_csrf(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        match = re.search(r'name="csrf_token" value="([^"]+)"', response.get_data(as_text=True))
        self.assertIsNotNone(match, f"CSRF token missing on {path}")
        return match.group(1)

    def test_health_and_security_headers(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"status": "ok", "database": "sqlite"})
        self.assertEqual(response.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(response.headers.get("X-Frame-Options"), "SAMEORIGIN")
        self.assertEqual(response.headers.get("Referrer-Policy"), "strict-origin-when-cross-origin")

    def test_demo_credentials_hidden_when_disabled(self):
        response = self.client.get("/login")
        self.assertNotIn("Admin@123", response.get_data(as_text=True))

    def test_csrf_blocks_unauthenticated_or_missing_token_post(self):
        response = self.client.post(
            "/login",
            data={"email": "admin@example.com", "password": "StrongPassword123!"},
        )
        self.assertEqual(response.status_code, 403)

    def test_404_renders_error_page(self):
        response = self.client.get("/does-not-exist")
        self.assertEqual(response.status_code, 404)
        self.assertIn("Page Not Found", response.get_data(as_text=True))

    def test_citizen_and_admin_end_to_end_flow(self):
        # Register citizen
        csrf = self._get_csrf("/register")
        reg = self.client.post(
            "/register",
            data={
                "csrf_token": csrf,
                "name": "Jane Citizen",
                "email": "jane@example.com",
                "password": "Password123!",
                "confirm": "Password123!",
            },
            follow_redirects=True,
        )
        self.assertEqual(reg.status_code, 200)
        self.assertIn("Registration successful", reg.get_data(as_text=True))

        # Login citizen
        csrf = self._get_csrf("/login")
        login = self.client.post(
            "/login",
            data={"csrf_token": csrf, "email": "jane@example.com", "password": "Password123!"},
            follow_redirects=True,
        )
        self.assertEqual(login.status_code, 200)
        self.assertIn("My Dashboard", login.get_data(as_text=True))

        # Reject spoofed non-image file
        csrf = self._get_csrf("/complaints/new")
        bad_upload = self.client.post(
            "/complaints/new",
            data={
                "csrf_token": csrf,
                "title": "Fake upload",
                "category": "Potholes",
                "description": "Not an image",
                "location": "Main St",
                "image": (io.BytesIO(b"not-a-real-png"), "fake.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_upload.status_code, 200)
        self.assertIn("does not appear to be a valid image", bad_upload.get_data(as_text=True))

        # Submit valid complaint with PNG image and formula-like title for CSV safety test
        csrf = self._get_csrf("/complaints/new")
        created = self.client.post(
            "/complaints/new",
            data={
                "csrf_token": csrf,
                "title": "=SUM(A1:A2) Pothole",
                "category": "Potholes",
                "description": "Deep pothole near crosswalk",
                "location": "Oak Avenue",
                "image": (io.BytesIO(PNG_BYTES), "pothole.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(created.status_code, 200)
        self.assertIn("FMA-000001", created.get_data(as_text=True))
        uploaded_files = list((self.base_path / "uploads").iterdir())
        self.assertEqual(len(uploaded_files), 1)

        # Logout and login as custom seeded admin
        self.client.get("/logout")
        csrf = self._get_csrf("/login")
        admin_login = self.client.post(
            "/login",
            data={"csrf_token": csrf, "email": "admin@example.com", "password": "StrongPassword123!"},
            follow_redirects=True,
        )
        self.assertEqual(admin_login.status_code, 200)
        self.assertIn("Admin Dashboard", admin_login.get_data(as_text=True))

        # Export CSV and verify formula escaping
        csv_resp = self.client.get("/admin/export.csv")
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn("'=SUM(A1:A2) Pothole", csv_resp.get_data(as_text=True))

        # Delete complaint and verify uploaded file cleanup
        csrf = self._get_csrf("/admin/complaints")
        deleted = self.client.post(
            "/admin/complaints/1/delete",
            data={"csrf_token": csrf},
            follow_redirects=True,
        )
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(list((self.base_path / "uploads").iterdir()), [])

    def test_vercel_defaults_to_temp_storage(self):
        vercel_tmp = self.base_path / "vercel_tmp"
        with (
            mock.patch("app.tempfile.gettempdir", return_value=str(vercel_tmp)),
            mock.patch.dict(os.environ, {"VERCEL": "1", "SECRET_KEY": "vercel-test-secret"}, clear=False),
        ):
            os.environ.pop("DATA_DIR", None)
            os.environ.pop("DATABASE_PATH", None)
            os.environ.pop("UPLOAD_FOLDER", None)
            v_app = create_app({"TESTING": True})
            expected_base = vercel_tmp / "fixmyarea"
            self.assertEqual(Path(v_app.config["DATABASE"]), expected_base / "database" / "fixmyarea.db")
            self.assertEqual(Path(v_app.config["UPLOAD_FOLDER"]), expected_base / "uploads")
            self.assertTrue(v_app.config["SESSION_COOKIE_SECURE"])
            self.assertTrue(v_app.config["STORE_UPLOADS_IN_DB"])
            self.assertEqual(v_app.test_client().get("/health").status_code, 200)

    def test_db_backed_image_storage_and_cleanup(self):
        db_app = create_app(
            {
                "TESTING": True,
                "DATABASE": self.base_path / "img_test.db",
                "UPLOAD_FOLDER": self.base_path / "img_uploads",
                "STORE_UPLOADS_IN_DB": True,
                "SECRET_KEY": "test-secret-key",
                "SESSION_COOKIE_SECURE": False,
                "ADMIN_EMAIL": "admin@example.com",
                "ADMIN_PASSWORD": "StrongPassword123!",
            }
        )
        client = db_app.test_client()

        login_page = client.get("/login")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', login_page.get_data(as_text=True)).group(1)
        client.post(
            "/login",
            data={"csrf_token": csrf, "email": "admin@example.com", "password": "StrongPassword123!"},
        )
        new_page = client.get("/complaints/new")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', new_page.get_data(as_text=True)).group(1)
        created = client.post(
            "/complaints/new",
            data={
                "csrf_token": csrf,
                "title": "DB image test",
                "category": "Potholes",
                "description": "Stored in DB",
                "location": "1st Ave",
                "image": (io.BytesIO(PNG_BYTES), "evidence.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(list((self.base_path / "img_uploads").iterdir()), [])

        img_match = re.search(r"/complaints/uploads/([a-f0-9]+\.png)", created.get_data(as_text=True))
        self.assertIsNotNone(img_match)
        img_resp = client.get(f"/complaints/uploads/{img_match.group(1)}")
        self.assertEqual(img_resp.status_code, 200)
        self.assertEqual(img_resp.mimetype, "image/png")
        self.assertEqual(img_resp.data, PNG_BYTES)

        list_page = client.get("/admin/complaints")
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', list_page.get_data(as_text=True)).group(1)
        client.post("/admin/complaints/1/delete", data={"csrf_token": csrf})
        self.assertEqual(client.get(f"/complaints/uploads/{img_match.group(1)}").status_code, 404)

    def test_postgres_adapter_helpers_and_schema(self):
        self.assertEqual(
            convert_qmark_to_pyformat("SELECT * FROM users WHERE email = ? AND note = 'why?'"),
            "SELECT * FROM users WHERE email = %s AND note = 'why?'",
        )
        self.assertEqual(
            normalize_postgres_url("postgres://u:p@ep-cool.neon.tech/neondb"),
            "postgresql://u:p@ep-cool.neon.tech/neondb?sslmode=require",
        )
        self.assertEqual(
            normalize_postgres_url("postgresql://u:p@localhost:5432/fixmyarea"),
            "postgresql://u:p@localhost:5432/fixmyarea",
        )

        from datetime import datetime

        norm = _normalize_row({"created_at": datetime(2026, 12, 5, 15, 30, 0), "data": memoryview(b"abc")})
        self.assertEqual(norm["created_at"], "2026-12-05 15:30:00")
        self.assertEqual(norm["data"], b"abc")

        pg_db = DBConnection(mock.MagicMock(), "postgres")
        self.assertEqual(pg_db.date_expr("created_at"), "TO_CHAR(created_at, 'YYYY-MM-DD')")
        self.assertEqual(pg_db.month_expr("created_at"), "TO_CHAR(created_at, 'YYYY-MM')")
        self.assertEqual(pg_db.ilike_expr("title"), "title ILIKE ?")

        schema_pg = (Path(__file__).resolve().parent.parent / "database" / "schema_postgres.sql").read_text(encoding="utf-8")
        for table in ("users", "complaints", "complaint_history", "notifications", "complaint_images"):
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", schema_pg)


if __name__ == "__main__":
    unittest.main()


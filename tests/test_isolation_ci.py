"""Repeatable two-user API isolation acceptance test for CI.

Runs entirely against a temporary SQLite metadata database and two distinct
temporary SQLite source databases. Requires no private credentials, no paid
model calls, and no live external database.

Usage:
    python -m unittest tests/test_isolation_ci.py -v
"""

import os
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

# Ensure repository root is importable
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

# Guarantee dummy config values before importing app modules so CI needs no .env
os.environ.setdefault("GROQ_API_KEY", "ci-dummy-groq-key")
os.environ.setdefault("JWT_SECRET", "ci-test-jwt-secret-not-for-production")

_BOOTSTRAP_TMPDIR = tempfile.TemporaryDirectory(prefix="aidb_iso_bootstrap_")
os.environ["METADATA_DB_PATH"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "bootstrap_meta.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import metadata_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services.history_service import save_query  # noqa: E402


def _create_source_db(path: str, table_name: str, rows: list[tuple[str, int]]) -> None:
    conn = sqlite3.connect(path)
    try:
        cur = conn.cursor()
        cur.execute(
            f"""
            CREATE TABLE {table_name} (
                claim_id TEXT PRIMARY KEY,
                amount_cents INTEGER NOT NULL
            )
            """
        )
        cur.executemany(
            f"INSERT INTO {table_name} (claim_id, amount_cents) VALUES (?, ?)",
            rows,
        )
        conn.commit()
    finally:
        conn.close()


class TestTwoUserApiIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="aidb_two_user_iso_")
        cls.meta_db_path = os.path.join(cls.tmpdir.name, "test_metadata.db")
        cls.source_a_path = os.path.join(cls.tmpdir.name, "source_alpha.db")
        cls.source_b_path = os.path.join(cls.tmpdir.name, "source_beta.db")

        _create_source_db(
            cls.source_a_path,
            "alpha_claims",
            [("00123", 10000), ("00124", 5500)],
        )
        _create_source_db(
            cls.source_b_path,
            "beta_remittances",
            [("00999", 8500)],
        )

        # Redirect metadata_db away from any working assistant_metadata.db
        cls._db_path_patch = patch.object(metadata_db, "DB_PATH", cls.meta_db_path)
        cls._db_path_patch.start()
        metadata_db.init_metadata_db()

        cls.client = TestClient(app)

        # Register and sign in User A and User B through actual auth routes
        cls.user_a = cls._register_and_login(
            "alice_iso", "alice_iso@example.com", "AlicePass123!"
        )
        cls.user_b = cls._register_and_login(
            "bob_iso", "bob_iso@example.com", "BobPass123!"
        )

    @classmethod
    def tearDownClass(cls):
        cls._db_path_patch.stop()
        cls.tmpdir.cleanup()
        _BOOTSTRAP_TMPDIR.cleanup()

    @classmethod
    def _register_and_login(cls, username: str, email: str, password: str) -> dict:
        reg = cls.client.post(
            "/auth/register",
            json={"username": username, "email": email, "password": password},
        )
        assert reg.status_code == 200, f"Register failed: {reg.status_code} {reg.text}"

        login = cls.client.post(
            "/auth/login",
            json={"username": username, "password": password},
        )
        assert login.status_code == 200, f"Login failed: {login.status_code} {login.text}"
        body = login.json()
        return {
            "id": body["user"]["id"],
            "username": body["user"]["username"],
            "headers": {"Authorization": f"Bearer {body['access_token']}"},
        }

    def _connect_sqlite(self, user: dict, db_path: str) -> None:
        res = self.client.post(
            "/test-connection",
            json={
                "db_type": "sqlite",
                "host": "localhost",
                "port": 0,
                "database": db_path,
                "username": "sqlite",
                "password": "",
            },
            headers=user["headers"],
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(res.json()["message"], "Connection successful")

    def test_two_user_schema_history_reports_and_disconnect_isolation(self):
        # 1. Connect each user to a distinct temporary SQLite source
        self._connect_sqlite(self.user_a, self.source_a_path)
        self._connect_sqlite(self.user_b, self.source_b_path)

        # 2. Confirm each user sees only their own schema and table data
        schema_a = self.client.get("/schema", headers=self.user_a["headers"])
        schema_b = self.client.get("/schema", headers=self.user_b["headers"])
        self.assertEqual(schema_a.status_code, 200, schema_a.text)
        self.assertEqual(schema_b.status_code, 200, schema_b.text)
        self.assertEqual(schema_a.json()["tables"], ["alpha_claims"])
        self.assertEqual(schema_b.json()["tables"], ["beta_remittances"])

        counts_a = self.client.get("/table-counts", headers=self.user_a["headers"])
        counts_b = self.client.get("/table-counts", headers=self.user_b["headers"])
        self.assertEqual(counts_a.status_code, 200, counts_a.text)
        self.assertEqual(counts_b.status_code, 200, counts_b.text)
        self.assertEqual(counts_a.json(), {"alpha_claims": 2})
        self.assertEqual(counts_b.json(), {"beta_remittances": 1})

        data_a = self.client.get("/table-data/alpha_claims", headers=self.user_a["headers"])
        data_b = self.client.get("/table-data/beta_remittances", headers=self.user_b["headers"])
        self.assertEqual(data_a.status_code, 200, data_a.text)
        self.assertEqual(data_b.status_code, 200, data_b.text)
        self.assertEqual([r["claim_id"] for r in data_a.json()["data"]], ["00123", "00124"])
        self.assertEqual([r["claim_id"] for r in data_b.json()["data"]], ["00999"])

        # Cross-user table access must not expose the other user's table
        cross_read = self.client.get(
            "/table-data/beta_remittances", headers=self.user_a["headers"]
        )
        self.assertEqual(cross_read.status_code, 404)

        # 3. Confirm query history is strictly isolated per user
        save_query(
            question="Alice confidential claim total",
            sql="SELECT SUM(amount_cents) FROM alpha_claims",
            execution_time_ms=12,
            success=True,
            row_count=1,
            user_id=self.user_a["id"],
        )
        save_query(
            question="Bob confidential remittance total",
            sql="SELECT SUM(amount_cents) FROM beta_remittances",
            execution_time_ms=9,
            success=True,
            row_count=1,
            user_id=self.user_b["id"],
        )

        hist_a = self.client.get("/history", headers=self.user_a["headers"])
        hist_b = self.client.get("/history", headers=self.user_b["headers"])
        self.assertEqual(hist_a.status_code, 200, hist_a.text)
        self.assertEqual(hist_b.status_code, 200, hist_b.text)
        self.assertEqual(
            [row["question"] for row in hist_a.json()],
            ["Alice confidential claim total"],
        )
        self.assertEqual(
            [row["question"] for row in hist_b.json()],
            ["Bob confidential remittance total"],
        )

        self.assertEqual(
            self.client.get("/history/count", headers=self.user_a["headers"]).json(),
            {"total_queries": 1},
        )
        self.assertEqual(
            self.client.get("/history/latest", headers=self.user_b["headers"]).json()[0]["question"],
            "Bob confidential remittance total",
        )

        # User B cannot delete User A's history entry
        alice_log_id = hist_a.json()[0]["id"]
        forbidden_del = self.client.delete(
            f"/history/{alice_log_id}", headers=self.user_b["headers"]
        )
        self.assertEqual(forbidden_del.status_code, 404)
        self.assertEqual(len(self.client.get("/history", headers=self.user_a["headers"]).json()), 1)

        # 4. Confirm saved reports and favorites are isolated per user
        rep_a = self.client.post(
            "/saved-reports",
            json={
                "report_name": "Alice Report",
                "question": "Alice claims",
                "generated_sql": "SELECT * FROM alpha_claims",
                "chart_type": "table",
            },
            headers=self.user_a["headers"],
        )
        self.assertEqual(rep_a.status_code, 200, rep_a.text)
        rep_a_id = rep_a.json()["id"]

        self.assertEqual(len(self.client.get("/saved-reports", headers=self.user_a["headers"]).json()), 1)
        self.assertEqual(self.client.get("/saved-reports", headers=self.user_b["headers"]).json(), [])
        self.assertEqual(
            self.client.delete(f"/saved-reports/{rep_a_id}", headers=self.user_b["headers"]).status_code,
            400,
        )

        fav_a = self.client.post(
            "/favorites",
            json={
                "question": "Alice favorite",
                "generated_sql": "SELECT * FROM alpha_claims",
            },
            headers=self.user_a["headers"],
        )
        self.assertEqual(fav_a.status_code, 200, fav_a.text)
        fav_a_id = fav_a.json()["id"]

        self.assertEqual(len(self.client.get("/favorites", headers=self.user_a["headers"]).json()), 1)
        self.assertEqual(self.client.get("/favorites", headers=self.user_b["headers"]).json(), [])
        self.assertEqual(
            self.client.delete(f"/favorites/{fav_a_id}", headers=self.user_b["headers"]).status_code,
            400,
        )

        # 5. Disconnecting User A leaves User B connected and unaffected
        disc_a = self.client.post("/disconnect", headers=self.user_a["headers"])
        self.assertEqual(disc_a.status_code, 200, disc_a.text)

        schema_a_after = self.client.get("/schema", headers=self.user_a["headers"])
        self.assertEqual(schema_a_after.status_code, 400)

        schema_b_after = self.client.get("/schema", headers=self.user_b["headers"])
        self.assertEqual(schema_b_after.status_code, 200, schema_b_after.text)
        self.assertEqual(schema_b_after.json()["tables"], ["beta_remittances"])

    def test_unauthenticated_requests_are_rejected(self):
        self.assertIn(self.client.get("/schema").status_code, (401, 403))
        self.assertIn(self.client.get("/history").status_code, (401, 403))
        self.assertIn(self.client.post("/disconnect").status_code, (401, 403))


if __name__ == "__main__":
    unittest.main()

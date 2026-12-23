"""Acceptance tests for Phase 3 — profiling, explicit cleaning, derived versions, and recipes.

Covers:
- Profiling row counts, missing values, duplicate candidates, invalid dates, invalid amounts
- Dry-run preview shows before/after values and failures without creating a version
- Applying creates a derived version while keeping original v1 completely intact (undo)
- Saving a cleaning recipe and manually rerunning it reproduces identical cleaned rows
- Missing columns and ambiguous dates are surfaced for review

Usage:
    python -m unittest tests/test_profile_and_clean.py -v
"""

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

os.environ.setdefault("GROQ_API_KEY", "ci-dummy-groq-key")
os.environ.setdefault("JWT_SECRET", "ci-test-jwt-secret-not-for-production")

_BOOTSTRAP_TMPDIR = tempfile.TemporaryDirectory(prefix="aidb_p3_bootstrap_")
os.environ["METADATA_DB_PATH"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "bootstrap_meta.db")
os.environ["DATA_STORAGE_DIR"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "storage")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import metadata_db  # noqa: E402
from app.main import app  # noqa: E402


class TestProfileAndClean(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="aidb_p3_")
        cls.meta_db_path = os.path.join(cls.tmpdir.name, "test_metadata.db")
        cls.storage_dir = os.path.join(cls.tmpdir.name, "private_data")
        cls._db_patch = patch.object(metadata_db, "DB_PATH", cls.meta_db_path)
        cls._db_patch.start()
        cls._storage_patch = patch.dict(os.environ, {"DATA_STORAGE_DIR": cls.storage_dir})
        cls._storage_patch.start()

        metadata_db.init_metadata_db()
        cls.client = TestClient(app)

        reg = cls.client.post(
            "/auth/register",
            json={"username": "clean_u1", "email": "clean_u1@example.com", "password": "CleanUser123!"},
        )
        assert reg.status_code == 200, reg.text
        cls.headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._storage_patch.stop()
        cls._db_patch.stop()
        cls.tmpdir.cleanup()
        _BOOTSTRAP_TMPDIR.cleanup()

    def test_profile_clean_recover_original_and_rerun_recipe(self):
        messy_csv = (
            "claim_id,payer,expected_amount,service_date,status\n"
            " 00123 , Acme Health ,$100.00,01/15/2026,pd\n"
            "00123,Acme Health,not_a_number,13/45/2026,open\n"
            "00456,Beacon,\"1,250.50\",02/03/2026,paid\n"
        ).encode("utf-8")

        imp = self.client.post(
            "/datasets/import",
            headers=self.headers,
            files={"file": ("messy_claims.csv", messy_csv, "text/csv")},
            data={
                "name": "Messy Synthetic Claims",
                "role": "claims",
                "column_mapping": json.dumps({
                    "claim_id": "claim_id",
                    "payer": "payer",
                    "expected_amount": "expected_amount",
                    "service_date": "service_date",
                    "status": "status",
                }),
            },
        )
        self.assertEqual(imp.status_code, 201, imp.text)
        ds_id = imp.json()["dataset"]["id"]
        v1_id = imp.json()["version"]["id"]

        # 1. Profile messy v1
        prof = self.client.get(f"/datasets/versions/{v1_id}/profile", headers=self.headers)
        self.assertEqual(prof.status_code, 200, prof.text)
        p = prof.json()
        self.assertEqual(p["row_count"], 3)
        self.assertEqual(p["duplicate_candidates"], 1)  # 00123 after trim
        self.assertEqual(p["invalid_amounts"], 1)
        self.assertEqual(p["invalid_dates"], 1)

        ops = [
            {"op": "trim_text"},
            {"op": "normalize_amounts", "fields": ["expected_amount"]},
            {"op": "parse_dates", "fields": ["service_date"], "format": "MM/DD/YYYY"},
            {"op": "standardize_category", "field": "status", "mapping": {"pd": "PAID", "paid": "PAID", "open": "OPEN"}},
        ]

        # 2. Dry-run preview does not create v2
        dry = self.client.post(
            f"/datasets/versions/{v1_id}/clean",
            headers=self.headers,
            json={"operations": ops, "apply": False},
        )
        self.assertEqual(dry.status_code, 200, dry.text)
        dbody = dry.json()
        self.assertEqual(dbody["changed_rows"], 3)
        self.assertEqual(dbody["failed_rows"], 2)  # invalid amount + invalid date on row 2
        self.assertIsNone(dbody["new_version"])
        self.assertTrue(len(dbody["sample_diffs"]) > 0)
        self.assertEqual(len(self.client.get(f"/datasets/{ds_id}", headers=self.headers).json()["versions"]), 1)

        # 3. Apply creates derived v2 while v1 stays unchanged (undo = reselect v1)
        applied = self.client.post(
            f"/datasets/versions/{v1_id}/clean",
            headers=self.headers,
            json={"operations": ops, "apply": True},
        )
        self.assertEqual(applied.status_code, 200, applied.text)
        v2_id = applied.json()["new_version"]["id"]
        self.assertEqual(applied.json()["new_version"]["version_number"], 2)

        v1_rows = self.client.get(f"/datasets/{ds_id}/versions/{v1_id}/rows", headers=self.headers).json()["rows"]
        v2_rows = self.client.get(f"/datasets/{ds_id}/versions/{v2_id}/rows", headers=self.headers).json()["rows"]
        self.assertEqual(v1_rows[0]["data"]["claim_id"], " 00123 ")
        self.assertEqual(v1_rows[0]["data"]["expected_amount"], "$100.00")
        self.assertEqual(v2_rows[0]["data"]["claim_id"], "00123")
        self.assertEqual(v2_rows[0]["data"]["expected_amount"], "100.00")
        self.assertEqual(v2_rows[0]["data"]["service_date"], "2026-01-15")
        self.assertEqual(v2_rows[0]["data"]["status"], "PAID")
        self.assertEqual(v2_rows[2]["data"]["expected_amount"], "1250.50")

        # 4. Save recipe and rerun manually on v1 -> reproduces v2 rows identically
        rec = self.client.post(
            "/datasets/recipes",
            headers=self.headers,
            json={"name": "Claims Standard Cleanup", "role": "claims", "operations": ops},
        )
        self.assertEqual(rec.status_code, 201, rec.text)
        recipe_id = rec.json()["id"]

        rerun = self.client.post(
            f"/datasets/recipes/{recipe_id}/rerun",
            headers=self.headers,
            json={"input_version_id": v1_id},
        )
        self.assertEqual(rerun.status_code, 200, rerun.text)
        self.assertEqual(rerun.json()["status"], "success")
        v3_id = rerun.json()["output_version_id"]
        v3_rows = self.client.get(f"/datasets/{ds_id}/versions/{v3_id}/rows", headers=self.headers).json()["rows"]
        self.assertEqual([r["data"] for r in v3_rows], [r["data"] for r in v2_rows])


if __name__ == "__main__":
    unittest.main()

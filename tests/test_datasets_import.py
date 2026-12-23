"""Acceptance tests for Phase 2 — dataset import, preview, versioning, and ownership.

Covers:
- .xlsx preview with worksheet and non-first header-row selection
- Distinguishing text ID "00123" from numeric cell 123 with "00000" display format
- Formula cells are flagged as untrusted text and never executed
- Save distinguishes preview from save, preserves private original file + immutable v1
- Column mapping to required fields for claims / remittances roles
- Restart persistence: fresh DB read / TestClient returns identical values & row_ref
- Ownership isolation: User B cannot list, inspect, fetch rows, or download User A's dataset
- Failed uploads leave zero accessible partial datasets

Usage:
    python -m unittest tests/test_datasets_import.py -v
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

_BOOTSTRAP_TMPDIR = tempfile.TemporaryDirectory(prefix="aidb_p2_bootstrap_")
os.environ["METADATA_DB_PATH"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "bootstrap_meta.db")
os.environ["DATA_STORAGE_DIR"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "storage")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import metadata_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services.xlsx_io import write_xlsx_workbook  # noqa: E402


def _build_synthetic_claims_xlsx() -> bytes:
    # Build two-sheet workbook with header row at row 3, blank row 5,
    # true text ID "00123", numeric formatted 123 ("00000"), and a real XML <f> formula cell.
    import io
    import zipfile

    notes_rows = [["Synthetic test workbook — not real patient data"]]
    claims_rows = [
        ["Export Title: Synthetic Claims"],
        [],
        ["Claim Number", "Payer", "Expected Amt", "Billed Amt", "Formatted Numeric ID", "Formula Note"],
        ["00123", "Acme Health", "100.00", "150.00", 123, "PLACEHOLDER_FORMULA"],
        [],
        ["00456", "Beacon Payer", "75.50", "90.00", 456, "ok"],
    ]
    raw_bytes = write_xlsx_workbook(
        [("Notes", notes_rows), ("ClaimsData", claims_rows)],
        cell_formats={
            ("ClaimsData", 4, 5): "00000",
            ("ClaimsData", 6, 5): "00000",
        },
    )
    # Inject a genuine OOXML formula tag into F4 so we verify <f> cells are flagged & never executed.
    out_buf = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zin, zipfile.ZipFile(out_buf, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == "xl/worksheets/sheet2.xml":
                xml_txt = data.decode("utf-8").replace(
                    '<c r="F4" t="inlineStr" s="1"><is><t xml:space="preserve">PLACEHOLDER_FORMULA</t></is></c>',
                    '<c r="F4"><f>SUM(1,2)</f><v>3</v></c>',
                )
                data = xml_txt.encode("utf-8")
            zout.writestr(info, data)
    return out_buf.getvalue()


class TestDatasetImportAndVersioning(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="aidb_p2_")
        cls.meta_db_path = os.path.join(cls.tmpdir.name, "test_metadata.db")
        cls.storage_dir = os.path.join(cls.tmpdir.name, "private_data")

        cls._db_patch = patch.object(metadata_db, "DB_PATH", cls.meta_db_path)
        cls._db_patch.start()
        cls._storage_env_patch = patch.dict(os.environ, {"DATA_STORAGE_DIR": cls.storage_dir})
        cls._storage_env_patch.start()

        metadata_db.init_metadata_db()
        cls.client = TestClient(app)

        cls.alice = cls._register("alice_p2", "alice_p2@example.com", "AlicePass123!")
        cls.bob = cls._register("bob_p2", "bob_p2@example.com", "BobPass123!")

    @classmethod
    def tearDownClass(cls):
        cls._storage_env_patch.stop()
        cls._db_patch.stop()
        cls.tmpdir.cleanup()
        _BOOTSTRAP_TMPDIR.cleanup()

    @classmethod
    def _register(cls, username: str, email: str, password: str) -> dict:
        res = cls.client.post(
            "/auth/register",
            json={"username": username, "email": email, "password": password},
        )
        assert res.status_code == 200, res.text
        return {
            "id": res.json()["user"]["id"],
            "headers": {"Authorization": f"Bearer {res.json()['access_token']}"},
        }

    def test_xlsx_preview_import_restart_and_ownership_isolation(self):
        xlsx_bytes = _build_synthetic_claims_xlsx()

        # 1. Preview worksheet & non-first header row (no dataset persisted yet)
        prev = self.client.post(
            "/datasets/preview",
            headers=self.alice["headers"],
            files={"file": ("synthetic_claims.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"sheet_name": "ClaimsData", "header_row": "3"},
        )
        self.assertEqual(prev.status_code, 200, prev.text)
        pbody = prev.json()
        self.assertEqual(pbody["sheets"], ["Notes", "ClaimsData"])
        self.assertEqual(pbody["selected_sheet"], "ClaimsData")
        self.assertEqual(pbody["header_row"], 3)
        self.assertEqual(pbody["total_rows"], 2)
        self.assertEqual(pbody["rows"][0][0], "00123")
        self.assertEqual(pbody["source_row_numbers"], [4, 6])
        # Warnings must flag numeric formatted ID and formula cell
        warning_codes = {w["code"] for w in pbody["warnings"]}
        self.assertIn("NUMERIC_DISPLAY_FORMAT", warning_codes)
        self.assertIn("FORMULA_NOT_EVALUATED", warning_codes)

        # Preview must NOT create any saved dataset
        listed_before = self.client.get("/datasets", headers=self.alice["headers"])
        self.assertEqual(listed_before.status_code, 200, listed_before.text)
        self.assertEqual(listed_before.json(), [])

        # 2. Import & save with role=claims and explicit column mapping
        mapping = {
            "claim_id": "Claim Number",
            "payer": "Payer",
            "expected_amount": "Expected Amt",
            "billed_amount": "Billed Amt",
        }
        imp = self.client.post(
            "/datasets/import",
            headers=self.alice["headers"],
            files={"file": ("synthetic_claims.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={
                "name": "Alice Synthetic Claims",
                "role": "claims",
                "sheet_name": "ClaimsData",
                "header_row": "3",
                "column_mapping": json.dumps(mapping),
                "currency": "USD",
            },
        )
        self.assertEqual(imp.status_code, 201, imp.text)
        ibody = imp.json()
        dataset_id = ibody["dataset"]["id"]
        version_id = ibody["version"]["id"]
        self.assertEqual(ibody["version"]["version_number"], 1)
        self.assertEqual(ibody["version"]["row_count"], 2)

        # 3. Simulate app restart by creating a new TestClient instance against persisted files/DB
        restarted_client = TestClient(app)
        detail = restarted_client.get(f"/datasets/{dataset_id}", headers=self.alice["headers"])
        self.assertEqual(detail.status_code, 200, detail.text)
        rows_res = restarted_client.get(
            f"/datasets/{dataset_id}/versions/{version_id}/rows",
            headers=self.alice["headers"],
        )
        self.assertEqual(rows_res.status_code, 200, rows_res.text)
        rows = rows_res.json()["rows"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source_row_number"], 4)
        self.assertEqual(rows[0]["data"]["claim_id"], "00123")
        self.assertEqual(rows[1]["source_row_number"], 6)
        self.assertEqual(rows[1]["data"]["claim_id"], "00456")
        self.assertTrue(rows[0]["row_ref"].endswith(":v1:r4"))

        # Original bytes are downloadable intact by owner
        dl = restarted_client.get(
            f"/datasets/{dataset_id}/versions/{version_id}/download",
            headers=self.alice["headers"],
        )
        self.assertEqual(dl.status_code, 200)
        self.assertEqual(dl.content, xlsx_bytes)

        # 4. Second user cannot list, inspect, fetch rows, or download Alice's dataset
        self.assertEqual(restarted_client.get("/datasets", headers=self.bob["headers"]).json(), [])
        self.assertEqual(
            restarted_client.get(f"/datasets/{dataset_id}", headers=self.bob["headers"]).status_code,
            404,
        )
        self.assertEqual(
            restarted_client.get(
                f"/datasets/{dataset_id}/versions/{version_id}/rows",
                headers=self.bob["headers"],
            ).status_code,
            404,
        )
        self.assertEqual(
            restarted_client.get(
                f"/datasets/{dataset_id}/versions/{version_id}/download",
                headers=self.bob["headers"],
            ).status_code,
            404,
        )

    def test_failed_upload_leaves_no_partial_dataset(self):
        before = self.client.get("/datasets", headers=self.bob["headers"]).json()
        # Missing required mapped field (expected_amount)
        bad = self.client.post(
            "/datasets/import",
            headers=self.bob["headers"],
            files={"file": ("bad.csv", b"claim_id,payer\n001,Acme\n", "text/csv")},
            data={
                "name": "Should Fail",
                "role": "claims",
                "column_mapping": json.dumps({"claim_id": "claim_id", "payer": "payer"}),
            },
        )
        self.assertEqual(bad.status_code, 422, bad.text)

        # Malformed xlsx bytes
        bad_xlsx = self.client.post(
            "/datasets/import",
            headers=self.bob["headers"],
            files={"file": ("corrupt.xlsx", b"not-a-zip-file", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"name": "Corrupt", "role": "claims"},
        )
        self.assertEqual(bad_xlsx.status_code, 422, bad_xlsx.text)

        after = self.client.get("/datasets", headers=self.bob["headers"]).json()
        self.assertEqual(after, before)

    def test_preview_missing_header_on_first_sheet_still_returns_sheet_list(self):
        xlsx_bytes = _build_synthetic_claims_xlsx()
        prev = self.client.post(
            "/datasets/preview",
            headers=self.bob["headers"],
            files={"file": ("claims_excel_row3.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
            data={"header_row": "3"},
        )
        self.assertEqual(prev.status_code, 200, prev.text)
        body = prev.json()
        self.assertEqual(body["sheets"], ["Notes", "ClaimsData"])
        self.assertEqual(body["selected_sheet"], "Notes")
        self.assertEqual(body["columns"], [])
        self.assertIn("HEADER_ROW_NOT_FOUND", {w["code"] for w in body["warnings"]})


if __name__ == "__main__":
    unittest.main()

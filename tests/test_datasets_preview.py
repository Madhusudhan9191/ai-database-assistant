"""Acceptance tests for CSV preview endpoint (POST /datasets/preview/csv).

Covers:
- Unauthenticated rejection (401/403)
- Leading-zero ID preservation ("00123")
- Quoted commas and embedded spaces
- Blank rows skipped cleanly
- 20-row preview cap with accurate total_rows count
- Missing/blank header rejection (422)
- Duplicate header detection (422)
- Column-count mismatch / malformed CSV rejection (422)
- Non-UTF-8 rejection (422)
- >1 MiB payload rejection (413)
- UTF-8 BOM handling

Usage:
    python -m unittest tests/test_datasets_preview.py -v
"""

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

_BOOTSTRAP_TMPDIR = tempfile.TemporaryDirectory(prefix="aidb_csv_bootstrap_")
os.environ["METADATA_DB_PATH"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "bootstrap_meta.db")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import metadata_db  # noqa: E402
from app.main import app  # noqa: E402


class TestCsvPreview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="aidb_csv_preview_")
        cls.meta_db_path = os.path.join(cls.tmpdir.name, "test_metadata.db")
        cls._db_path_patch = patch.object(metadata_db, "DB_PATH", cls.meta_db_path)
        cls._db_path_patch.start()
        metadata_db.init_metadata_db()

        cls.client = TestClient(app)
        reg = cls.client.post(
            "/auth/register",
            json={
                "username": "csv_tester",
                "email": "csv_tester@example.com",
                "password": "CsvTesterPass123!",
            },
        )
        assert reg.status_code == 200, reg.text
        cls.headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._db_path_patch.stop()
        cls.tmpdir.cleanup()
        _BOOTSTRAP_TMPDIR.cleanup()

    def _post_csv(self, content: bytes, filename: str = "sample.csv", headers=None):
        return self.client.post(
            "/datasets/preview/csv",
            headers=headers,
            files={"file": (filename, content, "text/csv")},
        )

    def test_requires_authentication(self):
        res = self._post_csv(b"claim_id,amount\n00123,100.00\n", headers=None)
        self.assertIn(res.status_code, (401, 403))

    def test_preserves_leading_zeros_quoted_commas_blank_rows_and_caps_at_20(self):
        lines = ["claim_id,payer,amount"]
        for i in range(25):
            if i == 1:
                lines.append("")
                lines.append("   ")
            lines.append(f'00{123 + i},"Acme, Health",100.00')
        payload = ("\n".join(lines) + "\n").encode("utf-8-sig")

        res = self._post_csv(payload, headers=self.headers)
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["columns"], ["claim_id", "payer", "amount"])
        self.assertEqual(body["total_rows"], 25)
        self.assertEqual(len(body["rows"]), 20)
        self.assertEqual(body["rows"][0], ["00123", "Acme, Health", "100.00"])
        self.assertEqual(body["rows"][19][0], "00142")

    def test_rejects_missing_or_blank_headers(self):
        self.assertEqual(self._post_csv(b"", headers=self.headers).status_code, 422)
        self.assertEqual(self._post_csv(b"  ,  \n1,2\n", headers=self.headers).status_code, 422)

    def test_rejects_duplicate_headers(self):
        res = self._post_csv(b"claim_id,Claim_ID,amount\n001,002,10\n", headers=self.headers)
        self.assertEqual(res.status_code, 422)

    def test_rejects_malformed_csv_and_column_mismatch(self):
        self.assertEqual(
            self._post_csv(b"a,b\n1,2,3\n", headers=self.headers).status_code,
            422,
        )
        self.assertEqual(
            self._post_csv(b'a,b\n"unterminated,2\n', headers=self.headers).status_code,
            422,
        )

    def test_rejects_non_utf8(self):
        res = self._post_csv(b"\xff\xfeclaim_id\n", headers=self.headers)
        self.assertEqual(res.status_code, 422)

    def test_rejects_file_over_1_mib(self):
        payload = b"claim_id\n" + b"0" * (1024 * 1024 + 1)
        res = self._post_csv(payload, headers=self.headers)
        self.assertEqual(res.status_code, 413)


if __name__ == "__main__":
    unittest.main()

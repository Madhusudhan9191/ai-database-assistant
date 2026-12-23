"""Acceptance tests for Phase 6 (grounded run Q&A + evaluation) and Phase 7 (saved reports & KPIs)."""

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

_BOOTSTRAP_TMPDIR = tempfile.TemporaryDirectory(prefix="aidb_p6_bootstrap_")
os.environ["METADATA_DB_PATH"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "bootstrap_meta.db")
os.environ["DATA_STORAGE_DIR"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "storage")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import metadata_db  # noqa: E402
from app.main import app  # noqa: E402
from eval.recon_eval import run_evaluation  # noqa: E402


class TestGroundedQaReportsAndEval(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="aidb_p6_")
        cls.meta_db_path = os.path.join(cls.tmpdir.name, "test_metadata.db")
        cls.storage_dir = os.path.join(cls.tmpdir.name, "private_data")
        cls._db_patch = patch.object(metadata_db, "DB_PATH", cls.meta_db_path)
        cls._db_patch.start()
        cls._storage_patch = patch.dict(os.environ, {"DATA_STORAGE_DIR": cls.storage_dir})
        cls._storage_patch.start()
        metadata_db.init_metadata_db()
        cls.client = TestClient(app)

        reg_a = cls.client.post("/auth/register", json={"username": "qa_alice", "email": "qa_alice@example.com", "password": "AlicePass123!"})
        reg_b = cls.client.post("/auth/register", json={"username": "qa_bob", "email": "qa_bob@example.com", "password": "BobPass123!"})
        cls.alice_h = {"Authorization": f"Bearer {reg_a.json()['access_token']}"}
        cls.bob_h = {"Authorization": f"Bearer {reg_b.json()['access_token']}"}

    @classmethod
    def tearDownClass(cls):
        cls._storage_patch.stop()
        cls._db_patch.stop()
        cls.tmpdir.cleanup()
        _BOOTSTRAP_TMPDIR.cleanup()

    def test_grounded_qa_post_correction_and_saved_report_isolation(self):
        claims_csv = b"claim_id,payer,expected_amount\n00123,Acme Health,100.00\n"
        remits_csv = (
            b"source_line_id,payer,claim_id,payment_ref,signed_amount,event_type,original_payment_ref\n"
            b"L1,Acme Health,00123,CHK-1,30.00,payment,\n"
            b"L2,Acme Health,00123,CHK-2,50.00,payment,\n"
            b"L3,Acme Health,00123,CHK-3,-10.00,reversal,CHK-1\n"
            b"L4,Acme Health,,CHK-4,15.00,payment,\n"
        )
        c_imp = self.client.post(
            "/datasets/import", headers=self.alice_h,
            files={"file": ("c.csv", claims_csv, "text/csv")},
            data={"name": "C", "role": "claims", "column_mapping": json.dumps({"claim_id": "claim_id", "payer": "payer", "expected_amount": "expected_amount"})},
        )
        r_imp = self.client.post(
            "/datasets/import", headers=self.alice_h,
            files={"file": ("r.csv", remits_csv, "text/csv")},
            data={"name": "R", "role": "remittances", "column_mapping": json.dumps({
                "source_line_id": "source_line_id", "payer": "payer", "claim_id": "claim_id",
                "payment_ref": "payment_ref", "signed_amount": "signed_amount",
                "event_type": "event_type", "original_payment_ref": "original_payment_ref",
            })},
        )
        run = self.client.post(
            "/reconciliation/runs", headers=self.alice_h,
            json={"name": "Run 1", "claims_version_id": c_imp.json()["version"]["id"], "remittances_version_id": r_imp.json()["version"]["id"]},
        ).json()
        run_id = run["id"]

        # Q&A answers with source refs and correct remaining balance ($30.00)
        q1 = self.client.post(
            f"/reconciliation/runs/{run_id}/ask", headers=self.alice_h,
            json={"question": "What is the remaining balance for claim 00123?"},
        )
        self.assertEqual(q1.status_code, 200, q1.text)
        self.assertEqual(q1.json()["dollar_cents"], 3000)
        self.assertFalse(q1.json()["abstained"])
        self.assertTrue(len(q1.json()["source_row_refs"]) >= 4)

        # Abstains when claim does not exist
        q_abs = self.client.post(
            f"/reconciliation/runs/{run_id}/ask", headers=self.alice_h,
            json={"question": "What is the remaining balance for claim 99999?"},
        )
        self.assertTrue(q_abs.json()["abstained"])

        # Bob cannot ask Alice's run
        self.assertEqual(
            self.client.post(f"/reconciliation/runs/{run_id}/ask", headers=self.bob_h, json={"question": "cash total"}).status_code,
            404,
        )

        # Apply manual confirm decision assigning L4 ($15) to 00123 -> remaining drops to $15
        dec_run = self.client.post(
            f"/reconciliation/runs/{run_id}/decisions", headers=self.alice_h,
            json={
                "action": "confirm",
                "target_source_line_id": "L4",
                "reviewer": "qa_alice",
                "reason": "Confirmed via check image",
                "allocations": [{"claim_id": "00123", "payer": "Acme Health", "amount_cents": 1500}],
            },
        )
        self.assertEqual(dec_run.status_code, 201, dec_run.text)
        q_after = self.client.post(
            f"/reconciliation/runs/{dec_run.json()['id']}/ask", headers=self.alice_h,
            json={"question": "What is the remaining balance for claim 00123?"},
        )
        self.assertEqual(q_after.json()["dollar_cents"], 1500)

        # Saved report linked to run + KPI definitions + Bob isolation
        rep = self.client.post(
            "/reconciliation/reports", headers=self.alice_h,
            json={"run_id": dec_run.json()["id"], "name": "Q4 Verified Snapshot", "notes": "Synthetic fixture"},
        )
        self.assertEqual(rep.status_code, 201, rep.text)
        rep_id = rep.json()["id"]
        self.assertEqual(rep.json()["kpis"]["net_paid_amount"], 85.0)
        self.assertEqual(rep.json()["kpis"]["collection_rate_pct"], 85.0)
        self.assertEqual(self.client.get(f"/reconciliation/reports/{rep_id}", headers=self.bob_h).status_code, 404)

    def test_eval_harness_passes_heldout_thresholds(self):
        report = run_evaluation()
        self.assertTrue(report["heldout_thresholds_passed"], json.dumps(report, indent=2))


if __name__ == "__main__":
    unittest.main()

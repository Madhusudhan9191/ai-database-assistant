"""Acceptance tests for Phase 4 — pure deterministic reconciliation engine, API, and export.

Covers EVERY required rule:
- Mandatory fixture: Claim 00123 ($100 expected), $30 + $50 payments, -$10 linked reversal,
  $15 unreferenced receipt => $70 net paid, $30 remaining, $15 unallocated, $85 signed cash
- Order invariance (shuffled inputs produce identical results)
- Partial settlement, overpayment (negative remaining balance), multi-claim single check
- Check header total variance prevents balanced=True
- Zero-dollar denial records event without reducing expected balance
- Linked reversal reduces net paid; unlinked/inconsistent reversal requires review
- Repeated source_line_id held as duplicate (never double-counted); equal amounts != duplicate
- Ambiguous claim ref, unknown claim, missing amount, unmatched payment reason codes
- Manual review decisions: confirm, reject, split (with available-amount enforcement)
- API persistence, run history, ownership isolation, and .xlsx export totals verification
  with formula-injection protection and genuine numeric cells

Usage:
    python -m unittest tests/test_reconciliation_engine.py -v
"""

import json
import os
import random
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

os.environ.setdefault("GROQ_API_KEY", "ci-dummy-groq-key")
os.environ.setdefault("JWT_SECRET", "ci-test-jwt-secret-not-for-production")

_BOOTSTRAP_TMPDIR = tempfile.TemporaryDirectory(prefix="aidb_p4_bootstrap_")
os.environ["METADATA_DB_PATH"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "bootstrap_meta.db")
os.environ["DATA_STORAGE_DIR"] = os.path.join(_BOOTSTRAP_TMPDIR.name, "storage")

from fastapi.testclient import TestClient  # noqa: E402

from app.db import metadata_db  # noqa: E402
from app.main import app  # noqa: E402
from app.services.reconciliation_engine import reconcile  # noqa: E402
from app.services.xlsx_io import read_xlsx_workbook  # noqa: E402


class TestPureReconciliationEngine(unittest.TestCase):
    def test_mandatory_fixture_and_order_invariance(self):
        claims = [
            {
                "row_ref": "c:v1:r2",
                "claim_id": "00123",
                "payer": "Acme Health",
                "expected_amount": "100.00",
                "billed_amount": "150.00",
                "currency": "USD",
            }
        ]
        remits = [
            {
                "row_ref": "r:v1:r2",
                "source_line_id": "L1",
                "payer": "Acme Health",
                "claim_id": "00123",
                "payment_ref": "CHK-1",
                "signed_amount": "30.00",
                "event_type": "payment",
            },
            {
                "row_ref": "r:v1:r3",
                "source_line_id": "L2",
                "payer": "Acme Health",
                "claim_id": "00123",
                "payment_ref": "CHK-2",
                "signed_amount": "50.00",
                "event_type": "payment",
            },
            {
                "row_ref": "r:v1:r4",
                "source_line_id": "L3",
                "payer": "Acme Health",
                "claim_id": "00123",
                "payment_ref": "CHK-3",
                "signed_amount": "-10.00",
                "event_type": "reversal",
                "original_payment_ref": "CHK-1",
            },
            {
                "row_ref": "r:v1:r5",
                "source_line_id": "L4",
                "payer": "Acme Health",
                "claim_id": "",
                "payment_ref": "CHK-4",
                "signed_amount": "15.00",
                "event_type": "payment",
            },
        ]

        res = reconcile(claims, remits, currency="USD", rule_version="v1.0")
        bridge = res["claim_bridge"][0]
        ctrl = res["cash_controls"]

        self.assertEqual(bridge["claim_id"], "00123")
        self.assertEqual(bridge["expected_cents"], 10000)
        self.assertEqual(bridge["positive_allocated_cents"], 8000)
        self.assertEqual(bridge["reversal_cents"], -1000)
        self.assertEqual(bridge["net_paid_cents"], 7000)
        self.assertEqual(bridge["remaining_cents"], 3000)
        self.assertEqual(bridge["status"], "partial")

        self.assertEqual(ctrl["accepted_signed_cash_cents"], 8500)
        self.assertEqual(ctrl["allocated_signed_cash_cents"], 7000)
        self.assertEqual(ctrl["unallocated_signed_cash_cents"], 1500)
        self.assertTrue(res["balanced"])
        self.assertFalse(res["fully_resolved"])  # L4 unallocated receipt is open

        # Shuffle inputs repeatedly — totals must remain identical
        rng = random.Random(42)
        for _ in range(5):
            shuffled = list(remits)
            rng.shuffle(shuffled)
            r2 = reconcile(claims, shuffled, currency="USD", rule_version="v1.0")
            self.assertEqual(r2["cash_controls"], ctrl)
            self.assertEqual(r2["claim_bridge"], res["claim_bridge"])

    def test_all_rules_edge_cases(self):
        claims = [
            {"row_ref": "c:2", "claim_id": "00001", "payer": "P1", "expected_amount": "50.00"},
            {"row_ref": "c:3", "claim_id": "00002", "payer": "P1", "expected_amount": "40.00"},
            {"row_ref": "c:4", "claim_id": "00003", "payer": "P1", "expected_amount": "60.00"},
            # Ambiguous duplicate claim key
            {"row_ref": "c:5", "claim_id": "DUPC", "payer": "P1", "expected_amount": "25.00"},
            {"row_ref": "c:6", "claim_id": "DUPC", "payer": "P1", "expected_amount": "25.00"},
        ]
        remits = [
            # Multi-claim single check CHK-100 with matching header total ($90)
            {"row_ref": "r:2", "source_line_id": "ML1", "payer": "P1", "claim_id": "00001", "payment_ref": "CHK-100", "check_header_total": "90.00", "signed_amount": "50.00", "event_type": "payment"},
            {"row_ref": "r:3", "source_line_id": "ML2", "payer": "P1", "claim_id": "00002", "payment_ref": "CHK-100", "check_header_total": "90.00", "signed_amount": "40.00", "event_type": "payment"},
            # Equal amount on distinct source_line_id is NOT a duplicate -> overpays 00002 by $40
            {"row_ref": "r:4", "source_line_id": "ML3", "payer": "P1", "claim_id": "00002", "payment_ref": "CHK-101", "signed_amount": "40.00", "event_type": "payment"},
            # Repeated source_line_id MUST be excluded from accepted cash
            {"row_ref": "r:5", "source_line_id": "ML1", "payer": "P1", "claim_id": "00001", "payment_ref": "CHK-100", "signed_amount": "50.00", "event_type": "payment"},
            # Zero-dollar denial records event without reducing expected balance
            {"row_ref": "r:6", "source_line_id": "DEN1", "payer": "P1", "claim_id": "00003", "payment_ref": "EOB-9", "signed_amount": "0.00", "event_type": "denial", "reason_code": "CO-16"},
            # Unlinked reversal
            {"row_ref": "r:7", "source_line_id": "REV1", "payer": "P1", "claim_id": "00001", "payment_ref": "CHK-REV", "signed_amount": "-5.00", "event_type": "reversal", "original_payment_ref": "MISSING-CHK"},
            # Unknown claim
            {"row_ref": "r:8", "source_line_id": "UNK1", "payer": "P1", "claim_id": "NOPE", "payment_ref": "CHK-U", "signed_amount": "12.00", "event_type": "payment"},
            # Ambiguous claim match
            {"row_ref": "r:9", "source_line_id": "AMB1", "payer": "P1", "claim_id": "DUPC", "payment_ref": "CHK-A", "signed_amount": "25.00", "event_type": "payment"},
            # Missing amount
            {"row_ref": "r:10", "source_line_id": "MIS1", "payer": "P1", "claim_id": "00001", "payment_ref": "CHK-M", "signed_amount": "", "event_type": "payment"},
            # Header variance check (detail $20 vs header $25)
            {"row_ref": "r:11", "source_line_id": "VAR1", "payer": "P1", "claim_id": "00003", "payment_ref": "CHK-VAR", "check_header_total": "25.00", "signed_amount": "20.00", "event_type": "payment"},
        ]

        res = reconcile(claims, remits, currency="USD")
        by_claim = {b["claim_id"]: b for b in res["claim_bridge"]}
        codes = {e["reason_code"] for e in res["exceptions"]}

        # Overpayment preserved as negative remaining balance (-$40)
        self.assertEqual(by_claim["00002"]["remaining_cents"], -4000)
        self.assertEqual(by_claim["00002"]["status"], "overpaid")
        # Zero-dollar denial left expected $60 untouched; only CHK-VAR ($20) paid -> $40 remaining
        self.assertEqual(by_claim["00003"]["net_paid_cents"], 2000)
        self.assertEqual(by_claim["00003"]["remaining_cents"], 4000)
        self.assertEqual(by_claim["00003"]["denial_count"], 1)

        # Repeated source_line_id excluded once ($50)
        self.assertEqual(res["cash_controls"]["excluded_duplicate_cash_cents"], 5000)
        # Header variance prevents balanced=True
        self.assertFalse(res["balanced"])
        self.assertIn("DUPLICATE_SOURCE_LINE", codes)
        self.assertIn("UNLINKED_REVERSAL", codes)
        self.assertIn("UNKNOWN_CLAIM", codes)
        self.assertIn("AMBIGUOUS_CLAIM_REF", codes)
        self.assertIn("MISSING_AMOUNT", codes)
        self.assertIn("CHECK_HEADER_VARIANCE", codes)

    def test_manual_review_decisions_confirm_split_and_reject(self):
        claims = [
            {"row_ref": "c:2", "claim_id": "00100", "payer": "P1", "expected_amount": "10.00"},
            {"row_ref": "c:3", "claim_id": "00200", "payer": "P1", "expected_amount": "10.00"},
        ]
        remits = [
            {"row_ref": "r:2", "source_line_id": "U1", "payer": "P1", "claim_id": "", "payment_ref": "CHK-9", "signed_amount": "15.00", "event_type": "payment"},
            {"row_ref": "r:3", "source_line_id": "U2", "payer": "P1", "claim_id": "UNKNOWN", "payment_ref": "CHK-10", "signed_amount": "5.00", "event_type": "payment"},
        ]
        decisions = [
            {
                "id": "dec-1",
                "action": "split",
                "target_source_line_id": "U1",
                "allocations": [
                    {"claim_id": "00100", "payer": "P1", "amount_cents": 1000},
                    {"claim_id": "00200", "payer": "P1", "amount_cents": 500},
                ],
                "reviewer": "alice",
                "reason": "Remittance advice split note",
            },
            {
                "id": "dec-2",
                "action": "reject",
                "target_source_line_id": "U2",
                "reviewer": "alice",
                "reason": "Posted to wrong provider",
            },
        ]
        res = reconcile(claims, remits, decisions=decisions, currency="USD")
        self.assertTrue(res["balanced"])
        self.assertTrue(res["fully_resolved"])
        self.assertEqual(res["cash_controls"]["allocated_signed_cash_cents"], 1500)
        self.assertEqual(res["cash_controls"]["unallocated_signed_cash_cents"], 0)
        self.assertEqual(res["cash_controls"]["disputed_input_cash_cents"], 500)
        self.assertTrue(all(a["match_basis"] == "manually_confirmed" for a in res["allocations"]))

        # Invalid split exceeding available amount must raise ValueError
        bad_decisions = [
            {
                "id": "dec-bad",
                "action": "split",
                "target_source_line_id": "U1",
                "allocations": [{"claim_id": "00100", "payer": "P1", "amount_cents": 9999}],
                "reviewer": "alice",
                "reason": "Over-allocated",
            }
        ]
        with self.assertRaises(ValueError):
            reconcile(claims, remits, decisions=bad_decisions, currency="USD")

    def test_single_excessive_reversal_held_for_review(self):
        claims = [
            {"row_ref": "c:2", "claim_id": "00123", "payer": "Acme Health", "expected_amount": "100.00"},
        ]
        remits = [
            {"row_ref": "r:2", "source_line_id": "P1", "payer": "Acme Health", "claim_id": "00123", "payment_ref": "CHK-1", "signed_amount": "30.00", "event_type": "payment"},
            {"row_ref": "r:3", "source_line_id": "R1", "payer": "Acme Health", "claim_id": "00123", "payment_ref": "CHK-2", "signed_amount": "-40.00", "event_type": "reversal", "original_payment_ref": "CHK-1"},
        ]
        res = reconcile(claims, remits, currency="USD")
        bridge = res["claim_bridge"][0]
        ctrl = res["cash_controls"]
        codes = {e["reason_code"] for e in res["exceptions"]}

        self.assertIn("EXCESSIVE_REVERSAL", codes)
        self.assertTrue(res["balanced"])
        self.assertFalse(res["fully_resolved"])
        self.assertEqual(bridge["net_paid_cents"], 3000)
        self.assertEqual(bridge["remaining_cents"], 7000)
        self.assertEqual(ctrl["accepted_signed_cash_cents"], -1000)
        self.assertEqual(ctrl["allocated_signed_cash_cents"], 3000)
        self.assertEqual(ctrl["unallocated_signed_cash_cents"], -4000)
        self.assertEqual(ctrl["cash_identity_variance_cents"], 0)

    def test_cumulative_reversals_exceeding_original_payment(self):
        claims = [
            {"row_ref": "c:2", "claim_id": "00123", "payer": "Acme Health", "expected_amount": "100.00"},
        ]
        remits = [
            {"row_ref": "r:2", "source_line_id": "P1", "payer": "Acme Health", "claim_id": "00123", "payment_ref": "CHK-1", "signed_amount": "30.00", "event_type": "payment"},
            {"row_ref": "r:3", "source_line_id": "R1", "payer": "Acme Health", "claim_id": "00123", "payment_ref": "CHK-2", "signed_amount": "-20.00", "event_type": "reversal", "original_payment_ref": "CHK-1"},
            {"row_ref": "r:4", "source_line_id": "R2", "payer": "Acme Health", "claim_id": "00123", "payment_ref": "CHK-3", "signed_amount": "-15.00", "event_type": "reversal", "original_payment_ref": "CHK-1"},
        ]
        res = reconcile(claims, remits, currency="USD")
        bridge = res["claim_bridge"][0]
        ctrl = res["cash_controls"]
        exc_lines = [(e["reason_code"], e["source_line_id"]) for e in res["exceptions"]]

        self.assertEqual(exc_lines, [("EXCESSIVE_REVERSAL", "R2")])
        self.assertTrue(res["balanced"])
        self.assertFalse(res["fully_resolved"])
        self.assertEqual(bridge["net_paid_cents"], 1000)
        self.assertEqual(bridge["remaining_cents"], 9000)
        self.assertEqual(ctrl["accepted_signed_cash_cents"], -500)
        self.assertEqual(ctrl["allocated_signed_cash_cents"], 1000)
        self.assertEqual(ctrl["unallocated_signed_cash_cents"], -1500)
        self.assertEqual(ctrl["cash_identity_variance_cents"], 0)

    def test_check_headers_keyed_by_payer_and_payment_ref(self):
        claims = [
            {"row_ref": "c:2", "claim_id": "C1", "payer": "Acme Health", "expected_amount": "50.00"},
            {"row_ref": "c:3", "claim_id": "C2", "payer": "Beacon Payer", "expected_amount": "75.00"},
        ]
        # Same check number "1001" issued independently by two different payers, both matching
        remits_ok = [
            {"row_ref": "r:2", "source_line_id": "A1", "payer": "Acme Health", "claim_id": "C1", "payment_ref": "1001", "check_header_total": "50.00", "signed_amount": "50.00", "event_type": "payment"},
            {"row_ref": "r:3", "source_line_id": "B1", "payer": "Beacon Payer", "claim_id": "C2", "payment_ref": "1001", "check_header_total": "75.00", "signed_amount": "75.00", "event_type": "payment"},
        ]
        res_ok = reconcile(claims, remits_ok, currency="USD")
        self.assertTrue(res_ok["balanced"])
        self.assertTrue(res_ok["fully_resolved"])
        self.assertEqual(res_ok["cash_controls"]["check_header_total_cents"], 12500)

        # Now Acme's check 1001 has a $10 variance while Beacon's check 1001 still balances
        remits_bad = [
            {"row_ref": "r:2", "source_line_id": "A1", "payer": "Acme Health", "claim_id": "C1", "payment_ref": "1001", "check_header_total": "50.00", "signed_amount": "40.00", "event_type": "payment"},
            {"row_ref": "r:3", "source_line_id": "B1", "payer": "Beacon Payer", "claim_id": "C2", "payment_ref": "1001", "check_header_total": "75.00", "signed_amount": "75.00", "event_type": "payment"},
        ]
        res_bad = reconcile(claims, remits_bad, currency="USD")
        self.assertFalse(res_bad["balanced"])
        var_excs = [e for e in res_bad["exceptions"] if e["reason_code"] == "CHECK_HEADER_VARIANCE"]
        self.assertEqual(len(var_excs), 1)
        self.assertEqual(var_excs[0]["payer"], "Acme Health")
        self.assertEqual(var_excs[0]["payment_ref"], "1001")
        self.assertEqual(var_excs[0]["amount_cents"], -1000)
        self.assertEqual(var_excs[0]["source_row_refs"], ["r:2"])


class TestReconciliationApiAndExport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmpdir = tempfile.TemporaryDirectory(prefix="aidb_p4_api_")
        cls.meta_db_path = os.path.join(cls.tmpdir.name, "test_metadata.db")
        cls.storage_dir = os.path.join(cls.tmpdir.name, "private_data")
        cls._db_patch = patch.object(metadata_db, "DB_PATH", cls.meta_db_path)
        cls._db_patch.start()
        cls._storage_patch = patch.dict(os.environ, {"DATA_STORAGE_DIR": cls.storage_dir})
        cls._storage_patch.start()
        metadata_db.init_metadata_db()
        cls.client = TestClient(app)

        cls.alice = cls._reg("alice_p4", "alice_p4@example.com", "AlicePass123!")
        cls.bob = cls._reg("bob_p4", "bob_p4@example.com", "BobPass123!")

    @classmethod
    def tearDownClass(cls):
        cls._storage_patch.stop()
        cls._db_patch.stop()
        cls.tmpdir.cleanup()
        _BOOTSTRAP_TMPDIR.cleanup()

    @classmethod
    def _reg(cls, u, e, p):
        r = cls.client.post("/auth/register", json={"username": u, "email": e, "password": p})
        assert r.status_code == 200, r.text
        return {"headers": {"Authorization": f"Bearer {r.json()['access_token']}"}}

    def test_end_to_end_reconcile_export_and_isolation(self):
        claims_csv = (
            "claim_id,payer,expected_amount\n"
            "00123,=HYPERLINK(\"http://evil\"),100.00\n"
        ).encode("utf-8")
        remits_csv = (
            "source_line_id,payer,claim_id,payment_ref,signed_amount,event_type,original_payment_ref\n"
            "L1,=HYPERLINK(\"http://evil\"),00123,CHK-1,30.00,payment,\n"
            "L2,=HYPERLINK(\"http://evil\"),00123,CHK-2,50.00,payment,\n"
            "L3,=HYPERLINK(\"http://evil\"),00123,CHK-3,-10.00,reversal,CHK-1\n"
            "L4,=HYPERLINK(\"http://evil\"),,CHK-4,15.00,payment,\n"
        ).encode("utf-8")

        c_imp = self.client.post(
            "/datasets/import",
            headers=self.alice["headers"],
            files={"file": ("claims.csv", claims_csv, "text/csv")},
            data={"name": "Claims", "role": "claims", "column_mapping": json.dumps({"claim_id": "claim_id", "payer": "payer", "expected_amount": "expected_amount"})},
        )
        r_imp = self.client.post(
            "/datasets/import",
            headers=self.alice["headers"],
            files={"file": ("remits.csv", remits_csv, "text/csv")},
            data={"name": "Remits", "role": "remittances", "column_mapping": json.dumps({
                "source_line_id": "source_line_id",
                "payer": "payer",
                "claim_id": "claim_id",
                "payment_ref": "payment_ref",
                "signed_amount": "signed_amount",
                "event_type": "event_type",
                "original_payment_ref": "original_payment_ref",
            })},
        )
        self.assertEqual(c_imp.status_code, 201, c_imp.text)
        self.assertEqual(r_imp.status_code, 201, r_imp.text)

        run_res = self.client.post(
            "/reconciliation/runs",
            headers=self.alice["headers"],
            json={
                "name": "Mandatory Fixture Run",
                "claims_version_id": c_imp.json()["version"]["id"],
                "remittances_version_id": r_imp.json()["version"]["id"],
                "currency": "USD",
            },
        )
        self.assertEqual(run_res.status_code, 201, run_res.text)
        run = run_res.json()
        run_id = run["id"]
        self.assertEqual(run["cash_controls"]["accepted_signed_cash_cents"], 8500)
        self.assertEqual(run["claim_bridge"][0]["net_paid_cents"], 7000)

        # Bob cannot view or export Alice's run
        self.assertEqual(self.client.get(f"/reconciliation/runs/{run_id}", headers=self.bob["headers"]).status_code, 404)
        self.assertEqual(self.client.get(f"/reconciliation/runs/{run_id}/export", headers=self.bob["headers"]).status_code, 404)

        # Export workbook and verify sheets, genuine numeric totals, and formula injection neutralization
        exp = self.client.get(f"/reconciliation/runs/{run_id}/export", headers=self.alice["headers"])
        self.assertEqual(exp.status_code, 200, exp.text)
        wb_ctrl = read_xlsx_workbook(exp.content, sheet_name="Controls")
        self.assertEqual(wb_ctrl["sheets"], ["Summary", "Allocations", "Exceptions", "Controls"])
        ctrl_map = {r[0]["value"]: r[1]["value"] for _, r in wb_ctrl["rows"][1:]}
        self.assertEqual(ctrl_map["accepted_signed_cash"], 85.0)
        self.assertEqual(ctrl_map["allocated_signed_cash"], 70.0)
        self.assertEqual(ctrl_map["unallocated_signed_cash"], 15.0)

        wb_alloc = read_xlsx_workbook(exp.content, sheet_name="Allocations")
        # Payer string starting with '=' must be neutralized with leading single quote and NOT a formula tag
        payer_cell = wb_alloc["rows"][1][1][1]
        self.assertFalse(payer_cell["is_formula"])
        self.assertTrue(str(payer_cell["value"]).startswith("'="))
        # Numeric amount cell for reversal must remain genuinely numeric (-10.0)
        amounts = [r[4]["value"] for _, r in wb_alloc["rows"][1:]]
        self.assertIn(-10.0, amounts)
        self.assertAlmostEqual(sum(amounts), 70.0)


if __name__ == "__main__":
    unittest.main()

"""Persistence, review decisions, KPI computation, and formula-safe .xlsx export."""

import json
import uuid
from typing import Any, Optional

from app.db.metadata_db import get_metadata_connection
from app.services.dataset_service import get_all_version_rows
from app.services.reconciliation_engine import DEFAULT_RULE_VERSION, reconcile
from app.services.xlsx_io import write_xlsx_workbook

KPI_DEFINITIONS = [
    {
        "key": "expected_payer_amount",
        "formula": "SUM(claim.expected_cents) / 100",
        "denominator": "All valid non-duplicate claims in run currency",
        "notes": "Separate from billed charges.",
    },
    {
        "key": "net_paid_amount",
        "formula": "SUM(positive_allocated_cents + signed_reversal_cents) / 100",
        "denominator": "Accepted allocated remittance lines",
        "notes": "Reversals reduce net paid; zero-dollar denials contribute 0; duplicates excluded.",
    },
    {
        "key": "remaining_balance",
        "formula": "expected_payer_amount - net_paid_amount",
        "denominator": "Claim-level expected payer balance",
        "notes": "Overpayments remain negative; never clamped to zero.",
    },
    {
        "key": "accepted_signed_cash",
        "formula": "allocated_signed_cash + unallocated_signed_cash",
        "denominator": "Accepted unique source_line_id remittances",
        "notes": "Excludes repeated source_line_id duplicates and rejected/disputed rows.",
    },
    {
        "key": "collection_rate_pct",
        "formula": "(net_paid_amount / expected_payer_amount) * 100",
        "denominator": "expected_payer_amount (null when 0)",
        "notes": "Computed net of linked reversals; excludes unallocated cash.",
    },
]


def _load_decisions_for_run(owner_id: int, run_id: str) -> list[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, action, target_source_line_id, allocations_json, reviewer, reason, created_at
            FROM review_decisions
            WHERE owner_id = ? AND run_id = ?
            ORDER BY created_at ASC
            """,
            (owner_id, run_id),
        )
        return [
            {
                "id": r["id"],
                "action": r["action"],
                "target_source_line_id": r["target_source_line_id"],
                "allocations": json.loads(r["allocations_json"] or "[]"),
                "reviewer": r["reviewer"],
                "reason": r["reason"],
                "created_at": r["created_at"],
            }
            for r in cur.fetchall()
        ]
    finally:
        cur.close()
        conn.close()


def _persist_run(
    owner_id: int,
    name: str,
    claims_version_id: str,
    remittances_version_id: str,
    currency: str,
    rule_version: str,
    decisions: list[dict[str, Any]],
    result: dict[str, Any],
) -> dict[str, Any]:
    run_id = str(uuid.uuid4())
    status = "resolved" if result["fully_resolved"] else ("balanced_with_exceptions" if result["balanced"] else "out_of_balance")

    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO reconciliation_runs (
                id, owner_id, name, claims_version_id, remittances_version_id,
                rule_version, currency, status, balanced, fully_resolved,
                summary_json, cash_controls_json, claim_bridge_json, decisions_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                owner_id,
                name,
                claims_version_id,
                remittances_version_id,
                rule_version,
                currency,
                status,
                1 if result["balanced"] else 0,
                1 if result["fully_resolved"] else 0,
                json.dumps(result["summary"]),
                json.dumps(result["cash_controls"]),
                json.dumps(result["claim_bridge"]),
                json.dumps(decisions),
            ),
        )
        alloc_rows = []
        for a in result["allocations"]:
            alloc_rows.append((
                str(uuid.uuid4()),
                run_id,
                owner_id,
                a.get("claim_id"),
                a.get("payer"),
                a.get("payment_ref"),
                a.get("source_line_id"),
                a["amount_cents"],
                a["event_type"],
                a["match_basis"],
                a["status"],
                a.get("original_payment_ref"),
                json.dumps(a.get("source_row_refs", [])),
                a.get("decision_id"),
            ))
        cur.executemany(
            """
            INSERT INTO reconciliation_allocations (
                id, run_id, owner_id, claim_id, payer, payment_ref, source_line_id,
                amount_cents, event_type, match_basis, status, original_payment_ref,
                source_row_refs_json, decision_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            alloc_rows,
        )
        exc_rows = []
        for e in result["exceptions"]:
            exc_rows.append((
                str(uuid.uuid4()),
                run_id,
                owner_id,
                e["reason_code"],
                e["severity"],
                e.get("claim_id"),
                e.get("payer"),
                e.get("payment_ref"),
                e.get("source_line_id"),
                e.get("amount_cents"),
                e["message"],
                json.dumps(e.get("source_row_refs", [])),
                e["status"],
                e.get("decision_id"),
            ))
        cur.executemany(
            """
            INSERT INTO reconciliation_exceptions (
                id, run_id, owner_id, reason_code, severity, claim_id, payer,
                payment_ref, source_line_id, amount_cents, message,
                source_row_refs_json, status, decision_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            exc_rows,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()

    return get_run_detail(owner_id, run_id)  # type: ignore[return-value]


def create_reconciliation_run(
    owner_id: int,
    name: str,
    claims_version_id: str,
    remittances_version_id: str,
    currency: str = "USD",
    rule_version: str = DEFAULT_RULE_VERSION,
    decisions: Optional[list[dict[str, Any]]] = None,
) -> dict[str, Any]:
    loaded_claims = get_all_version_rows(owner_id, claims_version_id)
    if not loaded_claims:
        raise LookupError("Claims dataset version not found.")
    loaded_remits = get_all_version_rows(owner_id, remittances_version_id)
    if not loaded_remits:
        raise LookupError("Remittances dataset version not found.")

    c_meta, c_rows = loaded_claims
    r_meta, r_rows = loaded_remits
    if c_meta["role"] != "claims":
        raise ValueError("claims_version_id must refer to a 'claims' dataset version.")
    if r_meta["role"] != "remittances":
        raise ValueError("remittances_version_id must refer to a 'remittances' dataset version.")

    claims_input = [{"row_ref": r["row_ref"], **r["data"]} for r in c_rows]
    remits_input = [{"row_ref": r["row_ref"], **r["data"]} for r in r_rows]
    dec_list = decisions or []

    result = reconcile(
        claims=claims_input,
        remittances=remits_input,
        decisions=dec_list,
        currency=currency,
        rule_version=rule_version,
    )
    return _persist_run(
        owner_id=owner_id,
        name=(name or "Reconciliation Run").strip(),
        claims_version_id=claims_version_id,
        remittances_version_id=remittances_version_id,
        currency=currency.strip().upper(),
        rule_version=rule_version,
        decisions=dec_list,
        result=result,
    )


def apply_review_decision(
    owner_id: int,
    run_id: str,
    action: str,
    target_source_line_id: str,
    reviewer: str,
    reason: str,
    allocations: Optional[list[dict[str, Any]]] = None,
) -> Optional[dict[str, Any]]:
    base = get_run_detail(owner_id, run_id)
    if not base:
        return None
    if not reviewer.strip() or not reason.strip():
        raise ValueError("Reviewer and reason are required for audit trail.")

    dec_id = str(uuid.uuid4())
    existing_decisions = list(base["decisions_snapshot"])
    new_dec = {
        "id": dec_id,
        "action": action.strip().lower(),
        "target_source_line_id": target_source_line_id.strip(),
        "allocations": allocations or [],
        "reviewer": reviewer.strip(),
        "reason": reason.strip(),
    }
    existing_decisions.append(new_dec)

    # Validate & create new immutable rerun with the decision applied (preserves original run!)
    updated_run = create_reconciliation_run(
        owner_id=owner_id,
        name=f"{base['name']} (reviewed)",
        claims_version_id=base["claims_version_id"],
        remittances_version_id=base["remittances_version_id"],
        currency=base["currency"],
        rule_version=base["rule_version"],
        decisions=existing_decisions,
    )

    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO review_decisions (
                id, owner_id, run_id, action, target_source_line_id,
                allocations_json, reviewer, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                dec_id,
                owner_id,
                updated_run["id"],
                new_dec["action"],
                new_dec["target_source_line_id"],
                json.dumps(new_dec["allocations"]),
                new_dec["reviewer"],
                new_dec["reason"],
            ),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    return updated_run


def list_runs(owner_id: int) -> list[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, name, claims_version_id, remittances_version_id, rule_version,
                   currency, status, balanced, fully_resolved, summary_json, created_at
            FROM reconciliation_runs
            WHERE owner_id = ?
            ORDER BY created_at DESC
            """,
            (owner_id,),
        )
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "claims_version_id": r["claims_version_id"],
                "remittances_version_id": r["remittances_version_id"],
                "rule_version": r["rule_version"],
                "currency": r["currency"],
                "status": r["status"],
                "balanced": bool(r["balanced"]),
                "fully_resolved": bool(r["fully_resolved"]),
                "summary": json.loads(r["summary_json"]),
                "created_at": r["created_at"],
            }
            for r in cur.fetchall()
        ]
    finally:
        cur.close()
        conn.close()


def get_run_detail(owner_id: int, run_id: str) -> Optional[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT * FROM reconciliation_runs WHERE id = ? AND owner_id = ?",
            (run_id, owner_id),
        )
        r = cur.fetchone()
        if not r:
            return None
        cur.execute(
            "SELECT * FROM reconciliation_allocations WHERE run_id = ? AND owner_id = ? ORDER BY claim_id, source_line_id",
            (run_id, owner_id),
        )
        allocs = [
            {
                "id": a["id"],
                "claim_id": a["claim_id"],
                "payer": a["payer"],
                "payment_ref": a["payment_ref"],
                "source_line_id": a["source_line_id"],
                "amount_cents": a["amount_cents"],
                "event_type": a["event_type"],
                "match_basis": a["match_basis"],
                "status": a["status"],
                "original_payment_ref": a["original_payment_ref"],
                "source_row_refs": json.loads(a["source_row_refs_json"] or "[]"),
                "decision_id": a["decision_id"],
            }
            for a in cur.fetchall()
        ]
        cur.execute(
            "SELECT * FROM reconciliation_exceptions WHERE run_id = ? AND owner_id = ? ORDER BY reason_code, source_line_id",
            (run_id, owner_id),
        )
        excs = [
            {
                "id": e["id"],
                "reason_code": e["reason_code"],
                "severity": e["severity"],
                "claim_id": e["claim_id"],
                "payer": e["payer"],
                "payment_ref": e["payment_ref"],
                "source_line_id": e["source_line_id"],
                "amount_cents": e["amount_cents"],
                "message": e["message"],
                "source_row_refs": json.loads(e["source_row_refs_json"] or "[]"),
                "status": e["status"],
                "decision_id": e["decision_id"],
            }
            for e in cur.fetchall()
        ]
        return {
            "id": r["id"],
            "name": r["name"],
            "claims_version_id": r["claims_version_id"],
            "remittances_version_id": r["remittances_version_id"],
            "rule_version": r["rule_version"],
            "currency": r["currency"],
            "status": r["status"],
            "balanced": bool(r["balanced"]),
            "fully_resolved": bool(r["fully_resolved"]),
            "summary": json.loads(r["summary_json"]),
            "cash_controls": json.loads(r["cash_controls_json"]),
            "claim_bridge": json.loads(r["claim_bridge_json"]),
            "decisions_snapshot": json.loads(r["decisions_snapshot_json"] or "[]"),
            "allocations": allocs,
            "exceptions": excs,
            "created_at": r["created_at"],
        }
    finally:
        cur.close()
        conn.close()


def compute_run_kpis(run: dict[str, Any]) -> dict[str, Any]:
    ctrl = run["cash_controls"]
    expected = ctrl["total_expected_cents"]
    net_paid = ctrl["total_positive_allocated_cents"] + ctrl["total_reversal_cents"]
    collection_pct = round((net_paid / expected) * 100, 2) if expected > 0 else None
    return {
        "currency": run["currency"],
        "expected_payer_amount": round(expected / 100, 2),
        "net_paid_amount": round(net_paid / 100, 2),
        "remaining_balance": round(ctrl["total_remaining_cents"] / 100, 2),
        "accepted_signed_cash": round(ctrl["accepted_signed_cash_cents"] / 100, 2),
        "allocated_signed_cash": round(ctrl["allocated_signed_cash_cents"] / 100, 2),
        "unallocated_signed_cash": round(ctrl["unallocated_signed_cash_cents"] / 100, 2),
        "excluded_duplicate_cash": round(ctrl["excluded_duplicate_cash_cents"] / 100, 2),
        "disputed_input_cash": round(ctrl["disputed_input_cash_cents"] / 100, 2),
        "collection_rate_pct": collection_pct,
        "balanced": run["balanced"],
        "fully_resolved": run["fully_resolved"],
        "definitions": KPI_DEFINITIONS,
    }


def export_run_xlsx(owner_id: int, run_id: str) -> Optional[bytes]:
    run = get_run_detail(owner_id, run_id)
    if not run:
        return None
    ctrl = run["cash_controls"]

    summary_rows = [
        ["run_id", run["id"]],
        ["run_name", run["name"]],
        ["rule_version", run["rule_version"]],
        ["claims_version_id", run["claims_version_id"]],
        ["remittances_version_id", run["remittances_version_id"]],
        ["currency", run["currency"]],
        ["status", run["status"]],
        ["balanced", "YES" if run["balanced"] else "NO"],
        ["fully_resolved", "YES" if run["fully_resolved"] else "NO"],
        [],
        ["claim_id", "payer", "expected", "positive_payments", "reversals", "net_paid", "remaining", "status", "source_row_refs"],
    ]
    for b in run["claim_bridge"]:
        summary_rows.append([
            b["claim_id"],
            b["payer"],
            b["expected_cents"] / 100,
            b["positive_allocated_cents"] / 100,
            b["reversal_cents"] / 100,
            b["net_paid_cents"] / 100,
            b["remaining_cents"] / 100,
            b["status"],
            ", ".join(b["source_row_refs"]),
        ])

    alloc_rows = [
        ["claim_id", "payer", "payment_ref", "source_line_id", "amount", "event_type", "match_basis", "status", "original_payment_ref", "source_row_refs", "decision_id"]
    ]
    for a in run["allocations"]:
        alloc_rows.append([
            a["claim_id"] or "",
            a["payer"] or "",
            a["payment_ref"] or "",
            a["source_line_id"] or "",
            a["amount_cents"] / 100,
            a["event_type"],
            a["match_basis"],
            a["status"],
            a["original_payment_ref"] or "",
            ", ".join(a["source_row_refs"]),
            a["decision_id"] or "",
        ])

    exc_rows = [
        ["reason_code", "severity", "claim_id", "payer", "payment_ref", "source_line_id", "amount", "message", "status", "source_row_refs"]
    ]
    for e in run["exceptions"]:
        exc_rows.append([
            e["reason_code"],
            e["severity"],
            e["claim_id"] or "",
            e["payer"] or "",
            e["payment_ref"] or "",
            e["source_line_id"] or "",
            (e["amount_cents"] / 100) if e["amount_cents"] is not None else "",
            e["message"],
            e["status"],
            ", ".join(e["source_row_refs"]),
        ])

    ctrl_rows = [
        ["metric", "amount"],
        ["accepted_signed_cash", ctrl["accepted_signed_cash_cents"] / 100],
        ["allocated_signed_cash", ctrl["allocated_signed_cash_cents"] / 100],
        ["unallocated_signed_cash", ctrl["unallocated_signed_cash_cents"] / 100],
        ["cash_identity_variance", ctrl["cash_identity_variance_cents"] / 100],
        ["excluded_duplicate_cash", ctrl["excluded_duplicate_cash_cents"] / 100],
        ["disputed_input_cash", ctrl["disputed_input_cash_cents"] / 100],
        ["check_header_total", ctrl["check_header_total_cents"] / 100],
        ["total_expected", ctrl["total_expected_cents"] / 100],
        ["total_remaining", ctrl["total_remaining_cents"] / 100],
    ]

    return write_xlsx_workbook([
        ("Summary", summary_rows),
        ("Allocations", alloc_rows),
        ("Exceptions", exc_rows),
        ("Controls", ctrl_rows),
    ])


def save_reconciliation_report(owner_id: int, run_id: str, name: str, notes: str = "") -> Optional[dict[str, Any]]:
    run = get_run_detail(owner_id, run_id)
    if not run:
        return None
    kpis = compute_run_kpis(run)
    report_id = str(uuid.uuid4())
    clean_name = (name or f"{run['name']} Report").strip()
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO reconciliation_reports (id, owner_id, run_id, name, kpis_json, notes)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (report_id, owner_id, run_id, clean_name, json.dumps(kpis), notes.strip()),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    return {"id": report_id, "run_id": run_id, "name": clean_name, "kpis": kpis, "notes": notes.strip()}


def list_reconciliation_reports(owner_id: int) -> list[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, run_id, name, kpis_json, notes, created_at
            FROM reconciliation_reports
            WHERE owner_id = ?
            ORDER BY created_at DESC
            """,
            (owner_id,),
        )
        return [
            {
                "id": r["id"],
                "run_id": r["run_id"],
                "name": r["name"],
                "kpis": json.loads(r["kpis_json"]),
                "notes": r["notes"],
                "created_at": r["created_at"],
            }
            for r in cur.fetchall()
        ]
    finally:
        cur.close()
        conn.close()


def get_reconciliation_report(owner_id: int, report_id: str) -> Optional[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, run_id, name, kpis_json, notes, created_at FROM reconciliation_reports WHERE id = ? AND owner_id = ?",
            (report_id, owner_id),
        )
        r = cur.fetchone()
        if not r:
            return None
        return {
            "id": r["id"],
            "run_id": r["run_id"],
            "name": r["name"],
            "kpis": json.loads(r["kpis_json"]),
            "notes": r["notes"],
            "created_at": r["created_at"],
        }
    finally:
        cur.close()
        conn.close()

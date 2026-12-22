"""Read-only, source-grounded Q&A over an authorized reconciliation run.

Design rules:
- Operates strictly on the stored reconciliation run belonging to `owner_id`.
- Cannot mutate allocations, exceptions, datasets, or review decisions.
- Uses narrowly defined read-only lookup tools (`get_claim_bridge`, `get_unmatched_and_exceptions`,
  `get_cash_controls`, `get_source_row_drilldown`).
- Works fully offline (`mode="deterministic_offline"`). Never fabricates missing evidence:
  returns explicit abstention when a claim or fact is absent from the run.
"""

import re
from typing import Any, Optional

from app.services.money import format_cents
from app.services.reconciliation_service import get_run_detail

_CLAIM_ID_RE = re.compile(r"\b(\d{4,12}|[A-Z]{2,6}-\d+)\b")


def _fmt_money(cents: Optional[int], currency: str) -> str:
    if cents is None:
        return "N/A"
    return f"{currency} {format_cents(cents)}"


# ── Narrowly defined read-only tools ─────────────────────────────────────────

def _tool_get_claim_bridge(run: dict[str, Any], claim_id: Optional[str] = None) -> list[dict[str, Any]]:
    bridge = run.get("claim_bridge", [])
    if claim_id is None:
        return bridge
    return [c for c in bridge if str(c.get("claim_id", "")).strip() == claim_id]


def _tool_get_exceptions(run: dict[str, Any], only_unmatched: bool = False) -> list[dict[str, Any]]:
    excs = run.get("exceptions", [])
    if only_unmatched:
        return [e for e in excs if e["reason_code"] in ("UNMATCHED_PAYMENT", "UNKNOWN_CLAIM", "AMBIGUOUS_CLAIM_REF")]
    return excs


def _tool_get_allocations_for_claim(run: dict[str, Any], claim_id: str) -> list[dict[str, Any]]:
    return [a for a in run.get("allocations", []) if str(a.get("claim_id", "")).strip() == claim_id]


def _tool_get_cash_controls(run: dict[str, Any]) -> dict[str, Any]:
    return run.get("cash_controls", {})


def answer_run_question_from_data(run: dict[str, Any], question: str) -> dict[str, Any]:
    """Answer a question strictly from an already-authorized run dictionary."""
    q = (question or "").strip()
    ql = q.lower()
    currency = run["currency"]
    run_id = run["id"]

    def _resp(answer: str, refs: list[str], tool_used: str, abstained: bool = False, dollar_cents: Optional[int] = None) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "rule_version": run["rule_version"],
            "claims_version_id": run["claims_version_id"],
            "remittances_version_id": run["remittances_version_id"],
            "currency": currency,
            "mode": "deterministic_offline",
            "tool_used": tool_used,
            "abstained": abstained,
            "dollar_cents": dollar_cents,
            "answer": answer,
            "source_row_refs": sorted(set(refs)),
        }

    if not q:
        return _resp("Please enter a question about this reconciliation run.", [], "none", abstained=True)

    # 1. Specific claim lookup (balance, paid, reversal, source rows)
    claim_match = _CLAIM_ID_RE.search(q)
    if claim_match and ("claim" in ql or "balance" in ql or "remaining" in ql or "paid" in ql or "source" in ql or "drill" in ql or "row" in ql or "reversal" in ql):
        cid = claim_match.group(1)
        matches = _tool_get_claim_bridge(run, cid)
        if not matches:
            return _resp(
                f"Insufficient evidence: claim '{cid}' was not found in reconciliation run {run_id}.",
                [],
                "get_claim_bridge",
                abstained=True,
            )
        c = matches[0]
        allocs = _tool_get_allocations_for_claim(run, cid)
        refs = list(c.get("source_row_refs", []))
        for a in allocs:
            refs.extend(a.get("source_row_refs", []))
        if "drill" in ql or "source" in ql or "row" in ql:
            alloc_desc = "; ".join(
                f"{a['source_line_id']} ({_fmt_money(a['amount_cents'], currency)}, {a['event_type']}, {a['match_basis']})"
                for a in allocs
            ) or "none"
            return _resp(
                f"Claim {cid} (payer: {c['payer']}) has allocations: {alloc_desc}. "
                f"Expected {_fmt_money(c['expected_cents'], currency)}, net paid {_fmt_money(c['net_paid_cents'], currency)}, "
                f"remaining {_fmt_money(c['remaining_cents'], currency)}.",
                refs,
                "get_source_row_drilldown",
                dollar_cents=c["remaining_cents"],
            )
        return _resp(
            f"Claim {cid} ({c['payer']}): expected {_fmt_money(c['expected_cents'], currency)}, "
            f"positive payments {_fmt_money(c['positive_allocated_cents'], currency)}, "
            f"reversals {_fmt_money(c['reversal_cents'], currency)}, "
            f"net paid {_fmt_money(c['net_paid_cents'], currency)}, "
            f"remaining balance {_fmt_money(c['remaining_cents'], currency)} (status: {c['status']}).",
            refs,
            "get_claim_bridge",
            dollar_cents=c["remaining_cents"],
        )

    # 2. Unmatched / unallocated payments
    if any(k in ql for k in ("unmatched", "unallocated", "unreferenced")):
        excs = _tool_get_exceptions(run, only_unmatched=True)
        ctrl = _tool_get_cash_controls(run)
        refs: list[str] = []
        for e in excs:
            refs.extend(e.get("source_row_refs", []))
        if not excs:
            return _resp(
                f"There are no unmatched payments in run {run_id}. Unallocated signed cash is {_fmt_money(ctrl['unallocated_signed_cash_cents'], currency)}.",
                [],
                "get_unmatched_and_exceptions",
                dollar_cents=ctrl["unallocated_signed_cash_cents"],
            )
        details = "; ".join(
            f"{e.get('source_line_id') or 'line'} ({_fmt_money(e.get('amount_cents'), currency)}, {e['reason_code']})"
            for e in excs
        )
        return _resp(
            f"Found {len(excs)} unmatched/exception payment(s): {details}. "
            f"Total unallocated signed cash: {_fmt_money(ctrl['unallocated_signed_cash_cents'], currency)}.",
            refs,
            "get_unmatched_and_exceptions",
            dollar_cents=ctrl["unallocated_signed_cash_cents"],
        )

    # 3. Exceptions / duplicates / reversals summary
    if any(k in ql for k in ("exception", "duplicate", "disputed", "variance")):
        excs = _tool_get_exceptions(run, only_unmatched=False)
        refs = []
        for e in excs:
            refs.extend(e.get("source_row_refs", []))
        if not excs:
            return _resp(f"Run {run_id} has zero exceptions.", [], "get_unmatched_and_exceptions", dollar_cents=0)
        counts: dict[str, int] = {}
        for e in excs:
            counts[e["reason_code"]] = counts.get(e["reason_code"], 0) + 1
        summary = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
        return _resp(f"Run {run_id} has {len(excs)} exception(s): {summary}.", refs, "get_unmatched_and_exceptions")

    # 4. Overall cash controls / totals / balanced status
    if any(k in ql for k in ("cash", "total", "balance", "remaining", "outstanding", "summary", "reconcil")):
        ctrl = _tool_get_cash_controls(run)
        refs = []
        for b in run.get("claim_bridge", []):
            refs.extend(b.get("source_row_refs", []))
        return _resp(
            f"Run {run_id} cash controls: accepted signed cash {_fmt_money(ctrl['accepted_signed_cash_cents'], currency)} "
            f"= allocated {_fmt_money(ctrl['allocated_signed_cash_cents'], currency)} "
            f"+ unallocated {_fmt_money(ctrl['unallocated_signed_cash_cents'], currency)}. "
            f"Total expected {_fmt_money(ctrl['total_expected_cents'], currency)}, "
            f"total remaining {_fmt_money(ctrl['total_remaining_cents'], currency)}. "
            f"Balanced={run['balanced']}, fully_resolved={run['fully_resolved']}.",
            refs,
            "get_cash_controls",
            dollar_cents=ctrl["accepted_signed_cash_cents"],
        )

    # 5. Otherwise abstain honestly rather than hallucinating
    return _resp(
        "Insufficient evidence: I can only answer read-only questions about claim balances, unmatched payments, "
        "exceptions, source-row drill-downs, and cash controls for this reconciliation run.",
        [],
        "abstain",
        abstained=True,
    )


def answer_run_question(owner_id: int, run_id: str, question: str) -> Optional[dict[str, Any]]:
    run = get_run_detail(owner_id, run_id)
    if not run:
        return None
    return answer_run_question_from_data(run, question)

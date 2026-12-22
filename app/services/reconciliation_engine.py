"""Pure deterministic healthcare claims-to-remittance reconciliation engine.

ZERO side effects: no network, no database, no UI, no LLM, no floating-point math.
All money is integer minor units (cents). Reordering inputs or rerunning with the
same versions and decisions produces identical financial results.

Input/Output example (mandatory fixture):
  Claim:      claim_id="00123", payer="Acme Health", expected_amount="100.00" (10000 cents)
  Remittance: L1 (+30.00), L2 (+50.00), L3 (-10.00 linked to CHK-1), L4 (+15.00 no claim_id)
  Output:     net_paid=7000 ($70.00), remaining=3000 ($30.00),
              unallocated=1500 ($15.00), accepted_signed_cash=8500 ($85.00)
"""

from collections import defaultdict
from typing import Any, Optional

from app.services.money import parse_amount_to_cents

DEFAULT_RULE_VERSION = "v1.0"


def _norm_key(val: Optional[str]) -> str:
    return (val or "").strip().lower()


def _norm_id(val: Optional[str]) -> str:
    # Preserve exact characters (including leading zeros); only trim surrounding whitespace.
    return (val or "").strip()


def _decision_map(decisions: Optional[list[dict[str, Any]]]) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    for dec in decisions or []:
        target = _norm_id(dec.get("target_source_line_id"))
        if target:
            # Later decisions for the same target override earlier ones deterministically
            mapping[target] = dec
    return mapping


def _claim_status(expected: int, net_paid: int, denial_count: int) -> str:
    if net_paid > expected:
        return "overpaid"
    if net_paid == expected and expected > 0:
        return "paid"
    if net_paid > 0:
        return "partial"
    if denial_count > 0:
        return "denied"
    return "unpaid"


def reconcile(
    claims: list[dict[str, Any]],
    remittances: list[dict[str, Any]],
    decisions: Optional[list[dict[str, Any]]] = None,
    currency: str = "USD",
    rule_version: str = DEFAULT_RULE_VERSION,
) -> dict[str, Any]:
    """Deterministically reconcile normalized claims against remittance lines."""
    run_currency = (currency or "USD").strip().upper()
    dec_by_line = _decision_map(decisions)

    # Canonical sort ensures complete order invariance across runs
    sorted_claims = sorted(
        claims,
        key=lambda c: (
            _norm_key(c.get("payer")),
            _norm_id(c.get("claim_id")),
            _norm_id(c.get("row_ref")),
        ),
    )
    sorted_remits = sorted(
        remittances,
        key=lambda r: (
            _norm_id(r.get("source_line_id")),
            _norm_key(r.get("payer")),
            _norm_id(r.get("payment_ref")),
            _norm_id(r.get("row_ref")),
        ),
    )

    allocations: list[dict[str, Any]] = []
    exceptions: list[dict[str, Any]] = []

    # ── Step 1: Index claims by (payer, claim_id) & detect duplicates/ambiguous keys ──
    claims_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    bridge_map: dict[tuple[str, str], dict[str, Any]] = {}

    for c in sorted_claims:
        payer = (c.get("payer") or "").strip()
        claim_id = _norm_id(c.get("claim_id"))
        row_ref = _norm_id(c.get("row_ref"))
        row_currency = (c.get("currency") or run_currency).strip().upper()

        if row_currency != run_currency:
            exceptions.append({
                "reason_code": "CURRENCY_MISMATCH",
                "severity": "error",
                "claim_id": claim_id,
                "payer": payer,
                "payment_ref": None,
                "source_line_id": None,
                "amount_cents": None,
                "message": f"Claim {claim_id} currency {row_currency} does not match run currency {run_currency}.",
                "source_row_refs": [row_ref] if row_ref else [],
                "status": "open",
                "decision_id": None,
            })
            continue

        expected_cents = parse_amount_to_cents(c.get("expected_amount"))
        if expected_cents is None:
            exceptions.append({
                "reason_code": "MISSING_EXPECTED_AMOUNT",
                "severity": "error",
                "claim_id": claim_id,
                "payer": payer,
                "payment_ref": None,
                "source_line_id": None,
                "amount_cents": None,
                "message": f"Claim {claim_id} has missing or invalid expected_amount.",
                "source_row_refs": [row_ref] if row_ref else [],
                "status": "open",
                "decision_id": None,
            })
            continue

        key = (_norm_key(payer), claim_id)
        claims_by_key[key].append(c)

        if key not in bridge_map:
            bridge_map[key] = {
                "claim_id": claim_id,
                "payer": payer,
                "expected_cents": expected_cents,
                "positive_allocated_cents": 0,
                "reversal_cents": 0,
                "net_paid_cents": 0,
                "remaining_cents": expected_cents,
                "denial_count": 0,
                "status": "unpaid",
                "source_row_refs": [row_ref] if row_ref else [],
            }
        else:
            if row_ref and row_ref not in bridge_map[key]["source_row_refs"]:
                bridge_map[key]["source_row_refs"].append(row_ref)

    ambiguous_keys = {k for k, items in claims_by_key.items() if len(items) > 1}

    # ── Step 2: Deduplicate source_line_id & validate basic remittance lines ──
    seen_line_ids: set[str] = set()
    accepted_remits: list[dict[str, Any]] = []
    excluded_duplicate_cash_cents = 0
    disputed_input_cash_cents = 0
    accepted_signed_cash_cents = 0
    allocated_signed_cash_cents = 0
    unallocated_signed_cash_cents = 0

    check_headers_seen: dict[tuple[str, str], int] = {}
    check_payer_labels: dict[tuple[str, str], str] = {}
    check_detail_sums: dict[tuple[str, str], int] = defaultdict(int)
    check_refs_for_header: dict[tuple[str, str], list[str]] = defaultdict(list)

    for r in sorted_remits:
        line_id = _norm_id(r.get("source_line_id"))
        payer = (r.get("payer") or "").strip()
        claim_id = _norm_id(r.get("claim_id"))
        pay_ref = _norm_id(r.get("payment_ref"))
        row_ref = _norm_id(r.get("row_ref"))
        refs = [row_ref] if row_ref else []
        event_type = (r.get("event_type") or "payment").strip().lower()
        row_currency = (r.get("currency") or run_currency).strip().upper()
        signed_cents = parse_amount_to_cents(r.get("signed_amount"))

        if row_currency != run_currency:
            exceptions.append({
                "reason_code": "CURRENCY_MISMATCH",
                "severity": "error",
                "claim_id": claim_id or None,
                "payer": payer,
                "payment_ref": pay_ref or None,
                "source_line_id": line_id or None,
                "amount_cents": signed_cents,
                "message": f"Remittance line {line_id} currency {row_currency} != {run_currency}.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            if signed_cents is not None:
                disputed_input_cash_cents += signed_cents
            continue

        if signed_cents is None:
            exceptions.append({
                "reason_code": "MISSING_AMOUNT",
                "severity": "error",
                "claim_id": claim_id or None,
                "payer": payer,
                "payment_ref": pay_ref or None,
                "source_line_id": line_id or None,
                "amount_cents": None,
                "message": f"Remittance line {line_id or '(blank)'} has missing or invalid amount.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        if not line_id:
            exceptions.append({
                "reason_code": "MISSING_SOURCE_LINE_ID",
                "severity": "error",
                "claim_id": claim_id or None,
                "payer": payer,
                "payment_ref": pay_ref or None,
                "source_line_id": None,
                "amount_cents": signed_cents,
                "message": "Remittance line is missing source_line_id and cannot be deduplicated safely.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            disputed_input_cash_cents += signed_cents
            continue

        if line_id in seen_line_ids:
            excluded_duplicate_cash_cents += signed_cents
            exceptions.append({
                "reason_code": "DUPLICATE_SOURCE_LINE",
                "severity": "warning",
                "claim_id": claim_id or None,
                "payer": payer,
                "payment_ref": pay_ref or None,
                "source_line_id": line_id,
                "amount_cents": signed_cents,
                "message": f"Repeated source_line_id '{line_id}' held for review and excluded from accepted cash.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        seen_line_ids.add(line_id)

        # Track check header totals exactly ONCE per (payer, payment_ref)
        raw_hdr = r.get("check_header_total")
        hdr_cents = parse_amount_to_cents(raw_hdr) if raw_hdr not in (None, "") else None
        payer_key = _norm_key(payer)
        check_key = (payer_key, pay_ref)
        if pay_ref and hdr_cents is not None:
            if check_key in check_headers_seen and check_headers_seen[check_key] != hdr_cents:
                exceptions.append({
                    "reason_code": "CHECK_HEADER_VARIANCE",
                    "severity": "error",
                    "claim_id": None,
                    "payer": payer,
                    "payment_ref": pay_ref,
                    "source_line_id": line_id,
                    "amount_cents": hdr_cents - check_headers_seen[check_key],
                    "message": (
                        f"Conflicting check_header_total values for payer '{payer}' "
                        f"payment_ref '{pay_ref}'."
                    ),
                    "source_row_refs": refs,
                    "status": "open",
                    "decision_id": None,
                })
            else:
                check_headers_seen[check_key] = hdr_cents
                check_payer_labels[check_key] = payer

        accepted_remits.append({
            "source_line_id": line_id,
            "payer": payer,
            "payer_key": payer_key,
            "claim_id": claim_id,
            "payment_ref": pay_ref,
            "original_payment_ref": _norm_id(r.get("original_payment_ref")),
            "signed_cents": signed_cents,
            "event_type": event_type,
            "reason_code": (r.get("reason_code") or "").strip(),
            "row_ref": row_ref,
        })

    # ── Step 3: Process positive payments & zero-dollar denials first (so reversals can link!) ──
    # Index accepted positive payments by (payer_key, payment_ref) -> list of allocated claim_ids
    accepted_payments_by_ref: dict[tuple[str, str], list[str]] = defaultdict(list)
    # Track remaining reversible amount per (payer_key, payment_ref, claim_id)
    reversible_remaining: dict[tuple[str, str, str], int] = defaultdict(int)

    non_reversals = [r for r in accepted_remits if r["signed_cents"] >= 0]
    reversals = [r for r in accepted_remits if r["signed_cents"] < 0]

    def _apply_decision(remit: dict[str, Any], dec: dict[str, Any]) -> bool:
        nonlocal accepted_signed_cash_cents, allocated_signed_cash_cents, disputed_input_cash_cents
        action = (dec.get("action") or "").strip().lower()
        dec_id = dec.get("id")
        amt = remit["signed_cents"]
        refs = [remit["row_ref"]] if remit["row_ref"] else []

        if action == "reject":
            disputed_input_cash_cents += amt
            return True

        if action in ("confirm", "split"):
            targets = dec.get("allocations") or []
            if not targets:
                raise ValueError(f"Decision '{dec_id}' ({action}) must supply at least one allocation.")
            total_target = sum(int(t["amount_cents"]) for t in targets)
            if total_target != amt:
                raise ValueError(
                    f"Decision '{dec_id}' allocations sum ({total_target}) must equal line amount ({amt})."
                )
            for t in targets:
                t_payer = (t.get("payer") or remit["payer"]).strip()
                t_claim = _norm_id(t.get("claim_id"))
                t_amt = int(t["amount_cents"])
                key = (_norm_key(t_payer), t_claim)
                if key not in bridge_map:
                    raise ValueError(f"Decision '{dec_id}' targets unknown claim '{t_claim}' for payer '{t_payer}'.")
                allocations.append({
                    "claim_id": t_claim,
                    "payer": t_payer,
                    "payment_ref": remit["payment_ref"] or None,
                    "source_line_id": remit["source_line_id"],
                    "amount_cents": t_amt,
                    "event_type": remit["event_type"],
                    "match_basis": "manually_confirmed",
                    "status": "allocated",
                    "original_payment_ref": remit["original_payment_ref"] or None,
                    "source_row_refs": refs,
                    "decision_id": dec_id,
                })
                if t_amt >= 0:
                    bridge_map[key]["positive_allocated_cents"] += t_amt
                else:
                    bridge_map[key]["reversal_cents"] += t_amt
                for rr in refs:
                    if rr not in bridge_map[key]["source_row_refs"]:
                        bridge_map[key]["source_row_refs"].append(rr)
                if t_amt > 0 and remit["payment_ref"]:
                    accepted_payments_by_ref[(remit["payer_key"], remit["payment_ref"])].append(t_claim)
                    reversible_remaining[(remit["payer_key"], remit["payment_ref"], t_claim)] += t_amt

            accepted_signed_cash_cents += amt
            allocated_signed_cash_cents += amt
            if remit["payment_ref"]:
                ck = (remit["payer_key"], remit["payment_ref"])
                check_detail_sums[ck] += amt
                check_refs_for_header[ck].extend(refs)
                check_payer_labels.setdefault(ck, remit["payer"])
            return True

        raise ValueError(f"Unsupported review decision action: '{action}'.")

    for r in non_reversals:
        refs = [r["row_ref"]] if r["row_ref"] else []
        dec = dec_by_line.get(r["source_line_id"])
        if dec:
            _apply_decision(r, dec)
            continue

        accepted_signed_cash_cents += r["signed_cents"]
        if r["payment_ref"]:
            ck = (r["payer_key"], r["payment_ref"])
            check_detail_sums[ck] += r["signed_cents"]
            check_refs_for_header[ck].extend(refs)
            check_payer_labels.setdefault(ck, r["payer"])

        # Zero-dollar denial event — never reduces expected balance
        if r["signed_cents"] == 0 and (r["event_type"] == "denial" or r["reason_code"]):
            key = (r["payer_key"], r["claim_id"])
            if key in bridge_map and key not in ambiguous_keys:
                bridge_map[key]["denial_count"] += 1
                allocations.append({
                    "claim_id": r["claim_id"],
                    "payer": r["payer"],
                    "payment_ref": r["payment_ref"] or None,
                    "source_line_id": r["source_line_id"],
                    "amount_cents": 0,
                    "event_type": "denial",
                    "match_basis": "exact",
                    "status": "denial_recorded",
                    "original_payment_ref": None,
                    "source_row_refs": refs,
                    "decision_id": None,
                })
            else:
                exceptions.append({
                    "reason_code": "UNKNOWN_CLAIM" if r["claim_id"] else "UNMATCHED_PAYMENT",
                    "severity": "info",
                    "claim_id": r["claim_id"] or None,
                    "payer": r["payer"],
                    "payment_ref": r["payment_ref"] or None,
                    "source_line_id": r["source_line_id"],
                    "amount_cents": 0,
                    "message": f"Zero-dollar denial line {r['source_line_id']} ({r['reason_code'] or 'no reason'}) could not link to a unique claim.",
                    "source_row_refs": refs,
                    "status": "open",
                    "decision_id": None,
                })
            continue

        # Positive payment without claim_id -> unallocated
        if not r["claim_id"]:
            unallocated_signed_cash_cents += r["signed_cents"]
            exceptions.append({
                "reason_code": "UNMATCHED_PAYMENT",
                "severity": "warning",
                "claim_id": None,
                "payer": r["payer"],
                "payment_ref": r["payment_ref"] or None,
                "source_line_id": r["source_line_id"],
                "amount_cents": r["signed_cents"],
                "message": f"Receipt {r['source_line_id']} has no claim reference.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        key = (r["payer_key"], r["claim_id"])
        if key in ambiguous_keys:
            unallocated_signed_cash_cents += r["signed_cents"]
            exceptions.append({
                "reason_code": "AMBIGUOUS_CLAIM_REF",
                "severity": "error",
                "claim_id": r["claim_id"],
                "payer": r["payer"],
                "payment_ref": r["payment_ref"] or None,
                "source_line_id": r["source_line_id"],
                "amount_cents": r["signed_cents"],
                "message": f"Claim ID '{r['claim_id']}' is ambiguous (multiple claim rows for payer '{r['payer']}').",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        if key not in bridge_map:
            unallocated_signed_cash_cents += r["signed_cents"]
            exceptions.append({
                "reason_code": "UNKNOWN_CLAIM",
                "severity": "warning",
                "claim_id": r["claim_id"],
                "payer": r["payer"],
                "payment_ref": r["payment_ref"] or None,
                "source_line_id": r["source_line_id"],
                "amount_cents": r["signed_cents"],
                "message": f"No claim found for payer '{r['payer']}' and claim_id '{r['claim_id']}'.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        # Exact unambiguous match!
        allocations.append({
            "claim_id": r["claim_id"],
            "payer": r["payer"],
            "payment_ref": r["payment_ref"] or None,
            "source_line_id": r["source_line_id"],
            "amount_cents": r["signed_cents"],
            "event_type": r["event_type"],
            "match_basis": "exact",
            "status": "allocated",
            "original_payment_ref": None,
            "source_row_refs": refs,
            "decision_id": None,
        })
        bridge_map[key]["positive_allocated_cents"] += r["signed_cents"]
        for rr in refs:
            if rr not in bridge_map[key]["source_row_refs"]:
                bridge_map[key]["source_row_refs"].append(rr)
        allocated_signed_cash_cents += r["signed_cents"]
        if r["payment_ref"]:
            accepted_payments_by_ref[(r["payer_key"], r["payment_ref"])].append(r["claim_id"])
            reversible_remaining[(r["payer_key"], r["payment_ref"], r["claim_id"])] += r["signed_cents"]

    # ── Step 4: Process signed reversals (must link to an accepted original payment) ──
    for r in reversals:
        refs = [r["row_ref"]] if r["row_ref"] else []
        dec = dec_by_line.get(r["source_line_id"])
        if dec:
            _apply_decision(r, dec)
            continue

        accepted_signed_cash_cents += r["signed_cents"]
        if r["payment_ref"]:
            ck = (r["payer_key"], r["payment_ref"])
            check_detail_sums[ck] += r["signed_cents"]
            check_refs_for_header[ck].extend(refs)
            check_payer_labels.setdefault(ck, r["payer"])

        orig_ref = r["original_payment_ref"]
        linked_claims = accepted_payments_by_ref.get((r["payer_key"], orig_ref), []) if orig_ref else []
        if not orig_ref or not linked_claims:
            unallocated_signed_cash_cents += r["signed_cents"]
            exceptions.append({
                "reason_code": "UNLINKED_REVERSAL",
                "severity": "error",
                "claim_id": r["claim_id"] or None,
                "payer": r["payer"],
                "payment_ref": r["payment_ref"] or None,
                "source_line_id": r["source_line_id"],
                "amount_cents": r["signed_cents"],
                "message": f"Reversal line {r['source_line_id']} could not link to an accepted original payment '{orig_ref or '(missing)'}'.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        target_claim = r["claim_id"] if r["claim_id"] in linked_claims else (linked_claims[0] if len(set(linked_claims)) == 1 and not r["claim_id"] else None)
        if not target_claim or (r["payer_key"], target_claim) not in bridge_map:
            unallocated_signed_cash_cents += r["signed_cents"]
            exceptions.append({
                "reason_code": "INCONSISTENT_REVERSAL",
                "severity": "error",
                "claim_id": r["claim_id"] or None,
                "payer": r["payer"],
                "payment_ref": r["payment_ref"] or None,
                "source_line_id": r["source_line_id"],
                "amount_cents": r["signed_cents"],
                "message": f"Reversal line {r['source_line_id']} does not consistently match claim(s) under payment '{orig_ref}'.",
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        rev_key = (r["payer_key"], orig_ref, target_claim)
        available_to_reverse = reversible_remaining.get(rev_key, 0)
        requested_reversal = abs(r["signed_cents"])
        if requested_reversal > available_to_reverse:
            unallocated_signed_cash_cents += r["signed_cents"]
            exceptions.append({
                "reason_code": "EXCESSIVE_REVERSAL",
                "severity": "error",
                "claim_id": target_claim,
                "payer": r["payer"],
                "payment_ref": r["payment_ref"] or None,
                "source_line_id": r["source_line_id"],
                "amount_cents": r["signed_cents"],
                "message": (
                    f"Reversal line {r['source_line_id']} ({requested_reversal}c) exceeds "
                    f"remaining reversible amount ({available_to_reverse}c) on payment "
                    f"'{orig_ref}' for claim '{target_claim}'."
                ),
                "source_row_refs": refs,
                "status": "open",
                "decision_id": None,
            })
            continue

        reversible_remaining[rev_key] = available_to_reverse - requested_reversal
        key = (r["payer_key"], target_claim)
        allocations.append({
            "claim_id": target_claim,
            "payer": r["payer"],
            "payment_ref": r["payment_ref"] or None,
            "source_line_id": r["source_line_id"],
            "amount_cents": r["signed_cents"],
            "event_type": "reversal",
            "match_basis": "exact",
            "status": "allocated",
            "original_payment_ref": orig_ref,
            "source_row_refs": refs,
            "decision_id": None,
        })
        bridge_map[key]["reversal_cents"] += r["signed_cents"]
        for rr in refs:
            if rr not in bridge_map[key]["source_row_refs"]:
                bridge_map[key]["source_row_refs"].append(rr)
        allocated_signed_cash_cents += r["signed_cents"]

    # ── Step 5: Verify check header totals counted once per (payer, payment_ref) ──
    header_variance_exists = False
    for check_key, header_total in sorted(check_headers_seen.items()):
        payer_key, pay_ref = check_key
        payer_label = check_payer_labels.get(check_key, payer_key)
        detail_total = check_detail_sums.get(check_key, 0)
        if detail_total != header_total:
            header_variance_exists = True
            exceptions.append({
                "reason_code": "CHECK_HEADER_VARIANCE",
                "severity": "error",
                "claim_id": None,
                "payer": payer_label,
                "payment_ref": pay_ref,
                "source_line_id": None,
                "amount_cents": detail_total - header_total,
                "message": (
                    f"Check '{pay_ref}' for payer '{payer_label}' detail sum ({detail_total}c) "
                    f"disagrees with header total ({header_total}c); variance={detail_total - header_total}c."
                ),
                "source_row_refs": sorted(set(check_refs_for_header.get(check_key, []))),
                "status": "open",
                "decision_id": None,
            })

    # ── Step 6: Compute per-claim bridge & cash control invariants ──
    claim_bridge: list[dict[str, Any]] = []
    for key in sorted(bridge_map.keys()):
        b = bridge_map[key]
        net_paid = b["positive_allocated_cents"] + b["reversal_cents"]
        remaining = b["expected_cents"] - net_paid
        b["net_paid_cents"] = net_paid
        b["remaining_cents"] = remaining
        b["status"] = _claim_status(b["expected_cents"], net_paid, b["denial_count"])
        claim_bridge.append(b)

    cash_identity_variance = accepted_signed_cash_cents - (
        allocated_signed_cash_cents + unallocated_signed_cash_cents
    )
    has_currency_mismatch = any(e["reason_code"] == "CURRENCY_MISMATCH" for e in exceptions)
    has_header_conflict = any(e["reason_code"] == "CHECK_HEADER_VARIANCE" for e in exceptions)
    balanced = (
        cash_identity_variance == 0
        and not header_variance_exists
        and not has_header_conflict
        and not has_currency_mismatch
    )
    open_exceptions = [e for e in exceptions if e["status"] == "open"]
    fully_resolved = balanced and len(open_exceptions) == 0

    total_expected_cents = sum(b["expected_cents"] for b in claim_bridge)
    total_remaining_cents = sum(b["remaining_cents"] for b in claim_bridge)
    total_positive_paid_cents = sum(b["positive_allocated_cents"] for b in claim_bridge)
    total_reversals_cents = sum(b["reversal_cents"] for b in claim_bridge)

    cash_controls = {
        "currency": run_currency,
        "accepted_signed_cash_cents": accepted_signed_cash_cents,
        "allocated_signed_cash_cents": allocated_signed_cash_cents,
        "unallocated_signed_cash_cents": unallocated_signed_cash_cents,
        "cash_identity_variance_cents": cash_identity_variance,
        "excluded_duplicate_cash_cents": excluded_duplicate_cash_cents,
        "disputed_input_cash_cents": disputed_input_cash_cents,
        "check_header_total_cents": sum(check_headers_seen.values()),
        "check_header_variance_exists": header_variance_exists or has_header_conflict,
        "total_expected_cents": total_expected_cents,
        "total_positive_allocated_cents": total_positive_paid_cents,
        "total_reversal_cents": total_reversals_cents,
        "total_remaining_cents": total_remaining_cents,
    }

    summary = {
        "claims_count": len(claim_bridge),
        "allocations_count": len(allocations),
        "exceptions_count": len(exceptions),
        "open_exceptions_count": len(open_exceptions),
        "exact_match_count": sum(1 for a in allocations if a["match_basis"] == "exact"),
        "manually_confirmed_count": sum(1 for a in allocations if a["match_basis"] == "manually_confirmed"),
        "denial_events_count": sum(1 for a in allocations if a["event_type"] == "denial"),
    }

    return {
        "rule_version": rule_version,
        "currency": run_currency,
        "balanced": balanced,
        "fully_resolved": fully_resolved,
        "summary": summary,
        "cash_controls": cash_controls,
        "claim_bridge": claim_bridge,
        "allocations": allocations,
        "exceptions": exceptions,
    }

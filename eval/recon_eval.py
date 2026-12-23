"""Reproducible evaluation harness for reconciliation engine + grounded Q&A.

Runs the EXACT same functions the UI/API invoke (`reconcile` and
`answer_run_question_from_data`). Declares release thresholds BEFORE scoring
the held-out synthetic set. Never fabricates metrics or labels an offline
run as a live LLM run.

Usage:
    python -m eval.recon_eval
"""

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.services.reconciliation_engine import reconcile  # noqa: E402
from app.services.run_qa_service import answer_run_question_from_data  # noqa: E402

# Release thresholds declared BEFORE scoring held-out set
RELEASE_THRESHOLDS = {
    "financial_invariants_pass_rate": 1.0,
    "qa_dollar_accuracy": 1.0,
    "qa_source_ref_rate": 1.0,
    "qa_abstention_accuracy": 1.0,
    "post_correction_update_pass": 1.0,
}


def _evaluate_fixture(path: Path) -> dict[str, Any]:
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    run_result = reconcile(
        claims=spec["claims"],
        remittances=spec["remittances"],
        currency=spec["currency"],
        rule_version=spec["rule_version"],
    )
    run_obj = {
        "id": f"eval-{spec['fixture_version']}",
        "claims_version_id": f"{spec['fixture_version']}-claims",
        "remittances_version_id": f"{spec['fixture_version']}-remits",
        **run_result,
    }

    failures: list[dict[str, Any]] = []

    # 1. Financial invariants & expected controls
    exp_ctrl = spec["expected_controls"]
    invariant_checks = {
        "cash_identity": run_result["cash_controls"]["cash_identity_variance_cents"] == 0,
        "accepted_signed_cash": run_result["cash_controls"]["accepted_signed_cash_cents"] == exp_ctrl["accepted_signed_cash_cents"],
        "allocated_signed_cash": run_result["cash_controls"]["allocated_signed_cash_cents"] == exp_ctrl["allocated_signed_cash_cents"],
        "unallocated_signed_cash": run_result["cash_controls"]["unallocated_signed_cash_cents"] == exp_ctrl["unallocated_signed_cash_cents"],
        "balanced_flag": run_result["balanced"] == exp_ctrl["balanced"],
        "fully_resolved_flag": run_result["fully_resolved"] == exp_ctrl["fully_resolved"],
    }
    if "excluded_duplicate_cash_cents" in exp_ctrl:
        invariant_checks["excluded_duplicate_cash"] = (
            run_result["cash_controls"]["excluded_duplicate_cash_cents"] == exp_ctrl["excluded_duplicate_cash_cents"]
        )
    for k, ok in invariant_checks.items():
        if not ok:
            failures.append({"check": f"invariant:{k}", "actual": run_result["cash_controls"]})

    # 2. Grounded Q&A checks
    q_items = spec.get("questions", [])
    dollar_ok = 0
    dollar_total = 0
    ref_ok = 0
    ref_total = 0
    abstain_ok = 0

    for item in q_items:
        ans = answer_run_question_from_data(run_obj, item["question"])
        if ans["abstained"] == item["expect_abstain"]:
            abstain_ok += 1
        else:
            failures.append({"check": f"{item['id']}:abstention", "expected": item["expect_abstain"], "actual": ans["abstained"]})

        if not item["expect_abstain"]:
            dollar_total += 1
            if ans["dollar_cents"] == item["expected_dollar_cents"]:
                dollar_ok += 1
            else:
                failures.append({"check": f"{item['id']}:dollar", "expected": item["expected_dollar_cents"], "actual": ans["dollar_cents"]})

            ref_total += 1
            if all(r in ans["source_row_refs"] for r in item["expected_refs_contain"]):
                ref_ok += 1
            else:
                failures.append({"check": f"{item['id']}:refs", "expected": item["expected_refs_contain"], "actual": ans["source_row_refs"]})

    # 3. Post-correction question check (answer MUST change after review decision!)
    post_corr_pass = None
    if "post_correction_decision" in spec:
        corrected = reconcile(
            claims=spec["claims"],
            remittances=spec["remittances"],
            decisions=[spec["post_correction_decision"]],
            currency=spec["currency"],
            rule_version=spec["rule_version"],
        )
        corr_obj = {
            "id": f"eval-{spec['fixture_version']}-corrected",
            "claims_version_id": f"{spec['fixture_version']}-claims",
            "remittances_version_id": f"{spec['fixture_version']}-remits",
            **corrected,
        }
        pcq = spec["post_correction_question"]
        ans_corr = answer_run_question_from_data(corr_obj, pcq["question"])
        post_corr_pass = (
            ans_corr["dollar_cents"] == pcq["expected_dollar_cents"]
            and all(r in ans_corr["source_row_refs"] for r in pcq["expected_refs_contain"])
        )
        if not post_corr_pass:
            failures.append({"check": "post_correction", "expected": pcq, "actual": ans_corr})

    return {
        "fixture_version": spec["fixture_version"],
        "rule_version": spec["rule_version"],
        "mode": "deterministic_offline",
        "sample_counts": {
            "claims": len(spec["claims"]),
            "remittances": len(spec["remittances"]),
            "questions": len(q_items),
        },
        "metrics": {
            "financial_invariants_pass_rate": round(sum(invariant_checks.values()) / len(invariant_checks), 4),
            "qa_dollar_accuracy": round(dollar_ok / dollar_total, 4) if dollar_total else 1.0,
            "qa_source_ref_rate": round(ref_ok / ref_total, 4) if ref_total else 1.0,
            "qa_abstention_accuracy": round(abstain_ok / len(q_items), 4) if q_items else 1.0,
            "post_correction_update_pass": None if post_corr_pass is None else (1.0 if post_corr_pass else 0.0),
        },
        "failures": failures,
    }


def run_evaluation() -> dict[str, Any]:
    dev_path = REPO_ROOT / "eval" / "datasets" / "recon_dev.yaml"
    heldout_path = REPO_ROOT / "eval" / "datasets" / "recon_heldout.yaml"

    dev_res = _evaluate_fixture(dev_path)
    heldout_res = _evaluate_fixture(heldout_path)

    thresholds_passed = all(
        heldout_res["metrics"][k] is not None and heldout_res["metrics"][k] >= v
        for k, v in RELEASE_THRESHOLDS.items()
    )

    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "mode": "deterministic_offline (no live LLM calls)",
        "release_thresholds": RELEASE_THRESHOLDS,
        "heldout_thresholds_passed": thresholds_passed,
        "dev": dev_res,
        "heldout": heldout_res,
    }

    out_dir = REPO_ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "recon_eval_latest.json"
    out_file.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main() -> int:
    report = run_evaluation()
    print(json.dumps(report, indent=2))
    return 0 if report["heldout_thresholds_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

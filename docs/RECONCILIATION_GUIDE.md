# Claims-to-Remittance Reconciliation Guide

> **Synthetic data only.** Do not upload real patient records. This application makes **no** regulatory compliance claims. All customer source databases remain read-only; corrections always create immutable local dataset versions or audited reconciliation decisions.

## 1. How a Source Row Becomes a Reported Balance (Core Algorithm)

Concrete walkthrough using the mandatory fixture:

- **Input Claim:** `claim_id="00123"`, `payer="Acme Health"`, `expected_amount="100.00"` (`10000` cents), `row_ref="c:v1:r2"`.
- **Input Remittances:**
  - `L1`: `claim_id="00123"`, `payment_ref="CHK-1"`, `signed_amount="30.00"` (`+3000` cents)
  - `L2`: `claim_id="00123"`, `payment_ref="CHK-2"`, `signed_amount="50.00"` (`+5000` cents)
  - `L3`: `claim_id="00123"`, `payment_ref="CHK-3"`, `signed_amount="-10.00"` (`-1000` cents), `event_type="reversal"`, `original_payment_ref="CHK-1"`
  - `L4`: `claim_id=""`, `payment_ref="CHK-4"`, `signed_amount="15.00"` (`+1500` cents)
- **Step-by-step inside [reconciliation_engine.py](../app/services/reconciliation_engine.py):**
  1. **Canonical sort:** Claims sorted by `(payer, claim_id, row_ref)` and remittances by `(source_line_id, payer, payment_ref, row_ref)` so input order never changes results.
  2. **Money as integer minor units:** `parse_amount_to_cents()` uses `Decimal` — never `float`.
  3. **Deduplication:** Repeated `source_line_id` lines are held as `DUPLICATE_SOURCE_LINE` and added to `excluded_duplicate_cash_cents`, never accepted cash.
  4. **Exact matching:** Unambiguous `(payer, claim_id)` matches receive `match_basis="exact"`. `L1` (`+3000`) and `L2` (`+5000`) allocate to `00123`. `L4` has no claim ID → `UNMATCHED_PAYMENT` (`unallocated_signed_cash_cents += 1500`).
  5. **Linked reversals:** `L3` (`-1000`) links to accepted payment `CHK-1` on `Acme Health` and reduces net paid on `00123`. Unlinked or inconsistent reversals stay open as exceptions.
  6. **Check header control:** Each unique `payment_ref` header total is counted **once**. Any detail-vs-header variance adds `CHECK_HEADER_VARIANCE` and sets `balanced = False`.
  7. **Per-claim bridge & cash controls:**
     - `net_paid = 3000 + 5000 - 1000 = 7000` (**\$70.00**)
     - `remaining = 10000 - 7000 = 3000` (**\$30.00**; overpayments stay negative!)
     - `accepted_signed_cash = 7000 + 1500 = 8500` (**\$85.00**)
     - `balanced = True` (cash identity holds, zero header/currency variance); `fully_resolved = False` (`L4` exception is still open).

## 2. KPI Definitions

| KPI | Formula | Denominator | Notes |
| --- | --- | --- | --- |
| `expected_payer_amount` | `SUM(expected_cents) / 100` | Valid non-duplicate claims in run currency | Separate from billed charges. |
| `net_paid_amount` | `SUM(positive_allocated_cents + reversal_cents) / 100` | Accepted allocated lines | Reversals reduce net paid; `$0` denials add `0`; duplicates excluded. |
| `remaining_balance` | `expected_payer_amount - net_paid_amount` | Claim-level expected payer balance | Overpayments stay negative. |
| `accepted_signed_cash` | `allocated_signed_cash + unallocated_signed_cash` | Unique accepted `source_line_id` lines | Excludes duplicate & rejected/disputed rows. |
| `collection_rate_pct` | `(net_paid_amount / expected_payer_amount) * 100` | `expected_payer_amount` (`null` if `0`) | Net of linked reversals; excludes unallocated cash. |

## 3. Run Locally, Test, and Evaluate

```bash
# Generate synthetic demo fixtures in sample_data/ (claims, remittances, messy CSV, row-3 Excel workbook)
python scripts/generate_recon_fixtures.py

# Backend (from repo root)
uvicorn app.main:app --reload --port 8000

# Frontend (separate terminal)
npm --prefix ai-db-frontend run dev

# Full offline CI test suite (uses temporary SQLite DBs — never touches assistant_metadata.db)
python -m unittest tests.test_isolation_ci tests.test_datasets_preview tests.test_datasets_import tests.test_profile_and_clean tests.test_reconciliation_engine tests.test_pg_migration tests.test_run_qa_and_eval -v

# Reproducible evaluation harness (writes eval/results/recon_eval_latest.json)
python -m eval.recon_eval
```

Frontend production build check:
```bash
npm --prefix ai-db-frontend run build
```

## 4. Actual Evaluation Results (`eval/results/recon_eval_latest.json`)

- **Run timestamp (UTC):** `2026-12-19T04:03:00.975209+00:00`
- **Mode:** `deterministic_offline (no live LLM calls)` — **NOT** a live LLM run.
- **Release thresholds (declared before scoring held-out):** `1.0` across all 5 metrics.
- **Held-out thresholds passed:** `true`

| Set | Fixture | Claims / Remits / Questions | Invariants | Q&A Dollar Acc. | Source Ref Rate | Abstention Acc. | Post-Correction Update |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Dev | `recon-dev-v1` | `1 / 4 / 3` | `1.0` | `1.0` | `1.0` | `1.0` | `n/a` |
| Held-out | `recon-heldout-v1` | `2 / 4 / 4` | `1.0` | `1.0` | `1.0` | `1.0` | `1.0` |

## 5. Decisions Log

| ID | Decision | Rationale |
| --- | --- | --- |
| D1 | Use stdlib `unittest` for all CI tests | Zero extra test runner dependency; matches existing `tests/`. |
| D2 | Use stdlib `zipfile` + `defusedxml` (`xlsx_io.py`) for `.xlsx` read/write | Works offline without `openpyxl`, blocks XXE/zip bombs, inspects raw OOXML cell types/formulas directly, and writes formula-safe text + genuine numeric cells. |
| D3 | Integer minor units (`cents`) via `Decimal` (`money.py`) | Eliminates floating-point rounding drift in accounting controls. |
| D4 | Pure `reconcile()` function independent of DB/UI/LLM | Keeps accounting deterministic, order-invariant, and easy to rebuild independently. |
| D5 | Immutable dataset versions + new rerun per review decision | Preserves audit trail, undo by reselecting prior version, and exact provenance on reports. |
| D6 | Offline deterministic run Q&A (`mode="deterministic_offline"`) | Ensures import/clean/reconcile/ask/export all work with model provider offline and never fabricate missing facts. |
| D7 | AWS single-service Terraform prepared locally, NOT applied | Prevents unauthorized cloud spend; requires explicit user approval before `terraform apply`. |

## 6. Five-Minute Demo Script (Video Recording: Outstanding)

Video recording is **not available** in this environment; use this script when recording:

1. **(0:00–0:45) Sign in & isolation:** Register/log in as User A, open the **Reconcile** tab. Explain that all data is synthetic and user-owned.
2. **(0:45–1:45) Import `.xlsx`/`.csv`:** Pick a synthetic workbook with a non-first header row and text ID `00123`. Click **Preview (No Save)** to show warnings for any formatted numeric IDs or formulas. Map columns and click **Save Immutable v1**.
3. **(1:45–2:30) Profile & Clean:** Switch to **2. Profile & Clean**, click **Profile**, run **Preview Cleaning** to show before/after diffs & failures, then **Apply → New Version** (confirm v1 remains untouched).
4. **(2:30–3:45) Deterministic Reconciliation & Export:** Switch to **3. Reconcile**, run the mandatory `$100` fixture (`$30`, `$50`, `-$10` linked reversal, `$15` unreferenced receipt). Show `$70` net paid, `$30` remaining, `$15` unallocated, `$85` accepted signed cash, `Balanced` vs `Open`. Download `.xlsx` and verify the 4 sheets (`Summary`, `Allocations`, `Exceptions`, `Controls`).
5. **(3:45–4:45) Grounded Q&A & Report:** Switch to **4. Ask Run & Reports**, ask *"What is the remaining balance for claim 00123?"* (verify source refs), ask about missing claim `99999` (verify abstention), then save a run-linked report.
6. **(4:45–5:00) Tests & Evals:** Run `python -m eval.recon_eval` in terminal to show dev vs held-out results.

## 7. Known Limitations & Deferred Work

- **AWS deployment status:** Prepared locally in `infra/` and [AWS_DEPLOYMENT.md](AWS_DEPLOYMENT.md); **not applied** (`terraform` CLI not installed locally).
- **PostgreSQL metadata cutover:** DDL & migration helpers exist in [init_reconciliation_pg.sql](../scripts/init_reconciliation_pg.sql) and [pg_adapter.py](../app/db/pg_adapter.py), while the running `app/db/metadata_db.py` still uses SQLite.
- **Metadata tables lacking `user_id` column:** Legacy `query_cache`, `sql_memory`, and `schema_dashboards` tables (used by legacy NL-to-SQL routes; `ask.py` hashes `user_id` into `question_hash`).
- **Live LLM phrasing over run results:** Currently `run_qa_service.py` runs `deterministic_offline` only (guarantees zero hallucination and offline availability).
- **Deferred (out of scope for thin slice):** Generic ML/forecasting, multi-tenant enterprise admin, arbitrary connectors, automatic incremental ingestion, scheduled reruns, production write-back to source DBs, live demo video recording.

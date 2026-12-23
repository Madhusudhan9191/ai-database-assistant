"""Dataset profiling, explicit non-destructive cleaning, and manual recipe reruns."""

import json
import uuid
from collections import Counter
from datetime import datetime
from typing import Any, Optional

from app.db.metadata_db import get_metadata_connection
from app.services.dataset_service import _make_row_ref, get_all_version_rows
from app.services.money import format_cents, parse_amount_to_cents

_DATE_FORMATS = {
    "YYYY-MM-DD": "%Y-%m-%d",
    "MM/DD/YYYY": "%m/%d/%Y",
    "DD/MM/YYYY": "%d/%m/%Y",
}

_AMOUNT_FIELDS = {"expected_amount", "billed_amount", "signed_amount", "check_header_total"}
_DATE_FIELDS = {"service_date", "payment_date"}


def _try_parse_date(raw: str, fmt_label: str) -> Optional[str]:
    val = (raw or "").strip()
    if not val:
        return None
    strptime_fmt = _DATE_FORMATS.get(fmt_label)
    if not strptime_fmt:
        raise ValueError(f"Unsupported date format '{fmt_label}'. Choose from: {', '.join(_DATE_FORMATS)}.")
    try:
        return datetime.strptime(val, strptime_fmt).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _is_any_valid_date(raw: str) -> bool:
    val = (raw or "").strip()
    if not val:
        return True
    for fmt in _DATE_FORMATS.values():
        try:
            datetime.strptime(val, fmt)
            return True
        except ValueError:
            continue
    return False


def profile_version(owner_id: int, version_id: str) -> Optional[dict[str, Any]]:
    loaded = get_all_version_rows(owner_id, version_id)
    if not loaded:
        return None
    meta, rows = loaded
    columns = meta["columns"]
    missing_values = {col: 0 for col in columns}
    invalid_dates = 0
    invalid_amounts = 0
    ambiguous_dates = 0
    id_field = "claim_id" if meta["role"] == "claims" else "source_line_id"
    id_counter: Counter[str] = Counter()

    for item in rows:
        data = item["data"]
        if id_field in data:
            key = str(data.get(id_field, "")).strip()
            if key:
                id_counter[key] += 1
        for col in columns:
            val = str(data.get(col, "") or "")
            if not val.strip():
                missing_values[col] += 1
                continue
            if col in _AMOUNT_FIELDS and parse_amount_to_cents(val) is None:
                invalid_amounts += 1
            if col in _DATE_FIELDS:
                if not _is_any_valid_date(val):
                    invalid_dates += 1
                elif "/" in val:
                    parts = val.strip().split("/")
                    if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
                        a, b = int(parts[0]), int(parts[1])
                        if 1 <= a <= 12 and 1 <= b <= 12 and a != b:
                            ambiguous_dates += 1

    duplicate_candidates = sum(c - 1 for c in id_counter.values() if c > 1)
    return {
        "version_id": version_id,
        "dataset_id": meta["dataset_id"],
        "role": meta["role"],
        "row_count": len(rows),
        "columns": columns,
        "missing_values": missing_values,
        "duplicate_candidates": duplicate_candidates,
        "invalid_dates": invalid_dates,
        "ambiguous_dates": ambiguous_dates,
        "invalid_amounts": invalid_amounts,
    }


def apply_cleaning_operations(
    owner_id: int,
    version_id: str,
    operations: list[dict[str, Any]],
    apply_changes: bool = False,
    recipe_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    loaded = get_all_version_rows(owner_id, version_id)
    if not loaded:
        return None
    meta, rows = loaded
    if not isinstance(operations, list) or not operations:
        raise ValueError("Provide at least one cleaning operation.")

    out_columns = list(meta["columns"])
    cleaned_rows: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    sample_diffs: list[dict[str, Any]] = []
    changed_rows = 0
    chosen_date_fmt = meta.get("date_format") or "YYYY-MM-DD"

    for op_spec in operations:
        op_name = op_spec.get("op")
        if op_name == "map_columns":
            rename_map = op_spec.get("mapping") or {}
            out_columns = [rename_map.get(c, c) for c in out_columns]
        elif op_name == "parse_dates":
            fmt = op_spec.get("format", "YYYY-MM-DD")
            if fmt not in _DATE_FORMATS:
                raise ValueError(f"Unsupported date format '{fmt}'.")
            chosen_date_fmt = fmt
        elif op_name in ("trim_text", "normalize_amounts", "standardize_category"):
            continue
        else:
            raise ValueError(f"Unsupported cleaning operation: '{op_name}'.")

    for item in rows:
        original = dict(item["data"])
        current = dict(original)
        row_ref = item["row_ref"]

        for op_spec in operations:
            op_name = op_spec["op"]
            if op_name == "trim_text":
                targets = op_spec.get("fields") or list(current.keys())
                for f in targets:
                    if f in current and isinstance(current[f], str):
                        current[f] = current[f].strip()

            elif op_name == "map_columns":
                rename_map = op_spec.get("mapping") or {}
                current = {rename_map.get(k, k): v for k, v in current.items()}

            elif op_name == "normalize_amounts":
                targets = op_spec.get("fields") or []
                for f in targets:
                    if f not in current:
                        failures.append({"row_ref": row_ref, "field": f, "reason": "Missing column"})
                        continue
                    raw = str(current[f] or "")
                    if not raw.strip():
                        continue
                    cents = parse_amount_to_cents(raw)
                    if cents is None:
                        failures.append({"row_ref": row_ref, "field": f, "reason": f"Invalid amount '{raw}'"})
                    else:
                        current[f] = format_cents(cents)

            elif op_name == "parse_dates":
                targets = op_spec.get("fields") or []
                fmt = op_spec.get("format", "YYYY-MM-DD")
                for f in targets:
                    if f not in current:
                        failures.append({"row_ref": row_ref, "field": f, "reason": "Missing column"})
                        continue
                    raw = str(current[f] or "")
                    if not raw.strip():
                        continue
                    parsed_iso = _try_parse_date(raw, fmt)
                    if parsed_iso is None:
                        failures.append({
                            "row_ref": row_ref,
                            "field": f,
                            "reason": f"Invalid date '{raw}' for format {fmt}",
                        })
                    else:
                        current[f] = parsed_iso

            elif op_name == "standardize_category":
                field = op_spec.get("field")
                lookup = {str(k).strip().lower(): str(v) for k, v in (op_spec.get("mapping") or {}).items()}
                if not field or field not in current:
                    failures.append({"row_ref": row_ref, "field": str(field), "reason": "Missing column"})
                    continue
                key = str(current[field] or "").strip().lower()
                if key in lookup:
                    current[field] = lookup[key]

        row_changed = current != original
        if row_changed:
            changed_rows += 1
            if len(sample_diffs) < 20:
                sample_diffs.append({
                    "row_ref": row_ref,
                    "source_row_number": item["source_row_number"],
                    "before": original,
                    "after": current,
                })

        cleaned_rows.append({
            "source_row_number": item["source_row_number"],
            "data": current,
        })

    new_version_info = None
    if apply_changes:
        new_version_id = str(uuid.uuid4())
        conn = get_metadata_connection()
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT MAX(version_number) AS max_v FROM dataset_versions WHERE dataset_id = ? AND owner_id = ?",
                (meta["dataset_id"], owner_id),
            )
            next_num = int((cur.fetchone()["max_v"] or 0)) + 1
            cur.execute(
                """
                INSERT INTO dataset_versions (
                    id, dataset_id, owner_id, version_number, parent_version_id,
                    operation, object_key, sha256, sheet_name, header_row,
                    column_mapping_json, columns_json, row_count, warnings_json,
                    recipe_id, currency, date_format
                ) VALUES (?, ?, ?, ?, ?, 'clean', NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_version_id,
                    meta["dataset_id"],
                    owner_id,
                    next_num,
                    version_id,
                    meta["sheet_name"],
                    meta["header_row"],
                    json.dumps(meta["column_mapping"]),
                    json.dumps(out_columns),
                    len(cleaned_rows),
                    json.dumps(failures[:200]),
                    recipe_id,
                    meta["currency"],
                    chosen_date_fmt,
                ),
            )
            cur.executemany(
                """
                INSERT INTO dataset_rows (version_id, owner_id, source_row_number, row_ref, data_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (
                        new_version_id,
                        owner_id,
                        r["source_row_number"],
                        _make_row_ref(meta["dataset_id"], next_num, r["source_row_number"]),
                        json.dumps(r["data"]),
                    )
                    for r in cleaned_rows
                ],
            )
            conn.commit()
            new_version_info = {
                "id": new_version_id,
                "dataset_id": meta["dataset_id"],
                "version_number": next_num,
                "parent_version_id": version_id,
                "operation": "clean",
                "columns": out_columns,
                "row_count": len(cleaned_rows),
                "recipe_id": recipe_id,
                "date_format": chosen_date_fmt,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            cur.close()
            conn.close()

    return {
        "input_version_id": version_id,
        "changed_rows": changed_rows,
        "failed_rows": len(failures),
        "failures": failures[:100],
        "sample_diffs": sample_diffs,
        "new_version": new_version_info,
    }


def save_recipe(owner_id: int, name: str, role: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
    if not name.strip():
        raise ValueError("Recipe name is required.")
    if role not in ("claims", "remittances"):
        raise ValueError("Recipe role must be 'claims' or 'remittances'.")
    if not operations:
        raise ValueError("Recipe requires at least one operation.")
    recipe_id = str(uuid.uuid4())
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO cleaning_recipes (id, owner_id, name, role, operations_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            (recipe_id, owner_id, name.strip(), role, json.dumps(operations)),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()
    return {"id": recipe_id, "name": name.strip(), "role": role, "operations": operations}


def list_recipes(owner_id: int) -> list[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name, role, operations_json, created_at FROM cleaning_recipes WHERE owner_id = ? ORDER BY created_at DESC",
            (owner_id,),
        )
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "role": r["role"],
                "operations": json.loads(r["operations_json"]),
                "created_at": r["created_at"],
            }
            for r in cur.fetchall()
        ]
    finally:
        cur.close()
        conn.close()


def rerun_recipe(owner_id: int, recipe_id: str, input_version_id: str) -> Optional[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT id, name, role, operations_json FROM cleaning_recipes WHERE id = ? AND owner_id = ?",
            (recipe_id, owner_id),
        )
        recipe = cur.fetchone()
    finally:
        cur.close()
        conn.close()
    if not recipe:
        return None

    run_id = str(uuid.uuid4())
    ops = json.loads(recipe["operations_json"])
    output_version_id = None
    status = "failed"
    summary: dict[str, Any] = {}

    try:
        result = apply_cleaning_operations(
            owner_id=owner_id,
            version_id=input_version_id,
            operations=ops,
            apply_changes=True,
            recipe_id=recipe_id,
        )
        if result is None:
            return None
        status = "success"
        output_version_id = result["new_version"]["id"] if result["new_version"] else None
        summary = {
            "changed_rows": result["changed_rows"],
            "failed_rows": result["failed_rows"],
        }
    except Exception as exc:
        summary = {"error": str(exc)}

    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO recipe_runs (id, recipe_id, owner_id, input_version_id, output_version_id, status, summary_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (run_id, recipe_id, owner_id, input_version_id, output_version_id, status, json.dumps(summary)),
        )
        conn.commit()
    finally:
        cur.close()
        conn.close()

    return {
        "run_id": run_id,
        "recipe_id": recipe_id,
        "input_version_id": input_version_id,
        "output_version_id": output_version_id,
        "status": status,
        "summary": summary,
    }

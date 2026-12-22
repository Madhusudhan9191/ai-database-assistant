"""Persistence service for owned datasets, immutable versions, and row provenance."""

import hashlib
import json
import uuid
from typing import Any, Optional

from app.db.metadata_db import get_metadata_connection
from app.services.dataset_parser import (
    apply_column_mapping,
    parse_dataset_file,
    sanitize_filename,
)
from app.services.storage_service import get_storage


def _make_row_ref(dataset_id: str, version_number: int, source_row_number: int) -> str:
    return f"{dataset_id[:8]}:v{version_number}:r{source_row_number}"


def import_dataset(
    owner_id: int,
    name: str,
    role: str,
    filename: str,
    content: bytes,
    sheet_name: Optional[str] = None,
    header_row: int = 1,
    column_mapping: Optional[dict[str, str]] = None,
    currency: str = "USD",
) -> dict[str, Any]:
    """Validate, store original private bytes, and persist immutable version 1 atomically."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Dataset name is required.")
    clean_filename = sanitize_filename(filename)

    parsed = parse_dataset_file(
        clean_filename,
        content,
        sheet_name=sheet_name,
        header_row=header_row,
    )
    out_columns, mapped_rows, used_mapping = apply_column_mapping(
        role=role,
        columns=parsed["columns"],
        rows=parsed["rows"],
        column_mapping=column_mapping,
    )

    dataset_id = str(uuid.uuid4())
    version_id = str(uuid.uuid4())
    sha256 = hashlib.sha256(content).hexdigest()
    ext = ".xlsx" if clean_filename.lower().endswith(".xlsx") else ".csv"
    object_key = f"users/{owner_id}/datasets/{dataset_id}/v1/original{ext}"
    content_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if ext == ".xlsx"
        else "text/csv; charset=utf-8"
    )

    storage = get_storage()
    storage.put_bytes(object_key, content, content_type=content_type)

    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO datasets (id, owner_id, name, role, original_filename)
            VALUES (?, ?, ?, ?, ?)
            """,
            (dataset_id, owner_id, clean_name, role, clean_filename),
        )
        cur.execute(
            """
            INSERT INTO dataset_versions (
                id, dataset_id, owner_id, version_number, parent_version_id,
                operation, object_key, sha256, sheet_name, header_row,
                column_mapping_json, columns_json, row_count, warnings_json, currency
            ) VALUES (?, ?, ?, 1, NULL, 'import', ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                dataset_id,
                owner_id,
                object_key,
                sha256,
                parsed["selected_sheet"],
                parsed["header_row"],
                json.dumps(used_mapping),
                json.dumps(out_columns),
                len(mapped_rows),
                json.dumps(parsed["warnings"]),
                currency.upper().strip() or "USD",
            ),
        )
        row_tuples = [
            (
                version_id,
                owner_id,
                src_row_num,
                _make_row_ref(dataset_id, 1, src_row_num),
                json.dumps(row_dict),
            )
            for src_row_num, row_dict in zip(parsed["source_row_numbers"], mapped_rows)
        ]
        cur.executemany(
            """
            INSERT INTO dataset_rows (version_id, owner_id, source_row_number, row_ref, data_json)
            VALUES (?, ?, ?, ?, ?)
            """,
            row_tuples,
        )
        conn.commit()
    except Exception:
        conn.rollback()
        try:
            storage.delete(object_key)
        except Exception:
            pass
        raise
    finally:
        cur.close()
        conn.close()

    return {
        "dataset": {
            "id": dataset_id,
            "name": clean_name,
            "role": role,
            "original_filename": clean_filename,
        },
        "version": {
            "id": version_id,
            "dataset_id": dataset_id,
            "version_number": 1,
            "parent_version_id": None,
            "operation": "import",
            "sha256": sha256,
            "sheet_name": parsed["selected_sheet"],
            "header_row": parsed["header_row"],
            "column_mapping": used_mapping,
            "columns": out_columns,
            "row_count": len(mapped_rows),
            "warnings": parsed["warnings"],
            "currency": currency.upper().strip() or "USD",
        },
    }


def list_datasets(owner_id: int) -> list[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT d.id, d.name, d.role, d.original_filename, d.created_at,
                   COUNT(v.id) AS version_count,
                   MAX(v.version_number) AS latest_version_number
            FROM datasets d
            LEFT JOIN dataset_versions v ON v.dataset_id = d.id AND v.owner_id = d.owner_id
            WHERE d.owner_id = ?
            GROUP BY d.id
            ORDER BY d.created_at DESC
            """,
            (owner_id,),
        )
        items = []
        for row in cur.fetchall():
            items.append({
                "id": row["id"],
                "name": row["name"],
                "role": row["role"],
                "original_filename": row["original_filename"],
                "created_at": row["created_at"],
                "version_count": row["version_count"],
                "latest_version_number": row["latest_version_number"],
            })
        return items
    finally:
        cur.close()
        conn.close()


def get_dataset_detail(owner_id: int, dataset_id: str) -> Optional[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, name, role, original_filename, created_at
            FROM datasets WHERE id = ? AND owner_id = ?
            """,
            (dataset_id, owner_id),
        )
        ds = cur.fetchone()
        if not ds:
            return None
        cur.execute(
            """
            SELECT id, version_number, parent_version_id, operation, sha256,
                   sheet_name, header_row, column_mapping_json, columns_json,
                   row_count, warnings_json, recipe_id, currency, date_format, created_at
            FROM dataset_versions
            WHERE dataset_id = ? AND owner_id = ?
            ORDER BY version_number ASC
            """,
            (dataset_id, owner_id),
        )
        versions = []
        for v in cur.fetchall():
            versions.append({
                "id": v["id"],
                "version_number": v["version_number"],
                "parent_version_id": v["parent_version_id"],
                "operation": v["operation"],
                "sha256": v["sha256"],
                "sheet_name": v["sheet_name"],
                "header_row": v["header_row"],
                "column_mapping": json.loads(v["column_mapping_json"] or "{}"),
                "columns": json.loads(v["columns_json"] or "[]"),
                "row_count": v["row_count"],
                "warnings": json.loads(v["warnings_json"] or "[]"),
                "recipe_id": v["recipe_id"],
                "currency": v["currency"],
                "date_format": v["date_format"],
                "created_at": v["created_at"],
            })
        return {
            "id": ds["id"],
            "name": ds["name"],
            "role": ds["role"],
            "original_filename": ds["original_filename"],
            "created_at": ds["created_at"],
            "versions": versions,
        }
    finally:
        cur.close()
        conn.close()


def get_version_meta(owner_id: int, version_id: str, dataset_id: Optional[str] = None) -> Optional[dict[str, Any]]:
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        if dataset_id:
            cur.execute(
                """
                SELECT v.*, d.role, d.name AS dataset_name, d.original_filename
                FROM dataset_versions v
                JOIN datasets d ON d.id = v.dataset_id
                WHERE v.id = ? AND v.dataset_id = ? AND v.owner_id = ? AND d.owner_id = ?
                """,
                (version_id, dataset_id, owner_id, owner_id),
            )
        else:
            cur.execute(
                """
                SELECT v.*, d.role, d.name AS dataset_name, d.original_filename
                FROM dataset_versions v
                JOIN datasets d ON d.id = v.dataset_id
                WHERE v.id = ? AND v.owner_id = ? AND d.owner_id = ?
                """,
                (version_id, owner_id, owner_id),
            )
        row = cur.fetchone()
        if not row:
            return None
        return {
            "id": row["id"],
            "dataset_id": row["dataset_id"],
            "dataset_name": row["dataset_name"],
            "original_filename": row["original_filename"],
            "role": row["role"],
            "version_number": row["version_number"],
            "parent_version_id": row["parent_version_id"],
            "operation": row["operation"],
            "object_key": row["object_key"],
            "sha256": row["sha256"],
            "sheet_name": row["sheet_name"],
            "header_row": row["header_row"],
            "column_mapping": json.loads(row["column_mapping_json"] or "{}"),
            "columns": json.loads(row["columns_json"] or "[]"),
            "row_count": row["row_count"],
            "warnings": json.loads(row["warnings_json"] or "[]"),
            "recipe_id": row["recipe_id"],
            "currency": row["currency"],
            "date_format": row["date_format"],
            "created_at": row["created_at"],
        }
    finally:
        cur.close()
        conn.close()


def get_version_rows(
    owner_id: int,
    version_id: str,
    dataset_id: Optional[str] = None,
    limit: int = 100,
    offset: int = 0,
) -> Optional[dict[str, Any]]:
    meta = get_version_meta(owner_id, version_id, dataset_id=dataset_id)
    if not meta:
        return None
    safe_limit = max(1, min(int(limit), 50_000))
    safe_offset = max(0, int(offset))

    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT source_row_number, row_ref, data_json
            FROM dataset_rows
            WHERE version_id = ? AND owner_id = ?
            ORDER BY source_row_number ASC
            LIMIT ? OFFSET ?
            """,
            (version_id, owner_id, safe_limit, safe_offset),
        )
        rows = [
            {
                "source_row_number": r["source_row_number"],
                "row_ref": r["row_ref"],
                "data": json.loads(r["data_json"]),
            }
            for r in cur.fetchall()
        ]
        return {
            "version_id": version_id,
            "dataset_id": meta["dataset_id"],
            "columns": meta["columns"],
            "total_rows": meta["row_count"],
            "rows": rows,
        }
    finally:
        cur.close()
        conn.close()


def get_all_version_rows(owner_id: int, version_id: str) -> Optional[tuple[dict[str, Any], list[dict[str, Any]]]]:
    meta = get_version_meta(owner_id, version_id)
    if not meta:
        return None
    conn = get_metadata_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT source_row_number, row_ref, data_json
            FROM dataset_rows
            WHERE version_id = ? AND owner_id = ?
            ORDER BY source_row_number ASC
            """,
            (version_id, owner_id),
        )
        rows = [
            {
                "source_row_number": r["source_row_number"],
                "row_ref": r["row_ref"],
                "data": json.loads(r["data_json"]),
            }
            for r in cur.fetchall()
        ]
        return meta, rows
    finally:
        cur.close()
        conn.close()


def download_version_original(owner_id: int, dataset_id: str, version_id: str) -> Optional[tuple[bytes, str, str]]:
    meta = get_version_meta(owner_id, version_id, dataset_id=dataset_id)
    if not meta or not meta.get("object_key"):
        return None
    data = get_storage().get_bytes(meta["object_key"])
    filename = meta["original_filename"]
    media_type = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if filename.lower().endswith(".xlsx")
        else "text/csv; charset=utf-8"
    )
    return data, filename, media_type

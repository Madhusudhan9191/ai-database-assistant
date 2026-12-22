"""Safe CSV and XLSX dataset parser with strict limits and identifier preservation.

Design rules:
- Preserve identifiers as exact text (never coerce "00123" to 123).
- Treat all spreadsheet cells, formulas, and filenames as untrusted input.
- Never execute Excel formulas or macros.
- Uses stdlib zipfile + defusedxml (via xlsx_io) for XXE & zip-bomb safety.
- Warns when numeric Excel cells use leading-zero display formats or risk precision loss.
"""

import csv
import io
import os
import re
import time
from typing import Any, Optional

from app.services.xlsx_io import read_xlsx_workbook, sanitize_excel_text

MAX_UPLOAD_BYTES = 5 * 1024 * 1024         # 5 MiB upload limit
MAX_DECOMPRESSED_BYTES = 25 * 1024 * 1024  # 25 MiB .xlsx expanded limit
MAX_SHEETS = 20
MAX_ROWS = 50_000
MAX_COLS = 100
PREVIEW_ROWS = 20
PARSE_TIMEOUT_SECONDS = 15.0

REQUIRED_FIELDS = {
    "claims": ["claim_id", "payer", "expected_amount"],
    "remittances": ["source_line_id", "payer", "signed_amount"],
}

OPTIONAL_FIELDS = {
    "claims": ["billed_amount", "service_date", "currency", "status"],
    "remittances": [
        "claim_id",
        "payment_ref",
        "check_header_total",
        "event_type",
        "original_payment_ref",
        "payment_date",
        "reason_code",
        "currency",
    ],
}


def sanitize_filename(filename: str) -> str:
    base = os.path.basename((filename or "upload.csv").replace("\\", "/"))
    safe = re.sub(r"[^a-zA-Z0-9._\- ]+", "_", base).strip()
    return safe[:120] or "upload.csv"


def _check_headers(raw_headers: list[str]) -> list[str]:
    if not raw_headers or not any(h.strip() for h in raw_headers):
        raise ValueError("The selected header row is empty.")
    cleaned = [h.strip() for h in raw_headers]
    if any(not h for h in cleaned):
        raise ValueError("Header names cannot be blank.")
    lowered = [h.lower() for h in cleaned]
    if len(set(lowered)) != len(lowered):
        raise ValueError("Duplicate column headers are not allowed.")
    if len(cleaned) > MAX_COLS:
        raise ValueError(f"Too many columns (max {MAX_COLS}).")
    return cleaned


def _format_cell_record(
    cell: dict[str, Any],
    col_idx: int,
    warnings: list[dict[str, Any]],
    seen_warning_keys: set[tuple],
) -> str:
    val = cell["value"]
    if val is None:
        return ""

    dtype = cell["data_type"]
    fmt = str(cell.get("number_format") or "")
    coord = cell["ref"]

    # Formula cells (either OOXML <f> tag or string starting with '=') are never executed
    if cell.get("is_formula") or dtype == "f" or (isinstance(val, str) and val.startswith("=")):
        key = ("FORMULA_NOT_EVALUATED", col_idx)
        if key not in seen_warning_keys:
            seen_warning_keys.add(key)
            warnings.append({
                "code": "FORMULA_NOT_EVALUATED",
                "cell": coord,
                "message": f"Cell {coord} contains a formula and was stored as text without execution.",
            })
        return sanitize_excel_text(str(val))

    if dtype == "n":
        stripped_fmt = re.sub(r"[^0#]", "", fmt)
        if (
            len(stripped_fmt) >= 2
            and set(stripped_fmt) == {"0"}
            and isinstance(val, (int, float))
            and float(val).is_integer()
        ):
            key = ("NUMERIC_DISPLAY_FORMAT", col_idx)
            if key not in seen_warning_keys:
                seen_warning_keys.add(key)
                warnings.append({
                    "code": "NUMERIC_DISPLAY_FORMAT",
                    "cell": coord,
                    "number_format": fmt,
                    "message": (
                        f"Cell {coord} is stored as a number ({int(val)}) with display format '{fmt}'. "
                        "Original text leading zeros cannot be guaranteed without text formatting; no digits were invented."
                    ),
                })
            return str(int(val))

        if isinstance(val, (int, float)) and abs(val) > 9007199254740991:
            key = ("IDENTIFIER_PRECISION_RISK", col_idx)
            if key not in seen_warning_keys:
                seen_warning_keys.add(key)
                warnings.append({
                    "code": "IDENTIFIER_PRECISION_RISK",
                    "cell": coord,
                    "message": f"Cell {coord} exceeds 53-bit exact Excel numeric precision; verify source digits.",
                })

        if isinstance(val, float) and val.is_integer():
            return str(int(val))
        return str(val)

    return str(val)


def parse_csv_dataset(content: bytes, header_row: int = 1) -> dict[str, Any]:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB upload limit.")
    if header_row < 1:
        raise ValueError("Header row must be at least 1.")

    start = time.monotonic()
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("Use a UTF-8 encoded CSV file.")

    stream = io.StringIO(text, newline="")
    reader = csv.reader(stream, strict=True)

    columns: Optional[list[str]] = None
    rows: list[list[str]] = []
    source_row_numbers: list[int] = []
    physical_row = 0

    try:
        for raw_row in reader:
            if time.monotonic() - start > PARSE_TIMEOUT_SECONDS:
                raise ValueError("CSV parsing exceeded time limit.")
            physical_row += 1
            if physical_row < header_row:
                continue
            if physical_row == header_row:
                columns = _check_headers(raw_row)
                continue
            if not raw_row or not any(cell.strip() for cell in raw_row):
                continue
            if len(raw_row) != len(columns):
                raise ValueError(f"Unexpected column count at row {physical_row}.")
            rows.append(raw_row)
            source_row_numbers.append(physical_row)
            if len(rows) > MAX_ROWS:
                raise ValueError(f"Dataset exceeds {MAX_ROWS:,} row limit.")
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV: {exc}")

    if columns is None:
        raise ValueError(f"Header row {header_row} was not found in the CSV.")

    return {
        "file_type": "csv",
        "sheets": [],
        "selected_sheet": None,
        "header_row": header_row,
        "columns": columns,
        "rows": rows,
        "source_row_numbers": source_row_numbers,
        "total_rows": len(rows),
        "warnings": [],
    }


def parse_xlsx_dataset(
    content: bytes,
    sheet_name: Optional[str] = None,
    header_row: int = 1,
    allow_missing_header: bool = False,
) -> dict[str, Any]:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB upload limit.")
    if header_row < 1:
        raise ValueError("Header row must be at least 1.")

    start = time.monotonic()
    wb = read_xlsx_workbook(
        content,
        sheet_name=sheet_name,
        max_decompressed_bytes=MAX_DECOMPRESSED_BYTES,
        max_sheets=MAX_SHEETS,
    )

    warnings: list[dict[str, Any]] = []
    seen_warning_keys: set[tuple] = set()
    columns: Optional[list[str]] = None
    col_count = 0
    rows: list[list[str]] = []
    source_row_numbers: list[int] = []

    for row_num, cell_row in wb["rows"]:
        if time.monotonic() - start > PARSE_TIMEOUT_SECONDS:
            raise ValueError("Workbook parsing exceeded time limit.")
        if row_num < header_row:
            continue
        if row_num == header_row:
            raw_headers = ["" if c["value"] is None else str(c["value"]) for c in cell_row]
            while raw_headers and not raw_headers[-1].strip():
                raw_headers.pop()
            columns = _check_headers(raw_headers)
            col_count = len(columns)
            continue
        if columns is None:
            continue

        formatted = [
            _format_cell_record(cell_row[i], i, warnings, seen_warning_keys)
            if i < len(cell_row) else ""
            for i in range(col_count)
        ]
        if not any(v.strip() for v in formatted):
            continue
        rows.append(formatted)
        source_row_numbers.append(row_num)
        if len(rows) > MAX_ROWS:
            raise ValueError(f"Dataset exceeds {MAX_ROWS:,} row limit.")

    if columns is None:
        msg = f"Header row {header_row} was not found in worksheet '{wb['selected_sheet']}'."
        if not allow_missing_header:
            raise ValueError(msg)
        return {
            "file_type": "xlsx",
            "sheets": wb["sheets"],
            "selected_sheet": wb["selected_sheet"],
            "header_row": header_row,
            "columns": [],
            "rows": [],
            "source_row_numbers": [],
            "total_rows": 0,
            "warnings": [{"code": "HEADER_ROW_NOT_FOUND", "message": f"{msg} Choose another worksheet or header row."}],
        }

    return {
        "file_type": "xlsx",
        "sheets": wb["sheets"],
        "selected_sheet": wb["selected_sheet"],
        "header_row": header_row,
        "columns": columns,
        "rows": rows,
        "source_row_numbers": source_row_numbers,
        "total_rows": len(rows),
        "warnings": warnings,
    }


def parse_dataset_file(
    filename: str,
    content: bytes,
    sheet_name: Optional[str] = None,
    header_row: int = 1,
    allow_missing_header: bool = False,
) -> dict[str, Any]:
    lower = (filename or "").lower()
    if lower.endswith(".xlsx"):
        return parse_xlsx_dataset(
            content,
            sheet_name=sheet_name,
            header_row=header_row,
            allow_missing_header=allow_missing_header,
        )
    if lower.endswith(".xlsm"):
        raise ValueError("Macro-enabled .xlsm files are not supported. Export as .xlsx or .csv.")
    if lower.endswith(".csv"):
        return parse_csv_dataset(content, header_row=header_row)
    raise ValueError("Only .csv and .xlsx files are supported.")


def apply_column_mapping(
    role: str,
    columns: list[str],
    rows: list[list[str]],
    column_mapping: Optional[dict[str, str]],
) -> tuple[list[str], list[dict[str, str]], dict[str, str]]:
    if role not in REQUIRED_FIELDS:
        raise ValueError("Dataset role must be 'claims' or 'remittances'.")

    col_index = {c: idx for idx, c in enumerate(columns)}
    mapping = column_mapping if column_mapping else {c: c for c in columns}

    missing_required = [f for f in REQUIRED_FIELDS[role] if f not in mapping]
    if missing_required:
        raise ValueError(
            f"Missing required field mappings for {role}: {', '.join(missing_required)}."
        )

    for target_field, source_col in mapping.items():
        if source_col not in col_index:
            raise ValueError(
                f"Mapped source column '{source_col}' for field '{target_field}' does not exist."
            )

    mapped_rows: list[dict[str, str]] = []
    out_columns = list(mapping.keys())
    for raw_row in rows:
        record = {
            target_field: raw_row[col_index[source_col]]
            for target_field, source_col in mapping.items()
        }
        mapped_rows.append(record)

    return out_columns, mapped_rows, mapping

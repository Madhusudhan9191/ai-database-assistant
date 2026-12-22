"""Minimal, safe OOXML (.xlsx) reader and writer using stdlib zipfile + defusedxml.

Why this module exists:
- Works in any Python environment without requiring openpyxl or Excel.
- Uses defusedxml to block XXE and XML entity-expansion attacks.
- Enforces uncompressed zip size and entry-count limits against zip bombs.
- Reads exact cell types (`s`, `inlineStr`, `str`, `n`, `b`) and `<f>` formula tags
  without ever executing formulas or macros.
- Distinguishes true text IDs ("00123") from numeric cells with zero-padded display
  formats (e.g. `123` formatted as `00000`).
- Writes multi-sheet `.xlsx` workbooks with genuine numeric cells for amounts and
  formula-injection neutralization on untrusted string cells.
"""

import io
import re
import zipfile
from typing import Any, Optional
from xml.sax.saxutils import escape

from defusedxml import ElementTree as ET

_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

_BUILTIN_NUM_FMTS = {
    0: "General",
    1: "0",
    2: "0.00",
    49: "@",
}

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _index_to_col_letters(idx: int) -> str:
    n = idx + 1
    out = []
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(ord("A") + rem))
    return "".join(reversed(out))


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    strings: list[str] = []
    for si in root.findall(f"{{{_NS_MAIN}}}si"):
        parts = [t.text or "" for t in si.iter(f"{{{_NS_MAIN}}}t")]
        strings.append("".join(parts))
    return strings


def _load_style_num_fmts(zf: zipfile.ZipFile) -> list[str]:
    """Return list indexed by cell `s` style attribute -> Excel format string."""
    if "xl/styles.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/styles.xml"))
    custom_fmts: dict[int, str] = {}
    num_fmts_el = root.find(f"{{{_NS_MAIN}}}numFmts")
    if num_fmts_el is not None:
        for nf in num_fmts_el.findall(f"{{{_NS_MAIN}}}numFmt"):
            try:
                fid = int(nf.attrib.get("numFmtId", "0"))
                custom_fmts[fid] = nf.attrib.get("formatCode", "General")
            except ValueError:
                continue

    result: list[str] = []
    cell_xfs = root.find(f"{{{_NS_MAIN}}}cellXfs")
    if cell_xfs is not None:
        for xf in cell_xfs.findall(f"{{{_NS_MAIN}}}xf"):
            try:
                fid = int(xf.attrib.get("numFmtId", "0"))
            except ValueError:
                fid = 0
            result.append(custom_fmts.get(fid, _BUILTIN_NUM_FMTS.get(fid, "General")))
    return result


def _load_sheet_targets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    """Return ordered list of (sheet_name, zip_entry_path)."""
    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
    rid_to_target: dict[str, str] = {}
    for rel in rels_root.findall(f"{{{_NS_PKG_REL}}}Relationship"):
        rid = rel.attrib.get("Id", "")
        target = rel.attrib.get("Target", "").lstrip("/")
        if not target.startswith("xl/"):
            target = f"xl/{target}"
        rid_to_target[rid] = target

    sheets: list[tuple[str, str]] = []
    sheets_el = wb_root.find(f"{{{_NS_MAIN}}}sheets")
    if sheets_el is None:
        return sheets
    for sh in sheets_el.findall(f"{{{_NS_MAIN}}}sheet"):
        name = sh.attrib.get("name", "")
        rid = sh.attrib.get(f"{{{_NS_REL}}}id", "")
        if name and rid in rid_to_target:
            sheets.append((name, rid_to_target[rid]))
    return sheets


def read_xlsx_workbook(
    content: bytes,
    sheet_name: Optional[str] = None,
    max_decompressed_bytes: int = 25 * 1024 * 1024,
    max_entries: int = 500,
    max_sheets: int = 20,
) -> dict[str, Any]:
    """Read raw cell records from one worksheet without executing formulas or macros.

    Returns:
      {
        "sheets": [str, ...],
        "selected_sheet": str,
        "rows": [(physical_row_number, [cell_dict, ...]), ...]
      }
    Each cell_dict has: {"ref", "value", "data_type", "number_format", "is_formula"}.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError("Invalid or corrupt .xlsx workbook.") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > max_entries:
            raise ValueError("Workbook contains too many internal archive entries.")
        if sum(i.file_size for i in infos) > max_decompressed_bytes:
            raise ValueError("Workbook expands beyond the allowed decompression limit.")

        if "xl/workbook.xml" not in zf.namelist():
            raise ValueError("Invalid .xlsx workbook: missing xl/workbook.xml.")

        sheet_targets = _load_sheet_targets(zf)
        if not sheet_targets:
            raise ValueError("Workbook has no worksheets.")
        if len(sheet_targets) > max_sheets:
            raise ValueError(f"Workbook exceeds {max_sheets} worksheet limit.")

        sheet_names = [name for name, _ in sheet_targets]
        selected = sheet_name or sheet_names[0]
        target_map = dict(sheet_targets)
        if selected not in target_map:
            raise ValueError(f"Worksheet '{selected}' was not found in workbook.")

        shared_strings = _load_shared_strings(zf)
        style_fmts = _load_style_num_fmts(zf)
        sheet_xml_path = target_map[selected]
        if sheet_xml_path not in zf.namelist():
            raise ValueError(f"Worksheet XML missing for '{selected}'.")

        root = ET.fromstring(zf.read(sheet_xml_path))
        sheet_data = root.find(f"{{{_NS_MAIN}}}sheetData")
        parsed_rows: list[tuple[int, list[dict[str, Any]]]] = []
        if sheet_data is None:
            return {"sheets": sheet_names, "selected_sheet": selected, "rows": parsed_rows}

        for row_el in sheet_data.findall(f"{{{_NS_MAIN}}}row"):
            row_num = int(row_el.attrib.get("r", len(parsed_rows) + 1))
            cell_map: dict[int, dict[str, Any]] = {}
            max_col_idx = -1
            for c_el in row_el.findall(f"{{{_NS_MAIN}}}c"):
                ref = c_el.attrib.get("r", "")
                m = _CELL_REF_RE.match(ref)
                col_idx = _col_letters_to_index(m.group(1)) if m else (max_col_idx + 1)
                max_col_idx = max(max_col_idx, col_idx)

                c_type = c_el.attrib.get("t", "n")
                style_idx = int(c_el.attrib.get("s", "0")) if c_el.attrib.get("s", "").isdigit() else 0
                num_fmt = style_fmts[style_idx] if style_idx < len(style_fmts) else "General"
                f_el = c_el.find(f"{{{_NS_MAIN}}}f")
                v_el = c_el.find(f"{{{_NS_MAIN}}}v")
                is_el = c_el.find(f"{{{_NS_MAIN}}}is")

                if f_el is not None:
                    raw_val = f"={f_el.text or ''}"
                    cell_map[col_idx] = {
                        "ref": ref or f"{_index_to_col_letters(col_idx)}{row_num}",
                        "value": raw_val,
                        "data_type": "f",
                        "number_format": num_fmt,
                        "is_formula": True,
                    }
                    continue

                if c_type == "s" and v_el is not None and v_el.text is not None:
                    s_idx = int(v_el.text)
                    val: Any = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                    dtype = "s"
                elif c_type == "inlineStr" and is_el is not None:
                    val = "".join(t.text or "" for t in is_el.iter(f"{{{_NS_MAIN}}}t"))
                    dtype = "s"
                elif c_type == "str":
                    val = v_el.text if v_el is not None and v_el.text is not None else ""
                    dtype = "s"
                elif c_type == "b":
                    val = "TRUE" if (v_el is not None and v_el.text == "1") else "FALSE"
                    dtype = "b"
                elif v_el is not None and v_el.text is not None:
                    # Numeric value — parse cleanly without losing exact digits when integer
                    txt = v_el.text.strip()
                    if re.fullmatch(r"-?\d+", txt):
                        val = int(txt)
                    else:
                        try:
                            val = float(txt)
                        except ValueError:
                            val = txt
                    dtype = "n"
                else:
                    val = None
                    dtype = "blank"

                cell_map[col_idx] = {
                    "ref": ref or f"{_index_to_col_letters(col_idx)}{row_num}",
                    "value": val,
                    "data_type": dtype,
                    "number_format": num_fmt,
                    "is_formula": False,
                }

            row_cells = [
                cell_map.get(
                    idx,
                    {
                        "ref": f"{_index_to_col_letters(idx)}{row_num}",
                        "value": None,
                        "data_type": "blank",
                        "number_format": "General",
                        "is_formula": False,
                    },
                )
                for idx in range(max_col_idx + 1)
            ]
            parsed_rows.append((row_num, row_cells))

        return {
            "sheets": sheet_names,
            "selected_sheet": selected,
            "rows": parsed_rows,
        }


def sanitize_excel_text(value: str) -> str:
    """Neutralize spreadsheet formula injection on untrusted text values."""
    if value and value[0] in _FORMULA_PREFIXES:
        return "'" + value
    return value


def _cell_xml(col_idx: int, row_num: int, val: Any, force_text: bool = False) -> str:
    ref = f"{_index_to_col_letters(col_idx)}{row_num}"
    if val is None:
        return f'<c r="{ref}" t="inlineStr"><is><t></t></is></c>'
    if not force_text and isinstance(val, bool):
        return f'<c r="{ref}" t="b"><v>{1 if val else 0}</v></c>'
    if not force_text and isinstance(val, (int, float)):
        return f'<c r="{ref}" t="n"><v>{val}</v></c>'
    safe_txt = escape(sanitize_excel_text(str(val)))
    return f'<c r="{ref}" t="inlineStr" s="1"><is><t xml:space="preserve">{safe_txt}</t></is></c>'


def _build_sheet_xml(rows: list[list[Any]]) -> str:
    row_xml_parts = []
    for r_idx, row in enumerate(rows, start=1):
        cells = "".join(_cell_xml(c_idx, r_idx, val) for c_idx, val in enumerate(row))
        row_xml_parts.append(f'<row r="{r_idx}">{cells}</row>')
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<worksheet xmlns="{_NS_MAIN}"><sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
    )


def write_xlsx_workbook(
    sheets: list[tuple[str, list[list[Any]]]],
    cell_formats: Optional[dict[tuple[str, int, int], str]] = None,
) -> bytes:
    """Create a valid multi-sheet .xlsx workbook in memory.

    - Strings are stored as inline strings with formula-injection protection.
    - Genuine numeric values (int/float) are stored as numeric `<c t="n">` cells.
    - Optional `cell_formats[(sheet_name, row_1based, col_1based)] = "00000"` lets tests
      create numeric cells with zero-padded display formats.
    """
    cell_formats = cell_formats or {}
    # Style table: 0=General, 1=Text(@), 2=00000 (optional custom formats appended)
    extra_fmts: list[str] = []
    fmt_to_style: dict[str, int] = {"General": 0, "@": 1}
    for fmt in cell_formats.values():
        if fmt not in fmt_to_style:
            fmt_to_style[fmt] = 2 + len(extra_fmts)
            extra_fmts.append(fmt)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        overrides = [
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(sheets) + 1)
        ]
        content_types = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + "".join(overrides)
            + "</Types>"
        )
        zf.writestr("[Content_Types].xml", content_types)

        root_rels = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_NS_PKG_REL}">'
            '<Relationship Id="rId1" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="xl/workbook.xml"/>'
            "</Relationships>"
        )
        zf.writestr("_rels/.rels", root_rels)

        sheet_tags = []
        wb_rels = []
        for i, (sname, srows) in enumerate(sheets, start=1):
            safe_name = escape(sname[:31])
            sheet_tags.append(f'<sheet name="{safe_name}" sheetId="{i}" r:id="rId{i}"/>')
            wb_rels.append(
                f'<Relationship Id="rId{i}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
                f'Target="worksheets/sheet{i}.xml"/>'
            )

            # Build sheet xml with optional custom cell style overrides
            row_xml_parts = []
            for r_idx, row in enumerate(srows, start=1):
                cells = []
                for c_idx, val in enumerate(row):
                    fmt = cell_formats.get((sname, r_idx, c_idx + 1))
                    if fmt is not None and isinstance(val, (int, float)) and not isinstance(val, bool):
                        s_id = fmt_to_style[fmt]
                        ref = f"{_index_to_col_letters(c_idx)}{r_idx}"
                        cells.append(f'<c r="{ref}" t="n" s="{s_id}"><v>{val}</v></c>')
                    else:
                        cells.append(_cell_xml(c_idx, r_idx, val))
                row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                f'<worksheet xmlns="{_NS_MAIN}"><sheetData>{"".join(row_xml_parts)}</sheetData></worksheet>'
            )
            zf.writestr(f"xl/worksheets/sheet{i}.xml", sheet_xml)

        styles_rid = f"rId{len(sheets) + 1}"
        wb_rels.append(
            f'<Relationship Id="{styles_rid}" '
            'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
            'Target="styles.xml"/>'
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<workbook xmlns="{_NS_MAIN}" xmlns:r="{_NS_REL}"><sheets>'
            + "".join(sheet_tags)
            + "</sheets></workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_NS_PKG_REL}">'
            + "".join(wb_rels)
            + "</Relationships>",
        )

        num_fmts_xml = ""
        extra_xfs = ""
        if extra_fmts:
            nf_tags = [
                f'<numFmt numFmtId="{164 + idx}" formatCode="{escape(fmt)}"/>'
                for idx, fmt in enumerate(extra_fmts)
            ]
            num_fmts_xml = f'<numFmts count="{len(nf_tags)}">{"".join(nf_tags)}</numFmts>'
            extra_xfs = "".join(
                f'<xf numFmtId="{164 + idx}" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
                for idx in range(len(extra_fmts))
            )

        styles_xml = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<styleSheet xmlns="{_NS_MAIN}">'
            f"{num_fmts_xml}"
            '<fonts count="1"><font><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="1"><fill><patternFill patternType="none"/></fill></fills>'
            '<borders count="1"><border/></borders>'
            f'<cellXfs count="{2 + len(extra_fmts)}">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/>'
            '<xf numFmtId="49" fontId="0" fillId="0" borderId="0" applyNumberFormat="1"/>'
            f"{extra_xfs}"
            "</cellXfs>"
            "</styleSheet>"
        )
        zf.writestr("xl/styles.xml", styles_xml)

    return buf.getvalue()

"""Exact minor-unit money parsing and formatting using Decimal (never float)."""

import re
from decimal import Decimal, InvalidOperation
from typing import Optional

_AMOUNT_CLEAN_RE = re.compile(r"^\(?[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d{1,2})?\)?$")


def parse_amount_to_cents(raw: Optional[str]) -> Optional[int]:
    """Parse a currency amount string into integer cents.

    Supports:
      "100.00" -> 10000
      "$1,250.50" -> 125050
      "-10.00" / "−10.00" / "(10.00)" -> -1000
    Returns None for blank or invalid strings (never guesses).
    """
    if raw is None:
        return None
    txt = str(raw).strip()
    if not txt:
        return None

    # Normalize Unicode minus and strip common currency symbol/spaces
    txt = txt.replace("\u2212", "-").replace("$", "").replace(" ", "")
    negative = False
    if txt.startswith("(") and txt.endswith(")"):
        negative = True
        txt = txt[1:-1]
    if not _AMOUNT_CLEAN_RE.match(txt):
        return None
    txt = txt.replace(",", "")
    try:
        dec = Decimal(txt)
    except InvalidOperation:
        return None
    if negative:
        dec = -dec
    cents = dec * 100
    if cents != int(cents):
        return None
    return int(cents)


def format_cents(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    abs_cents = abs(cents)
    return f"{sign}{abs_cents // 100}.{abs_cents % 100:02d}"

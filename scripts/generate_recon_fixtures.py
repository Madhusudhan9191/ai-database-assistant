"""Generate deterministic synthetic healthcare claims-to-remittance demo fixtures.

Creates synthetic files under `sample_data/` (no real patient data ever):
  1. claims_mandatory.csv      — Claim 00123 expects $100.00
  2. remittances_mandatory.csv — $30, $50, linked -$10 reversal, $15 unreferenced receipt
  3. claims_messy.csv          — Leading/trailing spaces, `$` amounts, MM/DD/YYYY dates, invalid row
  4. claims_excel_row3.xlsx    — Non-first header row (row 3), true text ID "00123", formatted numeric ID

Usage:
    python scripts/generate_recon_fixtures.py
"""

from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.services.xlsx_io import write_xlsx_workbook  # noqa: E402


def generate_all(out_dir: Path | None = None) -> dict[str, Path]:
    target = out_dir or (REPO_ROOT / "sample_data")
    target.mkdir(parents=True, exist_ok=True)

    claims_mandatory = target / "claims_mandatory.csv"
    claims_mandatory.write_text(
        "claim_id,payer,expected_amount,billed_amount,service_date,currency\n"
        "00123,Acme Health,100.00,150.00,2026-01-15,USD\n",
        encoding="utf-8",
    )

    remit_mandatory = target / "remittances_mandatory.csv"
    remit_mandatory.write_text(
        "source_line_id,payer,claim_id,payment_ref,signed_amount,event_type,original_payment_ref,payment_date,currency\n"
        "L1,Acme Health,00123,CHK-1,30.00,payment,,2026-01-20,USD\n"
        "L2,Acme Health,00123,CHK-2,50.00,payment,,2026-01-22,USD\n"
        "L3,Acme Health,00123,CHK-3,-10.00,reversal,CHK-1,2026-01-25,USD\n"
        "L4,Acme Health,,CHK-4,15.00,payment,,2026-01-28,USD\n",
        encoding="utf-8",
    )

    claims_messy = target / "claims_messy.csv"
    claims_messy.write_text(
        "claim_id,payer,expected_amount,service_date,status\n"
        " 00123 , Acme Health ,$100.00,01/15/2026,pd\n"
        "00123,Acme Health,not_a_number,13/45/2026,open\n"
        '00456,Beacon Payer,"1,250.50",02/03/2026,paid\n',
        encoding="utf-8",
    )

    claims_xlsx = target / "claims_excel_row3.xlsx"
    xlsx_bytes = write_xlsx_workbook(
        [
            ("Notes", [["Synthetic demo workbook — NOT real patient data."]]),
            (
                "ClaimsData",
                [
                    ["Export Title: Synthetic Claims (Header on Row 3)"],
                    [],
                    ["Claim Number", "Payer", "Expected Amt", "Billed Amt", "Formatted Numeric ID"],
                    ["00123", "Acme Health", "100.00", "150.00", 123],
                    [],
                    ["00456", "Beacon Payer", "75.50", "90.00", 456],
                ],
            ),
        ],
        cell_formats={
            ("ClaimsData", 4, 5): "00000",
            ("ClaimsData", 6, 5): "00000",
        },
    )
    claims_xlsx.write_bytes(xlsx_bytes)

    return {
        "claims_mandatory": claims_mandatory,
        "remittances_mandatory": remit_mandatory,
        "claims_messy": claims_messy,
        "claims_excel_row3": claims_xlsx,
    }


if __name__ == "__main__":
    files = generate_all()
    for name, path in files.items():
        print(f"generated {name}: {path}")

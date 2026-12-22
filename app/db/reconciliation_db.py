"""Metadata tables for datasets, versioning, cleaning recipes, reconciliation, and reports.

All tables carry `owner_id` so ownership checks are enforced server-side on every read,
write, preview, download, run, and report. Compatible with both the existing SQLite
metadata DB and the PostgreSQL schema in `scripts/init_reconciliation_pg.sql`.
"""

import logging

logger = logging.getLogger(__name__)


def init_reconciliation_tables(conn) -> None:
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS datasets (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            original_filename TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS dataset_versions (
            id TEXT PRIMARY KEY,
            dataset_id TEXT NOT NULL REFERENCES datasets(id),
            owner_id INTEGER NOT NULL REFERENCES users(id),
            version_number INTEGER NOT NULL,
            parent_version_id TEXT,
            operation TEXT NOT NULL,
            object_key TEXT,
            sha256 TEXT,
            sheet_name TEXT,
            header_row INTEGER,
            column_mapping_json TEXT,
            columns_json TEXT NOT NULL,
            row_count INTEGER NOT NULL,
            warnings_json TEXT,
            recipe_id TEXT,
            currency TEXT DEFAULT 'USD',
            date_format TEXT DEFAULT 'YYYY-MM-DD',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS dataset_rows (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            version_id TEXT NOT NULL REFERENCES dataset_versions(id),
            owner_id INTEGER NOT NULL REFERENCES users(id),
            source_row_number INTEGER NOT NULL,
            row_ref TEXT NOT NULL,
            data_json TEXT NOT NULL
        )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_dataset_rows_version ON dataset_rows(version_id, owner_id, source_row_number)"
    )

    cur.execute("""
        CREATE TABLE IF NOT EXISTS cleaning_recipes (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            role TEXT NOT NULL,
            operations_json TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS recipe_runs (
            id TEXT PRIMARY KEY,
            recipe_id TEXT NOT NULL REFERENCES cleaning_recipes(id),
            owner_id INTEGER NOT NULL REFERENCES users(id),
            input_version_id TEXT NOT NULL REFERENCES dataset_versions(id),
            output_version_id TEXT,
            status TEXT NOT NULL,
            summary_json TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS reconciliation_runs (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            claims_version_id TEXT NOT NULL REFERENCES dataset_versions(id),
            remittances_version_id TEXT NOT NULL REFERENCES dataset_versions(id),
            rule_version TEXT NOT NULL,
            currency TEXT NOT NULL,
            status TEXT NOT NULL,
            balanced INTEGER NOT NULL DEFAULT 0,
            fully_resolved INTEGER NOT NULL DEFAULT 0,
            summary_json TEXT NOT NULL,
            cash_controls_json TEXT NOT NULL,
            claim_bridge_json TEXT NOT NULL,
            decisions_snapshot_json TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS reconciliation_allocations (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES reconciliation_runs(id),
            owner_id INTEGER NOT NULL REFERENCES users(id),
            claim_id TEXT,
            payer TEXT,
            payment_ref TEXT,
            source_line_id TEXT,
            amount_cents INTEGER NOT NULL,
            event_type TEXT NOT NULL,
            match_basis TEXT NOT NULL,
            status TEXT NOT NULL,
            original_payment_ref TEXT,
            source_row_refs_json TEXT NOT NULL,
            decision_id TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS reconciliation_exceptions (
            id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL REFERENCES reconciliation_runs(id),
            owner_id INTEGER NOT NULL REFERENCES users(id),
            reason_code TEXT NOT NULL,
            severity TEXT NOT NULL,
            claim_id TEXT,
            payer TEXT,
            payment_ref TEXT,
            source_line_id TEXT,
            amount_cents INTEGER,
            message TEXT NOT NULL,
            source_row_refs_json TEXT NOT NULL,
            status TEXT NOT NULL,
            decision_id TEXT
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS review_decisions (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            run_id TEXT NOT NULL,
            action TEXT NOT NULL,
            target_source_line_id TEXT NOT NULL,
            allocations_json TEXT,
            reviewer TEXT NOT NULL,
            reason TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    cur.execute("""
        CREATE TABLE IF NOT EXISTS reconciliation_reports (
            id TEXT PRIMARY KEY,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            run_id TEXT NOT NULL REFERENCES reconciliation_runs(id),
            name TEXT NOT NULL,
            kpis_json TEXT NOT NULL,
            notes TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    conn.commit()
    logger.info("Reconciliation & dataset versioning tables initialized.")

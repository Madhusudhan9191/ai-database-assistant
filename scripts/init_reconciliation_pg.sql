-- ============================================================================
-- PostgreSQL Metadata Schema for AI Database Assistant (Reconciliation Edition)
-- ============================================================================
-- Matches the SQLite schema in app/db/metadata_db.py + app/db/reconciliation_db.py
-- so deployments can move off local SQLite onto private RDS PostgreSQL cleanly.
-- Apply once during DB initialization before switching METADATA_DB_BACKEND=postgres.

CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    refresh_token TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS query_logs (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    question TEXT NOT NULL,
    generated_sql TEXT,
    execution_time_ms INTEGER,
    success INTEGER,
    error_message TEXT,
    row_count INTEGER,
    chart_type TEXT,
    question_hash TEXT,
    repair_attempted INTEGER NOT NULL DEFAULT 0,
    repaired INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS saved_reports (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    report_name TEXT NOT NULL,
    question TEXT NOT NULL,
    generated_sql TEXT NOT NULL,
    chart_type TEXT NOT NULL,
    database_type TEXT NOT NULL,
    database_name TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    schema_version TEXT DEFAULT 'v1',
    is_active INTEGER NOT NULL DEFAULT 1,
    last_execution_time DOUBLE PRECISION,
    execution_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS favorites (
    id SERIAL PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    question TEXT NOT NULL,
    generated_sql TEXT NOT NULL,
    database_type TEXT NOT NULL,
    database_name TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    schema_version TEXT DEFAULT 'v1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_connections (
    user_id INTEGER PRIMARY KEY REFERENCES users(id),
    db_type TEXT NOT NULL,
    host TEXT NOT NULL,
    port TEXT NOT NULL,
    database TEXT NOT NULL,
    username TEXT NOT NULL,
    password TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS security_events (
    id SERIAL PRIMARY KEY,
    event_type TEXT NOT NULL,
    username TEXT,
    client_ip TEXT,
    details TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS query_cache (
    id SERIAL PRIMARY KEY,
    question_hash TEXT NOT NULL,
    schema_hash TEXT NOT NULL,
    generated_sql TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS schema_dashboards (
    schema_hash TEXT PRIMARY KEY,
    dashboard_config TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS sql_memory (
    id SERIAL PRIMARY KEY,
    schema_hash TEXT NOT NULL,
    question TEXT NOT NULL,
    generated_sql TEXT NOT NULL,
    execution_time_ms INTEGER NOT NULL DEFAULT 0,
    confidence_score DOUBLE PRECISION NOT NULL DEFAULT 1.0,
    success INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS datasets (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS dataset_rows (
    id BIGSERIAL PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES dataset_versions(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    source_row_number INTEGER NOT NULL,
    row_ref TEXT NOT NULL,
    data_json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dataset_rows_version
    ON dataset_rows(version_id, owner_id, source_row_number);

CREATE TABLE IF NOT EXISTS cleaning_recipes (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    operations_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS recipe_runs (
    id TEXT PRIMARY KEY,
    recipe_id TEXT NOT NULL REFERENCES cleaning_recipes(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    input_version_id TEXT NOT NULL REFERENCES dataset_versions(id),
    output_version_id TEXT,
    status TEXT NOT NULL,
    summary_json TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS reconciliation_allocations (
    id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL REFERENCES reconciliation_runs(id),
    owner_id INTEGER NOT NULL REFERENCES users(id),
    claim_id TEXT,
    payer TEXT,
    payment_ref TEXT,
    source_line_id TEXT,
    amount_cents BIGINT NOT NULL,
    event_type TEXT NOT NULL,
    match_basis TEXT NOT NULL,
    status TEXT NOT NULL,
    original_payment_ref TEXT,
    source_row_refs_json TEXT NOT NULL,
    decision_id TEXT
);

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
    amount_cents BIGINT,
    message TEXT NOT NULL,
    source_row_refs_json TEXT NOT NULL,
    status TEXT NOT NULL,
    decision_id TEXT
);

CREATE TABLE IF NOT EXISTS review_decisions (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    run_id TEXT NOT NULL,
    action TEXT NOT NULL,
    target_source_line_id TEXT NOT NULL,
    allocations_json TEXT,
    reviewer TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS reconciliation_reports (
    id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id),
    run_id TEXT NOT NULL REFERENCES reconciliation_runs(id),
    name TEXT NOT NULL,
    kpis_json TEXT NOT NULL,
    notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

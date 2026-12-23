-- =============================================================================
-- Database Roles & Security Setup
-- =============================================================================
-- Run this AS THE POSTGRES SUPERUSER after creating the healthcare_claims
-- database and loading the schema from init_healthcare.sql.
--
-- Creates two roles:
--   1. ai_readonly  — SELECT-only on healthcare_claims (used by MCP server & agent)
--   2. ai_app       — Full access to assistant_meta (used by FastAPI backend)
--
-- The ai_readonly role has defense-in-depth protections:
--   - SELECT-only grants (no INSERT/UPDATE/DELETE/TRUNCATE)
--   - default_transaction_read_only = on (Postgres enforces read-only at session level)
--   - statement_timeout = 30s (prevents runaway queries)
--
-- This means even if the Python validator (query_validator.py) has a bug,
-- the database itself will reject any write operation.
-- =============================================================================

-- ─── Create the healthcare_claims database ────────────────────────────────────
-- (Run these two lines separately if the database doesn't exist yet)
-- CREATE DATABASE healthcare_claims;
-- CREATE DATABASE assistant_meta;

-- ─── Connect to healthcare_claims first ───────────────────────────────────────
-- \c healthcare_claims

-- 1. Create the read-only role for AI access
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'ai_readonly') THEN
        CREATE ROLE ai_readonly WITH LOGIN PASSWORD 'readonly_secure_pw_change_me';
    END IF;
END
$$;

-- 2. Grant SELECT-only on the healthcare_claims schema
GRANT CONNECT ON DATABASE healthcare_claims TO ai_readonly;
GRANT USAGE ON SCHEMA public TO ai_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ai_readonly;

-- Future tables also get SELECT-only automatically
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO ai_readonly;

-- 3. Enforce read-only transactions at the role level
-- Even if Python code somehow sends an INSERT, Postgres will reject it.
ALTER ROLE ai_readonly SET default_transaction_read_only = on;

-- 4. Set statement timeout to prevent runaway queries (30 seconds)
ALTER ROLE ai_readonly SET statement_timeout = '30s';

-- 5. Explicitly revoke any write privileges (belt and suspenders)
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA public FROM ai_readonly;
REVOKE CREATE ON SCHEMA public FROM ai_readonly;

-- ─── App role for metadata database ───────────────────────────────────────────
-- The FastAPI backend needs write access for users, tokens, audit logs, etc.
-- This role has NO access to healthcare_claims data.

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'ai_app') THEN
        CREATE ROLE ai_app WITH LOGIN PASSWORD 'app_secure_pw_change_me';
    END IF;
END
$$;

-- ai_app gets full access to assistant_meta (run after \c assistant_meta)
-- GRANT ALL ON DATABASE assistant_meta TO ai_app;
-- GRANT ALL ON SCHEMA public TO ai_app;
-- GRANT ALL ON ALL TABLES IN SCHEMA public TO ai_app;
-- GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO ai_app;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO ai_app;
-- ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO ai_app;

-- ─── Verification queries ─────────────────────────────────────────────────────
-- Run these to confirm the role setup is correct:

-- Check role attributes:
-- SELECT rolname, rolcanlogin, rolsuper, rolcreatedb
-- FROM pg_roles WHERE rolname IN ('ai_readonly', 'ai_app');

-- Check grants on a specific table:
-- SELECT grantee, privilege_type
-- FROM information_schema.role_table_grants
-- WHERE table_name = 'claims' AND grantee = 'ai_readonly';

-- Test that writes are blocked (should fail):
-- SET ROLE ai_readonly;
-- INSERT INTO claims (patient_id, provider_id, diagnosis_id, submission_date,
--     service_date, billed_amount, status)
-- VALUES (1, 1, 1, '2026-01-01', '2026-01-01', 100.00, 'submitted');
-- ERROR: cannot execute INSERT in a read-only transaction
-- RESET ROLE;

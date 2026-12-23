-- =============================================================================
-- Healthcare Claims Database Schema
-- =============================================================================
-- Designed for the AI Database Assistant portfolio project.
--
-- Design decisions:
--   - Procedures attach ONLY via claim_line_items (no claims.procedure_id)
--     to avoid dual join paths that confuse LLM-generated SQL.
--   - claim_line_items includes days_supply for pharmacy lines, supporting
--     medication adherence analysis shared with the flagship data platform.
--   - CHECK constraints enforce domain values so generated SQL can rely on
--     known enum values.
--   - Indexes cover the most common query patterns identified in the
--     stakeholder question bank.
-- =============================================================================

-- Drop existing tables in reverse dependency order (idempotent re-runs)
DROP TABLE IF EXISTS claim_line_items CASCADE;
DROP TABLE IF EXISTS payments CASCADE;
DROP TABLE IF EXISTS claims CASCADE;
DROP TABLE IF EXISTS procedures CASCADE;
DROP TABLE IF EXISTS diagnoses CASCADE;
DROP TABLE IF EXISTS providers CASCADE;
DROP TABLE IF EXISTS patients CASCADE;

-- ─── Dimension Tables ─────────────────────────────────────────────────────────

CREATE TABLE patients (
    patient_id      SERIAL PRIMARY KEY,
    first_name      VARCHAR(100) NOT NULL,
    last_name       VARCHAR(100) NOT NULL,
    date_of_birth   DATE NOT NULL,
    gender          VARCHAR(10) CHECK (gender IN ('Male', 'Female', 'Other')),
    state           VARCHAR(2) NOT NULL,
    zip_code        VARCHAR(10),
    insurance_type  VARCHAR(50) CHECK (insurance_type IN
                        ('Medicare', 'Medicaid', 'Private', 'Self-Pay')),
    enrollment_date DATE NOT NULL
);

CREATE TABLE providers (
    provider_id     SERIAL PRIMARY KEY,
    provider_name   VARCHAR(200) NOT NULL,
    specialty       VARCHAR(100) NOT NULL,
    npi             VARCHAR(10) UNIQUE NOT NULL,
    city            VARCHAR(100),
    state           VARCHAR(2) NOT NULL,
    network_status  VARCHAR(20) CHECK (network_status IN
                        ('In-Network', 'Out-of-Network'))
);

CREATE TABLE diagnoses (
    diagnosis_id    SERIAL PRIMARY KEY,
    icd10_code      VARCHAR(10) UNIQUE NOT NULL,
    description     VARCHAR(500) NOT NULL,
    category        VARCHAR(100) CHECK (category IN
                        ('Chronic', 'Acute', 'Preventive'))
);

CREATE TABLE procedures (
    procedure_id    SERIAL PRIMARY KEY,
    cpt_code        VARCHAR(10) UNIQUE NOT NULL,
    description     VARCHAR(500) NOT NULL,
    category        VARCHAR(100) CHECK (category IN
                        ('Surgical', 'Diagnostic', 'Therapeutic', 'Pharmacy')),
    standard_cost   NUMERIC(10,2) NOT NULL
);

-- ─── Fact Tables ──────────────────────────────────────────────────────────────

CREATE TABLE claims (
    claim_id        SERIAL PRIMARY KEY,
    patient_id      INTEGER NOT NULL REFERENCES patients(patient_id),
    provider_id     INTEGER NOT NULL REFERENCES providers(provider_id),
    diagnosis_id    INTEGER NOT NULL REFERENCES diagnoses(diagnosis_id),
    -- NO procedure_id here: procedures attach via claim_line_items only.
    -- This eliminates the dual join path that confuses LLM SQL generation.
    submission_date DATE NOT NULL,
    service_date    DATE NOT NULL,
    billed_amount   NUMERIC(10,2) NOT NULL,
    allowed_amount  NUMERIC(10,2),
    status          VARCHAR(20) NOT NULL CHECK (status IN
                        ('submitted', 'approved', 'denied', 'pending', 'appealed')),
    denial_reason   VARCHAR(200),
    claim_type      VARCHAR(20) CHECK (claim_type IN
                        ('professional', 'institutional', 'pharmacy'))
);

CREATE TABLE claim_line_items (
    line_item_id    SERIAL PRIMARY KEY,
    claim_id        INTEGER NOT NULL REFERENCES claims(claim_id),
    procedure_id    INTEGER NOT NULL REFERENCES procedures(procedure_id),
    quantity        INTEGER NOT NULL DEFAULT 1,
    unit_cost       NUMERIC(10,2) NOT NULL,
    total_cost      NUMERIC(10,2) NOT NULL,
    modifier        VARCHAR(10),
    days_supply     INTEGER  -- pharmacy lines: number of days of medication supplied
);

CREATE TABLE payments (
    payment_id          SERIAL PRIMARY KEY,
    claim_id            INTEGER NOT NULL REFERENCES claims(claim_id),
    payment_date        DATE,
    paid_amount         NUMERIC(10,2) NOT NULL,
    adjustment_amount   NUMERIC(10,2) DEFAULT 0,
    copay_amount        NUMERIC(10,2) DEFAULT 0,
    payment_method      VARCHAR(50) CHECK (payment_method IN
                            ('EFT', 'Check', 'ERA'))
);

-- ─── Indexes ──────────────────────────────────────────────────────────────────
-- Cover the most common query patterns from stakeholder questions.

CREATE INDEX idx_claims_status ON claims(status);
CREATE INDEX idx_claims_submission_date ON claims(submission_date);
CREATE INDEX idx_claims_service_date ON claims(service_date);
CREATE INDEX idx_claims_provider ON claims(provider_id);
CREATE INDEX idx_claims_patient ON claims(patient_id);
CREATE INDEX idx_claims_diagnosis ON claims(diagnosis_id);
CREATE INDEX idx_claims_type ON claims(claim_type);

CREATE INDEX idx_payments_claim ON payments(claim_id);
CREATE INDEX idx_payments_date ON payments(payment_date);

CREATE INDEX idx_line_items_claim ON claim_line_items(claim_id);
CREATE INDEX idx_line_items_procedure ON claim_line_items(procedure_id);

CREATE INDEX idx_patients_insurance ON patients(insurance_type);
CREATE INDEX idx_patients_state ON patients(state);

CREATE INDEX idx_providers_specialty ON providers(specialty);
CREATE INDEX idx_providers_network ON providers(network_status);

CREATE INDEX idx_diagnoses_category ON diagnoses(category);
CREATE INDEX idx_procedures_category ON procedures(category);

"""
Healthcare Claims — Schema RAG Documents
==========================================
Table-level knowledge documents for the healthcare claims database.
Used by the RAG retriever (schema_rag_service.py) to provide relevant
schema context to the SQL generation LLM.

This supplements (not replaces) the existing property management documents
in schema_rag_service.py. The active set depends on which database is connected.
"""

from app.services.schema_rag_service import TableDocument


def build_healthcare_schema_documents():
    """
    Generates table-level knowledge documents for the healthcare claims domain.
    
    Each document includes:
    - Table description and columns
    - Relationships (foreign keys)
    - Business rules (domain logic the LLM needs to know)
    - Common metrics (semantic layer references)
    - Example questions (help the retriever match user intent)
    """
    return [
        TableDocument(
            table_name="patients",
            description=(
                "Stores patient demographic information: name, date of birth, "
                "gender, state, zip code, insurance type, and enrollment date."
            ),
            columns=[
                "patient_id", "first_name", "last_name", "date_of_birth",
                "gender", "state", "zip_code", "insurance_type", "enrollment_date",
            ],
            relationships=[
                "patients.patient_id → claims.patient_id",
            ],
            business_rules=[
                "Insurance types: Medicare, Medicaid, Private, Self-Pay.",
                "PII columns (date_of_birth, zip_code, first_name, last_name) are masked in results.",
                "A patient can have multiple claims.",
            ],
            common_metrics=[
                "Total patients = COUNT(DISTINCT patient_id)",
            ],
            example_questions=[
                "How many patients are enrolled in each insurance type?",
                "Which states have the most patients?",
                "Show patient demographics breakdown",
            ],
        ),
        TableDocument(
            table_name="providers",
            description=(
                "Stores healthcare provider information: name, specialty, "
                "NPI (National Provider Identifier), city, state, and "
                "network status (In-Network or Out-of-Network)."
            ),
            columns=[
                "provider_id", "provider_name", "specialty", "npi",
                "city", "state", "network_status",
            ],
            relationships=[
                "providers.provider_id → claims.provider_id",
            ],
            business_rules=[
                "Network status: In-Network or Out-of-Network.",
                "NPI is a unique 10-digit identifier.",
                "A provider can submit multiple claims.",
                "Specialties include Family Medicine, Cardiology, Orthopedics, etc.",
            ],
            common_metrics=[
                "Total providers = COUNT(DISTINCT provider_id)",
            ],
            example_questions=[
                "Which providers are out of network?",
                "Show providers by specialty",
                "Which provider has the most claims?",
            ],
        ),
        TableDocument(
            table_name="diagnoses",
            description=(
                "Reference table of ICD-10 diagnosis codes with descriptions "
                "and categories (Chronic, Acute, Preventive)."
            ),
            columns=[
                "diagnosis_id", "icd10_code", "description", "category",
            ],
            relationships=[
                "diagnoses.diagnosis_id → claims.diagnosis_id",
            ],
            business_rules=[
                "Categories: Chronic, Acute, Preventive.",
                "Each claim links to one primary diagnosis.",
                "ICD-10 codes are unique identifiers.",
            ],
            common_metrics=[],
            example_questions=[
                "What are the most common diagnoses?",
                "Show claims by diagnosis category",
            ],
        ),
        TableDocument(
            table_name="procedures",
            description=(
                "Reference table of CPT procedure codes with descriptions, "
                "categories (Surgical, Diagnostic, Therapeutic, Pharmacy), "
                "and standard costs."
            ),
            columns=[
                "procedure_id", "cpt_code", "description", "category",
                "standard_cost",
            ],
            relationships=[
                "procedures.procedure_id → claim_line_items.procedure_id",
            ],
            business_rules=[
                "Categories: Surgical, Diagnostic, Therapeutic, Pharmacy.",
                "Procedures attach to claims ONLY via claim_line_items, NOT directly.",
                "Standard cost is the reference price; actual cost varies per line item.",
                "CPT codes are unique identifiers.",
            ],
            common_metrics=[],
            example_questions=[
                "What are the most expensive procedures?",
                "Show procedure volume by category",
            ],
        ),
        TableDocument(
            table_name="claims",
            description=(
                "Core fact table: healthcare insurance claims submitted by "
                "providers for patients. Contains submission date, service date, "
                "billed amount, allowed amount, status, denial reason, and claim type."
            ),
            columns=[
                "claim_id", "patient_id", "provider_id", "diagnosis_id",
                "submission_date", "service_date", "billed_amount",
                "allowed_amount", "status", "denial_reason", "claim_type",
            ],
            relationships=[
                "claims.patient_id → patients.patient_id",
                "claims.provider_id → providers.provider_id",
                "claims.diagnosis_id → diagnoses.diagnosis_id",
                "claims.claim_id → claim_line_items.claim_id",
                "claims.claim_id → payments.claim_id",
            ],
            business_rules=[
                "Status values: submitted, approved, denied, pending, appealed.",
                "Claim types: professional, institutional, pharmacy.",
                "denial_reason is only populated when status = 'denied'.",
                "allowed_amount is NULL for denied claims.",
                "billed_amount is what the provider charges (pre-negotiation).",
                "allowed_amount is what the insurer agrees to cover.",
                "Claims do NOT have a procedure_id column — procedures attach via claim_line_items only.",
                "Revenue in healthcare = paid_amount (from payments table), NOT billed_amount.",
            ],
            common_metrics=[
                "Total billed = SUM(billed_amount)",
                "Denial rate = COUNT(denied) / COUNT(*) * 100",
                "Approval rate = COUNT(approved) / COUNT(*) * 100",
                "Total claims = COUNT(*)",
            ],
            example_questions=[
                "What's the denial rate this month?",
                "How many claims are pending?",
                "Show monthly claim volume",
                "What's the top denial reason?",
                "Compare claims by insurance type",
                "What's the total billed amount for pharmacy claims?",
            ],
        ),
        TableDocument(
            table_name="claim_line_items",
            description=(
                "Line-item detail for each claim: links claims to procedures "
                "with quantity, unit cost, total cost, modifier, and days_supply "
                "(for pharmacy lines)."
            ),
            columns=[
                "line_item_id", "claim_id", "procedure_id", "quantity",
                "unit_cost", "total_cost", "modifier", "days_supply",
            ],
            relationships=[
                "claim_line_items.claim_id → claims.claim_id",
                "claim_line_items.procedure_id → procedures.procedure_id",
            ],
            business_rules=[
                "This is the ONLY path from claims to procedures.",
                "days_supply is populated only for pharmacy claim types (medication lines).",
                "days_supply values: 30, 60, or 90 days.",
                "total_cost = unit_cost × quantity.",
                "A claim can have multiple line items (1-to-many).",
            ],
            common_metrics=[
                "Total procedure cost = SUM(total_cost)",
            ],
            example_questions=[
                "What procedures are most common?",
                "Show average days supply for pharmacy claims",
                "What's the total cost by procedure category?",
            ],
        ),
        TableDocument(
            table_name="payments",
            description=(
                "Payment records for claims: payment date, paid amount, "
                "adjustment amount, copay amount, and payment method "
                "(EFT, Check, ERA)."
            ),
            columns=[
                "payment_id", "claim_id", "payment_date", "paid_amount",
                "adjustment_amount", "copay_amount", "payment_method",
            ],
            relationships=[
                "payments.claim_id → claims.claim_id",
            ],
            business_rules=[
                "Only approved and appealed claims have payment records.",
                "Denied and pending claims have NO payment records.",
                "payment_date can be NULL if payment hasn't been processed yet.",
                "paid_amount is the actual revenue received (not billed_amount).",
                "Revenue = SUM(paid_amount), NOT SUM(billed_amount).",
                "Net reimbursement = SUM(paid_amount) - SUM(adjustment_amount).",
                "Days to payment = payment_date - claims.submission_date.",
                "Payment methods: EFT, Check, ERA.",
            ],
            common_metrics=[
                "Total revenue = SUM(paid_amount)",
                "Net reimbursement = SUM(paid_amount) - SUM(adjustment_amount)",
                "Avg days to payment = AVG(payment_date - submission_date)",
                "Total copay = SUM(copay_amount)",
            ],
            example_questions=[
                "What's our total revenue this year?",
                "Which providers are slow to pay?",
                "Show the monthly revenue trend",
                "What's the net reimbursement?",
                "Show payment breakdown by method",
                "Show claims that took more than 60 days to get paid",
            ],
        ),
    ]

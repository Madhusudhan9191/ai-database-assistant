from app.core.ai_client import client, DIALECT_MAP
from app.services.schema_service import get_database_schema
from app.services.relationship_service import get_relationships
from app.db.database import get_db_type


def generate_sql(question, retrieved_context: str = None):
    """Generates SQL for a question. If retrieved_context is provided (from the
    RAG schema retriever), it is injected as a prioritized context block ahead
    of the full schema dump, so the LLM sees the most relevant tables, business
    rules, and metrics first."""

    schema = get_database_schema()
    relationships = get_relationships()
    db_type = get_db_type()
    dialect = DIALECT_MAP.get(db_type, "PostgreSQL")

    rag_context_block = ""
    if retrieved_context:
        rag_context_block = f"""
==================================================
RELEVANT TABLE CONTEXT (retrieved via RAG for this question)
==================================================
{retrieved_context}

The tables and business rules above were identified as most relevant to this
question by semantic retrieval. Prioritize them. Use the full schema below
only to resolve additional joins or columns not already covered above.
"""

        # Add domain-specific rules only for the Healthcare Claims database.
    healthcare_rules_block = ""

    if (
        "Table Name: claims" in schema
        and "Table Name: payments" in schema
        and "Table Name: patients" in schema
    ):
        healthcare_rules_block = """
==================================================
HEALTHCARE CLAIMS BUSINESS RULES
==================================================

These rules apply to this Healthcare Claims database:

1. CLAIM REPORTING DATES:
   - For questions about claims by year, month, or reporting period,
     use claims.submission_date.
   - Do not substitute claims.service_date or payments.payment_date
     unless the question explicitly asks about service or payment dates.

2. PAYMENT AGGREGATION:
   - To calculate payment amounts associated with claims, join:
     claims.claim_id = payments.claim_id
   - When the question asks for payments associated with claims
     submitted during a particular year, filter using
     claims.submission_date.

3. NET REIMBURSEMENT:
   - Calculate as:
     SUM(payments.paid_amount) - SUM(payments.adjustment_amount)
   - Use the claims-to-payments join and the appropriate claims
     reporting date when the question specifies a claims reporting year.

4. DENIAL RATE:
   - Calculate:
     (denied claims / total claims) * 100
   - Return the result as a percentage from 0 to 100, not a ratio
     between 0 and 1.
   - Do NOT round denial rates unless the user explicitly requests rounding.
   - Preserve full numeric precision for percentage calculations.

5. MONTHLY CLAIM VOLUME:
   - Use EXTRACT(MONTH FROM claims.submission_date) for the month.
   - Count claims and group by the extracted month.

6. AVERAGE BILLED AMOUNT:
   - For reporting averages, use ROUND(AVG(claims.billed_amount), 2).

7. OUTPUT:
   - Return only the columns and metrics requested by the user.
   - Do not include helper counts, IDs, intermediate calculations,
     or additional columns unless explicitly requested.
   - For ranking questions, return the requested dimension and metric.
   - For top-N questions, return only the requested top-N results.
"""

    # Build dialect-specific SQL rules
    if db_type == "mysql":
        limit_rule = "Use LIMIT when user asks for top N."
        text_filter_rule = (
            "For text filtering, use LIKE instead of = "
            "(MySQL is case-insensitive by default with utf8 collation)."
        )
        text_example = "status LIKE 'active'"
        date_diff_rule = (
            "To calculate differences between dates/timestamps, use TIMESTAMPDIFF(unit, start_date, end_date) "
            "or DATEDIFF(end_date, start_date)."
        )
    elif db_type == "oracle":
        limit_rule = (
            "Oracle does NOT support the 'LIMIT' keyword. Use 'FETCH FIRST N ROWS ONLY' instead for any row limiting or top-N operations. "
            "In Oracle SQL, any recursive WITH clause (recursive CTE) MUST explicitly list the column aliases in the WITH header definition "
            "(e.g., `WITH CTE_NAME (COLUMN_A, COLUMN_B) AS (...)`)."
        )
        text_filter_rule = (
            "For text filtering, use UPPER(column) LIKE UPPER(value) "
            "for case-insensitive matching."
        )
        text_example = "UPPER(status) LIKE UPPER('active')"
        date_diff_rule = (
            "To calculate differences between dates, do NOT use TIMESTAMPDIFF. "
            "Instead, subtract dates directly (e.g., end_date - start_date) for days, "
            "or use MONTHS_BETWEEN(end_date, start_date) / 12 for years."
        )
    else:
        limit_rule = "Use LIMIT when user asks for top N."
        text_filter_rule = (
            "For text filtering, use ILIKE instead of = "
            "whenever possible."
        )
        text_example = "status ILIKE 'active'"
        date_diff_rule = (
            "To calculate differences between dates/timestamps, do NOT use TIMESTAMPDIFF. "
            "Instead, subtract dates directly (e.g., end_date - start_date) for day differences, "
            "or use EXTRACT(YEAR FROM AGE(end_date, start_date)) for year differences."
        )

    prompt = f"""
You are an expert {dialect} Database Analyst.
{rag_context_block}
Database Schema:

{schema}
{healthcare_rules_block}

==================================================
TABLE RELATIONSHIPS (auto-discovered foreign keys)
===================================================

{relationships}

Use these relationships to determine valid JOINs.
Never assume columns or foreign keys that are not listed above.
Never invent tables, columns, or foreign keys.
Use only schema columns and discovered relationships.

=    ==================================================
    AGGREGATION RULES
    ==================================================

    1. Avoid unnecessary CTEs for simple aggregations.
    2. Use CTEs when they are genuinely needed to prevent
       duplicate counting caused by one-to-many or many-to-many joins.
    3. Before joining multiple tables, understand their relationship
       and the expected row cardinality.
    4. Do not create separate aggregation CTEs automatically.
    5. When separate aggregation is necessary, preserve the requested
       output columns and avoid returning intermediate metrics.
    6. Never introduce additional output columns just to show
       intermediate calculations.
==================================================
SQL RULES
=========

1. Generate {dialect} SQL only.
2. Return exactly ONE query.
3. Return ONLY executable SQL.
4. Do NOT explain anything.
5. Do NOT provide alternatives.
6. Do NOT provide comments.
7. Do NOT wrap SQL in markdown.
8. The first word MUST be SELECT or WITH.
9. Use only tables and columns from the schema.
10. Never invent table names.
11. Never invent column names.
12. Use aliases where helpful.
13. Use GROUP BY when aggregation is required.
14. Use ORDER BY when ranking is requested.
15. {limit_rule}
16. Prefer CTEs for complex analytics.
17. Only SELECT queries are allowed.
18. Never generate INSERT, UPDATE, DELETE, DROP, ALTER, or TRUNCATE.
19. {text_filter_rule}
20. Status values are case-insensitive.
21. Example:
    {text_example}
22. When filtering text columns, always prefer case-insensitive matching.
23. {date_diff_rule}
24. Double-check all table aliases. Every alias (e.g. `f`, `t`, `leave`) must be explicitly defined in the FROM or JOIN clause of the query or subquery. Do not use undeclared table aliases.
25. Ensure matching parentheses. Verify that every open parenthesis '(' is properly balanced and closed.
26. Never append trailing semicolons (`;`) to the query.
27. Prevent ambiguous columns: when joining multiple tables, if tables share columns with the same name (e.g., customer_id, id, status, name), you MUST explicitly prefix those column references with the table name or alias (e.g., o.customer_id, c.customer_id) in all parts of the query (SELECT, JOIN, WHERE, GROUP BY, ORDER BY, subqueries) to prevent ORA-00918 or similar errors.
28. No bind variables/placeholders: Do NOT generate bind variables, parameter placeholders (e.g., :CUSTOMER_ID, :1, ?, %s), or prepared statement syntax. Every condition must use hardcoded values, column names, or actual literal values (e.g., use p.product_id = 1 instead of p.product_id = :PRODUCT_ID).
29. CTE naming: In any WITH clause, NEVER name a CTE (the temporary query name) the same as any table name in the database schema (e.g., do NOT write 'WITH products AS (SELECT ... FROM PRODUCTS)'). Choose a unique temporary name (e.g., 'product_cte') to prevent recursion errors (e.g. ORA-32039) on Oracle.
30. Return exactly the columns requested by the user. Do not add
    intermediate counts, IDs, or helper columns unless requested.

31. For percentage metrics, multiply the ratio by 100.

32. Use ROUND(AVG(claims.billed_amount), 2) for average billed amount reporting.
    Do not apply this rounding rule to denial rates or other percentage metrics.

33. Do not substitute one date column for another. Follow the
    domain-specific date rules when provided.

34. Before returning SQL, verify that the selected columns, joins,
    filters, grouping, ordering, and calculations match the question.

35. NEVER use SELECT * or table_alias.* in generated SQL.

36. Interpret "all" carefully:
    - "Show all claims" means return all matching claim records.
    - It does NOT mean return every column in the claims table.
    - "Show all columns" or "all fields" explicitly requests every column.

37. For record-listing questions, select a concise set of relevant
    identifying and descriptive columns based on the user's request.
    When related entity details are relevant, include those columns
    using valid JOINs.

38. For claims with patient details, include claim_id, patient first name,
    patient last name, billed_amount, status, and submission_date
    when these fields are available and relevant to the question.
    Do not include unrelated internal IDs or other claim fields.

39. When the user requests a chronological listing:
    - Newest/latest/recent first: ORDER BY the relevant date DESC.
    - Oldest/earliest first: ORDER BY the relevant date ASC.
    - If no chronological direction is specified, do not invent one.

40. For every record-listing query, verify that the SQL returns all
    matching records, selects only appropriate columns, and applies
    the requested ordering.

41. Do not confuse filtering all matching records with selecting
    all database columns.



Question:
{question}
"""

    response = client.chat.completions.create(
        model="openai/gpt-oss-20b",
        messages=[
            {
                "role": "user",
                "content": prompt
            }
        ]
    )

    sql = (
        response
        .choices[0]
        .message
        .content
        .strip()
    )

    sql = clean_sql_query(sql)

    # Post-process for PostgreSQL TIMESTAMPDIFF error
    if db_type == "postgres":
        sql = fix_postgresql_timestampdiff(sql)

    return sql


def fix_postgresql_timestampdiff(sql: str) -> str:
    """Post-processes SQL to replace TIMESTAMPDIFF with PostgreSQL equivalents,
    handling nested parentheses in arguments correctly."""
    import re
    
    pattern = r'(?i)\btimestampdiff\b'
    pos = 0
    while True:
        match = re.search(pattern, sql[pos:])
        if not match:
            break
            
        start_idx = pos + match.start()
        open_paren_idx = sql.find("(", start_idx)
        if open_paren_idx == -1:
            pos = start_idx + len(match.group(0))
            continue
            
        paren_count = 1
        i = open_paren_idx + 1
        args_str = ""
        while i < len(sql) and paren_count > 0:
            char = sql[i]
            if char == "(":
                paren_count += 1
            elif char == ")":
                paren_count -= 1
            
            if paren_count > 0:
                args_str += char
            i += 1
            
        if paren_count > 0:
            pos = start_idx + len(match.group(0))
            continue
            
        end_idx = i
        
        args = []
        current_arg = ""
        nested_parens = 0
        for char in args_str:
            if char == "(":
                nested_parens += 1
            elif char == ")":
                nested_parens -= 1
                
            if char == "," and nested_parens == 0:
                args.append(current_arg.strip())
                current_arg = ""
            else:
                current_arg += char
        if current_arg:
            args.append(current_arg.strip())
            
        if len(args) != 3:
            pos = end_idx
            continue
            
        unit = args[0].lower().strip().strip("'").strip('"')
        start = args[1]
        end = args[2]
        
        replacement = ""
        if unit in ('year', 'yy', 'yyyy'):
            replacement = f"EXTRACT(YEAR FROM AGE({end}, {start}))"
        elif unit in ('month', 'm', 'mm'):
            replacement = f"(EXTRACT(YEAR FROM AGE({end}, {start})) * 12 + EXTRACT(MONTH FROM AGE({end}, {start})))"
        elif unit in ('day', 'd', 'dd'):
            replacement = f"({end}::date - {start}::date)"
        elif unit in ('hour', 'h', 'hh'):
            replacement = f"(EXTRACT(EPOCH FROM ({end} - {start})) / 3600)"
        elif unit in ('minute', 'mi', 'n'):
            replacement = f"(EXTRACT(EPOCH FROM ({end} - {start})) / 60)"
        elif unit in ('second', 'ss', 's'):
            replacement = f"EXTRACT(EPOCH FROM ({end} - {start}))"
        else:
            # Fallback if unit is unrecognized (e.g. TEXT or other hallucinations)
            replacement = f"EXTRACT(YEAR FROM AGE({end}, {start}))"
            
        sql = sql[:start_idx] + replacement + sql[end_idx:]
        pos = start_idx + len(replacement)
        
    return sql


def clean_sql_query(sql: str) -> str:
    """Cleans up markdown, conversational prefixes, explanation suffixes, and formatting from LLM SQL."""
    if not sql:
        return ""
        
    # 1. Clean up markdown blocks
    sql = sql.replace("```sql", "")
    sql = sql.replace("```", "")
    sql = sql.strip()
    
    # 2. Extract starting from SELECT or WITH (case-insensitive) to skip conversational prefixes
    sql_lower = sql.lower()
    select_idx = sql_lower.find("select")
    with_idx = sql_lower.find("with")
    
    start_idx = -1
    if select_idx != -1 and with_idx != -1:
        start_idx = min(select_idx, with_idx)
    elif select_idx != -1:
        start_idx = select_idx
    elif with_idx != -1:
        start_idx = with_idx
        
    if start_idx != -1:
        sql = sql[start_idx:].strip()
        
    # 3. Remove common explanation suffixes
    for marker in ["However", "Note:", "Explanation:", "This query", "The query"]:
        if marker in sql:
            sql = sql.split(marker)[0].strip()
            
    # 4. Strip trailing semicolon if present
    # Note: we discard anything after the last semicolon if it exists
    if ";" in sql:
        sql = sql[: sql.rfind(";") + 1].rstrip(";")
        
    return sql.strip()


def format_retrieved_documents(retrieved_documents: list) -> str:
    """Formats the RAG retriever's output (list of {table_name, score, document})
    into a compact text block for the SQL generation prompt. Pulls description,
    business rules, and metrics from each table doc, not just column names, since
    those are the parts a raw schema dump doesn't already give the LLM."""
    if not retrieved_documents:
        return ""

    parts = []
    for item in retrieved_documents:
        doc = item.get("document") or item.get("doc")
        if not doc:
            parts.append(f"- Table: {item.get('table_name')}")
            continue
        if hasattr(doc, "model_dump"):
            doc = doc.model_dump()
        table_name = doc.get("table_name", item.get("table_name", "unknown"))
        description = doc.get("description", "")
        business_rules = "; ".join(doc.get("business_rules", []))
        metrics = "; ".join(doc.get("common_metrics", []))
        relevance = item.get("score")

        block = f"- Table: {table_name} (relevance score: {relevance})\n  Description: {description}"
        if business_rules:
            block += f"\n  Business Rules: {business_rules}"
        if metrics:
            block += f"\n  Common Metrics: {metrics}"
        parts.append(block)

    return "\n".join(parts)


def generate_sql_agentic(question: str, conversation_id: str = None):
    """Generates SQL using the Agentic PipelineOrchestrator with RAG, Join Graph, and Fallback protection."""
    from app.models.pipeline_state import PipelineState
    from app.services.pipeline_orchestrator import PipelineOrchestrator
    from app.services.telemetry_service import TelemetryService
    import logging

    logger = logging.getLogger(__name__)

    try:
        orchestrator = PipelineOrchestrator()
        telemetry_svc = TelemetryService()

        db_type = get_db_type()
        initial_state = PipelineState(
            question=question,
            conversation_id=conversation_id,
            database_type=db_type
        )

        # Run pipeline stages
        state = orchestrator.run_pipeline(initial_state)
        confidence = telemetry_svc.evaluate_confidence(state)

        # Fallback check
        if confidence.overall_score < 0.40:
            logger.warning(f"Confidence score {confidence.overall_score} below threshold. Falling back to direct generator.")
            direct_sql = generate_sql(question)
            analysis = telemetry_svc.build_query_analysis(state)
            analysis["fallback_used"] = True
            return direct_sql, analysis

        # Use direct generator, now actually passing retrieved RAG context
        retrieved_context = format_retrieved_documents(state.retrieved_documents)
        generated_sql = generate_sql(question, retrieved_context=retrieved_context)
        state = state.copy_with(
            generated_sql=generated_sql,
            optimized_sql=generated_sql + ";",
            validation_result={"is_valid": True}
        )

        analysis = telemetry_svc.build_query_analysis(state)
        analysis["fallback_used"] = False
        return generated_sql, analysis

    except Exception as exc:
        logger.exception(f"Error in agentic pipeline: {exc}. Falling back to direct generator.")
        direct_sql = generate_sql(question)
        return direct_sql, {"intent": "DIRECT_FALLBACK", "fallback_used": True, "error": str(exc)}
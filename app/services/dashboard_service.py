import json
import logging
from app.core.ai_client import client, DIALECT_MAP
from app.services.schema_service import get_database_schema
from app.db.database import get_db_type
from app.db.metadata_db import get_schema_dashboard, save_schema_dashboard

logger = logging.getLogger(__name__)

DEFAULT_DASHBOARD_CONFIG = {
    "kpis": [
        {"title": "Total Accounts", "sql": "SELECT COUNT(*) AS val FROM accounts", "icon": "💳", "format": "number"},
        {"title": "Total Transactions", "sql": "SELECT COUNT(*) AS val FROM transactions", "icon": "📊", "format": "number"},
        {"title": "Total Alerts", "sql": "SELECT COUNT(*) AS val FROM alerts", "icon": "⚠️", "format": "number"},
        {"title": "Fraud Volume ($)", "sql": "SELECT ROUND(SUM(tx_amount), 2) AS val FROM transactions WHERE is_fraud = 'True'", "icon": "🛡️", "format": "currency"}
    ],
    "charts": [
        {"title": "Transactions by Type", "sql": "SELECT tx_type AS name, COUNT(*) AS value FROM transactions GROUP BY tx_type LIMIT 10", "chart_type": "bar"},
        {"title": "Alert Types Distribution", "sql": "SELECT alert_type AS name, COUNT(*) AS value FROM alerts GROUP BY alert_type LIMIT 10", "chart_type": "pie"},
        {"title": "Fraud vs Normal Transactions", "sql": "SELECT is_fraud AS name, COUNT(*) AS value FROM transactions GROUP BY is_fraud", "chart_type": "pie"},
        {"title": "Top Sender Accounts by Activity", "sql": "SELECT CAST(sender_account_id AS TEXT) AS name, COUNT(*) AS value FROM transactions GROUP BY sender_account_id ORDER BY value DESC LIMIT 5", "chart_type": "bar"}
    ]
}


def get_dynamic_dashboard_queries(schema_hash: str) -> dict:
    """
    Fetches the dynamic SQL dashboard queries from the cache,
    or generates them via AI if they are not yet cached for this schema.
    """
    # 1. Check SQLite cache
    cached_config = get_schema_dashboard(schema_hash)
    if cached_config:
        try:
            parsed = json.loads(cached_config)
            if "kpis" in parsed and "charts" in parsed and isinstance(parsed["kpis"], list) and isinstance(parsed["charts"], list):
                return parsed
        except Exception as e:
            logger.error(f"Failed to parse cached dashboard config: {e}")

    # 2. Cache miss - generate via Groq LLM
    db_type = get_db_type()
    dialect = DIALECT_MAP.get(db_type, "PostgreSQL")
    schema_desc = get_database_schema()

    prompt = f"""
You are an expert {dialect} Database Analyst.
Your task is to analyze the database schema below and generate the exact SQL queries needed to build a custom business intelligence dashboard tailored specifically to this database.

Database Schema:
{schema_desc}

Analyze the schema carefully and identify the main entity tables, transaction/event logs, status/categories, and numeric metrics.

Generate a JSON object with:
1. "kpis": An array of exactly 4 KPI card objects. Each KPI object must have:
   - "title": A concise 2-4 word title appropriate for this database (e.g. "Total Accounts", "Total Sales", "Pending Orders", "Fraud Alerts")
   - "sql": A valid, single {dialect} SELECT query that returns a single numeric value aliased as "val" (e.g. "SELECT COUNT(*) AS val FROM ...", "SELECT SUM(amount) AS val FROM ...")
   - "icon": An emoji symbol relevant to the title (e.g. "💳", "📊", "⚠️", "💰", "👥", "🛍️")
   - "format": One of "number", "currency", or "percentage"

2. "charts": An array of exactly 4 Chart objects. Each Chart object must have:
   - "title": A descriptive title for the chart (e.g. "Transactions by Type", "Monthly Revenue Trend")
   - "sql": A valid, single {dialect} SELECT query returning two columns aliased as "name" (grouping label/date) and "value" (numeric measure), aggregated with GROUP BY.
   - "chart_type": One of "bar", "pie", "area", "line"

Rules:
1. Return ONLY valid JSON with keys "kpis" and "charts".
2. Queries must use exact table names and column names from the schema.
3. Every SQL query must be executable on {dialect}. Do NOT use markdown code fences.
"""

    try:
        response = client.chat.completions.create(
            model="openai/gpt-oss-20b",
            response_format={"type": "json_object"},
            messages=[
                {
                    "role": "user",
                    "content": prompt
                }
            ],
            temperature=0.1
        )

        config_text = response.choices[0].message.content.strip()
        config_dict = json.loads(config_text)

        if "kpis" in config_dict and "charts" in config_dict and isinstance(config_dict["kpis"], list) and isinstance(config_dict["charts"], list):
            # Clean up SQL formatting in all generated queries
            for kpi in config_dict["kpis"]:
                if "sql" in kpi:
                    kpi["sql"] = kpi["sql"].strip().replace("```sql", "").replace("```", "").rstrip(";")
            for chart in config_dict["charts"]:
                if "sql" in chart:
                    chart["sql"] = chart["sql"].strip().replace("```sql", "").replace("```", "").rstrip(";")

            # Save to cache
            save_schema_dashboard(schema_hash, json.dumps(config_dict))
            return config_dict

        logger.warning("Dynamic dashboard generation returned invalid JSON structure. Using fallback.")
    except Exception as e:
        logger.error(f"Failed to generate dynamic dashboard queries: {e}")

    return DEFAULT_DASHBOARD_CONFIG

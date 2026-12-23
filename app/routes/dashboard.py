from fastapi import APIRouter, HTTPException, Depends
import logging
import time
from datetime import datetime
from app.services.query_service import execute_query
from app.services.query_validator import validate_sql
from app.services.chat_data_service import generate_chart_data
from app.services.saved_reports_service import get_compatible_reports, increment_report_execution
from app.services.auth_service import get_current_user
from app.services.schema_service import get_schema_hash
from app.db.connection_store import active_connection
from app.services.dashboard_service import get_dynamic_dashboard_queries

logger = logging.getLogger(__name__)

router = APIRouter()

# In-memory TTL Cache: { "report_id:schema_hash": { "timestamp": float, "chart_data": dict } }
_report_cache = {}
CACHE_TTL_SECONDS = 60
MAX_DASHBOARD_REPORTS = 10

@router.get("/dashboard/summary")
def get_dashboard_summary(current_user: dict = Depends(get_current_user)):
    try:
        # Check connection first
        if not active_connection.get("host"):
            return {
                "kpis": [],
                "charts": [],
                "saved_reports": [],
                "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }

        db_type = active_connection.get("db_type", "postgres")
        db_name = active_connection.get("database", "")
        
        # Calculate schema fingerprint
        try:
            schema_hash = get_schema_hash()
        except Exception as e:
            logger.warning(f"Failed to generate schema hash for dashboard: {e}")
            schema_hash = "unknown"

        # Fetch KPIs and charts using dynamic queries mapped to schema
        dashboard_config = get_dynamic_dashboard_queries(schema_hash)

        # 1. Fetch Dynamic KPIs
        kpi_results = []
        raw_kpis = dashboard_config.get("kpis", [])
        if isinstance(raw_kpis, list):
            for item in raw_kpis:
                title = item.get("title", "Metric")
                sql = item.get("sql", "")
                icon = item.get("icon", "📊")
                fmt = item.get("format", "number")
                val = 0
                try:
                    if sql:
                        validate_sql(sql)
                        res = execute_query(sql)
                        if res and len(res) > 0:
                            row = res[0]
                            val = row.get("val") if "val" in row else next(iter(row.values())) if row else 0
                except Exception as e:
                    logger.warning(f"Failed to execute KPI query '{title}': {e}")
                    val = 0

                kpi_results.append({
                    "title": title,
                    "value": val,
                    "icon": icon,
                    "format": fmt
                })

        # 2. Fetch Dynamic Charts
        chart_results = []
        raw_charts = dashboard_config.get("charts", [])
        if isinstance(raw_charts, list):
            for item in raw_charts:
                title = item.get("title", "Analytics Chart")
                sql = item.get("sql", "")
                ctype = item.get("chart_type", "bar")
                chart_obj = {"title": title, "chart_type": ctype, "data": []}
                try:
                    if sql:
                        validate_sql(sql)
                        res = execute_query(sql)
                        formatted = generate_chart_data(res, ctype)
                        chart_obj["data"] = formatted.get("data", [])
                        chart_obj["chart_type"] = formatted.get("chart_type", ctype)
                except Exception as e:
                    logger.warning(f"Failed to execute Chart query '{title}': {e}")

                chart_results.append(chart_obj)

        # 3. Retrieve and Execute Compatible Saved Reports (Cap at 10)
        saved_reports_out = []
        try:
            reports = get_compatible_reports(db_type, db_name, schema_hash, current_user["id"])
            # Limit to maximum reports
            active_reports = reports[:MAX_DASHBOARD_REPORTS]
            
            for report in active_reports:
                report_id = report["id"]
                cache_key = f"{report_id}:{schema_hash}:{current_user['id']}"
                now = time.time()
                
                # Check Cache
                if cache_key in _report_cache and (now - _report_cache[cache_key]["timestamp"]) < CACHE_TTL_SECONDS:
                    formatted_chart = _report_cache[cache_key]["chart_data"]
                    logger.debug(f"Using cached result for saved report {report_id}")
                else:
                    # Execute SQL securely with validation
                    sql = report["generated_sql"]
                    try:
                        # Safety check on SQL query
                        validate_sql(sql)
                        
                        exec_start = time.time()
                        raw_result = execute_query(sql)
                        execution_time_ms = int((time.time() - exec_start) * 1000)
                        
                        # Format for Recharts
                        formatted_chart = generate_chart_data(raw_result, report["chart_type"])
                        
                        # Cache the outcome
                        _report_cache[cache_key] = {
                            "timestamp": now,
                            "chart_data": formatted_chart
                        }
                        
                        # Async/background stats logging
                        increment_report_execution(report_id, execution_time_ms)
                    except Exception as exec_err:
                        logger.exception(f"Failed to execute saved report {report_id} ({report['report_name']})")
                        formatted_chart = {
                            "chart_type": report["chart_type"],
                            "data": [],
                            "error": str(exec_err)
                        }

                saved_reports_out.append({
                    "id": report["id"],
                    "report_name": report["report_name"],
                    "question": report["question"],
                    "generated_sql": report["generated_sql"],
                    "chart_type": report["chart_type"],
                    "chart_data": formatted_chart
                })

        except Exception as re_err:
            logger.exception("Failed to fetch saved reports for dashboard")

        return {
            "kpis": kpi_results,
            "charts": chart_results,
            "saved_reports": saved_reports_out,
            "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        }

    except Exception as e:
        logger.exception("Failed to load dashboard summary")
        raise HTTPException(status_code=500, detail=f"Database execution error: {str(e)}")

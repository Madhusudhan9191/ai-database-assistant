"""
Ask V2 Route — LangGraph V2 Agentic Pipeline
==============================================
New endpoint that uses the v2 pipeline with:
- Semantic layer metric resolution
- sqlglot governance validation
- Intent clarification (capped at 2 turns)
- Human approval interrupts for expensive queries
- Business-friendly summarization with follow-up suggestions

The existing /ask endpoint (ask.py) continues to work unchanged.
This endpoint is additive — no breaking changes.

Usage:
    POST /ask/v2  { "question": "What's our denial rate?" }
"""

from fastapi import APIRouter, HTTPException, Depends, Request
import time
import logging
import hashlib
import json
from datetime import datetime, timezone

from app.models.schemas import UserQuestion, QueryResponse
from app.services.auth_service import get_current_user
from app.db.connection_store import active_connection
from app.services.schema_service import get_schema_hash
from app.db.metadata_db import log_security_event
from app.core.rate_limiter import ask_limiter

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/ask/v2")
def ask_question_v2(data: UserQuestion, request: Request, current_user: dict = Depends(get_current_user)):
    """
    Process a natural language question using the LangGraph v2 pipeline.

    Returns richer response than /ask:
    - suggested_followups: 2 follow-up questions
    - resolved_metrics: semantic layer metrics used
    - node_trace: which pipeline nodes ran
    - requires_approval: whether the query needed human approval
    """
    client_ip = request.client.host if request.client else "unknown"

    # Connection guard
    if not active_connection.get("host"):
        raise HTTPException(
            status_code=400,
            detail="No active database connection. Please connect a database first.",
        )

    # Rate limiting
    if ask_limiter.is_rate_limited(client_ip):
        log_security_event(
            event_type="RATE_LIMIT_TRIGGERED",
            username=current_user.get("username", "unknown"),
            client_ip=client_ip,
            details="Rate limit exceeded on /ask/v2 endpoint"
        )
        raise HTTPException(
            status_code=429,
            detail="Too many requests. Maximum 30 queries per minute allowed."
        )

    question = data.question
    start_time = time.time()

    try:
        from app.services.langgraph_pipeline_v2 import run_agentic_pipeline_v2

        # Run the v2 pipeline
        result = run_agentic_pipeline_v2(
            question=question,
            conversation_id=current_user.get("username"),
        )

        execution_time_ms = int((time.time() - start_time) * 1000)

        # Build response
        response_data = {
            "question": question,
            "generated_sql": result.get("sql"),
            "execution_time_ms": execution_time_ms,
            "data": result.get("data"),
            "insights": result.get("insights"),
            "kpis": result.get("kpis"),
            "show_chart": bool(result.get("chart_decision")),
            "chart_type": result.get("chart_decision", {}).get("chart_type") if result.get("chart_decision") else None,
            "chart_data": result.get("chart_data"),
            "explanation": result.get("summary"),

            # V2-specific fields
            "summary": result.get("summary"),
            "suggested_followups": result.get("suggested_followups", []),
            "resolved_metrics": result.get("resolved_metrics", []),
            "node_trace": result.get("node_trace", []),
            "retry_count": result.get("retry_count", 0),
            "error_history": result.get("error_history", []),
            "fallback_used": result.get("fallback_used", False),
            "requires_approval": result.get("requires_approval", False),

            # Pipeline version indicator
            "pipeline_version": "v2",
        }

        # Save to audit log
        try:
            from app.services.history_service import save_query
            chart_type = response_data.get("chart_type", "none")
            row_count = len(result.get("data", [])) if isinstance(result.get("data"), list) else 0
            save_query(
                question=question,
                sql=result.get("sql", ""),
                execution_time_ms=execution_time_ms,
                success=not result.get("fallback_used", False),
                row_count=row_count,
                chart_type=chart_type or "none",
                user_id=current_user["id"],
                repair_attempted=1 if result.get("retry_count", 0) > 0 else 0,
                repaired=1 if result.get("retry_count", 0) > 0 and not result.get("fallback_used") else 0,
            )
        except Exception as save_err:
            logger.warning(f"Failed to save v2 query to audit log: {save_err}")

        from fastapi.encoders import jsonable_encoder
        return jsonable_encoder(response_data)

    except Exception as e:
        execution_time_ms = int((time.time() - start_time) * 1000)
        logger.exception("V2 pipeline failed")

        # Save failure to audit log
        try:
            from app.services.history_service import save_query
            save_query(
                question=question,
                sql="",
                execution_time_ms=execution_time_ms,
                success=False,
                error_message=str(e),
                user_id=current_user["id"],
            )
        except Exception:
            pass

        raise HTTPException(
            status_code=500,
            detail=f"V2 pipeline error: {str(e)}",
        )


@router.get("/ask/v2/health")
def v2_health():
    """Health check for the v2 pipeline — verifies key components load."""
    status = {"pipeline": "unknown", "semantic_layer": "unknown", "governance": "unknown"}

    try:
        from app.services.langgraph_pipeline_v2 import build_graph_v2
        build_graph_v2()
        status["pipeline"] = "ok"
    except Exception as exc:
        status["pipeline"] = f"error: {exc}"

    try:
        from app.semantic.registry import get_semantic_registry
        reg = get_semantic_registry()
        status["semantic_layer"] = f"ok ({len(reg.metrics)} metrics)"
    except Exception as exc:
        status["semantic_layer"] = f"error: {exc}"

    try:
        from app.mcp.governance import GovernanceEngine
        import os
        config_path = os.environ.get("MCP_CONFIG_PATH", "mcp_config.yaml")
        engine = GovernanceEngine.from_config(config_path)
        status["governance"] = f"ok ({len(engine.allowed_tables)} tables)"
    except Exception as exc:
        status["governance"] = f"error: {exc}"

    overall = all(v.startswith("ok") for v in status.values())
    return {"status": "healthy" if overall else "degraded", "components": status}

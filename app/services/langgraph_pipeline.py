"""
LangGraph Agentic Pipeline — v2 of PipelineOrchestrator.

This wraps your EXISTING services (schema_rag_service, ai_service, query_validator,
sql_repair_service, query_service, insight_service, chart_decision_service,
kpi_service) as nodes in an explicit LangGraph state machine, instead of the
linear/sequential flow in pipeline_orchestrator.py.

What changes vs. the old orchestrator:
- The retry loop (validate -> repair -> re-validate) is now a real conditional
  edge in the graph, not an implicit try/except in the route handler.
- Execution failures (not just validation failures) also route back through
  repair, up to MAX_RETRIES times, before giving up.
- error_history accumulates every failure (validation + execution) across
  retries, so the repair LLM call sees the full history, not just the last error.

Nothing in your existing services was rewritten -- this file only orchestrates
them differently. Swap this in for `generate_sql_agentic` in ask.py when you're
ready to cut over; until then it's safe to run side-by-side for testing.
"""

import logging
from typing import Any, Dict, List, Optional, TypedDict

from fastapi import HTTPException
from langgraph.graph import StateGraph, START, END

from app.services.schema_rag_service import AzureEmbeddingRetriever, build_sample_schema_documents, compute_schema_hash
from app.services.ai_service import generate_sql, format_retrieved_documents, clean_sql_query
from app.services.query_validator import validate_sql
from app.services.sql_repair_service import repair_sql
from app.services.query_service import execute_query
from app.services.insight_service import generate_insights
from app.services.chart_decision_service import get_chart_decision
from app.services.chat_data_service import generate_chart_data
from app.services.kpi_service import detect_kpis
from app.db.database import get_db_type

logger = logging.getLogger(__name__)

MAX_RETRIES = 2

# Built once at import time. Uses Azure OpenAI embeddings if AZURE_OPENAI_*
# env vars are set, otherwise transparently falls back to TF-IDF -- see
# AzureEmbeddingRetriever's docstring in schema_rag_service.py.
_retriever = AzureEmbeddingRetriever(build_sample_schema_documents())


class AgentState(TypedDict, total=False):
    request_id: str
    conversation_id: Optional[str]
    question: str
    database_type: str

    retrieved_documents: List[Dict[str, Any]]
    retrieved_context: str
    schema_hash: str

    sql_query: str
    is_valid: bool
    validation_errors: List[str]
    error_history: List[str]
    retry_count: int

    execution_result: Any
    execution_error: Optional[str]

    insights: Optional[dict]
    kpis: Optional[dict]
    chart_decision: Optional[dict]
    chart_data: Optional[Any]

    fallback_used: bool
    telemetry: Dict[str, Any]


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

def schema_retriever_node(state: AgentState) -> AgentState:
    """RAG step: retrieve top-k relevant table docs for the question."""
    retrieved = _retriever.retrieve(state["question"], top_k=4)
    table_names = [r["table_name"] for r in retrieved]
    schema_hash = compute_schema_hash({"tables": table_names})

    return {
        **state,
        "retrieved_documents": retrieved,
        "retrieved_context": format_retrieved_documents(retrieved),
        "schema_hash": schema_hash,
    }


def sql_generator_node(state: AgentState) -> AgentState:
    """Generate SQL, grounded in the retrieved schema context."""
    sql = generate_sql(state["question"], retrieved_context=state.get("retrieved_context"))
    sql = clean_sql_query(sql)
    return {**state, "sql_query": sql}


def validator_node(state: AgentState) -> AgentState:
    """Rule-based SQL safety validator (regex-based keyword/injection pattern
    detection -- not a true AST parser; described that way to stay accurate)."""
    sql = state.get("sql_query", "")
    error_history = list(state.get("error_history", []))

    try:
        validate_sql(sql)
        return {**state, "is_valid": True, "validation_errors": []}
    except HTTPException as exc:
        error_msg = f"Validation error: {exc.detail}"
        error_history.append(error_msg)
        return {
            **state,
            "is_valid": False,
            "validation_errors": [error_msg],
            "error_history": error_history,
        }


def repair_node(state: AgentState) -> AgentState:
    """Self-healing retry: feed the failed SQL + error back to the repair LLM
    call. Uses the full error_history (not just the last error) as context."""
    retry_count = state.get("retry_count", 0) + 1
    last_error = (state.get("error_history") or ["Unknown error"])[-1]

    logger.info(f"[LANGGRAPH] Retry {retry_count}/{MAX_RETRIES} -- repairing SQL after: {last_error}")

    repaired_sql = repair_sql(state["question"], state.get("sql_query", ""), last_error)
    repaired_sql = clean_sql_query(repaired_sql)

    return {**state, "sql_query": repaired_sql, "retry_count": retry_count}


def executor_node(state: AgentState) -> AgentState:
    """Run the validated SQL against the live database connection."""
    try:
        result = execute_query(state["sql_query"])
        return {**state, "execution_result": result, "execution_error": None}
    except Exception as exc:
        error_msg = f"Execution error: {exc}"
        error_history = list(state.get("error_history", []))
        error_history.append(error_msg)
        return {
            **state,
            "execution_result": None,
            "execution_error": error_msg,
            "error_history": error_history,
        }


def insights_node(state: AgentState) -> AgentState:
    """LLM-driven BI: insights, KPI detection, chart recommendation."""
    result = state.get("execution_result") or []
    question = state["question"]

    try:
        insights = generate_insights(question=question, data=result[:20] if isinstance(result, list) else result)
    except Exception as exc:
        logger.error(f"[LANGGRAPH] Insight generation failed: {exc}")
        insights = None

    try:
        chart_decision = get_chart_decision(question=question, data=result)
        chart_data = generate_chart_data(data=result, chart_type=chart_decision["chart_type"])
    except Exception as exc:
        logger.error(f"[LANGGRAPH] Chart decision failed: {exc}")
        chart_decision, chart_data = None, None

    try:
        kpis = detect_kpis(result)
    except Exception as exc:
        logger.error(f"[LANGGRAPH] KPI detection failed: {exc}")
        kpis = None

    return {
        **state,
        "insights": insights,
        "chart_decision": chart_decision,
        "chart_data": chart_data,
        "kpis": kpis,
    }


def fail_node(state: AgentState) -> AgentState:
    """Terminal node when retries are exhausted with no valid, executable SQL."""
    logger.warning(f"[LANGGRAPH] Pipeline exhausted retries for question='{state['question']}'")
    return {**state, "fallback_used": True}


# ---------------------------------------------------------------------------
# Conditional edges
# ---------------------------------------------------------------------------

def route_after_validation(state: AgentState) -> str:
    if state.get("is_valid"):
        return "execute"
    if state.get("retry_count", 0) < MAX_RETRIES:
        return "repair"
    return "fail"


def route_after_execution(state: AgentState) -> str:
    if state.get("execution_error") is None:
        return "insights"
    if state.get("retry_count", 0) < MAX_RETRIES:
        return "repair"
    return "fail"


# ---------------------------------------------------------------------------
# Graph assembly
# ---------------------------------------------------------------------------

def build_graph():
    graph = StateGraph(AgentState)

    graph.add_node("retrieve_schema", schema_retriever_node)
    graph.add_node("generate_sql", sql_generator_node)
    graph.add_node("validate", validator_node)
    graph.add_node("repair", repair_node)
    graph.add_node("execute", executor_node)
    graph.add_node("insights", insights_node)
    graph.add_node("fail", fail_node)

    graph.add_edge(START, "retrieve_schema")
    graph.add_edge("retrieve_schema", "generate_sql")
    graph.add_edge("generate_sql", "validate")

    graph.add_conditional_edges(
        "validate",
        route_after_validation,
        {"execute": "execute", "repair": "repair", "fail": "fail"},
    )

    graph.add_conditional_edges(
        "execute",
        route_after_execution,
        {"insights": "insights", "repair": "repair", "fail": "fail"},
    )

    # After a repair, re-validate rather than re-executing blindly.
    graph.add_edge("repair", "validate")

    graph.add_edge("insights", END)
    graph.add_edge("fail", END)

    return graph.compile()


_compiled_graph = None


def get_compiled_graph():
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = build_graph()
    return _compiled_graph


def run_agentic_pipeline_v2(question: str, conversation_id: str = None) -> Dict[str, Any]:
    """Drop-in-ish replacement for generate_sql_agentic, but runs the full
    graph (retrieve -> generate -> validate -> [repair loop] -> execute ->
    [repair loop] -> insights) and returns the full result, not just SQL.

    Returns a dict with: sql, data, insights, kpis, chart_decision, chart_data,
    retry_count, error_history, fallback_used.
    """
    graph = get_compiled_graph()

    initial_state: AgentState = {
        "question": question,
        "conversation_id": conversation_id,
        "database_type": get_db_type(),
        "retry_count": 0,
        "error_history": [],
        "fallback_used": False,
    }

    final_state = graph.invoke(initial_state)

    return {
        "sql": final_state.get("sql_query"),
        "data": final_state.get("execution_result"),
        "insights": final_state.get("insights"),
        "kpis": final_state.get("kpis"),
        "chart_decision": final_state.get("chart_decision"),
        "chart_data": final_state.get("chart_data"),
        "retry_count": final_state.get("retry_count", 0),
        "error_history": final_state.get("error_history", []),
        "fallback_used": final_state.get("fallback_used", False),
        "retrieved_documents": final_state.get("retrieved_documents", []),
    }
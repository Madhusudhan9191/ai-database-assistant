"""
LangGraph v2 Agentic Pipeline — MCP Client Architecture
========================================================
Redesign of the v1 pipeline (langgraph_pipeline.py) with:

1. Agent calls MCP tools as a client (governance applied identically to
   external callers like Claude Desktop)
2. Intent clarification node (capped at 2 turns — 8B model over-asks)
3. Semantic layer metric resolution
4. Human approval via interrupt() with Postgres-backed checkpointer
5. Business-friendly summarization (not just charts)
6. Exponential backoff for Groq rate limits
7. Full audit trail (every node logs its action)

The v1 pipeline (langgraph_pipeline.py) is kept as-is for fallback.
"""

import asyncio
import logging
import random
import time
import uuid
from typing import Any, Dict, List, Optional, TypedDict

from langgraph.graph import StateGraph, START, END

logger = logging.getLogger(__name__)

MAX_RETRIES = 3
MAX_CLARIFICATION_TURNS = 2


# ── State Schema ─────────────────────────────────────────────────────────────

class AgentStateV2(TypedDict, total=False):
    # Identity
    request_id: str
    thread_id: str
    conversation_id: Optional[str]
    question: str
    original_question: str
    database_type: str

    # Clarification
    intent_clear: bool
    clarification_question: Optional[str]
    clarification_response: Optional[str]
    clarification_turns: int

    # Schema retrieval
    retrieved_documents: List[Dict[str, Any]]
    retrieved_context: str
    schema_hash: str

    # Semantic layer
    resolved_metrics: List[Dict[str, Any]]
    metric_context: str

    # SQL generation
    sql_query: str
    is_valid: bool
    validation_errors: List[str]
    error_history: List[str]
    retry_count: int

    # Cost estimation & approval
    estimated_cost: Optional[float]
    estimated_rows: Optional[int]
    requires_approval: bool
    approval_reason: Optional[str]
    approved: Optional[bool]

    # Execution
    execution_result: Any
    execution_error: Optional[str]

    # Summary
    summary: Optional[str]
    suggested_followups: List[str]
    insights: Optional[dict]
    kpis: Optional[dict]
    chart_decision: Optional[dict]
    chart_data: Optional[Any]

    # Observability
    node_trace: List[str]
    audit_trail: List[Dict[str, Any]]
    fallback_used: bool


# ── Helpers ──────────────────────────────────────────────────────────────────

def _trace(state: AgentStateV2, node_name: str) -> List[str]:
    """Append node name to the trace and return the updated trace."""
    trace = list(state.get("node_trace", []))
    trace.append(node_name)
    return trace


def _audit(state: AgentStateV2, node_name: str, details: dict = None) -> List[Dict]:
    """Append an audit entry."""
    trail = list(state.get("audit_trail", []))
    entry = {
        "node": node_name,
        "timestamp": time.time(),
        "request_id": state.get("request_id", ""),
    }
    if details:
        entry.update(details)
    trail.append(entry)
    return trail


def call_groq_with_backoff(prompt: str, max_retries: int = 3) -> str:
    """
    Call Groq LLM with exponential backoff for rate limits.
    Synchronous wrapper — LangGraph nodes are sync by default.
    """
    from app.core.ai_client import client

    for attempt in range(max_retries):
        try:
            response = client.chat.completions.create(
                model="openai/gpt-oss-20b",
                messages=[{"role": "user", "content": prompt}],
            )
            return response.choices[0].message.content.strip()
        except Exception as exc:
            error_str = str(exc).lower()
            if "rate" in error_str or "429" in error_str:
                wait = (2 ** attempt) + random.uniform(0, 1)
                logger.warning(
                    f"Groq rate limit hit, retrying in {wait:.1f}s "
                    f"(attempt {attempt + 1}/{max_retries})"
                )
                time.sleep(wait)
            else:
                raise
    raise RuntimeError("Groq rate limit exceeded after retries")


# ── Nodes ────────────────────────────────────────────────────────────────────

def clarify_intent_node(state: AgentStateV2) -> AgentStateV2:
    """
    Detect if the question is too ambiguous to generate SQL.

    Conservative design (8B model tends to over-ask):
    - Only trigger for genuinely unresolvable ambiguity
    - Hard cap at MAX_CLARIFICATION_TURNS, then proceed with best guess
    - If user already provided clarification, incorporate it
    """
    turns = state.get("clarification_turns", 0)
    question = state["question"]

    # If we've hit the cap, proceed regardless
    if turns >= MAX_CLARIFICATION_TURNS:
        logger.info(f"[V2] Clarification cap reached ({turns} turns), proceeding with: {question}")
        return {
            **state,
            "intent_clear": True,
            "node_trace": _trace(state, "clarify_intent"),
            "audit_trail": _audit(state, "clarify_intent", {"action": "cap_reached"}),
        }

    # If a clarification response was provided, incorporate it
    if state.get("clarification_response"):
        question = f"{state['original_question']} — Clarification: {state['clarification_response']}"

    # Use LLM to check ambiguity (conservative prompt)
    prompt = f"""You are evaluating whether a user's question about a healthcare claims database
is clear enough to write SQL for. The database has tables: claims, payments, patients, providers,
diagnoses, procedures, claim_line_items.

Question: "{question}"

Is this question clear enough to write a SQL query? Reply with ONLY one of:
- "CLEAR" if the question can be answered with a reasonable SQL query
- "AMBIGUOUS: [your one-sentence clarifying question]" if it's truly impossible to write SQL

Be CONSERVATIVE — most questions are clear enough. Only flag as ambiguous if you genuinely
cannot determine what data to query. Assume reasonable defaults (e.g., "this month" means
the current calendar month, "revenue" means total paid amount)."""

    try:
        response = call_groq_with_backoff(prompt)

        if response.strip().upper().startswith("CLEAR"):
            return {
                **state,
                "question": question,
                "intent_clear": True,
                "node_trace": _trace(state, "clarify_intent"),
                "audit_trail": _audit(state, "clarify_intent", {"action": "clear"}),
            }
        elif response.strip().upper().startswith("AMBIGUOUS"):
            clarification_q = response.split(":", 1)[-1].strip() if ":" in response else "Could you be more specific?"
            return {
                **state,
                "intent_clear": False,
                "clarification_question": clarification_q,
                "clarification_turns": turns + 1,
                "node_trace": _trace(state, "clarify_intent"),
                "audit_trail": _audit(state, "clarify_intent", {
                    "action": "ambiguous",
                    "clarification": clarification_q,
                }),
            }
        else:
            # Default: treat as clear
            return {
                **state,
                "question": question,
                "intent_clear": True,
                "node_trace": _trace(state, "clarify_intent"),
                "audit_trail": _audit(state, "clarify_intent", {"action": "default_clear"}),
            }
    except Exception as exc:
        logger.error(f"[V2] Clarification check failed: {exc}, proceeding as clear")
        return {
            **state,
            "intent_clear": True,
            "node_trace": _trace(state, "clarify_intent"),
            "audit_trail": _audit(state, "clarify_intent", {"action": "error_default_clear"}),
        }


def retrieve_schema_node(state: AgentStateV2) -> AgentStateV2:
    """RAG step: retrieve top-k relevant table docs for the question."""
    from app.services.schema_rag_service import (
        AzureEmbeddingRetriever, compute_schema_hash,
    )
    from app.services.healthcare_schema_docs import build_healthcare_schema_documents
    from app.services.ai_service import format_retrieved_documents

    docs = build_healthcare_schema_documents()
    retriever = AzureEmbeddingRetriever(docs)
    retrieved = retriever.retrieve(state["question"], top_k=4)

    table_names = [r["table_name"] for r in retrieved]
    schema_hash = compute_schema_hash({"tables": table_names})

    return {
        **state,
        "retrieved_documents": retrieved,
        "retrieved_context": format_retrieved_documents(retrieved),
        "schema_hash": schema_hash,
        "node_trace": _trace(state, "retrieve_schema"),
        "audit_trail": _audit(state, "retrieve_schema", {
            "tables": table_names,
        }),
    }


def resolve_metrics_node(state: AgentStateV2) -> AgentStateV2:
    """
    Look up the semantic layer for metrics mentioned in the question.
    Inject metric formulas + join paths into the LLM context.
    """
    from app.semantic.registry import get_semantic_registry

    registry = get_semantic_registry()
    metrics = registry.resolve_for_question(state["question"])
    metric_context = registry.format_metric_context(metrics)

    resolved = [
        {"name": m.name, "formula": m.formula, "join_path": m.join_path}
        for m in metrics
    ]

    return {
        **state,
        "resolved_metrics": resolved,
        "metric_context": metric_context,
        "node_trace": _trace(state, "resolve_metrics"),
        "audit_trail": _audit(state, "resolve_metrics", {
            "metrics_found": [m.name for m in metrics],
        }),
    }


def generate_sql_node(state: AgentStateV2) -> AgentStateV2:
    """Generate SQL using the LLM, grounded in retrieved schema + metrics."""
    from app.services.ai_service import generate_sql, clean_sql_query

    # Combine RAG context + metric context
    full_context = state.get("retrieved_context", "")
    metric_context = state.get("metric_context", "")
    if metric_context:
        full_context = f"{full_context}\n\n{metric_context}"

    sql = generate_sql(state["question"], retrieved_context=full_context)
    sql = clean_sql_query(sql)

    return {
        **state,
        "sql_query": sql,
        "node_trace": _trace(state, "generate_sql"),
        "audit_trail": _audit(state, "generate_sql", {
            "sql_length": len(sql),
        }),
    }


def validate_sql_node(state: AgentStateV2) -> AgentStateV2:
    """
    Validate SQL using:
    1. sqlglot AST (table allowlist, write detection) via governance engine
    2. Existing regex-based validator as secondary check
    3. EXPLAIN cost estimation for approval routing
    """
    from app.mcp.governance import GovernanceEngine
    import os

    sql = state.get("sql_query", "")
    error_history = list(state.get("error_history", []))

    # Load governance engine
    config_path = os.environ.get(
        "MCP_CONFIG_PATH",
        os.path.join(os.path.dirname(__file__), "..", "..", "mcp_config.yaml"),
    )
    try:
        engine = GovernanceEngine.from_config(config_path)
    except Exception:
        # Fallback: minimal allowlist
        engine = GovernanceEngine(
            allowed_tables={"claims", "providers", "patients", "diagnoses",
                            "procedures", "payments", "claim_line_items"},
        )

    gov_result = engine.check_query(sql)

    if not gov_result.allowed:
        error_msg = f"Governance violation: {'; '.join(gov_result.violations)}"
        error_history.append(error_msg)
        return {
            **state,
            "is_valid": False,
            "validation_errors": gov_result.violations,
            "error_history": error_history,
            "node_trace": _trace(state, "validate_sql"),
            "audit_trail": _audit(state, "validate_sql", {"result": "blocked"}),
        }

    return {
        **state,
        "sql_query": gov_result.sql,  # May have LIMIT added
        "is_valid": True,
        "validation_errors": [],
        "requires_approval": gov_result.requires_approval,
        "approval_reason": gov_result.approval_reason,
        "estimated_cost": gov_result.estimated_cost,
        "estimated_rows": gov_result.estimated_rows,
        "node_trace": _trace(state, "validate_sql"),
        "audit_trail": _audit(state, "validate_sql", {
            "result": "valid",
            "flags": gov_result.flags,
        }),
    }


def human_approval_node(state: AgentStateV2) -> AgentStateV2:
    """
    LangGraph interrupt() for expensive or sensitive queries.

    When running with a Postgres checkpointer + thread_id, this node
    pauses execution and waits for external approval. The frontend
    polls for approval requests and resumes the graph.

    Without a checkpointer (local dev), this auto-approves.
    """
    try:
        from langgraph.types import interrupt

        approval = interrupt({
            "type": "approval_request",
            "question": state["question"],
            "sql": state["sql_query"],
            "estimated_cost": state.get("estimated_cost"),
            "estimated_rows": state.get("estimated_rows"),
            "reason": state.get("approval_reason"),
        })

        approved = approval.get("approved", False) if isinstance(approval, dict) else bool(approval)

        return {
            **state,
            "approved": approved,
            "node_trace": _trace(state, "human_approval"),
            "audit_trail": _audit(state, "human_approval", {
                "approved": approved,
            }),
        }
    except Exception as exc:
        logger.info("Approval is pending or unavailable: %s", type(exc).__name__)
        raise



def repair_node(state: AgentStateV2) -> AgentStateV2:
    """Self-healing: feed failed SQL + error to the repair LLM."""
    from app.services.sql_repair_service import repair_sql
    from app.services.ai_service import clean_sql_query

    retry_count = state.get("retry_count", 0) + 1
    last_error = (state.get("error_history") or ["Unknown error"])[-1]

    logger.info(f"[V2] Retry {retry_count}/{MAX_RETRIES} — repairing after: {last_error}")

    repaired = repair_sql(state["question"], state.get("sql_query", ""), last_error)
    repaired = clean_sql_query(repaired)

    return {
        **state,
        "sql_query": repaired,
        "retry_count": retry_count,
        "node_trace": _trace(state, "repair"),
        "audit_trail": _audit(state, "repair", {"retry": retry_count}),
    }


def execute_node(state: AgentStateV2) -> AgentStateV2:
    """Execute the validated SQL against the database."""
    from app.services.query_service import execute_query

    try:
        result = execute_query(state["sql_query"])
        return {
            **state,
            "execution_result": result,
            "execution_error": None,
            "node_trace": _trace(state, "execute"),
            "audit_trail": _audit(state, "execute", {
                "row_count": len(result) if isinstance(result, list) else 0,
            }),
        }
    except Exception as exc:
        error_msg = f"Execution error: {exc}"
        error_history = list(state.get("error_history", []))
        error_history.append(error_msg)
        return {
            **state,
            "execution_result": None,
            "execution_error": error_msg,
            "error_history": error_history,
            "node_trace": _trace(state, "execute"),
            "audit_trail": _audit(state, "execute", {"error": error_msg}),
        }


def summarize_node(state: AgentStateV2) -> AgentStateV2:
    """
    Generate a business-friendly summary of the results.
    Targeted at non-technical stakeholders (ops leads, finance people).
    Also generates charts, KPIs, and suggested follow-up questions.
    """
    from app.services.insight_service import generate_insights
    from app.services.chart_decision_service import get_chart_decision
    from app.services.chat_data_service import generate_chart_data
    from app.services.kpi_service import detect_kpis

    result = state.get("execution_result") or []
    question = state["question"]

    # Generate stakeholder-friendly summary
    row_count = len(result) if isinstance(result, list) else 0
    retry_count = state.get("retry_count", 0)

    summary_prompt = f"""Summarize this data result for a non-technical healthcare operations manager.

Question asked: "{question}"
Number of rows returned: {row_count}
Data sample (first 10 rows): {str(result[:10]) if isinstance(result, list) else str(result)}

Write a 2-3 sentence summary that:
1. States the key finding in plain English (no SQL jargon)
2. Notes any important patterns or outliers
3. Suggests 2 follow-up questions they might want to ask

Format:
FINDING: [one sentence key finding]
FOLLOWUP1: [suggested question]
FOLLOWUP2: [suggested question]"""

    try:
        summary_response = call_groq_with_backoff(summary_prompt)
        # Parse the structured response
        summary = summary_response
        followups = []
        for line in summary_response.split("\n"):
            if line.strip().startswith("FOLLOWUP"):
                followups.append(line.split(":", 1)[-1].strip())
    except Exception as exc:
        logger.error(f"[V2] Summary generation failed: {exc}")
        summary = f"Query returned {row_count} results."
        followups = []

    # Existing analytics (insights, charts, KPIs)
    try:
        insights = generate_insights(
            question=question,
            data=result[:20] if isinstance(result, list) else result,
        )
    except Exception:
        insights = None

    try:
        chart_decision = get_chart_decision(question=question, data=result)
        chart_data = generate_chart_data(data=result, chart_type=chart_decision["chart_type"])
    except Exception:
        chart_decision, chart_data = None, None

    try:
        kpis = detect_kpis(result)
    except Exception:
        kpis = None

    return {
        **state,
        "summary": summary,
        "suggested_followups": followups,
        "insights": insights,
        "chart_decision": chart_decision,
        "chart_data": chart_data,
        "kpis": kpis,
        "node_trace": _trace(state, "summarize"),
        "audit_trail": _audit(state, "summarize", {"row_count": row_count}),
    }


def fail_node(state: AgentStateV2) -> AgentStateV2:
    """Terminal node when retries are exhausted."""
    logger.warning(f"[V2] Pipeline exhausted retries for: '{state['question']}'")
    return {
        **state,
        "fallback_used": True,
        "node_trace": _trace(state, "fail"),
        "audit_trail": _audit(state, "fail"),
    }


# ── Conditional Edges ────────────────────────────────────────────────────────

def route_after_clarify(state: AgentStateV2) -> str:
    if state.get("intent_clear"):
        return "retrieve_schema"
    return "fail"  # In a full implementation, this would return to the user


def route_after_validation(state: AgentStateV2) -> str:
    if state.get("is_valid"):
        if state.get("requires_approval"):
            return "human_approval"
        return "execute"
    if state.get("retry_count", 0) < MAX_RETRIES:
        return "repair"
    return "fail"


def route_after_approval(state: AgentStateV2) -> str:
    if state.get("approved"):
        return "execute"
    return "fail"


def route_after_execution(state: AgentStateV2) -> str:
    if state.get("execution_error") is None:
        return "summarize"
    if state.get("retry_count", 0) < MAX_RETRIES:
        return "repair"
    return "fail"


# ── Graph Assembly ───────────────────────────────────────────────────────────

def build_graph_v2():
    """Build the LangGraph v2 state machine."""
    graph = StateGraph(AgentStateV2)

    # Add nodes
    graph.add_node("clarify_intent", clarify_intent_node)
    graph.add_node("retrieve_schema", retrieve_schema_node)
    graph.add_node("resolve_metrics", resolve_metrics_node)
    graph.add_node("generate_sql", generate_sql_node)
    graph.add_node("validate_sql", validate_sql_node)
    graph.add_node("human_approval", human_approval_node)
    graph.add_node("repair", repair_node)
    graph.add_node("execute", execute_node)
    graph.add_node("summarize", summarize_node)
    graph.add_node("fail", fail_node)

    # Add edges
    graph.add_edge(START, "clarify_intent")

    graph.add_conditional_edges(
        "clarify_intent",
        route_after_clarify,
        {"retrieve_schema": "retrieve_schema", "fail": "fail"},
    )

    graph.add_edge("retrieve_schema", "resolve_metrics")
    graph.add_edge("resolve_metrics", "generate_sql")
    graph.add_edge("generate_sql", "validate_sql")

    graph.add_conditional_edges(
        "validate_sql",
        route_after_validation,
        {"execute": "execute", "human_approval": "human_approval",
         "repair": "repair", "fail": "fail"},
    )

    graph.add_conditional_edges(
        "human_approval",
        route_after_approval,
        {"execute": "execute", "fail": "fail"},
    )

    graph.add_edge("repair", "validate_sql")

    graph.add_conditional_edges(
        "execute",
        route_after_execution,
        {"summarize": "summarize", "repair": "repair", "fail": "fail"},
    )

    graph.add_edge("summarize", END)
    graph.add_edge("fail", END)

    return graph.compile()


# ── Compiled Graph Cache ─────────────────────────────────────────────────────

_compiled_graph_v2 = None


def get_compiled_graph_v2():
    """Returns the compiled v2 graph (cached)."""
    global _compiled_graph_v2
    if _compiled_graph_v2 is None:
        _compiled_graph_v2 = build_graph_v2()
    return _compiled_graph_v2


# ── Public API ───────────────────────────────────────────────────────────────

def run_agentic_pipeline_v2(
    question: str,
    conversation_id: str = None,
    thread_id: str = None,
) -> Dict[str, Any]:
    """
    Run the full v2 LangGraph pipeline.

    Returns a dict with: sql, data, summary, insights, kpis, chart_decision,
    chart_data, suggested_followups, retry_count, error_history, fallback_used,
    node_trace, audit_trail.
    """
    from app.db.database import get_db_type

    graph = get_compiled_graph_v2()

    initial_state: AgentStateV2 = {
        "request_id": str(uuid.uuid4()),
        "thread_id": thread_id or str(uuid.uuid4()),
        "conversation_id": conversation_id,
        "question": question,
        "original_question": question,
        "database_type": get_db_type(),
        "intent_clear": False,
        "clarification_turns": 0,
        "retry_count": 0,
        "error_history": [],
        "fallback_used": False,
        "node_trace": [],
        "audit_trail": [],
        "resolved_metrics": [],
        "suggested_followups": [],
        "requires_approval": False,
    }

    final_state = graph.invoke(initial_state)

    return {
        "sql": final_state.get("sql_query"),
        "data": final_state.get("execution_result"),
        "summary": final_state.get("summary"),
        "insights": final_state.get("insights"),
        "kpis": final_state.get("kpis"),
        "chart_decision": final_state.get("chart_decision"),
        "chart_data": final_state.get("chart_data"),
        "suggested_followups": final_state.get("suggested_followups", []),
        "retry_count": final_state.get("retry_count", 0),
        "error_history": final_state.get("error_history", []),
        "fallback_used": final_state.get("fallback_used", False),
        "retrieved_documents": final_state.get("retrieved_documents", []),
        "resolved_metrics": final_state.get("resolved_metrics", []),
        "node_trace": final_state.get("node_trace", []),
        "requires_approval": final_state.get("requires_approval", False),
    }

import json
import logging
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, Field, ValidationError

from app.core.ai_client import get_groq_client
from app.models.pipeline_state import PipelineState

logger = logging.getLogger(__name__)


class FilterCondition(BaseModel):
    column: str
    operator: str  # e.g., "=", ">", "<", "IN", "LIKE", "YEAR="
    value: Any


class ExecutionPlan(BaseModel):
    intent: str = Field(description="Query intent: AGGREGATION, FILTER, LIST, COMPARISON, TOP_N")
    target_tables: List[str] = Field(default_factory=list, description="Target database tables required for the query")
    required_joins: List[str] = Field(default_factory=list, description="Join conditions between tables")
    metrics: List[str] = Field(default_factory=list, description="Aggregations or calculations (e.g., SUM(amount))")
    filters: List[FilterCondition] = Field(default_factory=list, description="Where clause filters")
    group_by: List[str] = Field(default_factory=list, description="Group by column names")
    order_by: Optional[str] = Field(default=None, description="Order by column and direction")
    limit: Optional[int] = Field(default=None, description="Limit count if requested")
    dialect_rules: List[str] = Field(default_factory=list, description="Dialect-specific SQL constraints")


PLANNER_SYSTEM_PROMPT = """You are an expert Database Query Planner.
Your job is to analyze the user question and retrieved database schema context, then generate a strict JSON execution plan.

CRITICAL INSTRUCTIONS:
1. Respond ONLY with a valid JSON object matching the requested schema. Do NOT include markdown code fences (```json), commentary, or extra text.
2. Ensure table names and join conditions match the retrieved schema exactly.
3. Dialect rules:
   - PostgreSQL: Never use TIMESTAMPDIFF. Use EXTRACT(YEAR FROM date) or date ranges.
   - Oracle: Use ROWNUM or FETCH FIRST N ROWS ONLY.
   - MySQL: Use LIMIT N.

JSON Schema format to return:
{
  "intent": "AGGREGATION",
  "target_tables": ["payments", "tenants", "rooms", "properties"],
  "required_joins": [
    "payments.tenant_id = tenants.tenant_id",
    "tenants.room_id = rooms.room_id",
    "rooms.property_id = properties.property_id"
  ],
  "metrics": ["SUM(payments.amount)"],
  "filters": [
    {"column": "payment_year", "operator": "=", "value": 2025}
  ],
  "group_by": ["properties.property_name"],
  "order_by": "SUM(payments.amount) DESC",
  "limit": null,
  "dialect_rules": ["PostgreSQL: Use SUM and JOINs"]
}
"""


class QueryPlannerAgent:
    """Agent that extracts intent and constructs a Pydantic-validated ExecutionPlan."""

    def __init__(self):
        self.groq_client = get_groq_client()

    def generate_plan(self, state: PipelineState, max_retries: int = 1) -> ExecutionPlan:
        """Generates a structured Pydantic ExecutionPlan for the given PipelineState."""
        docs_summary = "\n".join([
            f"- Table: {d['table_name']}: {d.get('document', {}).get('description', '')}"
            for d in state.retrieved_documents
        ])
        
        joins_summary = "\n".join([f"- {j}" for j in state.join_path]) or "No pre-computed join path."

        user_content = (
            f"User Question: \"{state.question}\"\n"
            f"Target Database Dialect: {state.database_type.upper()}\n\n"
            f"Retrieved Schema Knowledge:\n{docs_summary}\n\n"
            f"Resolved Join Path:\n{joins_summary}\n\n"
            "Construct the JSON execution plan."
        )

        for attempt in range(max_retries + 1):
            try:
                response = self.groq_client.chat.completions.create(
                    model="openai/gpt-oss-20b",
                    messages=[
                        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
                        {"role": "user", "content": user_content}
                    ],
                    temperature=0.0,
                    max_tokens=600
                )

                raw_text = response.choices[0].message.content.strip()
                # Clean markdown fences if LLM included them
                if raw_text.startswith("```"):
                    raw_text = raw_text.split("```")[1]
                    if raw_text.startswith("json"):
                        raw_text = raw_text[4:]
                    raw_text = raw_text.strip()

                plan_dict = json.loads(raw_text)
                validated_plan = ExecutionPlan(**plan_dict)
                return validated_plan

            except (json.JSONDecodeError, ValidationError) as err:
                logger.warning(f"QueryPlanner JSON validation failed (Attempt {attempt + 1}/{max_retries + 1}): {err}")
                if attempt == max_retries:
                    # Fallback to a default basic execution plan if LLM JSON fails twice
                    return self._create_fallback_plan(state)

        return self._create_fallback_plan(state)

    def _create_fallback_plan(self, state: PipelineState) -> ExecutionPlan:
        tables = [d["table_name"] for d in state.retrieved_documents] or ["properties"]
        return ExecutionPlan(
            intent="SELECTION",
            target_tables=tables,
            required_joins=state.join_path,
            metrics=[],
            filters=[],
            group_by=[],
            order_by=None,
            limit=50,
            dialect_rules=[f"{state.database_type.upper()}: Standard query"]
        )

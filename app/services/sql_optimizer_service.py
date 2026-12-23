import re
import logging
from typing import List, Dict, Any, Tuple, Optional
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class OptimizationResult(BaseModel):
    original_sql: str
    optimized_sql: str
    is_valid: bool = True
    optimizations_applied: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class SQLOptimizerAgent:
    """Agent that performs AST-like static analysis and dialect optimization on generated SQL queries."""

    def optimize(self, sql: str, database_type: str = "postgres") -> OptimizationResult:
        if not sql:
            return OptimizationResult(original_sql="", optimized_sql="", is_valid=False, warnings=["Empty SQL string."])

        db_type = database_type.lower()
        working_sql = sql.strip().rstrip(";").strip()
        applied: List[str] = []
        warns: List[str] = []

        # Rule 1: Check dialect prohibited syntax (e.g. TIMESTAMPDIFF on PostgreSQL)
        if db_type == "postgres" and "timestampdiff" in working_sql.lower():
            warns.append("PostgreSQL does not support TIMESTAMPDIFF(). Use EXTRACT or AGE().")

        # Rule 2: Clean up redundant whitespace or trailing semicolons
        cleaned_sql = re.sub(r"\s+", " ", working_sql).strip()
        if cleaned_sql != working_sql:
            applied.append("Normalized whitespace formatting")
            working_sql = cleaned_sql

        # Rule 3: Detect missing GROUP BY when aggregations are paired with columns
        sql_lower = working_sql.lower()
        has_aggregates = any(fn in sql_lower for fn in ["sum(", "count(", "avg(", "min(", "max("])
        has_group_by = "group by" in sql_lower

        if has_aggregates and "select " in sql_lower:
            select_part = sql_lower.split("from")[0].replace("select ", "").strip()
            cols = [c.strip() for c in select_part.split(",")]
            unaggregated_cols = [c for c in cols if not any(fn in c for fn in ["sum(", "count(", "avg(", "min(", "max("])]

            if unaggregated_cols and not has_group_by:
                warns.append(f"Aggregate query selects non-aggregated columns {unaggregated_cols} without GROUP BY clause.")

        # Rule 4: Add dialect statement terminator convention
        final_sql = working_sql + ";"

        return OptimizationResult(
            original_sql=sql,
            optimized_sql=final_sql,
            is_valid=len(warns) == 0,
            optimizations_applied=applied,
            warnings=warns
        )

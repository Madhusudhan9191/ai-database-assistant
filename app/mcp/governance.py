"""
MCP Governance Engine
=====================
Multi-layer governance for all database access through the MCP server.

Enforcement layers (defense in depth):
  1. DB-Level: ai_readonly Postgres role (SELECT-only, read-only txn, 30s timeout)
  2. Application-Level: sqlglot AST parsing (table allowlist, write detection)
  3. Cost-Level: EXPLAIN estimate (approval threshold for expensive queries)
  4. Row-Level: Automatic LIMIT enforcement
  5. PII-Level: Column value masking in results

The DB-level enforcement (layer 1) is the last resort — even if this Python
code has a bug, Postgres will reject write operations.
"""

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml
import sqlglot
from sqlglot import exp

logger = logging.getLogger(__name__)


@dataclass
class GovernanceResult:
    """Result of a governance check on a SQL query."""
    allowed: bool
    sql: str                           # Possibly modified SQL (with LIMIT added)
    violations: List[str] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)  # Informational: "row_limit_applied", "pii_masked"
    requires_approval: bool = False
    approval_reason: Optional[str] = None
    estimated_cost: Optional[float] = None
    estimated_rows: Optional[int] = None


@dataclass
class CostEstimate:
    """Result of EXPLAIN cost estimation."""
    total_cost: float
    estimated_rows: int
    plan_summary: str


class GovernanceEngine:
    """
    Validates and governs SQL queries before execution.

    Usage:
        engine = GovernanceEngine.from_config("mcp_config.yaml")
        result = engine.check_query(sql, db_connection)
        if not result.allowed:
            raise PermissionError(result.violations)
        if result.requires_approval:
            # Route to human approval
        # Execute result.sql (may have LIMIT added)
    """

    def __init__(
        self,
        allowed_tables: Set[str],
        max_rows: int = 1000,
        query_timeout_seconds: int = 30,
        cost_threshold: float = 50000.0,
        pii_columns: Optional[Dict[str, str]] = None,
    ):
        self.allowed_tables = {t.lower() for t in allowed_tables}
        self.max_rows = max_rows
        self.query_timeout_seconds = query_timeout_seconds
        self.cost_threshold = cost_threshold
        self.pii_columns = pii_columns or {}

    @classmethod
    def from_config(cls, config_path: str) -> "GovernanceEngine":
        """Load governance settings from a YAML config file."""
        with open(config_path, "r", encoding="utf-8") as f:
            config = yaml.safe_load(f)

        gov = config.get("governance", {})
        return cls(
            allowed_tables=set(gov.get("allowed_tables", [])),
            max_rows=gov.get("max_rows", 1000),
            query_timeout_seconds=gov.get("query_timeout_seconds", 30),
            cost_threshold=gov.get("cost_threshold", 50000.0),
            pii_columns=gov.get("pii_columns", {}),
        )

    def check_query(self, sql: str, db_connection=None) -> GovernanceResult:
        """
        Run all governance checks on a SQL query.

        Args:
            sql: The SQL query to validate
            db_connection: Optional DB connection for EXPLAIN cost estimation

        Returns:
            GovernanceResult with allowed/denied status, flags, and possibly modified SQL
        """
        violations = []
        flags = []
        modified_sql = sql.strip()

        # ── Layer 2: sqlglot AST Validation ───────────────────────────────
        ast_result = self._check_ast(modified_sql)
        if ast_result.violations:
            return GovernanceResult(
                allowed=False,
                sql=modified_sql,
                violations=ast_result.violations,
            )
        flags.extend(ast_result.flags)

        # ── Layer 4: Row Limit Enforcement ────────────────────────────────
        modified_sql, limit_applied = self._enforce_row_limit(modified_sql)
        if limit_applied:
            flags.append("row_limit_applied")

        # ── Layer 3: Cost Estimation (if DB connection available) ─────────
        requires_approval = False
        approval_reason = None
        estimated_cost = None
        estimated_rows = None

        if db_connection:
            try:
                cost_est = self._estimate_cost(modified_sql, db_connection)
                estimated_cost = cost_est.total_cost
                estimated_rows = cost_est.estimated_rows

                if cost_est.total_cost > self.cost_threshold:
                    requires_approval = True
                    approval_reason = (
                        f"Query estimated cost ({cost_est.total_cost:,.0f}) exceeds "
                        f"threshold ({self.cost_threshold:,.0f}). "
                        f"Estimated rows: {cost_est.estimated_rows:,}."
                    )
                    flags.append("high_cost_query")
            except Exception as exc:
                logger.warning(f"EXPLAIN cost estimation failed: {exc}")

        # ── Check for PII columns in SELECT ───────────────────────────────
        pii_detected = self._detect_pii_columns(modified_sql)
        if pii_detected:
            flags.append("pii_columns_detected")
            flags.extend([f"pii:{col}" for col in pii_detected])

        return GovernanceResult(
            allowed=True,
            sql=modified_sql,
            violations=[],
            flags=flags,
            requires_approval=requires_approval,
            approval_reason=approval_reason,
            estimated_cost=estimated_cost,
            estimated_rows=estimated_rows,
        )

    def _check_ast(self, sql: str) -> GovernanceResult:
        """
        Parse SQL into AST using sqlglot and validate:
        1. Only SELECT/WITH statements allowed
        2. All referenced tables must be in the allowlist
        3. No write operations (INSERT, UPDATE, DELETE, DROP, etc.)
        """
        violations = []
        flags = []

        try:
            parsed = sqlglot.parse(sql, read="postgres")
        except sqlglot.errors.ParseError as exc:
            return GovernanceResult(
                allowed=False,
                sql=sql,
                violations=[f"SQL parse error: {exc}"],
            )

        if not parsed:
            return GovernanceResult(
                allowed=False,
                sql=sql,
                violations=["Empty or unparseable SQL"],
            )

        for statement in parsed:
            if statement is None:
                continue

            # Check statement type — only SELECT allowed
            stmt_type = type(statement).__name__
            if not isinstance(statement, (exp.Select, exp.Union, exp.Intersect, exp.Except)):
                # Check if it's a CTE (WITH ... SELECT)
                if isinstance(statement, exp.Query):
                    pass  # CTEs are fine
                else:
                    violations.append(
                        f"Forbidden statement type: {stmt_type}. Only SELECT queries are allowed."
                    )
                    continue

            # Check for write operations anywhere in the AST
            write_types = (
                exp.Insert, exp.Update, exp.Delete, exp.Drop,
                exp.Create, exp.Alter, exp.Command,
            )
            for node in statement.walk():
                if isinstance(node, write_types):
                    violations.append(
                        f"Write operation detected: {type(node).__name__}. "
                        f"This system is read-only."
                    )

            # Extract ALL table references (including inside CTEs and subqueries)
            cte_names = set()
            for cte in statement.find_all(exp.CTE):
                if cte.alias:
                    cte_names.add(cte.alias.lower())

            for table in statement.find_all(exp.Table):
                table_name = table.name.lower()

                # Skip CTE references (they're virtual tables, not physical)
                if table_name in cte_names:
                    continue

                # Skip if it has a catalog/schema (system tables like pg_catalog.pg_tables)
                if table.db:
                    violations.append(
                        f"Access to schema-qualified table '{table.db}.{table_name}' is not allowed. "
                        f"Only allowlisted tables may be queried."
                    )
                    continue

                if table_name not in self.allowed_tables:
                    violations.append(
                        f"Table '{table_name}' is not in the allowlist. "
                        f"Allowed tables: {', '.join(sorted(self.allowed_tables))}"
                    )

        # Check for dangerous functions
        dangerous_functions = {
            "pg_sleep", "sleep", "benchmark", "load_file",
            "pg_read_file", "pg_ls_dir", "dbms_pipe",
        }
        sql_lower = sql.lower()
        for func in dangerous_functions:
            if re.search(rf"\b{func}\s*\(", sql_lower):
                violations.append(f"Dangerous function '{func}' is not allowed.")

        return GovernanceResult(
            allowed=len(violations) == 0,
            sql=sql,
            violations=violations,
            flags=flags,
        )

    def _enforce_row_limit(self, sql: str) -> Tuple[str, bool]:
        """
        If the query doesn't already have a LIMIT clause, wrap it to enforce
        the max_rows limit.

        Returns (modified_sql, was_limit_applied).
        """
        try:
            parsed = sqlglot.parse_one(sql, read="postgres")

            # Check if there's already a LIMIT
            limit_node = parsed.find(exp.Limit)
            if limit_node:
                # There's already a LIMIT — check if it exceeds our max
                limit_val = limit_node.expression
                if isinstance(limit_val, exp.Literal):
                    try:
                        current_limit = int(limit_val.this)
                        if current_limit > self.max_rows:
                            # Replace with our max
                            limit_node.set("expression", exp.Literal.number(self.max_rows))
                            return parsed.sql(dialect="postgres"), True
                    except (ValueError, TypeError):
                        pass
                return sql, False

            # No LIMIT — wrap the query
            wrapped = f"SELECT * FROM ({sql}) _gov_limited LIMIT {self.max_rows}"
            return wrapped, True

        except Exception as exc:
            logger.warning(f"Row limit enforcement failed (using fallback): {exc}")
            # Fallback: simple string append if parsing fails
            if "limit" not in sql.lower():
                return f"{sql.rstrip(';')} LIMIT {self.max_rows}", True
            return sql, False

    def _estimate_cost(self, sql: str, db_connection) -> CostEstimate:
        """
        Run EXPLAIN (without ANALYZE — never executes the query) to get
        the Postgres planner's cost estimate.
        """
        cursor = db_connection.cursor()
        try:
            cursor.execute(f"EXPLAIN (FORMAT JSON) {sql}")
            plan_json = cursor.fetchone()[0]

            if isinstance(plan_json, list) and len(plan_json) > 0:
                plan = plan_json[0].get("Plan", {})
            elif isinstance(plan_json, dict):
                plan = plan_json.get("Plan", {})
            else:
                plan = {}

            total_cost = plan.get("Total Cost", 0.0)
            estimated_rows = plan.get("Plan Rows", 0)
            node_type = plan.get("Node Type", "unknown")

            return CostEstimate(
                total_cost=total_cost,
                estimated_rows=estimated_rows,
                plan_summary=f"{node_type}, cost={total_cost:.1f}, rows={estimated_rows}",
            )
        finally:
            cursor.close()

    def _detect_pii_columns(self, sql: str) -> List[str]:
        """
        Detect if the query SELECTs any PII columns defined in the config.
        Returns a list of matched PII column names.
        """
        detected = []
        sql_lower = sql.lower()

        for pii_col_spec in self.pii_columns:
            # pii_col_spec is like "patients.date_of_birth"
            parts = pii_col_spec.split(".")
            col_name = parts[-1].lower() if parts else ""
            if col_name and col_name in sql_lower:
                detected.append(pii_col_spec)

        return detected

    def mask_pii_in_results(
        self, results: List[Dict[str, Any]], columns: List[str]
    ) -> List[Dict[str, Any]]:
        """
        Mask PII column values in query results.

        Masking strategies:
        - mask_year_only: 1985-03-15 → 1985-01-01
        - mask_last_3: 90210 → 902XX
        - hash_or_initial: "John" → "J."
        """
        if not results or not self.pii_columns:
            return results

        # Build column-name → masking-strategy map
        mask_map: Dict[str, str] = {}
        for pii_spec, strategy in self.pii_columns.items():
            col_name = pii_spec.split(".")[-1].lower()
            mask_map[col_name] = strategy

        # Apply masking
        masked_results = []
        for row in results:
            masked_row = dict(row)
            for col_name, value in row.items():
                strategy = mask_map.get(col_name.lower())
                if strategy and value is not None:
                    masked_row[col_name] = self._apply_mask(value, strategy)
            masked_results.append(masked_row)

        return masked_results

    def _apply_mask(self, value: Any, strategy: str) -> Any:
        """Apply a masking strategy to a single value."""
        str_value = str(value)

        if strategy == "mask_year_only":
            # 1985-03-15 → 1985-01-01
            match = re.match(r"(\d{4})-\d{2}-\d{2}", str_value)
            if match:
                return f"{match.group(1)}-01-01"
            return str_value

        elif strategy == "mask_last_3":
            # 90210 → 902XX
            if len(str_value) >= 3:
                return str_value[:-3] + "XXX"
            return "XXX"

        elif strategy == "hash_or_initial":
            # "John" → "J."
            if str_value:
                return f"{str_value[0].upper()}."
            return "*"

        return str_value

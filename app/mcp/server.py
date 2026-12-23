"""
MCP Server — Governed Database Tools
=====================================
Exposes healthcare claims database as MCP tools with governance enforcement.

Architecture:
    This is the governed tool layer. Two consumers:
    1. LangGraph agent (calls as MCP client via agent_mcp_client.py)
    2. Claude Desktop (calls directly via stdio or Streamable HTTP)

    Governance is written once here, applied identically to both consumers.

Transports:
    - stdio: for local dev and Claude Desktop (no auth)
    - Streamable HTTP: for production / remote access (JWT auth)

Usage:
    # stdio (local dev / Claude Desktop)
    python -m app.mcp.server --transport stdio

    # Streamable HTTP (production)
    python -m app.mcp.server --transport http --port 8080
"""

import argparse
import asyncio
import json
import logging
import os
import sys
from typing import Any

import psycopg2
from mcp.server import Server
from mcp.types import Tool, TextContent

from app.mcp.governance import GovernanceEngine

logger = logging.getLogger(__name__)

# ── Database Connection ──────────────────────────────────────────────────────

def get_readonly_connection():
    """
    Returns a connection using the ai_readonly role.
    This role has SELECT-only grants, read-only transactions, and 30s timeout
    enforced at the Postgres level.
    """
    return psycopg2.connect(
        host=os.environ.get("HC_DB_HOST", os.environ.get("DB_HOST", "localhost")),
        port=os.environ.get("HC_DB_PORT", os.environ.get("DB_PORT", "5432")),
        database=os.environ.get("HC_DB_NAME", "healthcare_claims"),
        user=os.environ.get("HC_DB_USER", "ai_readonly"),
        password=os.environ.get("HC_DB_PASSWORD", "readonly_secure_pw_change_me"),
    )


# ── Governance Engine ────────────────────────────────────────────────────────

_config_path = os.path.join(os.path.dirname(__file__), "..", "..", "mcp_config.yaml")
_governance = GovernanceEngine.from_config(
    os.environ.get("MCP_CONFIG_PATH", _config_path)
)


# ── MCP Server Setup ─────────────────────────────────────────────────────────

server = Server("ai-db-assistant")


@server.list_tools()
async def list_tools() -> list[Tool]:
    """Register all MCP tools."""
    return [
        Tool(
            name="list_tables",
            description=(
                "List all tables in the healthcare claims database with row counts. "
                "Only tables in the governance allowlist are returned."
            ),
            inputSchema={
                "type": "object",
                "properties": {},
                "required": [],
            },
        ),
        Tool(
            name="describe_schema",
            description=(
                "Get the schema (columns, types, primary keys, foreign keys) for a specific table. "
                "Only allowlisted tables can be described."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "table_name": {
                        "type": "string",
                        "description": "Name of the table to describe",
                    }
                },
                "required": ["table_name"],
            },
        ),
        Tool(
            name="run_readonly_query",
            description=(
                "Execute a read-only SQL query against the healthcare claims database. "
                "The query must be a SELECT statement. Only allowlisted tables may be queried. "
                "Results are limited to 1000 rows. PII columns are masked. "
                "Expensive queries may require human approval."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": "The SQL SELECT query to execute",
                    }
                },
                "required": ["sql"],
            },
        ),
        Tool(
            name="explain_query",
            description=(
                "Get a plain-English explanation of what a SQL query does, "
                "without executing it."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "sql": {
                        "type": "string",
                        "description": "The SQL query to explain",
                    }
                },
                "required": ["sql"],
            },
        ),
        Tool(
            name="get_metric_definition",
            description=(
                "Look up a business metric definition from the semantic layer. "
                "Returns the SQL formula, join path, and description for metrics like "
                "'denial_rate', 'total_paid_amount', 'average_days_to_payment', etc."
            ),
            inputSchema={
                "type": "object",
                "properties": {
                    "metric_name": {
                        "type": "string",
                        "description": (
                            "Name of the metric to look up. Examples: "
                            "'denial_rate', 'total_paid_amount', 'net_reimbursement', "
                            "'average_days_to_payment', 'claim_approval_rate'"
                        ),
                    }
                },
                "required": ["metric_name"],
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    """Route tool calls to implementations with governance enforcement."""
    try:
        if name == "list_tables":
            return await _tool_list_tables()
        elif name == "describe_schema":
            return await _tool_describe_schema(arguments["table_name"])
        elif name == "run_readonly_query":
            return await _tool_run_readonly_query(arguments["sql"])
        elif name == "explain_query":
            return await _tool_explain_query(arguments["sql"])
        elif name == "get_metric_definition":
            return await _tool_get_metric_definition(arguments["metric_name"])
        else:
            return [TextContent(type="text", text=f"Unknown tool: {name}")]
    except Exception as exc:
        logger.exception(f"Tool '{name}' failed: {exc}")
        return [TextContent(type="text", text=f"Error: {exc}")]


# ── Tool Implementations ─────────────────────────────────────────────────────

async def _tool_list_tables() -> list[TextContent]:
    """List allowlisted tables with row counts."""
    conn = get_readonly_connection()
    try:
        cursor = conn.cursor()
        tables = []
        for table in sorted(_governance.allowed_tables):
            try:
                cursor.execute(
                    "SELECT COUNT(*) FROM information_schema.tables "
                    "WHERE table_schema = 'public' AND table_name = %s",
                    (table,),
                )
                exists = cursor.fetchone()[0] > 0
                if not exists:
                    continue

                cursor.execute(f"SELECT COUNT(*) FROM {table}")
                count = cursor.fetchone()[0]
                tables.append({"table": table, "row_count": count})
            except Exception as exc:
                tables.append({"table": table, "error": str(exc)})

        cursor.close()
        return [TextContent(type="text", text=json.dumps(tables, indent=2))]
    finally:
        conn.close()


async def _tool_describe_schema(table_name: str) -> list[TextContent]:
    """Describe schema for an allowlisted table."""
    table_lower = table_name.lower()
    if table_lower not in _governance.allowed_tables:
        return [TextContent(
            type="text",
            text=f"Table '{table_name}' is not in the allowlist. "
                 f"Allowed tables: {', '.join(sorted(_governance.allowed_tables))}",
        )]

    conn = get_readonly_connection()
    try:
        cursor = conn.cursor()

        # Columns
        cursor.execute("""
            SELECT column_name, data_type, is_nullable, column_default,
                   character_maximum_length, numeric_precision
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            ORDER BY ordinal_position
        """, (table_lower,))
        columns = [
            {
                "name": row[0],
                "type": row[1],
                "nullable": row[2] == "YES",
                "default": row[3],
                "max_length": row[4],
                "precision": row[5],
            }
            for row in cursor.fetchall()
        ]

        # Primary keys
        cursor.execute("""
            SELECT kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
            WHERE tc.table_name = %s
              AND tc.constraint_type = 'PRIMARY KEY'
        """, (table_lower,))
        pks = [row[0] for row in cursor.fetchall()]

        # Foreign keys
        cursor.execute("""
            SELECT kcu.column_name,
                   ccu.table_name AS foreign_table,
                   ccu.column_name AS foreign_column
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
            JOIN information_schema.constraint_column_usage ccu
              ON tc.constraint_name = ccu.constraint_name
            WHERE tc.table_name = %s
              AND tc.constraint_type = 'FOREIGN KEY'
        """, (table_lower,))
        fks = [
            {
                "column": row[0],
                "references_table": row[1],
                "references_column": row[2],
            }
            for row in cursor.fetchall()
        ]

        # Check constraints (for enum-like values)
        cursor.execute("""
            SELECT constraint_name, check_clause
            FROM information_schema.check_constraints
            WHERE constraint_name IN (
                SELECT constraint_name
                FROM information_schema.table_constraints
                WHERE table_name = %s AND constraint_type = 'CHECK'
            )
        """, (table_lower,))
        checks = [
            {"name": row[0], "clause": row[1]}
            for row in cursor.fetchall()
        ]

        cursor.close()

        schema = {
            "table": table_lower,
            "columns": columns,
            "primary_keys": pks,
            "foreign_keys": fks,
            "check_constraints": checks,
        }

        return [TextContent(type="text", text=json.dumps(schema, indent=2, default=str))]
    finally:
        conn.close()


async def _tool_run_readonly_query(sql: str) -> list[TextContent]:
    """Execute a governed read-only query."""
    conn = get_readonly_connection()
    try:
        # Run governance checks
        gov_result = _governance.check_query(sql, db_connection=conn)

        if not gov_result.allowed:
            return [TextContent(
                type="text",
                text=json.dumps({
                    "error": "Query blocked by governance",
                    "violations": gov_result.violations,
                }, indent=2),
            )]

        if gov_result.requires_approval:
            return [TextContent(
                type="text",
                text=json.dumps({
                    "status": "approval_required",
                    "reason": gov_result.approval_reason,
                    "estimated_cost": gov_result.estimated_cost,
                    "estimated_rows": gov_result.estimated_rows,
                    "sql": gov_result.sql,
                    "governance_flags": gov_result.flags,
                }, indent=2),
            )]

        # Execute with the governed SQL (may have LIMIT added)
        cursor = conn.cursor()
        cursor.execute(gov_result.sql)

        # Fetch column names
        col_names = [desc[0] for desc in cursor.description] if cursor.description else []

        # Fetch rows as dicts
        rows = cursor.fetchall()
        results = [dict(zip(col_names, row)) for row in rows]

        # Apply PII masking
        results = _governance.mask_pii_in_results(results, col_names)

        cursor.close()

        response = {
            "data": results,
            "row_count": len(results),
            "columns": col_names,
            "governance_flags": gov_result.flags,
        }

        return [TextContent(
            type="text",
            text=json.dumps(response, indent=2, default=str),
        )]
    finally:
        conn.close()


async def _tool_explain_query(sql: str) -> list[TextContent]:
    """Generate a plain-English explanation of a SQL query."""
    from app.services.explanation_service import explain_query

    try:
        explanation = explain_query(sql, "Explain this query")
        return [TextContent(type="text", text=explanation)]
    except Exception as exc:
        return [TextContent(
            type="text",
            text=f"Failed to generate explanation: {exc}",
        )]


async def _tool_get_metric_definition(metric_name: str) -> list[TextContent]:
    """Look up a metric from the semantic layer."""
    from app.semantic.registry import get_semantic_registry

    registry = get_semantic_registry()
    metric = registry.get_metric(metric_name)

    if not metric:
        # Try glossary lookup
        all_metrics = registry.get_all_metrics()
        available = [m.name for m in all_metrics]
        return [TextContent(
            type="text",
            text=json.dumps({
                "error": f"Metric '{metric_name}' not found",
                "available_metrics": available,
            }, indent=2),
        )]

    return [TextContent(
        type="text",
        text=json.dumps({
            "name": metric.name,
            "description": metric.description,
            "formula": metric.formula,
            "tables": metric.tables,
            "join_path": metric.join_path,
            "alias_map": metric.alias_map,
            "aggregation": metric.aggregation,
            "unit": metric.unit,
        }, indent=2),
    )]


# ── Entry Point ──────────────────────────────────────────────────────────────

async def run_stdio():
    """Run the MCP server with stdio transport."""
    from mcp.server.stdio import stdio_server

    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


async def run_http(port: int = 8080):
    """Run the MCP server with Streamable HTTP transport (mcp 1.x SDK)."""
    import contextlib
    import uvicorn
    from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
    from starlette.applications import Starlette
    from starlette.responses import JSONResponse
    from starlette.routing import Mount, Route

    session_manager = StreamableHTTPSessionManager(
        app=server,
        event_store=None,
        stateless=True,
    )

    async def handle_streamable_http(scope, receive, send) -> None:
        await session_manager.handle_request(scope, receive, send)

    async def health(request):
        return JSONResponse({"status": "ok", "service": "mcp-server"})

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette):
        async with session_manager.run():
            logger.info(f"MCP Streamable HTTP server listening on port {port} (/mcp, /health)")
            yield

    starlette_app = Starlette(
        debug=False,
        routes=[
            Route("/health", health, methods=["GET"]),
            Mount("/mcp", app=handle_streamable_http),
        ],
        lifespan=lifespan,
    )
    config = uvicorn.Config(starlette_app, host="0.0.0.0", port=port, log_level="info")
    uvicorn_server = uvicorn.Server(config)
    await uvicorn_server.serve()


def main():
    parser = argparse.ArgumentParser(description="AI DB Assistant MCP Server")
    parser.add_argument(
        "--transport", choices=["stdio", "http"], default="stdio",
        help="Transport mode (default: stdio)",
    )
    parser.add_argument(
        "--port", type=int, default=8080,
        help="Port for HTTP transport (default: 8080)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, stream=sys.stderr)

    if args.transport == "stdio":
        asyncio.run(run_stdio())
    else:
        asyncio.run(run_http(port=args.port))


if __name__ == "__main__":
    main()

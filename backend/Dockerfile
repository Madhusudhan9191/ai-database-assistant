# =============================================================================
# Backend Dockerfile — FastAPI + MCP Server
# =============================================================================
# Multi-purpose image: runs either the FastAPI backend or the MCP server
# depending on the CMD/entrypoint override.
#
# Default: uvicorn (FastAPI backend on port 8000)
# MCP:     python -m app.mcp.server --transport http --port 8080
# =============================================================================

FROM python:3.11-slim

WORKDIR /app

# System dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy application code
COPY app/ ./app/
COPY mcp_config.yaml .
COPY scripts/init_reconciliation_pg.sql ./scripts/init_reconciliation_pg.sql

# Create log directory
RUN mkdir -p /app/logs

# Expose ports (8000=FastAPI, 8080=MCP HTTP)
EXPOSE 8000 8080

# Health check (default: FastAPI backend)
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Default: run FastAPI backend
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

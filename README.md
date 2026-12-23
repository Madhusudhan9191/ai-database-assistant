# AI Database Assistant

> **Focused Application — Claims-to-Remittance Reconciliation (Synthetic Data Only)**  
> Start with **[docs/RECONCILIATION_GUIDE.md](docs/RECONCILIATION_GUIDE.md)** for the core matching walkthrough, KPI definitions, decisions log, actual evaluation results (`eval/results/recon_eval_latest.json`), 5-minute demo script, known limitations, and deferred work. See **[docs/AWS_DEPLOYMENT.md](docs/AWS_DEPLOYMENT.md)** for the AWS thin-slice Terraform plan (**prepared locally only — NOT applied**).
>
> **Quick offline verification (touches zero working databases):**
> ```bash
> python -m unittest tests.test_isolation_ci tests.test_datasets_preview tests.test_datasets_import tests.test_profile_and_clean tests.test_reconciliation_engine tests.test_pg_migration tests.test_run_qa_and_eval -v
> python -m eval.recon_eval
> npm --prefix ai-db-frontend run build
> ```

An enterprise-ready, full-stack business intelligence platform that translates plain-English questions into valid, optimized SQL queries using Groq LLMs (Llama 3.1 8B), runs them securely against target databases, and renders interactive analytics, charts, summaries, and executive reports.

---

## Key Features

* **Natural Language to SQL**: Ask questions in plain English (e.g. *"show monthly revenue for 2025"*) and watch the AI translate, execute, and explain the generated query.
* **Multi-Database Support**: Connects dynamically to **PostgreSQL**, **MySQL**, and **Oracle** databases.
* **Interactive Schema Explorer**: Inspect table structures, primary/foreign key relationships, column data types, row counts, and sample data previews.
* **AI Analytics & Visualization**: Automatically generates executive summaries, key findings, risks, and actionable recommendations alongside intelligent chart recommendations (Bar, Line, Area, Pie).
* **Dynamic Portfolio Dashboard**: Real-time KPI widgets and saved reports synchronized with active database connections.
* **Automatic SQL Repair (Self-Healing)**: Detects syntax, missing table, or dialect mismatch errors and automatically repairs queries using real-time database engine exception feedback.
* **Data Export Capabilities**: Export query results instantly to **CSV** or **Excel (`.xlsx`)** spreadsheets.
* **User-Scoped Lifecycle & History**: Bookmarking (Favorites), saved reports, session disconnect lifecycle management, and searchable past query history.

### V2 Enhancements (New)

* **MCP Server**: Governed tool layer exposing `list_tables`, `describe_schema`, `run_readonly_query`, `explain_query`, and `get_metric_definition`. Consumed by both the LangGraph agent and Claude Desktop.
* **Semantic Layer**: YAML-driven metric registry with 11 business metrics (denial rate, net reimbursement, days to payment, etc.) and 13 glossary terms. Ensures the LLM uses the *correct* formulas.
* **sqlglot Governance Engine**: AST-based SQL validation — table allowlist enforcement across CTEs/subqueries, write operation detection, dangerous function blocking, automatic row limits, and PII masking. 13 adversarial tests, all passing.
* **LangGraph v2 Pipeline**: Clarify intent (capped at 2 turns) → retrieve schema → resolve metrics → generate SQL → validate → human approval (for expensive queries) → execute → summarize.
* **Eval Harness**: 10-pair dev set (prompt tuning) + 15-pair held-out test set (accuracy reporting). Execution-match scoring with float tolerance.
* **Healthcare Claims Domain**: 7-table schema (patients, providers, diagnoses, procedures, claims, claim_line_items, payments) with realistic synthetic data generator.
* **Defense-in-Depth Security**:
  * **DB-Level**: `ai_readonly` Postgres role — SELECT-only, `default_transaction_read_only=on`, 30s timeout
  * **App-Level**: sqlglot AST parsing — table allowlist, CTE resolution, write blocking
  * **Cost-Level**: EXPLAIN-based cost estimation — approval threshold for expensive queries
  * **Row-Level**: Automatic LIMIT 1000 enforcement
  * **PII-Level**: Column value masking (dates → year only, names → initials, zip → masked)
* **AWS Infrastructure**: Terraform skeleton — VPC, RDS PostgreSQL (free tier), ECS Fargate, ECR, Secrets Manager, $5 budget alert.

---

## Architecture Overview

```
                    ┌─────────────────────┐
                    │   React Frontend    │
                    │  (Vite + React 19)  │
                    └────────┬────────────┘
                             │
                    ┌────────▼────────────┐
                    │   FastAPI Backend   │
                    │  /ask (v1) + /ask/v2│
                    └───┬────────────┬────┘
                        │            │
              ┌─────────▼──┐   ┌─────▼──────────┐
              │  LangGraph  │   │   MCP Server   │◄── Claude Desktop
              │  v2 Agent   │──▶│  (Governed)    │
              └─────────────┘   └───────┬────────┘
                                        │
                              ┌─────────▼────────┐
                              │  Governance      │
                              │  Engine          │
                              │  (sqlglot AST)   │
                              └─────────┬────────┘
                                        │
                              ┌─────────▼────────┐
                              │   PostgreSQL     │
                              │  ai_readonly     │
                              │  (SELECT-only)   │
                              └──────────────────┘
```

### LangGraph v2 Pipeline Flow

```
Question → Clarify Intent → Retrieve Schema (RAG) → Resolve Metrics (Semantic)
   → Generate SQL → Validate (sqlglot AST) → [Human Approval] → Execute
   → Summarize → Response
         ↑                        │
         └── Repair Loop ◄───────┘ (on validation/execution failure, max 3)
```

---

## Project Structure

```text
AI -db assistant/
├── app/
│   ├── core/               # Config, rate limiting, logging, AI client
│   ├── db/                 # Metadata DB, connection store
│   ├── mcp/                # MCP server + governance engine (NEW)
│   │   ├── server.py       # 5 governed tools (stdio + HTTP transport)
│   │   └── governance.py   # sqlglot AST validation, PII masking, row limits
│   ├── models/             # Pydantic request & response schemas
│   ├── routes/             # FastAPI routers (auth, ask, ask_v2, etc.)
│   ├── semantic/           # Semantic layer (NEW)
│   │   ├── registry.py     # YAML-driven metric registry + glossary
│   │   └── definitions/    # healthcare_metrics.yaml
│   └── services/           # Business logic
│       ├── langgraph_pipeline_v2.py  # V2 agentic pipeline (NEW)
│       ├── healthcare_schema_docs.py # RAG docs for claims domain (NEW)
│       └── ...             # AI service, repair, validation, etc.
├── eval/                   # Eval harness (NEW)
│   ├── datasets/           # Dev (10 pairs) + test (15 pairs) YAML files
│   ├── runner.py           # CLI runner with markdown reports
│   ├── scorer.py           # Execution-match scorer
│   └── governance_tests.py # 13 adversarial governance tests
├── infra/                  # Terraform AWS infrastructure (NEW)
│   ├── main.tf             # VPC, RDS, ECR, ECS, Secrets Manager
│   ├── ecs.tf              # Fargate task definitions + services
│   ├── variables.tf        # Input variables
│   ├── outputs.tf          # Output values
│   └── environments/       # Per-environment tfvars
├── scripts/                # Database setup scripts (NEW)
│   ├── init_healthcare.sql # Healthcare claims DDL (7 tables)
│   ├── init_roles.sql      # Postgres roles (ai_readonly, ai_app)
│   ├── init_meta_db.sql    # Metadata DB schema (replaces SQLite)
│   └── generate_healthcare_data.py  # Synthetic data generator
├── docs/                   # Documentation (NEW)
│   ├── discovery/          # Phase 0: stakeholder requirements
│   ├── status_updates/     # Weekly status template
│   └── executive_summary.md # One-page non-technical summary
├── ai-db-frontend/         # React 19 + Vite frontend
├── docker-compose.yml      # Postgres + Backend + MCP + Frontend
├── mcp_config.yaml         # MCP governance configuration
├── claude_desktop_config.json  # Claude Desktop MCP integration
└── requirements.txt        # Python dependencies
```

---

## Quick Start

### Option A: Docker Compose (Recommended)

```bash
# 1. Configure environment
cp .env.example .env
# Edit .env — set GROQ_API_KEY at minimum

# 2. Launch full stack (Postgres + Backend + MCP + Frontend)
docker compose up --build

# 3. Generate healthcare claims data
docker compose exec backend python scripts/generate_healthcare_data.py
```

| Service | URL |
|:--|:--|
| React Frontend | http://localhost:5173 |
| FastAPI Backend | http://localhost:8000 |
| MCP Server (HTTP) | http://localhost:8080/mcp |
| Swagger Docs | http://localhost:8000/docs |

### Option B: Local Development

```bash
# 1. Install Python dependencies
python -m venv venv && venv\Scripts\activate
pip install -r requirements.txt

# 2. Set up PostgreSQL (requires local Postgres)
psql -U postgres -f scripts/init_healthcare.sql
psql -U postgres -f scripts/init_roles.sql
python scripts/generate_healthcare_data.py

# 3. Configure and start backend
cp .env.example .env
uvicorn app.main:app --reload --port 8000

# 4. Start MCP server (separate terminal)
python -m app.mcp.server --transport stdio

# 5. Start frontend
cd ai-db-frontend && npm install && npm run dev
```

---

## Running Eval & Tests

```bash
# Run adversarial governance tests (no DB needed)
python -m eval.governance_tests --config mcp_config.yaml

# Run eval harness against dev set (requires DB)
python -m eval.runner --split dev --db-url postgresql://ai_readonly:pw@localhost/healthcare_claims --verbose

# Run eval harness against test set (accuracy reporting)
python -m eval.runner --split test --db-url postgresql://ai_readonly:pw@localhost/healthcare_claims --report eval/results/report.md

# Run unit tests
python -m unittest discover -s tests
```

---

## Claude Desktop Integration

Copy `claude_desktop_config.json` to your Claude Desktop config directory to
enable Claude to query the healthcare claims database through the governed
MCP tools.

---

## AWS Deployment (Terraform)

```bash
cd infra
terraform init
terraform plan -var-file=environments/dev.tfvars
terraform apply -var-file=environments/dev.tfvars

# IMPORTANT: destroy after each session to avoid costs
terraform destroy -var-file=environments/dev.tfvars
```

---

## API Endpoints

| Category | Endpoint | Method | Description |
| :--- | :--- | :--- | :--- |
| **Auth** | `/auth/register` | `POST` | Register a new user |
| **Auth** | `/auth/login` | `POST` | Authenticate & return tokens |
| **Auth** | `/auth/refresh` | `POST` | Rotate refresh token |
| **Auth** | `/auth/me` | `GET` | Current user profile |
| **Connection** | `/test-connection` | `POST` | Validate DB credentials |
| **Connection** | `/disconnect` | `POST` | Clear active connection |
| **Schema** | `/schema` | `GET` | Fetch DB schema |
| **Ask (v1)** | `/ask` | `POST` | NL → SQL (v1 pipeline) |
| **Ask (v2)** | `/ask/v2` | `POST` | NL → SQL (v2 pipeline + semantic layer) |
| **Ask (v2)** | `/ask/v2/health` | `GET` | V2 component health check |
| **Analytics** | `/dashboard/summary` | `GET` | KPI summary cards |
| **History** | `/history` | `GET`/`DELETE` | Query history |
| **Favorites** | `/favorites` | `GET`/`POST` | Bookmark queries |
| **Reports** | `/reports` | `GET`/`POST` | Saved reports |
| **Admin** | `/admin/users` | `GET`/`DELETE` | User management |
| **Admin** | `/admin/stats` | `GET` | System telemetry |

---

## Environment Variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `GROQ_API_KEY` | *Required* | Groq Cloud API key |
| `JWT_SECRET` | `ai-database-...` | JWT signing secret |
| `HC_DB_HOST` | `localhost` | Healthcare claims DB host |
| `HC_DB_NAME` | `healthcare_claims` | Healthcare claims DB name |
| `HC_DB_USER` | `ai_readonly` | Read-only DB role |
| `MCP_SERVER_URL` | `http://localhost:8080/mcp` | MCP server endpoint |
| `MCP_CONFIG_PATH` | `mcp_config.yaml` | Governance config path |
| `ADMIN_USERNAME` | `admin` | Seed admin username |
| `ADMIN_EMAIL` | `admin@example.com` | Seed admin email |
| `ADMIN_PASSWORD` | *empty* | Seed admin password |

See [`.env.example`](.env.example) for the full list with descriptions.

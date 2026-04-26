# Tutorial: Building an Agent with Databricks Managed MCP Servers

## What is this tutorial about?

This tutorial walks you through a working demo of an AI agent that queries data in Databricks using **Managed MCP Servers**. MCP (Model Context Protocol) is an open standard that lets AI agents call external tools. Databricks provides ready-to-use MCP servers that give agents access to SQL warehouses, Genie spaces, Vector Search indexes, and Unity Catalog functions — all with built-in authentication and governance.

The goal of this demo is to show **two different ways** an agent can query the same data, and help you understand when to use each:

1. **DBSQL MCP Server** — The agent writes SQL and executes it directly on a SQL warehouse. You control what SQL the agent is allowed to run via the system prompt.
2. **Genie MCP Server** — The agent sends a natural language question to a Genie space. Genie translates it to SQL automatically. No SQL writing needed from the agent.

The agent runs inside a **Databricks App** (the recommended deployment method for agents), uses **LangGraph** as the agent framework, and calls a Databricks-hosted LLM via the Foundation Model API.

---

## Table of Contents

1. [The Two MCP Servers: DBSQL vs Genie](#the-two-mcp-servers-dbsql-vs-genie)
2. [Try It Yourself: Example Questions](#try-it-yourself-example-questions)
3. [Where Is Everything in the Code?](#where-is-everything-in-the-code)
4. [Architecture Overview](#architecture-overview)
5. [How Authentication Works](#how-authentication-works)
6. [Why Databricks Apps Instead of Model Serving](#why-databricks-apps-instead-of-model-serving)
7. [Adapting to a Different Use Case](#adapting-to-a-different-use-case)
8. [Scaling to Many Tables (10s to 100s)](#scaling-to-many-tables-10s-to-100s)
9. [Deployment Steps (from scratch)](#deployment-steps-from-scratch)
10. [Gotchas & Lessons Learned](#gotchas--lessons-learned)

---

## The Two MCP Servers: DBSQL vs Genie

This demo uses data from `vn.mule_demo.gold_account_risk_graph` — a table with 1,000 Thai bank accounts analyzed for mule (money laundering) activity. Each account has demographics, graph analytics (PageRank, triangle count, community detection), transaction flows, and a composite risk score.

### DBSQL MCP Server

**URL**: `https://<workspace>/api/2.0/mcp/sql`

The DBSQL MCP server gives the agent a tool called `execute_sql`. The agent writes a SQL query and the server executes it on a SQL warehouse. The result comes back as JSON.

**How it works in this demo:**
- The system prompt constrains the agent to use a **hardcoded SQL pattern**: `SELECT * FROM vn.mule_demo.gold_account_risk_graph WHERE account_id = '<ID>'`
- The agent extracts the account ID from the user's question and plugs it into the query
- This is intentional — in production, you often want to restrict the agent to predefined queries for security and auditability

**When to use DBSQL MCP:**
- You want the agent (or the system prompt) to control the exact SQL being executed
- You need read + write access (DBSQL supports INSERT, CREATE TABLE, etc.)
- You want the agent to run `DESCRIBE TABLE` to discover schemas dynamically
- Your use case requires precise, predictable queries

**Tools exposed by the DBSQL MCP server:**

| Tool name | What it does |
|-----------|-------------|
| `execute_sql` | Execute a SQL statement (read + write) |
| `execute_sql_read_only` | Execute a SQL statement (read only) |
| `poll_sql_result` | Poll for results of a long-running query |

### Genie MCP Server

**URL**: `https://<workspace>/api/2.0/mcp/genie/<space_id>`

The Genie MCP server gives the agent a tool called `query_space_<id>`. The agent sends a natural language question and Genie translates it to SQL, executes it, and returns the results. The agent never writes SQL.

**How it works in this demo:**
- The system prompt tells the agent to route analytical questions (aggregations, comparisons, filters) to the Genie space
- The agent sends the user's question as-is to Genie
- Genie generates the SQL, runs it, and returns structured results
- The agent then formats the answer for the user

**When to use Genie MCP:**
- Users ask open-ended analytical questions ("how many X by Y?", "what's the average Z?")
- You don't want to predefine every possible query
- The tables have good comments in Unity Catalog (Genie uses these to understand the data)
- You want a no-code path for data exploration

**Tools exposed by the Genie MCP server:**

| Tool name | What it does |
|-----------|-------------|
| `query_space_<space_id>` | Send a natural language question to the Genie space |
| `poll_response_<space_id>` | Poll for the Genie response (for long-running queries) |

### Side-by-Side Comparison

| Aspect | DBSQL MCP | Genie MCP |
|--------|-----------|-----------|
| **Input** | SQL query | Natural language question |
| **Who writes the SQL?** | The LLM (controlled by system prompt) | Genie (automatic NL-to-SQL) |
| **Flexibility** | Unlimited — any SQL the identity has access to | Limited to tables attached to the Genie space |
| **Control** | High — you dictate the SQL pattern | Low — Genie decides the SQL |
| **Read + Write** | Yes | Read only |
| **Setup** | Just grant access to tables | Must create a Genie space and attach tables via UI |
| **Best for** | Predefined lookups, writes, schema discovery | Open-ended analytics, non-technical users |

---

## Try It Yourself: Example Questions

Open the app at the deployed URL and try these questions. Check the app logs (`databricks apps logs agent-langgraph --follow`) to see which tool is called.

### Questions that trigger DBSQL (account lookup by ID)

These should produce `[TOOL_CALL] tool=execute_sql` in the logs:

- **"Show me account A-1000"**
- **"Pull up the details for A-1001"**
- **"What is the risk score for account A-1050?"**

What to look for in the logs:
```
[TOOL_CALL] tool=execute_sql args={"query": "SELECT * FROM vn.mule_demo.gold_account_risk_graph WHERE account_id = 'A-1000'"}
[TOOL_RESULT] tool=execute_sql status=success content=[...]
```

### Questions that trigger Genie (analytical questions)

These should produce `[TOOL_CALL] tool=query_space_01f11ecc...` in the logs:

- **"How many BOT-confirmed mule accounts are there by province?"**
- **"Which accounts have a risk score above 0.6 but are not yet confirmed by BOT?"**
- **"What is the average two-hop ratio and average hold time by behavior profile?"**
- **"Show me the top 10 accounts by total inflow"**

What to look for in the logs:
```
[TOOL_CALL] tool=query_space_01f11ecc56171223878afd18ef9d6432 args={"query": "How many BOT-confirmed mule accounts are there by province?"}
[TOOL_RESULT] tool=query_space_01f11ecc56171223878afd18ef9d6432 status=success content=[...]
```

### Questions that trigger UC Functions (table discovery)

These should produce `[TOOL_CALL] tool=vn__mule_demo__list_tables` or `tool=vn__mule_demo__describe_table` in the logs:

- **"What tables are available in this dataset?"**
- **"What data do we have for mule detection?"**
- **"Describe the columns in the silver_transactions table"**
- **"What fields does the gold_account_risk_graph table have?"**

What to look for in the logs:
```
[TOOL_CALL] tool=vn__mule_demo__list_tables args={}
[TOOL_RESULT] tool=vn__mule_demo__list_tables status=success content=[...]
```

```
[TOOL_CALL] tool=vn__mule_demo__describe_table args={"table_name": "silver_transactions"}
[TOOL_RESULT] tool=vn__mule_demo__describe_table status=success content=[...]
```

### Questions that test routing

Try these to see if the agent picks the right tool:

- **"Tell me about A-1003 and whether it looks suspicious"** → should use DBSQL (specific account by ID)
- **"Compare pass_through vs steady accounts — which group has higher average inflow?"** → should use Genie (complex comparison)
- **"What does account A-1001 look like?"** → should use DBSQL
- **"What tables do we have and what's in the silver_bot_mule_list table?"** → should use discovery functions (list_tables then describe_table)

---

## Where Is Everything in the Code?

### File overview

```
existing-app/
├── agent_server/
│   ├── agent.py          ← Main file: MCP server config, system prompt, LLM endpoint
│   ├── utils.py           ← Auth helpers, stream processing, tool call logging
│   ├── start_server.py    ← FastAPI server setup (you rarely change this)
│   └── evaluate_agent.py  ← Agent evaluation (not used in this demo)
├── databricks.yml         ← App config: OAuth scopes, resource permissions
├── app.yaml               ← Runtime config: start command, env vars
└── pyproject.toml         ← Python dependencies
```

### `agent_server/agent.py` — The main file

This is where all the important logic lives. Here's what each section does:

**Lines 30–53 — System prompt** (`SYSTEM_PROMPT`)
Defines the agent's persona, routing rules, and the hardcoded SQL pattern. This is what tells the LLM to use `execute_sql` for account lookups and Genie for everything else. **Change this when adapting to a new use case.**

**Lines 56–74 — MCP server configuration** (`init_mcp_client`)
Creates connections to the two managed MCP servers. The DBSQL server URL is always `/api/2.0/mcp/sql`. The Genie server URL includes the space ID: `/api/2.0/mcp/genie/<space_id>`. **Change the Genie space ID here when pointing to a different space.**

**Lines 77–87 — Agent initialization** (`init_agent`)
Connects to the MCP servers, discovers tools, and creates a LangGraph agent with those tools and the LLM. The LLM endpoint (`databricks-claude-sonnet-4-6`) is set here. **Change the endpoint here to use a different model.**

**Lines 100–117 — Request handling** (`stream_handler`)
Receives a user message, prepends the system prompt, runs the agent, and streams the response. Line 110 is where authentication mode is set — `init_agent()` uses the Service Principal; `init_agent(workspace_client=get_user_workspace_client())` would use the logged-in user's identity.

### `agent_server/utils.py` — Helpers and logging

**Lines 24–28 — On-behalf-of-user auth** (`get_user_workspace_client`)
Extracts the user's OAuth token from request headers. Used when you want queries to run as the logged-in user instead of the Service Principal.

**Lines 31–37 — Workspace host discovery** (`get_databricks_host_from_env`)
Gets the workspace URL from environment variables. The MCP server URLs are built from this.

**Lines 40–75 — Stream processing with tool call logging** (`process_agent_astream_events`)
Processes the LangGraph event stream and logs `[TOOL_CALL]` and `[TOOL_RESULT]` entries. These are the log lines you see when checking app logs.

### `databricks.yml` — App configuration

**Lines 10–12 — OAuth scopes** (`user_api_scopes`)
Declares which MCP server types the app needs access to: `sql` for DBSQL, `genie` for Genie.

**Lines 35–38 — SQL warehouse resource**
Grants the app's Service Principal `CAN_USE` access to the SQL warehouse. The warehouse ID is specified here.

### `app.yaml` — Runtime config

Start command and environment variables. You rarely need to change this unless you're modifying the server setup.

### `pyproject.toml` — Dependencies

Key packages:
- `databricks-langchain>=0.17.0` — provides `DatabricksMCPServer`, `DatabricksMultiServerMCPClient`, `ChatDatabricks`
- `langchain-mcp-adapters>=0.2.1` — adapts MCP tools to LangChain-compatible tools
- `mlflow>=3.10.0` — provides `AgentServer`, tracing, `@invoke`/`@stream` decorators
- `langgraph>=1.0.9` — the agent framework

---

## Architecture Overview

```
┌──────────────────────────────────────────────────────────────────┐
│  Databricks App                                                   │
│                                                                   │
│  ┌─────────────┐    ┌────────────────────────────────────────┐   │
│  │  Chat UI     │───▶│  MLflow AgentServer (FastAPI)          │   │
│  │  (React)     │    │  start_server.py                       │   │
│  └─────────────┘    └───────────────┬────────────────────────┘   │
│                                     │                            │
│                            ┌────────▼─────────┐                  │
│                            │  LangGraph Agent   │                  │
│                            │  agent.py          │                  │
│                            └────────┬─────────┘                  │
│                                     │                            │
│                    ┌────────────────┼────────────────┐           │
│                    │                │                │           │
│          ┌─────────▼──────┐  ┌─────▼──────────────┐ │           │
│          │ DBSQL MCP       │  │ Genie MCP          │ │           │
│          │ /api/2.0/mcp/sql│  │ /api/2.0/mcp/genie │ │           │
│          │                 │  │ /{space_id}         │ │           │
│          └─────────┬───────┘  └─────┬──────────────┘ │           │
│                    │                │                │           │
└────────────────────┼────────────────┼────────────────┘           │
                     │                │                            │
             ┌───────▼──────┐  ┌──────▼───────────┐               │
             │ SQL Warehouse │  │ Genie Space       │               │
             │ (runs SQL)    │  │ (NL → SQL → runs) │               │
             └───────┬───────┘  └──────┬───────────┘               │
                     │                 │                            │
                     └────────┬────────┘                            │
                              │                                     │
                      ┌───────▼────────┐                            │
                      │ Unity Catalog   │                            │
                      │ (Delta tables)  │                            │
                      └────────────────┘                            │
```

**Flow for a DBSQL query:**
User → Chat UI → AgentServer → LangGraph → LLM picks `execute_sql` → MCP client sends SQL to DBSQL server → SQL Warehouse executes → results back to LLM → formatted answer to user

**Flow for a Genie query:**
User → Chat UI → AgentServer → LangGraph → LLM picks `query_space_<id>` → MCP client sends NL question to Genie server → Genie generates + executes SQL → results back to LLM → formatted answer to user

---

## How Authentication Works

Every MCP call carries an identity. The managed MCP server authenticates the caller and Unity Catalog enforces permissions against that identity. There are two options:

### Option A: Service Principal (used in this demo)

When a Databricks App is created, it automatically gets a **Service Principal (SP)** — a non-human identity with its own client ID and credentials, managed by the platform.

```
App starts
  → Platform injects DATABRICKS_HOST, DATABRICKS_CLIENT_ID, DATABRICKS_CLIENT_SECRET
  → WorkspaceClient() reads these env vars
  → All MCP calls authenticate as the SP
```

**Code location:** `agent_server/agent.py`, line 28:
```python
sp_workspace_client = WorkspaceClient()  # Reads SP credentials from env vars
```

And line 110:
```python
agent = await init_agent()  # Uses sp_workspace_client by default
```

**What the SP needs access to:**

| Resource | Permission | How to grant |
|----------|-----------|--------------|
| SQL Warehouse | CAN_USE | `databricks.yml` → `resources` → `sql_warehouse` |
| Table | SELECT | `GRANT SELECT ON TABLE ... TO \`<sp_client_id>\`` |
| Schema | USE SCHEMA | `GRANT USE SCHEMA ON SCHEMA ... TO \`<sp_client_id>\`` |
| Catalog | USE CATALOG | `GRANT USE CATALOG ON CATALOG ... TO \`<sp_client_id>\`` |
| Genie Space | CAN_VIEW | Add SP as user in the Genie space UI |

Get the SP client ID:
```bash
databricks apps get <app-name> --output json | python3 -c "
import sys,json; d=json.load(sys.stdin)
print(f\"SP Client ID: {d['service_principal_client_id']}\")
"
```

### Option B: On-Behalf-Of User

If you want queries to run as the logged-in user (so UC permissions apply per user), the app forwards the user's OAuth token.

When a user opens the app in their browser, the Databricks Apps proxy injects their token as a header:
```
Browser → Databricks Apps Proxy → App Backend
                                  ├── x-forwarded-access-token: <user's OAuth token>
                                  └── x-forwarded-user-email: user@example.com
```

**Code location:** To switch to on-behalf-of-user, change `agent_server/agent.py`, line 110:
```python
# Change from:
agent = await init_agent()
# To:
agent = await init_agent(workspace_client=get_user_workspace_client())
```

The `get_user_workspace_client()` function is in `agent_server/utils.py`, lines 26–28:
```python
def get_user_workspace_client() -> WorkspaceClient:
    token = get_request_headers().get("x-forwarded-access-token")
    return WorkspaceClient(token=token, auth_type="pat")
```

### Token flow through the full stack

```
1. User sends message in Chat UI
2. Frontend POSTs to /api/chat → forwards to http://localhost:8000/invocations
3. stream_handler() creates WorkspaceClient (SP or user token)
4. init_mcp_client() builds DatabricksMCPServer objects with that WorkspaceClient
5. mcp_client.get_tools() connects to each MCP server URL (Bearer token in header)
6. LLM decides which tool to call
7. MCP client sends tools/call to the server (same Bearer token)
8. Server executes SQL/Genie query using the token's identity
9. Unity Catalog checks permissions → returns results or denies
10. Results flow back: MCP server → LangGraph → LLM → Chat UI
```

### OAuth Scopes

The app declares which MCP server types it needs via `user_api_scopes` in `databricks.yml` (line 10):
```yaml
user_api_scopes:
  - sql     # Required for DBSQL MCP server
  - genie   # Required for Genie MCP server
```

### When to use which?

| | Service Principal | On-Behalf-Of User |
|-|-------------------|-------------------|
| **Data access** | Same for all users | Per-user UC permissions |
| **Setup** | Simpler — grant SP once | Each user must have access |
| **Audit trail** | Queries attributed to SP | Queries attributed to individual users |
| **Best for** | Internal tools, demos | Multi-tenant apps, compliance |

---

## Why Databricks Apps Instead of Model Serving

Databricks offers two deployment options for agents: **Model Serving** (traditional) and **Databricks Apps** (now recommended).

| Aspect | Model Serving | Databricks Apps |
|--------|---------------|-----------------|
| **Deployment** | Stateless REST endpoint | Full app with backend + frontend |
| **Framework** | Must use MLflow `ResponsesAgent` | Any: LangGraph, LangChain, raw Python |
| **Chat UI** | None (build your own) | Built-in React chat UI |
| **MCP support** | Requires async wrappers | Native via `DatabricksMCPServer` |
| **Streaming** | Manual SSE | Native via MLflow AgentServer |
| **Timeouts** | ~60s HTTP limit | 300s+ configurable |
| **State/memory** | Stateless | Can attach Lakebase |
| **User identity** | Complex token forwarding | Built-in `x-forwarded-access-token` |
| **Logs** | Delayed, hard to access | Real-time `databricks apps logs --follow` |
| **Cost** | Per-request, scales to zero | Always-on compute |

**Why this demo uses Apps:**
- MCP server integration is native and simpler
- Built-in chat UI — no frontend needed
- Real-time logs make debugging tool calls easy
- LangGraph's full feature set works without constraints

**When Model Serving still makes sense:**
- High-throughput, sub-100ms latency APIs without tools
- Need to scale to zero when idle
- Existing MLflow model CI/CD pipeline

---

## Adapting to a Different Use Case

Here's what to change, file by file:

### 1. System prompt → `agent_server/agent.py`, lines 30–53

Rewrite the `SYSTEM_PROMPT` for your domain. Change:
- Agent persona and description
- The hardcoded SQL pattern (table name, key column, WHERE clause)
- Routing rules (when to use DBSQL vs Genie)

### 2. Genie Space ID → `agent_server/agent.py`, line 68

Change the URL to point to your Genie space:
```python
url=f"{host_name}/api/2.0/mcp/genie/<YOUR_SPACE_ID>",
```
Make sure your Genie space has the target tables attached (via the Genie UI).

### 3. SQL Warehouse ID → `databricks.yml`, line 37

Change the warehouse ID:
```yaml
sql_warehouse:
  id: "<YOUR_WAREHOUSE_ID>"
  permission: 'CAN_USE'
```

### 4. LLM Endpoint → `agent_server/agent.py`, line 86

Change the model:
```python
model=ChatDatabricks(endpoint="<YOUR_ENDPOINT>")
```

### 5. SP Permissions

Grant the app's SP access to your new tables:
```sql
GRANT USE CATALOG ON CATALOG <catalog> TO `<sp_client_id>`;
GRANT USE SCHEMA ON SCHEMA <catalog>.<schema> TO `<sp_client_id>`;
GRANT SELECT ON TABLE <catalog>.<schema>.<table> TO `<sp_client_id>`;
```
Add the SP to your Genie space via the UI.

### 6. (Optional) Add more MCP servers → `agent_server/agent.py`, `init_mcp_client`

Add entries to the `DatabricksMultiServerMCPClient` list:

| Server | URL Pattern | OAuth Scope |
|--------|-------------|-------------|
| DBSQL | `/api/2.0/mcp/sql` | `sql` |
| Genie | `/api/2.0/mcp/genie/{space_id}` | `genie` |
| Vector Search | `/api/2.0/mcp/vector-search/{catalog}/{schema}/{index}` | `vector-search` |
| UC Functions | `/api/2.0/mcp/functions/{catalog}/{schema}/{function}` | `unity-catalog` |

---

## Scaling to Many Tables (10s to 100s)

When your use case grows beyond a single table, the approach changes. Here are four strategies:

### Option 1: Single Genie Space (1–30 tables)

Attach multiple tables to one Genie space (maximum 30 tables per space). Genie understands relationships and generates JOINs automatically.

```
Agent → Genie MCP → Genie Space (up to 30 tables) → SQL Warehouse → Unity Catalog
```

**Pros:** No code changes to add tables; Genie handles complex queries across tables.
**Cons:** Tables must be added via UI; hard limit of 30 tables per space.

**Tip:** Add good table/column comments in Unity Catalog — Genie uses them to understand the data:
```sql
COMMENT ON TABLE catalog.schema.customers IS 'Customer master data with demographics';
ALTER TABLE catalog.schema.customers ALTER COLUMN customer_id COMMENT 'Unique customer ID, primary key';
```

### Option 2: DBSQL MCP Only (unlimited tables)

The DBSQL MCP server can query any table the identity has access to. No predefined list needed.

```
Agent → DBSQL MCP → SQL Warehouse → Unity Catalog (any table)
```

**Pros:** Scales to hundreds of tables; supports writes.
**Cons:** LLM must know table names/schemas (via system prompt); SQL quality depends on the LLM.

**Tip for many tables:** Don't list all schemas in the prompt. Let the agent discover them:
```
If you need columns for a table, first run: DESCRIBE TABLE <catalog>.<schema>.<table>
```

### Option 3: Multiple Genie Spaces (domain separation)

Split tables by business domain. The agent routes to the right space based on the question topic.

```
Agent → Genie MCP (customers) → 15 tables
      → Genie MCP (transactions) → 20 tables
      → Genie MCP (risk) → 10 tables
      → DBSQL MCP → fallback for anything else
```

**Pros:** Better NL-to-SQL accuracy per domain; clear governance.
**Cons:** More spaces to manage; more complex routing in the system prompt.

### Option 4: UC Functions (controlled access)

Wrap predefined queries as Unity Catalog functions. Each function becomes a typed tool.

```sql
CREATE FUNCTION prod.analytics.get_customer_summary(cust_id STRING)
RETURNS TABLE(name STRING, balance DOUBLE, risk DOUBLE)
RETURN SELECT ...;
```

```
Agent → UC Functions MCP → Function executes predefined SQL → Results
```

**Pros:** SQL is auditable and predefined; UC governance applies.
**Cons:** Less flexible; requires upfront work to define every query pattern.

### Comparison

| Approach | Tables | Flexibility | Setup | SQL Control | Best For |
|----------|--------|-------------|-------|-------------|----------|
| Single Genie space | 1–30 | High | Low | Genie decides | Single-domain analytics |
| DBSQL only | Unlimited | Very high | Low | LLM decides | Broad access, power users |
| Multiple Genie spaces | 30–200+ | High | Medium | Genie per domain | Enterprise, multi-domain |
| UC Functions (queries) | Unlimited | Low | High | You decide | Compliance, audit |
| UC Functions (discovery) + DBSQL | Unlimited | High | Medium | You control discovery, LLM queries | Governed dynamic access |
| Hybrid (this demo) | Any | Mixed | Medium | Both | Best of both worlds |

**Recommendation:** Start with a Genie space for analytics + DBSQL for direct lookups. Split into multiple Genie spaces when you exceed the 30-table limit per space or when domain separation improves accuracy.

### How does the agent know what tables exist?

You might wonder: "The whole point of MCP is tool discovery — why do I need to list tables in the system prompt?"

Good question. Here's the distinction:

**What MCP does automatically:** When the agent starts, it calls `tools/list` on each MCP server and discovers the available *tools* (e.g., `execute_sql`, `query_space_<id>`). The agent knows it *can* run SQL or ask Genie a question.

**What MCP does NOT do:** The DBSQL MCP server exposes `execute_sql` as a tool, but it doesn't tell the agent *which tables exist*. The tool accepts any SQL query — the agent must know what tables to query. This is where the system prompt or dynamic discovery comes in.

**Four approaches to handle table discovery:**

1. **System prompt (simplest)** — List table names in the prompt. Works for up to ~20 tables. The LLM knows exactly what's available.

2. **Dynamic discovery via DBSQL** — Don't list tables. Instead, instruct the agent to run `SHOW TABLES IN <schema>` or `DESCRIBE TABLE <table>` as a first step. The agent discovers schemas on-demand:
   ```
   System prompt: "You have access to tables in catalog 'production'.
   Before querying, run SHOW TABLES IN production.<schema> to discover available tables,
   then DESCRIBE TABLE to get columns."
   ```
   This scales to hundreds of tables without bloating the prompt. However, the agent uses `execute_sql` to run these discovery queries, which means the LLM is generating SQL freely — you have less control over what it runs.

3. **UC Functions for controlled discovery (recommended for production)** — Create Unity Catalog functions that expose table metadata as typed tools. The agent calls these functions to discover schemas and tables, then uses the results to build queries. This gives you the same dynamic discovery as approach 2, but through a governed, auditable interface where you control exactly what the agent can see.

   **Step 1: Create a function to list tables in a schema**

   ```sql
   CREATE OR REPLACE FUNCTION production.discovery.list_tables(schema_name STRING)
   RETURNS TABLE(
     table_name STRING,
     table_description STRING
   )
   RETURN
     SELECT
       t.table_name,
       t.comment AS table_description
     FROM system.information_schema.tables t
     WHERE t.table_catalog = 'production'
       AND t.table_schema = schema_name
       AND t.table_type = 'MANAGED'
     ORDER BY t.table_name;
   ```

   **Step 2: Create a function to describe a table's columns**

   ```sql
   CREATE OR REPLACE FUNCTION production.discovery.describe_table(
     schema_name STRING,
     table_name STRING
   )
   RETURNS TABLE(
     column_name STRING,
     data_type STRING,
     column_description STRING
   )
   RETURN
     SELECT
       c.column_name,
       c.full_data_type AS data_type,
       c.comment AS column_description
     FROM system.information_schema.columns c
     WHERE c.table_catalog = 'production'
       AND c.table_schema = schema_name
       AND c.table_name = table_name
     ORDER BY c.ordinal_position;
   ```

   **Step 3: (Optional) Create a function to list available schemas**

   ```sql
   CREATE OR REPLACE FUNCTION production.discovery.list_schemas()
   RETURNS TABLE(
     schema_name STRING,
     schema_description STRING
   )
   RETURN
     SELECT
       s.schema_name,
       s.comment AS schema_description
     FROM system.information_schema.schemata s
     WHERE s.catalog_name = 'production'
       AND s.schema_name NOT IN ('information_schema', 'default')
     ORDER BY s.schema_name;
   ```

   **Step 4: Expose these functions via the UC Functions MCP server**

   Add a new MCP server in `agent_server/agent.py` → `init_mcp_client`:

   ```python
   DatabricksMCPServer(
       name="discovery-functions",
       url=f"{host_name}/api/2.0/mcp/functions/production/discovery",
       workspace_client=workspace_client,
   ),
   ```

   This exposes three tools to the agent: `list_schemas`, `list_tables`, and `describe_table`. The agent can call them with typed parameters.

   **Step 5: Update the system prompt**

   ```python
   SYSTEM_PROMPT = """You have access to data in the 'production' catalog.

   To discover what data is available, use the discovery tools:
   1. Call list_schemas() to see available schemas
   2. Call list_tables(schema_name) to see tables in a schema
   3. Call describe_table(schema_name, table_name) to see columns and their descriptions

   Once you know the table structure, use execute_sql to query the data.
   For complex analytical questions, use the Genie space instead.
   """
   ```

   **Step 6: Add `unity-catalog` OAuth scope and grant permissions**

   In `databricks.yml`:
   ```yaml
   user_api_scopes:
     - sql
     - unity-catalog
   ```

   Grant the SP access to the functions:
   ```sql
   GRANT EXECUTE ON FUNCTION production.discovery.list_schemas TO `<sp_client_id>`;
   GRANT EXECUTE ON FUNCTION production.discovery.list_tables TO `<sp_client_id>`;
   GRANT EXECUTE ON FUNCTION production.discovery.describe_table TO `<sp_client_id>`;
   ```

   **How the agent uses this:**

   ```
   User: "What data do we have about transactions?"

   Agent flow:
   1. Calls list_schemas() → sees schemas: customers, transactions, risk, ...
   2. Calls list_tables("transactions") → sees: payments, transfers, refunds, ...
   3. Calls describe_table("transactions", "payments") → sees columns: id, amount, currency, ...
   4. Now knows the schema → calls execute_sql with a targeted query
   ```

   **Why this is better than raw DBSQL discovery:**
   - **Controlled scope** — The functions hardcode `table_catalog = 'production'`, so the agent can't explore other catalogs
   - **Filtered results** — You can exclude internal/system tables, add business descriptions, or limit to specific schemas
   - **Auditable** — UC function calls are logged and governed separately from raw SQL
   - **Typed parameters** — The agent calls `list_tables("transactions")` instead of generating `SHOW TABLES IN production.transactions` — less room for SQL injection or unexpected queries

4. **Genie handles it** — When using the Genie MCP server, you don't need to tell the agent about tables at all. Genie already knows which tables are attached to the space and their schemas. The agent just sends a natural language question. This is the most hands-off approach but limited to the 30 tables per Genie space.

**In this demo**, we use approach 1 (system prompt) for DBSQL and approach 4 (Genie handles it) for analytical questions. For a production system with many tables, approach 3 (UC Functions for discovery) combined with Genie spaces gives the best balance of scalability, governance, and flexibility.

---

## Deployment Steps (from scratch)

### 1. Create the app
```bash
databricks apps create <app-name> --description "Your agent" --profile DEFAULT
```

### 2. Upload code
```bash
databricks workspace import-dir ./ \
  /Workspace/Users/<email>/databricks_apps/<folder>/<app-name> \
  --overwrite --profile DEFAULT
```

### 3. Set OAuth scopes and resources
```bash
HOST=$(databricks auth env --profile DEFAULT | grep DATABRICKS_HOST | cut -d= -f2)
TOKEN=$(databricks auth env --profile DEFAULT | grep DATABRICKS_TOKEN | cut -d= -f2)

curl -X PATCH "$HOST/api/2.0/apps/<app-name>" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "user_api_scopes": ["sql"],
    "resources": [
      {"name": "sql-warehouse", "sql_warehouse": {"id": "<warehouse_id>", "permission": "CAN_USE"}}
    ]
  }'
```

### 4. Grant SP permissions
```sql
GRANT USE CATALOG ON CATALOG <catalog> TO `<sp_client_id>`;
GRANT USE SCHEMA ON SCHEMA <catalog>.<schema> TO `<sp_client_id>`;
GRANT SELECT ON TABLE <catalog>.<schema>.<table> TO `<sp_client_id>`;
```
Add SP to Genie space via the UI.

### 5. Deploy
```bash
databricks apps deploy <app-name> \
  --source-code-path /Workspace/Users/<email>/databricks_apps/<folder>/<app-name> \
  --profile DEFAULT
```

### 6. Check logs
```bash
databricks apps logs <app-name> --follow --profile DEFAULT
```

Look for:
- `[MCP] Loaded N tools: [...]` — MCP servers connected
- `[TOOL_CALL] tool=execute_sql args={...}` — DBSQL being called
- `[TOOL_CALL] tool=query_space_<id> args={...}` — Genie being called
- `[TOOL_RESULT] tool=... status=success` — tools returned data

---

## Gotchas & Lessons Learned

| Issue | Solution |
|-------|----------|
| `DatabricksMCPServer` does not accept `meta` parameter | Warehouse ID is auto-selected based on SP permissions. Don't pass `meta={"warehouse_id": ...}` |
| `create_agent()` does not accept `prompt` parameter | Inject system prompt as a `{"role": "system", "content": ...}` message prepended to the chat history (see `agent.py` line 112) |
| `logger.info()` / `logger.warning()` not visible in app logs | Use `print(..., flush=True)` instead — logger output is suppressed in the app runtime |
| `genie` OAuth scope rejected on some workspaces | The Genie MCP server may still work via SP credentials without the scope |
| MCP tool loading fails silently | The `except Exception` in `init_agent` swallows errors — always add `print()` to the except block for debugging |
| Genie space tables must be attached via UI | The API does not support programmatically adding tables to a Genie space |
| SP needs explicit grants even if `account users` has ALL PRIVILEGES | Verify with `SHOW GRANTS ON TABLE ...` if queries fail |

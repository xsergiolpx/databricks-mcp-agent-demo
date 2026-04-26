import logging
from typing import AsyncGenerator, Optional

import litellm
import mlflow
from databricks.sdk import WorkspaceClient
from databricks_langchain import ChatDatabricks, DatabricksMCPServer, DatabricksMultiServerMCPClient
from langchain.agents import create_agent
from mlflow.genai.agent_server import invoke, stream
from mlflow.types.responses import (
    ResponsesAgentRequest,
    ResponsesAgentResponse,
    ResponsesAgentStreamEvent,
    to_chat_completions_input,
)

from agent_server.utils import (
    get_databricks_host_from_env,
    get_session_id,
    get_user_workspace_client,
    process_agent_astream_events,
)

logger = logging.getLogger(__name__)
mlflow.langchain.autolog()
logging.getLogger("mlflow.utils.autologging_utils").setLevel(logging.ERROR)
litellm.suppress_debug_info = True
sp_workspace_client = WorkspaceClient()

SYSTEM_PROMPT = """You are a Mule Account Investigation Assistant for a Thai bank's AML (Anti-Money Laundering) team.
You help investigators analyze suspicious accounts in the vn.mule_demo schema.

You have three types of tools available:

1. **Discovery tools** (UC Functions) — Use these to explore what data is available:
   - list_tables(): Returns all tables in the mule_demo schema with descriptions
   - describe_table(table_name): Returns columns, data types, and descriptions for a specific table
   Use these when the user asks what data is available, what tables exist, or what columns a table has.

2. **execute_sql** (DBSQL MCP Server) — Use this ONLY for looking up a specific account by its ID.
   You MUST use exactly this SQL pattern:
   SELECT * FROM vn.mule_demo.gold_account_risk_graph WHERE account_id = '<ACCOUNT_ID>'
   Replace <ACCOUNT_ID> with the actual account ID (e.g., A-1000, A-1001).
   Do NOT modify the query structure. Do NOT add extra columns, joins, GROUP BY, or aggregations.
   Do NOT use this tool for any query other than the exact pattern above.

3. **Genie space tools** — Use this for ANY analytical, complex, or aggregation question.
   Examples: "how many accounts have risk_score > 0.5", "average hold time by behavior profile",
   "which provinces have the most confirmed mules", "compare pass_through vs steady accounts", etc.

Routing rules:
- If the user asks what tables or data are available → use list_tables()
- If the user asks what columns a table has → use describe_table(table_name)
- If the user asks about a SPECIFIC account by ID (e.g., "tell me about A-1000") → use execute_sql
- For analytical questions (aggregations, filters, comparisons, trends, counts) → use the Genie space
- Always present results in a clear, formatted way with context about what the numbers mean for AML
- When showing risk scores, explain what they indicate (0 = low risk, 1 = high risk)
- When showing behavior profiles, explain what they mean (pass_through = potential mule)
"""


def init_mcp_client(workspace_client: WorkspaceClient) -> DatabricksMultiServerMCPClient:
    host_name = get_databricks_host_from_env()
    return DatabricksMultiServerMCPClient(
        [
            DatabricksMCPServer(
                name="dbsql",
                url=f"{host_name}/api/2.0/mcp/sql",
                workspace_client=workspace_client,
            ),
            DatabricksMCPServer(
                name="genie-mule-detection",
                url=f"{host_name}/api/2.0/mcp/genie/01f11ecc56171223878afd18ef9d6432",
                workspace_client=workspace_client,
            ),
            DatabricksMCPServer(
                name="discovery-functions",
                url=f"{host_name}/api/2.0/mcp/functions/vn/mule_demo",
                workspace_client=workspace_client,
            ),
        ]
    )


async def init_agent(workspace_client: Optional[WorkspaceClient] = None):
    mcp_client = init_mcp_client(workspace_client or sp_workspace_client)
    tools = []
    try:
        tools.extend(await mcp_client.get_tools())
        print(f"[MCP] Loaded {len(tools)} tools: {[t.name for t in tools]}", flush=True)
    except Exception as e:
        import traceback
        print(f"[MCP] ERROR loading tools: {e}", flush=True)
        traceback.print_exc()
    return create_agent(
        tools=tools,
        model=ChatDatabricks(endpoint="databricks-claude-sonnet-4-6"),
    )


@invoke()
async def invoke_handler(request: ResponsesAgentRequest) -> ResponsesAgentResponse:
    outputs = [
        event.item
        async for event in stream_handler(request)
        if event.type == "response.output_item.done"
    ]
    return ResponsesAgentResponse(output=outputs)


@stream()
async def stream_handler(
    request: ResponsesAgentRequest,
) -> AsyncGenerator[ResponsesAgentStreamEvent, None]:
    if session_id := get_session_id(request):
        mlflow.update_current_trace(metadata={"mlflow.trace.session": session_id})

    # By default, uses service principal credentials.
    # For on-behalf-of user authentication, use get_user_workspace_client() instead:
    #   agent = await init_agent(workspace_client=get_user_workspace_client())
    agent = await init_agent()
    chat_messages = to_chat_completions_input([i.model_dump() for i in request.input])
    messages = {"messages": [{"role": "system", "content": SYSTEM_PROMPT}] + chat_messages}

    async for event in process_agent_astream_events(
        agent.astream(input=messages, stream_mode=["updates", "messages"])
    ):
        yield event

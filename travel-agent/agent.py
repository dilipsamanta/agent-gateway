"""travel-agent: an A2A (Agent2Agent) specialist that plans trips.

Other agents reach it over A2A through agentgateway, and it reaches its own tools over MCP
through agentgateway too:

    agent --A2A--> agentgateway --> travel-agent --MCP--> agentgateway --> mcp-tool

Endpoints:
  GET  /.well-known/agent-card.json  A2A Agent Card (name, skills, where to send messages)
  POST /                             A2A JSON-RPC endpoint (SendMessage, GetTask, ...)
  GET  /healthz                      liveness probe

MCP_URL must point at agentgateway's MCP route, and PUBLIC_URL at agentgateway's A2A route
for this agent, so that callers who read the Agent Card also go through the gateway.
"""

import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import openai
from a2a.helpers import new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, TransportProtocol
from fastapi import FastAPI
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

MCP_URL = os.getenv("MCP_URL", "http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp")
PUBLIC_URL = os.getenv("PUBLIC_URL", "http://agentgateway-proxy.agentgateway-system.svc.cluster.local/a2a/travel")
MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna")
REASONING_EFFORT = os.getenv("AGENT_REASONING_EFFORT", "").strip()
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "10"))
SYSTEM_PROMPT = os.getenv(
    "AGENT_SYSTEM_PROMPT",
    "You are a travel planning specialist. Another agent sends you travel questions. Use the "
    "weather and time tools for every place the question mentions, compare them where useful, "
    "and give a short, concrete recommendation based on what the tools return. The weather "
    "data is demo data; say so if the user seems to rely on it.",
)

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("travel-agent")

AGENT_CARD = AgentCard(
    name="Travel Agent",
    description="Plans trips: compares destinations using current (demo) weather and local time.",
    version="0.1.0",
    supported_interfaces=[
        AgentInterface(
            url=PUBLIC_URL,
            protocol_binding=TransportProtocol.JSONRPC.value,
            protocol_version=PROTOCOL_VERSION_CURRENT,
        )
    ],
    capabilities=AgentCapabilities(streaming=False, push_notifications=False),
    default_input_modes=["text/plain"],
    default_output_modes=["text/plain"],
    skills=[
        AgentSkill(
            id="plan_trip",
            name="Plan a trip",
            description="Answers travel questions such as which destination has better weather, "
            "or what time it is there now, using weather and time tools.",
            tags=["travel", "weather", "time"],
            examples=["Should I visit Paris or Rome this weekend?", "What time is it in Tokyo, and is it warm?"],
        )
    ],
)


@asynccontextmanager
async def mcp_session():
    """Open an MCP session to agentgateway for the length of one request."""
    async with streamable_http_client(MCP_URL) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def _root_cause(exc: BaseException) -> BaseException:
    """The MCP client runs in anyio task groups, which wrap errors in ExceptionGroups; unwrap them."""
    while isinstance(exc, BaseExceptionGroup) and len(exc.exceptions) == 1:
        exc = exc.exceptions[0]
    return exc


def _to_openai_tool(tool) -> dict:
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description or "",
        "parameters": tool.input_schema or {"type": "object", "properties": {}},
        "strict": False,
    }


def _tool_output(result) -> str:
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    text = "\n".join(texts) if texts else json.dumps(result.model_dump(mode="json", by_alias=True, exclude_none=True))
    return f"ERROR: {text}" if result.is_error else text


async def plan(question: str) -> str:
    """Answer one travel question with the OpenAI model and the MCP tools behind agentgateway."""
    if not os.getenv("OPENAI_API_KEY"):
        return "travel-agent has no OpenAI credentials: set OPENAI_API_KEY (see travel-agent/k8s/10-travel-agent.yaml)."

    client = openai.AsyncOpenAI()
    try:
        async with mcp_session() as session:
            tools = [_to_openai_tool(t) for t in (await session.list_tools()).tools]
            params: dict[str, Any] = {"model": MODEL, "instructions": SYSTEM_PROMPT, "tools": tools}
            if REASONING_EFFORT:
                params["reasoning"] = {"effort": REASONING_EFFORT}

            response = await client.responses.create(input=question, **params)
            for _ in range(MAX_STEPS):
                calls = [item for item in response.output if item.type == "function_call"]
                if not calls:
                    break
                outputs = []
                for call in calls:
                    try:
                        args = json.loads(call.arguments or "{}")
                    except json.JSONDecodeError:
                        output = "ERROR: the arguments were not valid JSON"
                    else:
                        log.info("function_call %s %s", call.name, json.dumps(args))
                        output = _tool_output(await session.call_tool(call.name, args))
                    outputs.append({"type": "function_call_output", "call_id": call.call_id, "output": output})
                response = await client.responses.create(input=outputs, previous_response_id=response.id, **params)
            else:
                log.warning("stopped after %d tool rounds (AGENT_MAX_STEPS)", MAX_STEPS)
    except Exception as wrapped:
        exc = _root_cause(wrapped)
        log.exception("plan failed")
        if isinstance(exc, openai.AuthenticationError):
            return f"travel-agent could not use OpenAI: authentication failed ({exc.message})"
        if isinstance(exc, openai.APIError):
            return f"travel-agent could not use OpenAI: {exc.message}"
        return f"travel-agent failed: {exc!r}"

    return response.output_text or "travel-agent produced no answer."


class TravelAgentExecutor(AgentExecutor):
    """Turns each A2A message into one plan() call and replies with a single text message."""

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        question = context.get_user_input()
        log.info("A2A request: %s", question)
        answer = await plan(question)
        await event_queue.enqueue_event(
            new_text_message(answer, context_id=context.context_id, task_id=context.task_id)
        )

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        raise NotImplementedError("travel-agent answers immediately; there is nothing to cancel")


app = FastAPI(title="travel-agent (A2A)")

_handler = DefaultRequestHandler(
    agent_executor=TravelAgentExecutor(), task_store=InMemoryTaskStore(), agent_card=AGENT_CARD
)
add_a2a_routes_to_fastapi(
    app,
    agent_card_routes=create_agent_card_routes(AGENT_CARD),
    # enable_v0_3_compat also accepts A2A v0.3 clients (message/send).
    jsonrpc_routes=create_jsonrpc_routes(_handler, rpc_url="/", enable_v0_3_compat=True),
)


@app.get("/healthz")
async def healthz() -> dict:
    return {
        "status": "ok",
        "mcp_url": MCP_URL,
        "public_url": PUBLIC_URL,
        "provider": "openai",
        "model": MODEL,
        "llm_configured": bool(os.getenv("OPENAI_API_KEY")),
    }

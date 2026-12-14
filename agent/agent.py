"""Demo agent that reaches its MCP tools only through agentgateway.

Endpoints:
  GET  /healthz  liveness probe
  GET  /tools    list the tools agentgateway exposes (no LLM, no API key needed)
  POST /call     call one tool by name through agentgateway (no LLM, no API key needed)
  POST /ask      ask a question; an OpenAI model decides which tools to call, through agentgateway.
                 Besides the MCP tools it can delegate travel questions to travel-agent over A2A.

MCP_URL must point at agentgateway's MCP route, not at the tool server, e.g.
  http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp
TRAVEL_AGENT_URL must point at agentgateway's A2A route for travel-agent (empty disables it), e.g.
  http://agentgateway-proxy.agentgateway-system.svc.cluster.local/a2a/travel
"""

import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import httpx
import openai
from a2a.client import A2ACardResolver, ClientConfig, create_client
from a2a.helpers import get_stream_response_text, new_text_message
from a2a.types import Role, SendMessageRequest
from fastapi import FastAPI, HTTPException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

MCP_URL = os.getenv("MCP_URL", "http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp")
MODEL = os.getenv("OPENAI_MODEL", "gpt-6-luna")
# Optional: "low" / "medium" / "high". Only reasoning models accept it, so it is sent only when set.
REASONING_EFFORT = os.getenv("AGENT_REASONING_EFFORT", "").strip()
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "10"))
TRAVEL_AGENT_URL = os.getenv(
    "TRAVEL_AGENT_URL", "http://agentgateway-proxy.agentgateway-system.svc.cluster.local/a2a/travel"
).strip().rstrip("/")
A2A_TIMEOUT_SECONDS = float(os.getenv("A2A_TIMEOUT_SECONDS", "240"))
SYSTEM_PROMPT = os.getenv(
    "AGENT_SYSTEM_PROMPT",
    "You are a helpful assistant. Use the available tools whenever they can answer part of the "
    "question, and base your answer on what they return. Trip planning and destination "
    "comparisons belong to the travel agent: pass those to ask_travel_agent rather than "
    "answering them yourself. Keep the answer short.",
)

# A tool the model can call that is not an MCP tool: delegation to travel-agent over A2A.
TRAVEL_TOOL = {
    "type": "function",
    "name": "ask_travel_agent",
    "description": "Ask the travel agent, a separate specialist agent, a travel planning question "
    "(which destination to pick, weather and local time at places you might visit). "
    "It answers in plain text.",
    "parameters": {
        "type": "object",
        "properties": {"question": {"type": "string", "description": "The full travel question, with all places and dates."}},
        "required": ["question"],
        "additionalProperties": False,
    },
    "strict": True,
}

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("agent")

app = FastAPI(title="agentgateway demo agent")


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


def _has_openai_credentials() -> bool:
    return bool(os.getenv("OPENAI_API_KEY"))


def _to_openai_tool(tool) -> dict:
    """Describe an MCP tool as an OpenAI Responses API function tool."""
    return {
        "type": "function",
        "name": tool.name,
        "description": tool.description or "",
        "parameters": tool.input_schema or {"type": "object", "properties": {}},
        # MCP schemas have optional arguments with defaults, which strict mode does not allow.
        "strict": False,
    }


def _tool_output(result) -> str:
    """Flatten an MCP tool result into the text the model reads."""
    texts = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    text = "\n".join(texts) if texts else json.dumps(result.model_dump(mode="json", by_alias=True, exclude_none=True))
    return f"ERROR: {text}" if result.is_error else text


async def ask_travel_agent(question: str) -> str:
    """Send one A2A message to travel-agent through agentgateway and return its text reply."""
    async with httpx.AsyncClient(timeout=A2A_TIMEOUT_SECONDS) as http:
        card = await A2ACardResolver(http, TRAVEL_AGENT_URL).get_agent_card()
        # Whatever address the Agent Card advertises, send the message to the gateway route.
        for interface in card.supported_interfaces:
            interface.url = TRAVEL_AGENT_URL
        client = await create_client(card, client_config=ClientConfig(streaming=False, httpx_client=http))
        try:
            request = SendMessageRequest(message=new_text_message(question, role=Role.ROLE_USER))
            replies = [get_stream_response_text(event) async for event in client.send_message(request)]
        finally:
            await client.close()
    return "\n".join(r for r in replies if r) or "The travel agent returned no text."


async def _delegate_to_travel_agent(args: dict) -> str:
    """Run ask_travel_agent for the model; failures become text the model can read."""
    try:
        return await ask_travel_agent(str(args.get("question", "")))
    except Exception as wrapped:
        exc = _root_cause(wrapped)
        log.exception("A2A call to travel-agent via %s failed", TRAVEL_AGENT_URL)
        return f"ERROR: could not reach the travel agent via agentgateway ({exc!r})"


class CallRequest(BaseModel):
    name: str = Field(description="Tool name as listed by GET /tools")
    arguments: dict[str, Any] = Field(default_factory=dict)


class AskRequest(BaseModel):
    question: str


@app.get("/healthz")
async def healthz() -> dict:
    return {
        "status": "ok",
        "mcp_url": MCP_URL,
        "provider": "openai",
        "model": MODEL,
        "llm_configured": _has_openai_credentials(),
        "travel_agent_url": TRAVEL_AGENT_URL or None,
    }


@app.get("/tools")
async def list_tools() -> dict:
    try:
        async with mcp_session() as session:
            result = await session.list_tools()
    except Exception as exc:  # surface gateway/connectivity problems to the caller
        log.exception("list_tools via %s failed", MCP_URL)
        raise HTTPException(status_code=502, detail=f"MCP via gateway failed: {_root_cause(exc)!r}") from exc
    # by_alias=True gives the MCP wire names (inputSchema, isError, ...) in the JSON response.
    return {
        "mcp_url": MCP_URL,
        "tools": [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in result.tools],
    }


@app.post("/call")
async def call_tool(req: CallRequest) -> dict:
    try:
        async with mcp_session() as session:
            result = await session.call_tool(req.name, req.arguments)
    except Exception as exc:
        log.exception("call_tool %s via %s failed", req.name, MCP_URL)
        raise HTTPException(status_code=502, detail=f"MCP via gateway failed: {_root_cause(exc)!r}") from exc
    return {"tool": req.name, **result.model_dump(mode="json", by_alias=True, exclude_none=True)}


@app.post("/ask")
async def ask(req: AskRequest) -> dict:
    if not _has_openai_credentials():
        raise HTTPException(
            status_code=503,
            detail="No OpenAI credentials: set OPENAI_API_KEY (see agent/k8s/10-agent.yaml). /tools and /call work without it.",
        )

    client = openai.AsyncOpenAI()  # reads OPENAI_API_KEY (and OPENAI_BASE_URL, if set)
    trace: list[dict] = []
    try:
        async with mcp_session() as session:
            tools = [_to_openai_tool(t) for t in (await session.list_tools()).tools]
            if TRAVEL_AGENT_URL:
                tools.append(TRAVEL_TOOL)
            params: dict[str, Any] = {"model": MODEL, "instructions": SYSTEM_PROMPT, "tools": tools}
            if REASONING_EFFORT:
                params["reasoning"] = {"effort": REASONING_EFFORT}

            response = await client.responses.create(input=req.question, **params)
            steps = 0
            while calls := [item for item in response.output if item.type == "function_call"]:
                if steps >= MAX_STEPS:
                    log.warning("stopping after %d tool rounds (AGENT_MAX_STEPS)", MAX_STEPS)
                    return {"answer": response.output_text or None, "stop_reason": "max_steps",
                            "model": response.model, "tool_calls": trace}
                steps += 1

                outputs = []
                for call in calls:
                    try:
                        args = json.loads(call.arguments or "{}")
                    except json.JSONDecodeError:
                        args, output = None, "ERROR: the arguments were not valid JSON"
                    else:
                        log.info("function_call %s %s", call.name, json.dumps(args))
                        if call.name == TRAVEL_TOOL["name"]:
                            output = await _delegate_to_travel_agent(args)
                        else:
                            output = _tool_output(await session.call_tool(call.name, args))
                    entry = {"tool": call.name, "input": args}
                    if call.name == TRAVEL_TOOL["name"]:
                        entry.update(via="A2A", agent="travel-agent", output=output)
                    trace.append(entry)
                    outputs.append({"type": "function_call_output", "call_id": call.call_id, "output": output})

                # previous_response_id carries the conversation; instructions and tools must be re-sent.
                response = await client.responses.create(
                    input=outputs, previous_response_id=response.id, **params
                )
    except Exception as wrapped:
        exc = _root_cause(wrapped)
        if isinstance(exc, openai.AuthenticationError):
            raise HTTPException(status_code=401, detail=f"OpenAI auth failed: {exc.message}") from wrapped
        if isinstance(exc, openai.RateLimitError):
            raise HTTPException(status_code=429, detail=f"OpenAI rate limit: {exc.message}") from wrapped
        if isinstance(exc, openai.NotFoundError):
            raise HTTPException(status_code=502, detail=f"OpenAI model {MODEL!r} not found or not available to this key: {exc.message}") from wrapped
        if isinstance(exc, openai.APIStatusError):
            raise HTTPException(status_code=502, detail=f"OpenAI API error {exc.status_code}: {exc.message}") from wrapped
        if isinstance(exc, openai.APIConnectionError):
            raise HTTPException(status_code=502, detail=f"Could not reach OpenAI API: {exc!r}") from wrapped
        log.exception("ask failed")
        raise HTTPException(status_code=502, detail=f"Agent run failed: {exc!r}") from wrapped

    refused = any(
        content.type == "refusal"
        for item in response.output if item.type == "message"
        for content in item.content
    )
    if refused:
        return {"answer": None, "stop_reason": "refusal", "model": response.model, "tool_calls": trace}

    stop_reason = response.status
    if response.status == "incomplete" and response.incomplete_details:
        stop_reason = f"incomplete: {response.incomplete_details.reason}"
    return {"answer": response.output_text, "stop_reason": stop_reason, "model": response.model, "tool_calls": trace}

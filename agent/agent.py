"""Demo agent that reaches its MCP tools only through agentgateway.

Endpoints:
  GET  /healthz  liveness probe
  GET  /tools    list the tools agentgateway exposes (no LLM, no API key needed)
  POST /call     call one tool by name through agentgateway (no LLM, no API key needed)
  POST /ask      ask a question; Claude decides which tools to call, through agentgateway

MCP_URL must point at agentgateway's MCP route, not at the tool server, e.g.
  http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp
"""

import json
import logging
import os
from contextlib import asynccontextmanager
from typing import Any

import anthropic
from anthropic.lib.tools.mcp import async_mcp_tool
from fastapi import FastAPI, HTTPException
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from pydantic import BaseModel, Field

MCP_URL = os.getenv("MCP_URL", "http://agentgateway-proxy.agentgateway-system.svc.cluster.local/mcp")
MODEL = os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5")
EFFORT = os.getenv("AGENT_EFFORT", "medium")
MAX_STEPS = int(os.getenv("AGENT_MAX_STEPS", "10"))
SYSTEM_PROMPT = os.getenv(
    "AGENT_SYSTEM_PROMPT",
    "You are a helpful assistant. Use the available tools whenever they can answer part of the "
    "question, and base your answer on what they return. Keep the answer short.",
)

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


def _has_anthropic_credentials() -> bool:
    return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))


class CallRequest(BaseModel):
    name: str = Field(description="Tool name as listed by GET /tools")
    arguments: dict[str, Any] = Field(default_factory=dict)


class AskRequest(BaseModel):
    question: str


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "mcp_url": MCP_URL, "model": MODEL, "llm_configured": _has_anthropic_credentials()}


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
    if not _has_anthropic_credentials():
        raise HTTPException(
            status_code=503,
            detail="No Anthropic credentials: set ANTHROPIC_API_KEY (see agent/k8s/10-agent.yaml). /tools and /call work without it.",
        )

    client = anthropic.AsyncAnthropic()
    trace: list[dict] = []
    final = None
    try:
        async with mcp_session() as session:
            mcp_tools = (await session.list_tools()).tools
            runner = client.beta.messages.tool_runner(
                model=MODEL,
                max_tokens=16000,
                max_iterations=MAX_STEPS,
                system=SYSTEM_PROMPT,
                thinking={"type": "adaptive"},
                output_config={"effort": EFFORT},
                # On a safety refusal, let the API retry on a suitable fallback model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                tools=[async_mcp_tool(t, session) for t in mcp_tools],
                messages=[{"role": "user", "content": req.question}],
            )
            async for message in runner:
                final = message
                for block in message.content:
                    if block.type == "tool_use":
                        log.info("tool_use %s %s", block.name, json.dumps(block.input))
                        trace.append({"tool": block.name, "input": block.input})
    except Exception as wrapped:
        exc = _root_cause(wrapped)
        if isinstance(exc, anthropic.AuthenticationError):
            raise HTTPException(status_code=401, detail=f"Anthropic auth failed: {exc.message}") from wrapped
        if isinstance(exc, anthropic.RateLimitError):
            raise HTTPException(status_code=429, detail=f"Anthropic rate limit: {exc.message}") from wrapped
        if isinstance(exc, anthropic.APIStatusError):
            raise HTTPException(status_code=502, detail=f"Anthropic API error {exc.status_code}: {exc.message}") from wrapped
        if isinstance(exc, anthropic.APIConnectionError):
            raise HTTPException(status_code=502, detail=f"Could not reach Anthropic API: {exc!r}") from wrapped
        log.exception("ask failed")
        raise HTTPException(status_code=502, detail=f"Agent run failed: {exc!r}") from wrapped

    if final is None:
        raise HTTPException(status_code=502, detail="Model returned no message")
    if final.stop_reason == "refusal":
        return {"answer": None, "stop_reason": "refusal", "tool_calls": trace}

    answer = "".join(b.text for b in final.content if b.type == "text")
    return {"answer": answer, "stop_reason": final.stop_reason, "model": final.model, "tool_calls": trace}

"""Simple web UI for the demo agent.

Serves one HTML page and proxies its API calls to the agent Service, so the browser only
ever talks to this app (no CORS, and the agent stays a ClusterIP Service).

  browser -> ui (/api/*) -> agent -> agentgateway -> mcp-tool
"""

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

AGENT_URL = os.getenv("AGENT_URL", "http://agent.agent.svc.cluster.local:8080").rstrip("/")
# /ask runs a model plus several tool calls, so give it plenty of time.
TIMEOUT = httpx.Timeout(float(os.getenv("AGENT_TIMEOUT_SECONDS", "300")), connect=5.0)
STATIC_DIR = Path(__file__).parent / "static"

# Only these agent endpoints are reachable through the UI.
ALLOWED = {("GET", "healthz"), ("GET", "tools"), ("POST", "call"), ("POST", "ask")}

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("ui")


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.http = httpx.AsyncClient(base_url=AGENT_URL, timeout=TIMEOUT)
    log.info("Proxying /api/* to %s", AGENT_URL)
    yield
    await app.state.http.aclose()


app = FastAPI(title="agent demo UI", lifespan=lifespan)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz() -> dict:
    return {"status": "ok", "agent_url": AGENT_URL}


@app.api_route("/api/{path}", methods=["GET", "POST"])
async def proxy(path: str, request: Request) -> JSONResponse:
    if (request.method, path) not in ALLOWED:
        return JSONResponse({"detail": f"{request.method} /api/{path} is not allowed"}, status_code=404)
    try:
        upstream = await request.app.state.http.request(
            request.method,
            f"/{path}",
            content=await request.body() if request.method == "POST" else None,
            headers={"content-type": "application/json"},
        )
    except httpx.HTTPError as exc:
        log.warning("agent call %s /%s failed: %r", request.method, path, exc)
        return JSONResponse({"detail": f"Could not reach the agent at {AGENT_URL}: {exc!r}"}, status_code=502)
    try:
        body = upstream.json()
    except ValueError:
        body = {"detail": upstream.text}
    return JSONResponse(body, status_code=upstream.status_code)

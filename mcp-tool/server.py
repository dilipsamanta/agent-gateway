"""Demo MCP tool server.

Serves a few simple tools over MCP Streamable HTTP at http://<host>:<port>/mcp.
In minikube the agent never calls this service directly: it calls agentgateway,
which forwards MCP traffic here.

Every tool result carries `served_by` (the pod hostname) so you can see which
replica handled a call that came through the gateway.
"""

import logging
import os
import socket
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from starlette.requests import Request
from starlette.responses import JSONResponse

HOST = os.getenv("HOST", "0.0.0.0")
PORT = int(os.getenv("PORT", "8000"))
HOSTNAME = socket.gethostname()

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("mcp-tool")

mcp = MCPServer(
    name="demo-tools",
    version="0.1.0",
    instructions="Demo tools for testing agentgateway: weather lookup, arithmetic, and current time.",
)


@mcp.tool()
def get_weather(city: str) -> dict:
    """Get the current weather for a city.

    This is fake, deterministic demo data: the same city always returns the same result.

    Args:
        city: City name, for example "Bengaluru" or "Paris".
    """
    log.info("tool=get_weather city=%r", city)
    seed = sum(ord(c) for c in city.strip().lower())
    conditions = ["sunny", "cloudy", "rainy", "windy", "foggy", "stormy"]
    return {
        "city": city,
        "temperature_c": 10 + seed % 25,
        "humidity_pct": 30 + seed % 60,
        "condition": conditions[seed % len(conditions)],
        "note": "demo data, not a real forecast",
        "served_by": HOSTNAME,
    }


@mcp.tool()
def calculate(a: float, b: float, operation: str) -> dict:
    """Do basic arithmetic on two numbers.

    Args:
        a: The first number.
        b: The second number.
        operation: One of "add", "subtract", "multiply", "divide".
    """
    log.info("tool=calculate a=%s b=%s operation=%r", a, b, operation)
    ops = {
        "add": lambda: a + b,
        "subtract": lambda: a - b,
        "multiply": lambda: a * b,
        "divide": lambda: a / b,
    }
    if operation not in ops:
        raise ToolError(f"Unknown operation {operation!r}; use one of {sorted(ops)}")
    if operation == "divide" and b == 0:
        raise ToolError("Cannot divide by zero")
    return {"a": a, "b": b, "operation": operation, "result": ops[operation](), "served_by": HOSTNAME}


@mcp.tool()
def get_current_time(timezone: str = "UTC") -> dict:
    """Get the current date and time in an IANA timezone.

    Args:
        timezone: IANA timezone name, for example "Asia/Kolkata" or "Europe/London". Defaults to UTC.
    """
    log.info("tool=get_current_time timezone=%r", timezone)
    try:
        now = datetime.now(ZoneInfo(timezone))
    except ZoneInfoNotFoundError:
        raise ToolError(f"Unknown timezone {timezone!r}") from None
    return {"timezone": timezone, "iso_time": now.isoformat(timespec="seconds"), "served_by": HOSTNAME}


@mcp.custom_route("/healthz", methods=["GET"])
async def healthz(_: Request) -> JSONResponse:
    """Liveness/readiness probe for Kubernetes."""
    return JSONResponse({"status": "ok", "served_by": HOSTNAME})


if __name__ == "__main__":
    log.info("Starting MCP server on %s:%s (streamable HTTP at /mcp)", HOST, PORT)
    # Stateless mode: each request stands alone, so any replica behind the gateway can serve it.
    # Binding to 0.0.0.0 leaves the SDK's localhost-only DNS-rebinding check off, so requests
    # arriving from agentgateway with an in-cluster Host header are accepted.
    mcp.run(transport="streamable-http", host=HOST, port=PORT, stateless_http=True)

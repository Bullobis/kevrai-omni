"""Version-neutral in-process MCP test server helpers.

mcp 1.x exposes ``FastMCP``; mcp 2.x renamed it to ``MCPServer`` and moved the
HTTP host/port from the constructor to ``run_streamable_http_async``. The
production client supports both, so the tests must build a server against
whichever SDK the environment has instead of pinning the suite to 1.x.
"""
from __future__ import annotations

import inspect
from typing import Any

try:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as _Server
except ImportError:  # mcp 2.x
    from mcp.server.mcpserver import MCPServer as _Server


def make_server(name: str, host: str = "127.0.0.1", port: int = 8000) -> Any:
    params = inspect.signature(_Server.__init__).parameters
    if "host" in params:
        return _Server(name, host=host, port=port)
    return _Server(name)


async def run_http(server: Any, host: str, port: int) -> None:
    params = inspect.signature(server.run_streamable_http_async).parameters
    if "host" in params:
        await server.run_streamable_http_async(host=host, port=port)
    else:
        await server.run_streamable_http_async()

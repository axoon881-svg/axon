"""Start the Agent Factory MCP server over stdio with a real MCP client and call its tools."""
import sys
from pathlib import Path

import anyio
import pytest

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parent.parent
EXPECTED = {"factory_status", "list_agents", "get_leads", "list_drafts", "read_output", "run_agent", "get_run", "stop_agent"}


async def _session_calls(calls):
    params = StdioServerParameters(command=sys.executable, args=["-m", "factory.mcp_server"], cwd=str(ROOT))
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            results = {}
            for name, args in calls:
                r = await session.call_tool(name, args)
                results[name] = "".join(getattr(c, "text", "") for c in r.content)
            return {t.name for t in tools.tools}, results


def test_mcp_server_tools_over_stdio():
    names, results = anyio.run(_session_calls, [
        ("factory_status", {}),
        ("read_output", {"path": "../../.env"}),
        ("list_drafts", {"status": "pending", "limit": 2}),
    ])
    assert EXPECTED <= names
    assert not any(n.startswith(("approve", "reject", "send")) for n in names)   # humans approve in the dashboard
    assert "Provider:" in results["factory_status"]
    assert "Error" in results["read_output"]                                        # can't escape the business folder
    assert "dashboard" in results["list_drafts"]

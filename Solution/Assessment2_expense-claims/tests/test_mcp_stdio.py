"""The external stdio MCP server really starts as a separate process and answers over MCP."""
import asyncio
import os
import sys

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from expense_review import config, store


async def _session_calls():
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "expense_review.claims_mcp"],
        env={**os.environ, "PYTHONPATH": str(config.ROOT), "EXPENSE_WORKSPACE": str(config.WORKSPACE)})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = [t.name for t in (await session.list_tools()).tools]
            listed = (await session.call_tool("list_claims", {"status": "pending"})).content[0].text
            read_ok = (await session.call_tool("read_claim", {"claim_id": "CLM-3008"})).content[0].text
            read_bad = (await session.call_tool("read_claim", {"claim_id": "../x"})).content[0].text
            bad_status = (await session.call_tool("list_claims", {"status": "nope"})).content[0].text
            return tools, listed, read_ok, read_bad, bad_status


def test_stdio_server_lists_and_reads_claims():
    store.seed_samples()
    tools, listed, read_ok, read_bad, bad_status = asyncio.run(_session_calls())
    assert {"list_claims", "read_claim"} <= set(tools)
    assert "CLM-3001" in listed
    assert "untrusted" in read_ok and "gym membership" in read_ok     # description is fenced as untrusted data
    assert read_bad.startswith("No claim")                             # bad id: a helpful message, not a crash
    assert bad_status.startswith("status must be")

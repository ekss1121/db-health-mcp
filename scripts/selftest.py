#!/usr/bin/env python3
"""Self-test: launch the server over stdio, do the MCP handshake, list the
tools, and verify the error paths — including engine dispatch for both
mysql:// and postgresql:// URLs (pointed at an unreachable port, so no
live database is needed).

Usage:
    python scripts/selftest.py
"""

import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

EXPECTED_TOOLS = {
    "health_report",
    "db_overview",
    "slow_queries",
    "missing_indexes",
    "table_bloat",
    "index_usage",
}


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "db_health_mcp.server"],
        env={
            **{k: v for k, v in os.environ.items() if k != "DATABASE_URL"},
            "PYTHONPATH": "src",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = {t.name for t in tools.tools}
            print("Tools exposed:", ", ".join(sorted(names)))
            missing = EXPECTED_TOOLS - names
            if missing:
                print("FAIL: missing tools:", ", ".join(sorted(missing)))
                return 1

            # With no DATABASE_URL configured the tool must return a clean
            # error message, not crash the server.
            result = await session.call_tool("db_overview", {})
            text = result.content[0].text if result.content else ""
            print("db_overview without DATABASE_URL ->", text[:120])
            if "DATABASE_URL" not in text:
                print("FAIL: expected a configuration error mentioning DATABASE_URL")
                return 1

            # Engine dispatch: both schemes must route to their backend and
            # fail cleanly (unreachable port 1) instead of crashing.
            for scheme_url in (
                "mysql://root@127.0.0.1:1/dbhealth",
                "postgresql://postgres@127.0.0.1:1/dbhealth",
            ):
                result = await session.call_tool(
                    "health_report", {"database_url": scheme_url}
                )
                text = result.content[0].text if result.content else ""
                print(f"health_report {scheme_url.split(':')[0]} ->", text[:120])
                if "error" not in text:
                    print("FAIL: expected a clean connection error for", scheme_url)
                    return 1

            # A bad scheme must be rejected with guidance, not a traceback.
            result = await session.call_tool(
                "db_overview", {"database_url": "sqlite:///tmp/x.db"}
            )
            text = result.content[0].text if result.content else ""
            print("db_overview with sqlite:// URL ->", text[:120])
            if "Unsupported" not in text:
                print("FAIL: expected an unsupported-scheme error")
                return 1

    print("OK: handshake, tool list, dispatch, and error paths all work.")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

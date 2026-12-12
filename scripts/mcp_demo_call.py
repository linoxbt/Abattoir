"""Call Abattoir's MCP server the way any agent would, and print what comes back.

Usage: python scripts/mcp_demo_call.py <base-url>

Used for the MCP segment of the demo video: the output is printed line by line as it arrives.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time

from mcp.client import Client


def say(line: str = "") -> None:
    print(line, flush=True)


async def main(base: str) -> None:
    url = f"{base.rstrip('/')}/mcp"
    say(f"connecting to {url}")
    async with Client(url) as client:
        tools = await client.list_tools()
        say(f"tools: {', '.join(t.name for t in tools.tools)}")
        say()
        say('> audit_workbook({"demo": true})')
        t0 = time.perf_counter()
        result = await client.call_tool("audit_workbook", {"demo": True})
        data = result.structured_content or json.loads(result.content[0].text)
        say(f"  status {data['status']} in {time.perf_counter() - t0:.1f} s · "
            f"{data['rules']} rules · {data['experiments_run']:,} recalculations · "
            f"{data['experiments_failed']} failed")
        for f in data["findings"]:
            impact = f["impact"] or "not an error: declared one-off"
            say(f"  {f['id']}  {f['severity'].upper():<6}  {f['culprit']:<12}  {impact}")
        say(f"  corrected workbook: {data['download_url']}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/mcp_demo_call.py <base-url>")
    asyncio.run(main(sys.argv[1]))

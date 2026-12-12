"""MCP server (spec §11). Phase 0: the server object only; tools arrive in Phase 5."""

from __future__ import annotations

from mcp.server import MCPServer


def build_mcp_server(audits=None) -> MCPServer:
    return MCPServer(
        "abattoir",
        instructions=(
            "Abattoir audits financial-model .xlsx files by inferring rules from row labels "
            "and testing them with real recalculations."
        ),
    )

"""Deterministic read-only MCP fixture used by the integration suite."""
from mcp.server.mcpserver import MCPServer

server = MCPServer("office_demo")


@server.tool()
async def lookup_target(region: str) -> dict:
    """Return the sample sales target for a region."""
    return {"region": region, "target": 180, "unit": "CNY"}


if __name__ == "__main__":
    server.run(transport="stdio")

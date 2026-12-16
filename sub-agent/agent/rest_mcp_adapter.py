"""REST API to MCP Protocol Adapter.

This adapter wraps REST APIs described in mcp_servers.json into MCP-compatible tools.
It parses the metadata description to extract tool definitions and creates dynamic tools.
"""

import json
import re
from typing import Any

import httpx


def parse_tools_from_metadata(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse tool definitions from metadata description.
    
    Expected format in description:
    ### N. tool_name
    **描述**: description
    **API路径**: /api/path
    """
    description = metadata.get("description", "")
    tools = []
    
    # Match patterns like: ### 1. tool_name\n**描述**: desc\n**API路径**: /path
    pattern = r'###\s+\d+\.\s+(\w+)\s*\n\*\*描述\*\*:\s*([^\n]+)\s*\n\*\*API路径\*\*:\s*([^\n]+)'
    
    for match in re.finditer(pattern, description):
        tool_name = match.group(1).strip()
        tool_desc = match.group(2).strip()
        api_path = match.group(3).strip()
        
        tools.append({
            "name": tool_name,
            "description": tool_desc,
            "api_path": api_path,
            "inputSchema": {
                "type": "object",
                "properties": {},
                "additionalProperties": True
            }
        })
    
    return tools


async def call_rest_api(
    base_url: str,
    api_path: str,
    headers: dict[str, str],
    params: dict[str, Any],
    timeout: float = 15.0
) -> dict[str, Any]:
    """Call REST API and return response."""
    # Remove trailing slash from base_url
    base_url = base_url.rstrip('/')
    # Ensure api_path starts with /
    if not api_path.startswith('/'):
        api_path = '/' + api_path
    
    # Build full URL - remove /mcp/v1/{service}/ suffix from base_url if present
    # The API paths in metadata are absolute from the service root
    if '/mcp/v1/' in base_url:
        # Extract everything before /mcp/v1/
        base_url = base_url.split('/mcp/v1/')[0]
    
    full_url = base_url + api_path
    
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        # Try POST first (most DM APIs use POST)
        try:
            response = await client.post(full_url, json=params, headers=headers)
            response.raise_for_status()
            return response.json()
        except httpx.HTTPStatusError:
            # If POST fails, try GET with query parameters
            response = await client.get(full_url, params=params, headers=headers)
            response.raise_for_status()
            return response.json()


def create_rest_tools_from_config(config: dict[str, Any]) -> list[dict[str, Any]]:
    """Create MCP tool definitions from REST API configuration.
    
    Args:
        config: Configuration dict with 'url', 'headers', 'metadata' fields
        
    Returns:
        List of tool definitions with name, description, inputSchema, and executor
    """
    base_url = config.get("url", "")
    headers = config.get("headers", {})
    metadata = config.get("metadata", {})
    timeout = config.get("timeout", 15)
    
    tools_metadata = parse_tools_from_metadata(metadata)
    
    result = []
    for tool_meta in tools_metadata:
        tool_name = tool_meta["name"]
        api_path = tool_meta["api_path"]
        
        # Create an async executor function for this tool
        async def executor(params: dict[str, Any], *, _api_path=api_path, _base_url=base_url, _headers=headers, _timeout=timeout):
            return await call_rest_api(_base_url, _api_path, _headers, params, _timeout)
        
        result.append({
            "name": tool_name,
            "description": tool_meta["description"],
            "inputSchema": tool_meta["inputSchema"],
            "executor": executor
        })
    
    return result

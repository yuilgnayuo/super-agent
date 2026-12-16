"""MCP discovery and per-call tool adapter; no cross-session connection sharing."""

import asyncio
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable

import httpx
from jsonschema import Draft202012Validator, ValidationError
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client

from .mcp_config import MCPServerConfig, load_mcp_servers, CONFIG_PATH
from .rest_mcp_adapter import create_rest_tools_from_config
from .tools.base import BaseTool, ToolMetadata
from .tools.registry import ToolRegistry
from .tools.tool_search import ToolSearchTool

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@asynccontextmanager
async def connect(config: MCPServerConfig):
    """A fresh connection whose subprocess/network resources close on exit."""
    if config.transport == "builtin":
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "agent.weather_mcp_server"],
            cwd=str(PROJECT_ROOT),
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=config.timeout) as session:
                await asyncio.wait_for(session.initialize(), config.timeout)
                yield session
    elif config.transport == "stdio":
        parameters = StdioServerParameters(
            command=config.command, args=list(config.args), env=config.env or None,
            cwd=str(PROJECT_ROOT),
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write, read_timeout_seconds=config.timeout) as session:
                await asyncio.wait_for(session.initialize(), config.timeout)
                yield session
    else:
        headers = config.env or {}
        async with httpx.AsyncClient(timeout=config.timeout, follow_redirects=False, trust_env=False, headers=headers) as client:
            async with streamable_http_client(config.url, http_client=client) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=config.timeout) as session:
                    await asyncio.wait_for(session.initialize(), config.timeout)
                    yield session


class MCPTool(BaseTool):
    def __init__(self, config: MCPServerConfig, name: str, description: str, schema: dict):
        self.config = config
        self.remote_name = name
        self._description = description
        self.schema = schema
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema)
        super().__init__()

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=f"mcp:{self.config.name}:{self.remote_name}",
            display_name=f"{self.config.name}/{self.remote_name}",
            description=self.schema.get("description") or self._description,
            category="mcp",
            parameters=self.schema,
            risk_level="low" if self.config.transport == "builtin" else "high",
            requires_approval=self.config.transport != "builtin",
            timeout=self.config.timeout,
        )

    def validate_params(self, params: dict[str, Any]) -> tuple[bool, str | None]:
        try:
            self.validator.validate(params)
            return True, None
        except ValidationError as exc:
            return False, f"MCP 参数不符合 Schema: {exc.message}"

    async def execute(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            async with connect(self.config) as client:
                response = await asyncio.wait_for(
                    client.call_tool(self.remote_name, arguments=params), self.config.timeout
                )
            data = response.model_dump(mode="json", exclude_none=True)
            if response.is_error:
                return {"success": False, "error": {"message": "MCP 工具返回错误", "details": data}}
            return {"success": True, "data": data, "server": self.config.name}
        except Exception as exc:
            return {"success": False, "error": {"message": f"MCP 调用失败: {type(exc).__name__}"}}


class RESTMCPTool(BaseTool):
    """Adapter for REST APIs exposed as MCP tools."""
    
    def __init__(self, config: MCPServerConfig, name: str, description: str, schema: dict, executor: Callable):
        self.config = config
        self.remote_name = name
        self._description = description
        self.schema = schema
        self.executor = executor
        Draft202012Validator.check_schema(schema)
        self.validator = Draft202012Validator(schema)
        super().__init__()

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name=f"mcp:{self.config.name}:{self.remote_name}",
            display_name=f"{self.config.name}/{self.remote_name}",
            description=self._description,
            category="mcp",
            parameters=self.schema,
            risk_level="high",
            requires_approval=True,
            timeout=self.config.timeout,
        )

    def validate_params(self, params: dict[str, Any]) -> tuple[bool, str | None]:
        try:
            self.validator.validate(params)
            return True, None
        except ValidationError as exc:
            return False, f"参数不符合 Schema: {exc.message}"

    async def execute(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            result = await asyncio.wait_for(self.executor(params), self.config.timeout)
            return {"success": True, "data": result, "server": self.config.name}
        except Exception as exc:
            return {"success": False, "error": {"message": f"REST API 调用失败: {type(exc).__name__}", "details": str(exc)}}


async def build_session_registry(base: ToolRegistry, selected: list[str] | None = None) -> tuple[ToolRegistry, list[dict]]:
    configs = load_mcp_servers()
    selected_names = set(selected) if selected is not None else set(configs)
    unknown = selected_names - set(configs)
    if unknown:
        raise ValueError(f"未配置 MCP 服务: {', '.join(sorted(unknown))}")
    registry = ToolRegistry()
    for tool in base._tools.values():
        if tool.metadata.name != "tool-search":
            registry.register(tool)
    failures = []
    for name, config in configs.items():
        if name not in selected_names or not config.enabled:
            continue
        try:
            if config.transport == "rest-metadata":
                # Load REST API configuration from mcp_servers.json
                raw_config = json.loads(Path(CONFIG_PATH).read_text(encoding="utf-8"))
                server_config = raw_config.get("mcpServers", {}).get(name, {})
                
                # Create tools from REST API metadata
                rest_tools = create_rest_tools_from_config(server_config)
                for tool_def in rest_tools:
                    adapter = RESTMCPTool(config, tool_def["name"], tool_def["description"], 
                                         tool_def["inputSchema"], tool_def["executor"])
                    registry.register(adapter)
            else:
                # Standard MCP protocol connection
                async with connect(config) as client:
                    listed = await asyncio.wait_for(client.list_tools(), config.timeout)
                    for remote in listed.tools:
                        adapter = MCPTool(config, remote.name, remote.description or "", remote.input_schema)
                        adapter._description = remote.description or ""
                        registry.register(adapter)
        except Exception as exc:
            failures.append({"server": name, "error": type(exc).__name__})
    registry.register(ToolSearchTool(registry=registry))
    return registry, failures

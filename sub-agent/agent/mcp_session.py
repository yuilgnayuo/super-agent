"""Shared MCP session policy for the regular and PER API entry points."""

import json
from typing import Any

from .mcp_config import load_mcp_servers, public_servers
from .mcp_tools import build_session_registry
from .models import Plan
from .tools import ToolRegistry


def selected_servers(config: dict[str, Any]) -> list[str] | None:
    if "mcpServers" in config:
        raise ValueError("mcpServers 只能在项目 config/mcp_servers.json 配置，不能通过会话请求启动服务")
    selected = config.get("enabledMcpServers")
    if selected is not None and (not isinstance(selected, list) or not all(isinstance(x, str) for x in selected)):
        raise ValueError("enabledMcpServers 必须是服务名列表")
    return selected


def approved_calls(plan: Plan | None) -> set[tuple[str, str]]:
    if not plan or plan.user_action != "approve":
        return set()
    return {
        (task.tool, json.dumps(task.params, ensure_ascii=False, sort_keys=True))
        for task in plan.tasks if task.tool.startswith("mcp:")
    }


async def session_tools(base: ToolRegistry, config: dict[str, Any]):
    selected = selected_servers(config)
    return await build_session_registry(base, selected)


def public_config():
    return public_servers(load_mcp_servers())

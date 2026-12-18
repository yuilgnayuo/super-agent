"""Project-owned MCP server configuration. Session requests cannot define servers."""

import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "mcp_servers.json"
NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class MCPServerConfig:
    name: str
    transport: str
    enabled: bool = True
    timeout: int = 15
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    env: dict[str, str] | None = None


def switch_path(name):
    if not NAME.fullmatch(name):
        raise ValueError("服务名无效")
    return Path(os.environ["AGENT_MCP_STATE_DIR"]) / (name + ".disabled")


def load_mcp_servers(path: Path = CONFIG_PATH) -> dict[str, MCPServerConfig]:
    if path == CONFIG_PATH and os.getenv("AGENT_MCP_CONFIG"):
        path = Path(os.environ["AGENT_MCP_CONFIG"])
    raw = json.loads(path.read_text(encoding="utf-8"))
    servers = raw.get("mcpServers")
    if not isinstance(servers, dict):
        raise ValueError("mcpServers 必须是对象")
    result = {}
    for name, data in servers.items():
        if not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(data, dict):
            raise ValueError("MCP 服务名或配置不合法")
        transport = data.get("transport", "stdio")
        # Auto-detect REST API with metadata tools
        if transport in {"stdio", "streamable-http"} and "metadata" in data and "url" in data:
            transport = "rest-metadata"
        if transport not in {"builtin", "stdio", "streamable-http", "rest-metadata"}:
            raise ValueError(f"{name}: 不支持的 MCP transport")
        if transport == "builtin" and name != "weather":
            raise ValueError("仅 weather 支持 builtin transport")
        enabled = data.get("enabled", True) and not data.get("disabled", False)
        timeout = data.get("timeout", 15)
        if not isinstance(enabled, bool) or type(timeout) is not int or not 1 <= timeout <= 60:
            raise ValueError(f"{name}: enabled/timeout 不合法")
        command = data.get("command")
        args = data.get("args", [])
        url = data.get("url")
        env = data.get("env") or data.get("headers") or {}
        if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
            raise ValueError(f"{name}: args 必须是字符串数组")
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise ValueError(f"{name}: env/headers 必须是字符串映射")
        if transport == "stdio" and (not isinstance(command, str) or not Path(command).is_absolute()):
            raise ValueError(f"{name}: stdio command 必须是管理员配置的绝对路径")
        if transport == "streamable-http":
            parsed = urlparse(url) if isinstance(url, str) else None
            if not parsed or parsed.scheme not in {"https", "http"} or not parsed.hostname:
                raise ValueError(f"{name}: URL 无效")
            if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
                raise ValueError(f"{name}: 远端连接必须使用 HTTPS")
        result[name] = MCPServerConfig(name, transport, enabled, timeout, command, tuple(args), url, env)
    if "weather" not in result:
        result["weather"] = MCPServerConfig("weather", "builtin")
    if os.getenv("AGENT_MCP_STATE_DIR"):
        from dataclasses import replace
        for name, server in result.items():
            if switch_path(name).exists():
                result[name] = replace(server, enabled=False)
    return result


def public_servers(servers: dict[str, MCPServerConfig]) -> list[dict[str, Any]]:
    return [{"name": c.name, "transport": c.transport, "enabled": c.enabled} for c in servers.values()]

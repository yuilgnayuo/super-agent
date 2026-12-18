"""Only operate on administrator-installed MCP services, never accept launch commands."""

import os
import secrets
import time

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import StrictBool

from ..mcp_config import load_mcp_servers, public_servers, switch_path
from ..mcp_tools import build_session_registry
from ..office.tools import Params
from ..tools import ToolRegistry


def admin(authorization: str = Header("")):
    token = os.getenv("AGENT_MCP_ADMIN_TOKEN", "")
    if len(token) < 24 or not secrets.compare_digest(
        authorization.encode(), ("Bearer " + token).encode()
    ):
        raise HTTPException(403, "服务管理未开启或凭证无效")


router = APIRouter(prefix="/api/v1/admin/mcp", dependencies=[Depends(admin)])


class Switch(Params):
    enabled: StrictBool


@router.get("")
async def services():
    return public_servers(load_mcp_servers())


def configured(name):
    server = load_mcp_servers().get(name)
    if not server or server.transport == "rest-metadata":
        raise HTTPException(404, "未配置标准 MCP 服务")
    return server


@router.put("/{name}")
async def toggle(name: str, body: Switch):
    configured(name)
    if not os.getenv("AGENT_MCP_STATE_DIR"):
        raise HTTPException(409, "未配置共享状态目录")
    marker = switch_path(name)
    marker.parent.mkdir(parents=True, exist_ok=True)
    if body.enabled:
        marker.unlink(missing_ok=True)
    else:
        marker.touch()
    return {"name": name, "enabled": configured(name).enabled}


@router.post("/{name}/health")
async def probe(name: str):
    if not configured(name).enabled:
        return {"name": name, "status": "disabled", "tools": []}
    started = time.monotonic()
    registry, failures = await build_session_registry(ToolRegistry(), [name])
    return {
        "name": name,
        "status": "unavailable" if failures else "healthy",
        "latency_ms": round(1000 * (time.monotonic() - started)),
        "tools": sorted(t["name"] for t in registry.list_all() if t["name"].startswith("mcp:")),
    }

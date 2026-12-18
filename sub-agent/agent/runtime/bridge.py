"""Workspace MCP is opt-in on both the server and the submitted team."""
import hashlib
import json
import os

from pydantic import Field
from ..library.catalog import Invalid
from ..mcp_tools import build_session_registry
from ..office.tools import Params
from ..tools import ToolRegistry


class Invocation(Params):
    name: str = Field(pattern=r"^mcp:[A-Za-z0-9_-]+:[A-Za-z0-9_.-]+$", max_length=180)
    arguments: dict = Field(default_factory=dict)


async def discover(names):
    if not names:
        return {}, {}
    allowed = set(os.getenv("AGENT_MCP_ALLOW", "").split(","))
    for name in names:
        Invocation(name=name)
        if name not in allowed:
            raise Invalid("工作区 MCP 工具未获服务端许可")
    servers = sorted({name.split(":")[1] for name in names})
    registry, failures = await build_session_registry(ToolRegistry(), servers)
    if failures:
        raise Invalid("MCP 服务发现失败")
    tools, catalog = {}, {}
    for name in names:
        tool = registry.get(name)
        if not tool or tool.config.transport == "rest-metadata":
            raise Invalid("工作区仅支持已启用的标准 MCP 工具")
        fingerprint = hashlib.sha256(json.dumps([vars(tool.config), tool.schema],
                                    sort_keys=True).encode()).hexdigest()
        catalog[name] = dict(schema=tool.schema, description=tool.metadata.description[:500],
                             fingerprint=fingerprint)
        tools[name] = tool
    return tools, catalog


def validate_calls(cfg, tools):
    for n in cfg["nodes"]:
        if n["tool"] == "mcp":
            p = Invocation(**n["params"])
            if p.name not in tools or not tools[p.name].validate_params(p.arguments)[0]:
                raise Invalid("MCP 工具或参数不符合授权契约")


async def invoke(t, cfg):
    p = Invocation(**t.params)
    tools, catalog = await discover([p.name])
    if catalog[p.name] != cfg["catalog"][p.name]:
        raise Invalid("审批后 MCP 配置或工具契约已变化")
    tool = tools[p.name]
    if not tool.validate_params(p.arguments)[0]:
        raise Invalid("MCP 参数无效")
    response = await tool.execute(p.arguments)
    if not response.get("success"):
        raise ValueError("MCP 调用失败，请核对外部结果")
    if len(json.dumps(response, ensure_ascii=False).encode()) > 65536:
        raise ValueError("MCP 返回超过 64 KiB，请缩小查询范围")
    return response

"""MCP configuration, discovery, and session tool isolation tests."""

import asyncio
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from agent.mcp_config import load_mcp_servers
from agent.mcp_session import approved_calls, selected_servers
from agent.mcp_tools import build_session_registry
from agent.models import Plan, Task, TaskStatus
from agent.tools import ToolRegistry


class MCPConfigTests(unittest.TestCase):
    def test_load_default_weather(self):
        servers = load_mcp_servers()
        self.assertIn("weather", servers)
        self.assertEqual(servers["weather"].transport, "builtin")
        self.assertTrue(servers["weather"].enabled)

    def test_reject_session_defined_servers(self):
        with self.assertRaises(ValueError) as ctx:
            selected_servers({"mcpServers": {"custom": {"command": "/usr/bin/mcp"}}})
        self.assertIn("只能在项目", str(ctx.exception))

    def test_invalid_enabled_list(self):
        with self.assertRaises(ValueError):
            selected_servers({"enabledMcpServers": "not-a-list"})


class MCPToolDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_weather_discovered(self):
        base = ToolRegistry()
        registry, failures = await build_session_registry(base, selected=["weather"])
        self.assertEqual(len(failures), 0)
        weather = registry.get("mcp:weather:get_weather")
        self.assertIsNotNone(weather)
        self.assertEqual(weather.metadata.category, "mcp")
        self.assertEqual(weather.metadata.risk_level, "low")
        self.assertFalse(weather.metadata.requires_approval)

    async def test_unknown_server_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            await build_session_registry(ToolRegistry(), selected=["nonexistent"])
        self.assertIn("未配置 MCP 服务", str(ctx.exception))

    async def test_weather_param_validation(self):
        base = ToolRegistry()
        registry, _ = await build_session_registry(base, selected=["weather"])
        weather = registry.get("mcp:weather:get_weather")
        valid, err = weather.validate_params({"city": "上海"})
        self.assertTrue(valid)
        self.assertIsNone(err)
        valid, err = weather.validate_params({})
        self.assertFalse(valid)
        self.assertIn("Schema", err)


class MCPApprovalTests(unittest.TestCase):
    def test_approved_calls_requires_approval(self):
        plan = Plan(
            plan_id="plan_test",
            session_id="sess_test",
            goal="Test",
            tasks=[
                Task(
                    task_id="t1",
                    session_id="sess_test",
                    description="Weather",
                    tool="mcp:weather:get_weather",
                    params={"city": "北京"},
                    status=TaskStatus.PENDING,
                )
            ],
        )
        plan.user_action = "approve"
        calls = approved_calls(plan)
        sig = ("mcp:weather:get_weather", json.dumps({"city": "北京"}, ensure_ascii=False, sort_keys=True))
        self.assertIn(sig, calls)

    def test_unapproved_plan_no_calls(self):
        plan = Plan(plan_id="p", session_id="s", goal="g", tasks=[])
        self.assertEqual(len(approved_calls(plan)), 0)


if __name__ == "__main__":
    unittest.main()

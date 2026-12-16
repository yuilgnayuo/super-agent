import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent.api import main, main_per
from agent.core.executor import Executor
from agent.core.react_executor import ReactExecutor
from agent.core.sse_streamer import SSEStreamer
from agent.mcp_session import approved_calls, session_tools
from agent.models import Plan, Session, SessionMode, Task
from agent.tools import ToolRegistry


class FakeTool:
    def __init__(self, name, transport=None):
        self.metadata = SimpleNamespace(name=name, display_name=name, timeout=5)
        if transport is not None:
            self.config = SimpleNamespace(transport=transport)
        self.execute = AsyncMock(return_value={"success": True})

    def validate_params(self, params):
        return True, None


def make_plan(name="mcp:custom:call", params=None, approved=False):
    return Plan(plan_id="p", session_id="s", goal="g", user_action="approve" if approved else None,
                tasks=[Task(task_id="t", session_id="s", description="call", tool=name,
                            params=params or {"key": "value"})])


class RegistrationTests(unittest.TestCase):
    def test_both_apis_register_same_tools_and_search_own_registry(self):
        expected = {"read", "write", "web-search", "web-fetch", "bash", "execute",
                    "present-files", "gold-quote", "market-quotes", "tool-search"}
        for api in (main, main_per):
            self.assertEqual({item["name"] for item in api.tool_registry.list_all()}, expected)
            self.assertIs(api.tool_registry.get("tool-search").registry, api.tool_registry)
        self.assertIsNot(main.tool_registry, main_per.tool_registry)


class PermissionTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_registries_and_search_are_isolated(self):
        first, failures = await session_tools(main.tool_registry, {"enabledMcpServers": []})
        second, _ = await session_tools(main.tool_registry, {"enabledMcpServers": []})
        self.assertEqual(failures, [])
        self.assertIsNot(first, second)
        self.assertIs(first.get("tool-search").registry, first)
        self.assertIs(second.get("tool-search").registry, second)
        first.register(FakeTool("mcp:custom:call", "stdio"))
        self.assertIsNone(second.get("mcp:custom:call"))
        self.assertIsNone(main.tool_registry.get("mcp:custom:call"))

    async def run_case(self, executor_class, name, transport, mode, approvals, params=None):
        registry = ToolRegistry()
        tool = FakeTool(name, transport)
        registry.register(tool)
        plan = make_plan(name, params)
        executor = executor_class(registry, approved_mcp_calls=approvals)
        stream = SSEStreamer("s")
        if executor_class is ReactExecutor:
            result = await executor._execute_action(plan.tasks[0], tool, plan.tasks[0].params, stream, mode)
            success = result["success"]
        else:
            result = await executor.execute_plan(plan, stream, mode)
            success = result["tasks_completed"] == 1
        return success, tool.execute.await_count

    async def test_same_mcp_policy_for_both_executors(self):
        name = "mcp:custom:call"
        signature = (name, json.dumps({"key": "value"}, sort_keys=True, ensure_ascii=False))
        cases = [
            (name, "stdio", "plan", {signature}, None, True),
            (name, "stdio", "plan", set(), None, False),
            (name, "stdio", "plan", {signature}, {"key": "changed"}, False),
            (name, "stdio", "auto", {signature}, None, False),
            (name, None, "plan", {signature}, None, False),
            ("mcp:other:call", "builtin", "plan", set(), None, False),
            ("mcp:weather:get_weather", "builtin", "ask", set(), None, True),
            ("mcp:weather:get_weather", "stdio", "ask", set(), None, False),
            ("write", None, "plan", set(), None, False),
            ("execute", None, "auto", set(), None, False),
            ("unknown", None, "plan", set(), None, False),
            ("gold-quote", None, "ask", set(), None, True),
        ]
        for executor_class in (Executor, ReactExecutor):
            for name, transport, mode, approvals, params, expected in cases:
                with self.subTest(executor=executor_class.__name__, name=name, mode=mode, params=params):
                    success, calls = await self.run_case(executor_class, name, transport, mode, approvals, params)
                    self.assertEqual((success, calls), (expected, int(expected)))


class PerWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_approved_session_registry_reaches_both_per_executors(self):
        for use_react in (False, True):
            with self.subTest(use_react=use_react):
                registry = ToolRegistry()
                tool = FakeTool("mcp:custom:call", "stdio")
                registry.register(tool)
                plan = make_plan(approved=True)
                session = Session(session_id="s", user_input="查本地项目", mode=SessionMode.PLAN, plan_id="p")
                orchestrator = main_per.PEROrchestrator(main_per.tool_registry, max_rounds=1,
                                                         enable_reflection=False, use_react_executor=use_react)
                with patch.dict(main_per.plans, {"p": plan}, clear=True), \
                     patch.dict(main_per.per_orchestrators, {"s": orchestrator}, clear=True), \
                     patch.object(main_per, "session_tools", AsyncMock(return_value=(registry, []))), \
                     patch.object(main_per.intent_recognizer, "recognize", AsyncMock(return_value={})), \
                     patch.object(main_per.mode_selector, "select_mode", AsyncMock(return_value=(SessionMode.PLAN, "plan"))), \
                     patch.object(main_per, "get_llm_client", return_value=SimpleNamespace(generate_answer=AsyncMock(return_value="done"))):
                    await main_per.run_session_with_per(session, SSEStreamer("s"))
                self.assertIs(orchestrator.tool_registry, registry)
                self.assertIs(orchestrator.planner.tool_registry, registry)
                self.assertIs(orchestrator.executor.tool_registry, registry)
                self.assertEqual(orchestrator.executor.approved_mcp_calls, approved_calls(plan))
                self.assertEqual(tool.execute.await_count, 1)
                self.assertEqual(session.final_answer, "done")


if __name__ == "__main__":
    unittest.main()

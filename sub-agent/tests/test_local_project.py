import os
import unittest
from unittest.mock import AsyncMock, patch

from agent.api import main
from agent.core.executor import Executor
from agent.core.sse_streamer import SSEStreamer
from agent.core.task_planner import TaskPlanner
from agent.models import Session, SessionMode, SessionStatus
from agent.tools import BashTool, ToolRegistry


class LocalProjectTests(unittest.IsolatedAsyncioTestCase):
    async def test_local_project_uses_read_only_listing_even_if_llm_is_unavailable(self):
        with patch.dict(os.environ, {"LLM_API_KEY": "test"}):
            with patch("agent.llm_client.get_llm_client") as get_client:
                plan = await TaskPlanner().create_plan(
                    "sess_test", "帮我分析一下当前项目的结构",
                    {"intent_type": "query", "entities": {}}, "auto",
                )
                get_client.assert_not_called()
        self.assertEqual(len(plan.tasks), 1)
        self.assertEqual(plan.tasks[0].tool, "bash")
        self.assertEqual(plan.tasks[0].params, {"command": "ls -la"})

    async def test_named_local_file_is_not_replaced_by_directory_listing(self):
        with patch.dict(os.environ, {"LLM_API_KEY": ""}):
            plan = await TaskPlanner().create_plan(
                "sess_test", "读取当前项目的 README.md",
                {"intent_type": "question", "entities": {"file_path": "README.md"}}, "auto",
            )
        self.assertEqual(plan.tasks[0].tool, "read")

    async def test_ask_allows_only_safe_shell_listing(self):
        registry = ToolRegistry()
        registry.register(BashTool())
        plan = await TaskPlanner().create_plan(
            "sess_test", "项目结构", {"intent_type": "question"}, "ask",
        )
        result = await Executor(registry).execute_plan(plan, SSEStreamer("sess_test"), "ask")
        self.assertEqual(result["tasks_completed"], 1)
        self.assertIn("stdout", plan.tasks[0].result)
        with self.assertRaises(PermissionError):
            Executor._check_permission("bash", {"command": "ls -la; whoami"}, "ask")

    async def test_answer_falls_back_to_actual_listing(self):
        session = Session(session_id="sess_local_test", user_input="分析当前项目结构", mode=SessionMode.AUTO)
        stream = SSEStreamer(session.session_id)
        registry = ToolRegistry()
        registry.register(BashTool())
        with patch.object(main.intent_recognizer, "recognize", new=AsyncMock(return_value={"intent_type": "query", "complexity": "low", "entities": {}})), \
             patch.object(main, "tool_registry", registry), \
             patch.object(main, "get_llm_client") as get_client:
            get_client.return_value.generate_answer = AsyncMock(side_effect=RuntimeError("模型未能生成可靠回答"))
            await main.run_session(session, stream)
        self.assertEqual(session.status, SessionStatus.COMPLETED)
        self.assertIn("模型未能生成分析", session.final_answer)
        self.assertIn("agent", session.final_answer)
        main.plans.pop(session.plan_id, None)


if __name__ == "__main__":
    unittest.main()

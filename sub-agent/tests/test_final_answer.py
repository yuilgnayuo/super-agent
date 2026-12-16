import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from agent.api import main_per
from agent.llm_client import LLMClient
from agent.core.sse_streamer import SSEStreamer
from agent.models import Plan, Session, SessionMode, SessionStatus, Task, TaskStatus


class FinalAnswerGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_answer_includes_context_and_normalizes_markdown(self):
        client = LLMClient.__new__(LLMClient)
        captured = {}

        async def fake_chat(messages, **kwargs):
            captured["messages"] = messages
            captured["kwargs"] = kwargs
            return {"content": "黄金价格结果已根据搜索证据整理。"}

        client.chat = fake_chat
        answer = await client.generate_answer(
            "今日 黄金",
            [{"tool": "web-search", "result": {"success": True, "title": "报价"}}],
            answer_context={
                "architecture": "Plan-Execute-Reflect",
                "reflection_summary": "用户目标已达成",
                "rounds": [{"round": 1, "execution_summary": {"tasks_completed": 1}}],
            },
        )

        self.assertTrue(answer.startswith("## 结论"))
        prompt = captured["messages"][1]["content"]
        self.assertIn("Plan-Execute-Reflect", prompt)
        self.assertIn("用户目标已达成", prompt)
        self.assertIn("完整 Markdown", captured["messages"][0]["content"])
        self.assertEqual(captured["kwargs"]["max_tokens"], 1800)

    async def test_per_final_sse_matches_session_answer_and_uses_markdown_generator(self):
        session = Session(
            session_id="sess_answer_test",
            user_input="今日 黄金",
            mode=SessionMode.AUTO,
        )
        streamer = SSEStreamer(session.session_id)
        task = Task(
            task_id="task_1",
            session_id=session.session_id,
            description="搜索今日黄金价格信息",
            tool="web-search",
            params={"query": "今日 黄金"},
            status=TaskStatus.COMPLETED,
            result={
                "success": True,
                "title": "黄金报价",
                "url": "https://example.test/gold",
                "retrieved_at": "2026-11-04T00:00:00Z",
                "price": "示例数据",
            },
        )
        plan = Plan(
            plan_id="plan_answer_test",
            session_id=session.session_id,
            goal=session.user_input,
            tasks=[task],
        )
        fake_orchestrator = SimpleNamespace(
            run=AsyncMock(
                return_value={
                    "status": "success",
                    "total_rounds": 1,
                    "execution_summary": {
                        "tasks_completed": 1,
                        "tasks_failed": 0,
                        "total_tasks": 1,
                        "total_time": 1.2,
                    },
                    "plan": plan,
                    "reflection": SimpleNamespace(
                        final_answer="用户目标已达成。任务1成功。",
                        confidence=1.0,
                    ),
                    "rounds": [
                        {
                            "round": 1,
                            "plan_id": plan.plan_id,
                            "tasks": [
                                {
                                    "task_id": task.task_id,
                                    "description": task.description,
                                    "tool": task.tool,
                                    "status": task.status.value,
                                    "result": task.result,
                                    "error": None,
                                }
                            ],
                            "execution_summary": {"tasks_completed": 1},
                            "reflection": {
                                "is_goal_achieved": True,
                                "confidence": 1.0,
                                "final_summary": "用户目标已达成。任务1成功。",
                            },
                        }
                    ],
                    "answer_context": {
                        "final_reflection": {
                            "is_goal_achieved": True,
                            "confidence": 1.0,
                            "final_summary": "用户目标已达成。任务1成功。",
                        }
                    },
                    "confidence": 1.0,
                }
            )
        )
        markdown_answer = (
            "# 今日黄金信息\n\n"
            "## 结论\n\n已根据实时搜索结果整理。\n\n"
            "## 来源\n\n- [黄金报价](https://example.test/gold)"
        )
        fake_client = SimpleNamespace(
            generate_answer=AsyncMock(return_value=markdown_answer)
        )

        original_orchestrator = main_per.per_orchestrators.get(session.session_id)
        main_per.per_orchestrators[session.session_id] = fake_orchestrator
        try:
            with patch.object(
                main_per.intent_recognizer,
                "recognize",
                new=AsyncMock(return_value={"intent_type": "query", "entities": {}}),
            ), patch.object(
                main_per.mode_selector,
                "select_mode",
                new=AsyncMock(return_value=(SessionMode.AUTO, "使用 auto 模式")),
            ), patch.object(main_per, "get_llm_client", return_value=fake_client):
                await main_per.run_session_with_per(session, streamer)
        finally:
            if original_orchestrator is None:
                main_per.per_orchestrators.pop(session.session_id, None)
            else:
                main_per.per_orchestrators[session.session_id] = original_orchestrator

        final_payload = next(
            event for event in streamer.get_all_events()
            if event["method"] == "message_chunk" and event["is_final"]
        )
        self.assertEqual(session.status, SessionStatus.COMPLETED)
        self.assertEqual(session.final_answer, markdown_answer)
        self.assertEqual(final_payload["content"], session.final_answer)
        self.assertTrue(final_payload["content"].startswith("# "))
        fake_client.generate_answer.assert_awaited_once()
        call = fake_client.generate_answer.await_args
        self.assertIn("reflection_summary", call.kwargs["answer_context"])
        self.assertNotEqual(session.final_answer, "用户目标已达成。任务1成功。")


if __name__ == "__main__":
    unittest.main()

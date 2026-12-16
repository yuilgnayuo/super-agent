import asyncio
import json
import unittest

from agent.core.executor import Executor
from agent.core.sse_streamer import SSEStreamer
from agent.models import Plan, Task
from agent.tools import ReadTool, ToolRegistry, ToolSearchTool


def payload(event):
    lines = event.strip().splitlines()
    assert lines[0] == "event: data"
    return json.loads(next(line[6:] for line in lines if line.startswith("data: ")))


class StreamProtocolTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_envelope_and_final_chunk(self):
        stream = SSEStreamer("sess_test")
        await stream.emit_thought_chunk("核对请求")
        await stream.emit_message_chunk("已回答", is_final=True)
        first = payload(await stream.queue.get())
        last = payload(await stream.queue.get())
        self.assertEqual(set(first), set(last))
        self.assertEqual(first["method"], "thought_chunk")
        self.assertEqual(last["method"], "message_chunk")
        self.assertTrue(last["is_final"])

    async def test_tool_events_share_tool_id(self):
        registry = ToolRegistry()
        registry.register(ToolSearchTool(registry))
        stream = SSEStreamer("sess_test")
        plan = Plan(
            plan_id="plan_test", session_id="sess_test", goal="有哪些工具",
            tasks=[Task(task_id="task_1", session_id="sess_test", description="列出工具",
                        tool="tool-search", params={"query": "所有工具"})],
        )
        summary = await Executor(registry).execute_plan(plan, stream, "auto")
        events = [payload(await stream.queue.get()) for _ in range(stream.queue.qsize())]
        calls = [event for event in events if event["method"] == "tool_call"]
        self.assertEqual([event["data"]["phase"] for event in calls], ["start", "result"])
        self.assertEqual(calls[0]["tool_id"], calls[1]["tool_id"])
        self.assertEqual(summary["tasks_completed"], 1)

    async def test_failures_are_not_counted_as_success(self):
        registry = ToolRegistry()
        registry.register(ReadTool())
        stream = SSEStreamer("sess_test")
        plan = Plan(
            plan_id="plan_test", session_id="sess_test", goal="读取配置",
            tasks=[Task(task_id="task_1", session_id="sess_test", description="读取配置",
                        tool="read", params={"file_path": ".env"})],
        )
        summary = await Executor(registry).execute_plan(plan, stream, "auto")
        self.assertEqual(summary["tasks_completed"], 0)
        self.assertEqual(summary["tasks_failed"], 1)
        events = [payload(await stream.queue.get()) for _ in range(stream.queue.qsize())]
        self.assertEqual(events[-1]["data"]["phase"], "error")


if __name__ == "__main__":
    unittest.main()

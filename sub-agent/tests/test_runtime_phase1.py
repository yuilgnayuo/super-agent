"""Offline regression tests for the shared session and execution paths."""
import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from agent.api import main, main_per
from agent.core.executor import Executor
from agent.core.per_orchestrator import PEROrchestrator
from agent.core.react_executor import ReactExecutor
from agent.core.reflector import ReflectionResult
from agent.core.sse_streamer import SSEStreamer
from agent.models import Plan, Session, SessionMode, SessionStatus, Task, TaskStatus
from agent.tools import ReadTool, ToolRegistry


def step(key="a", **kwargs):
    return Task(task_id=key, session_id="s", description=key, tool="read",
                params={"file_path": key}, **kwargs)


def plan(*tasks):
    return Plan(session_id="s", plan_id="p", goal="read", tasks=list(tasks))


@pytest.fixture
def registry():
    tools = ToolRegistry()
    tool = ReadTool()
    tool.execute = AsyncMock(return_value={"success": True, "content": "value"})
    tools.register(tool)
    return tools


def test_unified_api():
    assert main.app is main_per.app
    assert main.sessions is main_per.sessions
    assert main.CreateSessionRequest(user_input="test", mode="auto").mode == SessionMode.CRAFT


@pytest.mark.asyncio
@pytest.mark.parametrize("react", [False, True])
async def test_dependencies_and_acceptance(registry, react):
    executor = ReactExecutor(registry) if react else Executor(registry)
    run = executor.execute_with_react_loop if react else executor.execute_plan
    stream = SSEStreamer("s")
    for invalid in (plan(step(), step()), plan(step(dependencies=["missing"])),
                    plan(step(dependencies=["b"]), step("b", dependencies=["a"]))):
        with pytest.raises(ValueError):
            await run(invalid, stream, "ask")
    registry.get("read").execute.assert_not_awaited()
    child = step("b", dependencies=["a"])
    parent = step(required_result_fields=["missing"])
    summary = await run(plan(child, parent), stream, "ask")
    assert summary["tasks_failed"] == 2
    assert child.status == TaskStatus.SKIPPED
    assert parent.status == TaskStatus.FAILED
    assert registry.get("read").execute.await_count == 1
    summary = await run(plan(step("b", dependencies=["a"]), step()), stream, "ask")
    assert summary["tasks_completed"] == 2
    assert [c.args[0]["file_path"] for c in registry.get("read").execute.await_args_list] == ["a", "a", "b"]


@pytest.mark.asyncio
async def test_retry_budget_and_reset(registry):
    tool = registry.get("read")
    tool.execute.side_effect = [TimeoutError(), TimeoutError(), {"success": True, "content": "ok"}]
    executor = ReactExecutor(registry, max_task_retries=1, max_iterations=2)
    first = step()
    await executor.execute_with_react_loop(plan(first), SSEStreamer("s"), "ask")
    assert first.retry_count == 1 and first.status == TaskStatus.FAILED
    result = await executor.execute_with_react_loop(plan(step()), SSEStreamer("s"), "ask")
    assert result["tasks_completed"] == 1 and result["adjustments"] == 0
    assert len(executor.observations) == 1


@pytest.mark.asyncio
async def test_duplicate_replan_stops(registry):
    per = PEROrchestrator(registry)
    per.reflector.reflect = AsyncMock(return_value=ReflectionResult(False, 0, [], [], True, [
        {"description": "same action", "tool": "read", "params": {"file_path": "a"}}
    ]))
    result = await per.run("s", "read", {}, "craft", SSEStreamer("s"), plan(step()))
    assert result["stop_reason"] == "no_progress"
    assert result["total_rounds"] == 1
    registry.get("read").execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_replan_approval_preserves_rounds(registry):
    per = PEROrchestrator(registry, max_rounds=2)
    per.reflector.reflect = AsyncMock(side_effect=[
        ReflectionResult(False, 0, [], [], True, [
            {"description": "more", "tool": "read", "params": {"file_path": "b"}}
        ]),
        ReflectionResult(True, 1, [], [], False),
    ])
    original = plan(step())
    original.user_action = "approve"
    result = await per.run("s", "read", {}, "plan", SSEStreamer("s"), original)
    assert result["status"] == "waiting_approval"
    registry.get("read").execute.assert_awaited_once()
    result["plan"].user_action = "approve"
    result = await per.run("s", "read", {}, "plan", SSEStreamer("s"), result["plan"])
    assert result["status"] == "success"
    assert [r["round"] for r in result["rounds"]] == [1, 2]
    assert registry.get("read").execute.await_count == 2


@pytest.mark.asyncio
async def test_cancel_during_execution(registry, runtime):
    entered = asyncio.Event()

    async def wait_for_cancel(params):
        entered.set()
        await asyncio.Event().wait()

    registry.get("read").execute.side_effect = wait_for_cancel
    with patch.object(main, "session_tools", AsyncMock(return_value=(registry, []))), \
         patch.object(main.TaskPlanner, "create_plan", AsyncMock(return_value=plan(step(), step("b")))), \
         patch.object(main.intent_recognizer, "recognize", AsyncMock(return_value={})):
        await runtime.create(Session(session_id="s", mode=SessionMode.CRAFT, user_input="read"),
                             {"enable_per": False})
        await asyncio.wait_for(entered.wait(), 5)
        assert (await main.cancel_session("s"))["status"] == "cancelled"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://test") as http:
            response = await http.get("/api/v1/sessions/s/stream")
            assert "cancelled" in response.text.split("data: ")[-1]
        assert (await main.get_session("s"))["status"] == "cancelled"
        registry.get("read").execute.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("per,react", [(False, False), (True, False), (True, True)])
async def test_http_approval_and_final_event(per, react, runtime):
    transport = httpx.ASGITransport(app=main_per.app)
    with patch.dict(main.sessions, {}), patch.dict(main.plans, {}), \
         patch.dict(main.per_orchestrators, {}), \
         patch.object(main.intent_recognizer, "recognize", AsyncMock(return_value={"entities": {}})), \
         patch.object(main, "get_llm_client") as client:
        client.return_value.generate_answer = AsyncMock(return_value="done")
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            creation = await http.post("/api/v1/sessions", json={
                "user_input": "当前项目结构", "mode": "plan", "enable_per": per,
                "use_react_executor": react, "enable_reflection": False,
                "config": {"enabledMcpServers": []},
            })
            url = creation.json()["stream_url"]
            base = url.removesuffix("/stream")
            waiting = await http.get(url)
            assert "tool_call" not in waiting.text
            state = (await http.get(base)).json()
            assert state["status"] == "waiting_approval"
            approval = {"plan_id": state["plan_id"], "action": "approve"}
            assert (await http.post(base + "/approve", json=approval)).status_code == 200
            assert (await http.post(base + "/approve", json=approval)).status_code == 409
            response = await http.get(url)
            assert "tool_call" in response.text and "done" in response.text
            assert (await http.get(base)).json()["status"] == "completed"
            # A second subscription now replays the journal, without executing again.
            assert (await http.get(url)).text == response.text
            assert (await http.post(base + "/cancel")).status_code == 409
            client.return_value.generate_answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_reflector_cannot_override_failed_acceptance(registry):
    per = PEROrchestrator(registry)
    per.reflector.reflect = AsyncMock(return_value=ReflectionResult(True, 1, [], [], False))
    task = step(required_result_fields=["unavailable"])
    result = await per.run("s", "read", {}, "craft", SSEStreamer("s"), plan(task))
    assert result["status"] == "failed"
    assert not result["reflection"].is_goal_achieved
    assert result["confidence"] == 0
    registry.get("read").execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_iteration_limit_marks_blocked_steps(registry):
    executor = ReactExecutor(registry, max_iterations=1)
    child = step("b", dependencies=["a"])
    result = await executor.execute_with_react_loop(plan(step(), child), SSEStreamer("s"), "ask")
    assert result["iterations"] == 1 and result["tasks_failed"] == 1
    assert child.status == TaskStatus.SKIPPED
    assert "最大迭代次数" in child.error["message"]
    registry.get("read").execute.assert_awaited_once()

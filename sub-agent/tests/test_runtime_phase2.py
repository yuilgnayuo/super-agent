"""End-to-end persistence, fencing, reconnect and crash recovery tests."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from starlette.requests import Request

from agent.api import main
from agent.core.reflector import ReflectionResult
from agent.models import Plan, Session, SessionMode, Task
from agent.runtime.store import Conflict, LeaseLost, Store, database_url, state_event
from agent.runtime.worker import execute, supervise
from agent.tools import ReadTool, ToolRegistry

pytestmark = pytest.mark.asyncio
OPTIONS = dict(enable_per=True, max_per_rounds=3, enable_reflection=False, use_react_executor=True)


def session():
    return Session(session_id="s", user_input="read", mode=SessionMode.CRAFT)


def steps():
    return Plan(plan_id="p", session_id="s", goal="read", tasks=[
        Task(task_id=key, description=key, session_id="s", tool="read",
             params={"file_path": key}, dependencies=deps)
        for key, deps in [("a", []), ("b", ["a"])]
    ])


async def until(store, status):
    async def poll():
        while True:
            row = await store.get("s")
            if row["status"] == status:
                return row
            await asyncio.sleep(0.02)
    return await asyncio.wait_for(poll(), 6)


async def test_one_claim_and_stale_owner(runtime_url):
    first = Store(database_url(), lease=0.5)
    second = Store(database_url())
    await first.start()
    await second.start()
    try:
        await first.create(session(), OPTIONS)
        other = second if first.pg else first
        other.lease = 0.5
        claims = await asyncio.gather(first.claim(), other.claim())
        assert sum(x is not None for x in claims) == 1
        sid, old, snap = next(x for x in claims if x)
        assert await first.renew(sid, old)
        assert await second.claim() is None
        await asyncio.sleep(0.6)
        sid, new, _ = await second.claim()
        assert new != old
        assert not await first.renew(sid, old)
        with pytest.raises(LeaseLost):
            await first.save(sid, old, snap, "completed", {})
        assert await second.control(sid, "cancel") == "cancelled"
        assert not await second.renew(sid, new)
        assert await first.claim() is None
    finally:
        await first.close()
        await second.close()


@pytest.mark.parametrize("per,react", [(False, False), (True, False), (True, True)])
async def test_restart_after_first_step(runtime_url, per, react):
    registry = ToolRegistry()
    read = ReadTool()
    registry.register(read)
    entered = asyncio.Event()
    calls = []

    async def tool(params):
        calls.append(params["file_path"])
        if calls == ["a", "b"]:
            entered.set()
            await asyncio.Event().wait()
        return {"success": True, "content": calls[-1]}

    read.execute = tool
    store = Store(database_url(), lease=1)
    await store.start()
    await store.create(session(), dict(OPTIONS, enable_per=per, use_react_executor=react))
    with patch.object(main, "session_tools", AsyncMock(return_value=(registry, []))), \
         patch.object(main.TaskPlanner, "create_plan", AsyncMock(return_value=steps())) as planner, \
         patch.object(main.intent_recognizer, "recognize", AsyncMock(return_value={})), \
         patch.object(main, "get_llm_client") as client:
        client.return_value.generate_answer = AsyncMock(return_value="done")
        worker = asyncio.create_task(supervise(store, await store.claim(), main.run_session, registry))
        try:
            await asyncio.wait_for(entered.wait(), 5)
            row = await store.get("s")
            assert [t["status"] for t in row["snapshot"]["plan"]["tasks"]] == ["completed", "running"]
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await store.close()
        await asyncio.sleep(1.1)
        reopened = Store(database_url())
        await reopened.start()
        try:
            await supervise(reopened, await reopened.claim(), main.run_session, registry)
            row = await reopened.get("s")
            assert row["status"] == "completed"
            assert row["snapshot"]["session"]["final_answer"] == "done"
            assert calls == ["a", "b", "b"]
            planner.assert_awaited_once()
            page = await reopened.page("s", 0, 500)
            assert [e["id"] for e in page["events"]] == list(range(1, row["seq"] + 1))
            assert sum(e["is_final"] for e in page["events"]) == 1
        finally:
            await reopened.close()


async def test_unknown_external_outcome_is_not_replayed(runtime_url):
    store = Store(database_url(), lease=0.4)
    await store.start()
    try:
        await store.create(session(), OPTIONS)
        sid, owner, snap = await store.claim()
        plan = steps()
        task = plan.tasks[0]
        task.tool = "mcp:remote:submit"
        snap["session"]["plan_id"] = plan.plan_id
        snap["plan"] = plan.model_dump(mode="json")
        snap["plan"]["tasks"][0]["status"] = "running"
        await store.save(sid, owner, snap, "running", state_event(sid, "running", "start"))
        await asyncio.sleep(0.5)
        runner = AsyncMock()
        await execute(store, await store.claim(), runner, main.tool_registry)
        assert (await store.get(sid))["status"] == "needs_review"
        runner.assert_not_awaited()
        assert await store.claim() is None
    finally:
        await store.close()


async def test_disconnect_then_resume_and_page(runtime):
    entered, release = asyncio.Event(), asyncio.Event()

    async def answer(*args, **kwargs):
        entered.set()
        await release.wait()
        return "done"

    with patch.object(main, "session_tools", AsyncMock(return_value=(main.tool_registry, []))), \
         patch.object(main.intent_recognizer, "recognize", AsyncMock(return_value={})), \
         patch.object(main, "get_llm_client") as client:
        client.return_value.generate_answer = AsyncMock(side_effect=answer)
        job = session()
        job.user_input = "当前项目结构"
        await runtime.create(job, OPTIONS)
        await asyncio.wait_for(entered.wait(), 5)  # No stream needed to execute.
        req = Request({"type": "http", "app": main.app})
        response = await main.stream_session("s", req, 0, None)
        iterator = response.body_iterator
        first = await anext(iterator)
        assert "id: 1" in first
        await iterator.aclose()
        release.set()
        row = await until(runtime, "completed")
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                                     base_url="http://test/api/v1/sessions/s/") as http:
            response = await http.get("stream", headers={"Last-Event-ID": "1"})
            ids = [int(x[4:]) for x in response.text.splitlines() if x.startswith("id: ")]
            assert ids == list(range(2, row["seq"] + 1))
            assert (await http.get("stream", params={"after": row["seq"]})).status_code == 204
            assert (await http.get("stream", headers={"Last-Event-ID": "-1"})).status_code == 400
            assert (await http.get("events?after=9999")).status_code == 409
            cursor, events = 0, []
            while cursor < row["seq"]:
                page = (await http.get(f"events?after={cursor}&limit=3")).json()
                events.extend(page["events"])
                assert page["next_cursor"] > cursor
                cursor = page["next_cursor"]
            assert [e["id"] for e in events] == [1] + ids
            assert events[-1]["content"] == "done"
            assert events[-1]["is_final"]
            client.return_value.generate_answer.assert_awaited_once()


async def test_per_rounds_survive_reapproval_and_restart(runtime_url):
    store = Store(database_url())
    await store.start()
    job = session()
    job.mode = SessionMode.PLAN
    job.user_input = "当前项目结构"
    await store.create(job, dict(OPTIONS, enable_reflection=True))
    with patch.object(main, "session_tools", AsyncMock(return_value=(main.tool_registry, []))), \
         patch.object(main.intent_recognizer, "recognize", AsyncMock(return_value={})), \
         patch("agent.core.reflector.Reflector.reflect", AsyncMock(side_effect=[
             ReflectionResult(False, 0, [], [], True, [
                 {"description": "pwd", "tool": "bash", "params": {"command": "pwd"}}]),
             ReflectionResult(True, 1, [], [], False)])), \
         patch.object(main, "get_llm_client") as client:
        client.return_value.generate_answer = AsyncMock(return_value="done")
        try:
            for i in range(2):
                await supervise(store, await store.claim(), main.run_session, main.tool_registry)
                row = await store.get("s")
                assert row["status"] == "waiting_approval"
                assert len(row["snapshot"]["rounds"]) == i
                plan_id = row["snapshot"]["plan"]["plan_id"]
                await store.close()
                store = Store(database_url())
                await store.start()
                await store.control("s", "approve", plan_id)
                with pytest.raises(Conflict):
                    await store.control("s", "approve", plan_id)
            await supervise(store, await store.claim(), main.run_session, main.tool_registry)
            row = await store.get("s")
            assert row["status"] == "completed"
            assert len(row["snapshot"]["stats"]["execution_history"]) == 2
            assert row["snapshot"]["session"]["tasks_completed"] == 2
        finally:
            await store.close()

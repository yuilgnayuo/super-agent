import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa

from agent.office.files import files
from agent.runtime import bridge, guard, loop, team
from agent.runtime.budget import Account, BudgetError
from agent.runtime.evaluation import evaluate
from agent.runtime.store import LeaseLost

from .test_library import API, approve, post, submit, upload
from .test_library import client as client


@pytest.mark.asyncio
async def test_graph_change_batch_rework_and_replacement(client, runtime, monkeypatch):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "1")
    nodes = [
        dict(
            id="data",
            tool="compare",
            params=dict(
                files=["a.csv", "b.csv"],
                group_by="地区",
                column="实收",
                target="目标",
                output="out.xlsx",
            ),
        ),
        dict(id="copy", tool="read", params=dict(file_path="out.xlsx"), dependencies=["data"]),
        dict(id="explain", tool="analyze", params=dict(instruction="简述"), dependencies=["copy"]),
        dict(id="advice", tool="analyze", params=dict(instruction="建议"), dependencies=["explain"]),
        dict(
            id="doc",
            tool="report",
            params=dict(title="周报", files=["out.xlsx"], output="out.docx"),
            dependencies=["data"],
        ),
        dict(
            id="pick",
            tool="present-files",
            params=dict(files=["out.xlsx", "out.docx"], summary="周报"),
            dependencies=["doc"],
        ),
    ]
    model = AsyncMock(
        side_effect=[
            (json.dumps(dict(nodes=nodes, criteria=["核对金额"])), 10),
            ("错误", 10),
            ("建议", 10),
            (json.dumps(dict(passed=False, reason="重做", repair_nodes=["explain", "doc"])), 10),
            ("实际7", 10),
            ("核对缺口3", 10),
            (json.dumps(dict(passed=True, reason="符合")), 10),
        ]
    )
    monkeypatch.setattr(team, "complete", model)
    ids = [
        await upload(c, root, "a.csv", "地区,实收\n甲,7\n"),
        await upload(c, root, "b.csv", "地区,目标\n甲,10\n"),
    ]
    path, state, _ = await submit(
        c,
        root,
        "交付 out.xlsx 和 out.docx",
        ids,
        auto_match=False,
        team=dict(
            autonomous=True,
            closed_loop=True,
            auto_rework=True,
            tiered_approval=True,
            max_replans=0,
            max_tokens=90000,
            max_cost_microusd=100000,
        ),
    )
    done = await approve(c, path, state)
    assert done["status"] == "completed", done
    result = done["result"]
    assert set(result["batch"]["nodes"]) == {"explain", "doc", "advice", "final_review", "pick"}
    assert result["contract"]["criteria"] == ["核对金额"] and all(result["checks"].values())
    assert {a["name"]: a["version"] for a in result["artifacts"]} == {"out.docx": 2, "out.xlsx": 1}
    async with runtime.transaction() as con:
        old = await con.scalar(sa.select(files.c.id).where(files.c.name.startswith(".")))
    assert old and (await c.get(root + "/artifacts/" + old + "/download")).status_code == 404
    events = (await c.get(path + "/events?limit=500")).json()["events"]
    assert any(e["data"].get("event") == "dag_adjusted" for e in events)
    assert (
        sum(e["data"].get("event") == "started" and e["data"].get("task_id") == "data" for e in events)
        == 1
    )
    upstream = json.loads(model.await_args_list[1].args[1])["upstream"]
    assert any(key.startswith("audit_") for key in upstream)
    assert (
        evaluate(
            [
                (
                    dict(state=done, events=events),
                    dict(
                        files=["out.docx", "out.xlsx"],
                        closed_loop=True,
                        events=["dag_adjusted", "batch_rework"],
                    ),
                )
            ]
        )["success_rate"]
        == 1
    )


@pytest.mark.asyncio
async def test_auto_read_and_manual_write(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("AGENT_AUTO_READ", "1")
    fid = await upload(c, root)
    options = dict(
        tiered_approval=True, nodes=[dict(id="r", tool="read", params=dict(file_path="销售.csv"))]
    )
    job = await post(
        c,
        API + "/sessions",
        dict(user_input="read", workspace_id=root.split("/")[-1], input_ids=[fid], team=options),
    )
    path = API + "/sessions/" + job["session_id"]
    await asyncio.wait_for(c.get(path + "/stream"), 10)
    assert (await c.get(path)).json()["status"] == "completed"
    assert any(
        e["data"].get("event") == "auto_approved"
        for e in (await c.get(path + "/events")).json()["events"]
    )
    options["nodes"] = [dict(id="w", tool="write", params=dict(file_path="x.txt", content="x"))]
    path, state, _ = await submit(c, root, "write", team=options)
    assert state["status"] == "waiting_approval"
    assert (await c.get(path + "/events")).json()["events"][-1]["data"]["team"]["risk_levels"][
        "w"
    ] == "medium"


def test_locked_contract():
    cfg = dict(nodes=[dict(tool="present-files", params=dict(files=["x.docx"]))])
    for previous in (None, dict(files=["y.docx"], required_tools=[])):
        with pytest.raises(ValueError):
            loop.contract("交付 y.docx", {}, cfg, [], previous)


@pytest.mark.asyncio
async def test_model_failover_cap_and_cached_response(monkeypatch):
    mock = AsyncMock(side_effect=[ConnectionError("offline"), ("ok", 20)])
    monkeypatch.setattr(team, "complete", mock)
    cfg = dict(
        model="a",
        rate=2,
        timeout_seconds=60,
        max_tokens=4000,
        fallbacks={"plan": [{"model": "b", "rate": 1}]},
    )
    j = SimpleNamespace(
        snapshot={"options": {"limits": cfg}},
        session=SimpleNamespace(plan_id="x"),
        emit_thought_chunk=AsyncMock(),
    )
    account = Account(j)
    assert await account.generate("plan", "plan", "hello", 100) == ("ok", 20)
    assert await Account(j).generate("plan", "plan", "hello", 100) == ("ok", 0)
    assert [c.args[0] for c in mock.await_args_list] == ["a", "b"]
    first, second = account.usage["calls"]
    assert first["status"] == "unknown" and account.usage["cost_microusd"] == first["reserved"] * 2 + 20
    cfg["max_tokens"] = account.usage["tokens"]
    with pytest.raises(BudgetError):
        await account.generate("plan", "plan", "another", 100)
    assert mock.await_count == 2


@pytest.mark.asyncio
async def test_cross_fallback_overlap(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("LLM_MODEL", "a")
    monkeypatch.setenv("TEAM_MODELS", json.dumps(dict(cross=dict(model="b", rate=1))))
    monkeypatch.setenv("TEAM_FALLBACKS", json.dumps(dict(review=[dict(model="b", rate=1)])))
    resp = await c.post(
        API + "/sessions",
        json=dict(
            workspace_id=root.split("/")[-1],
            user_input="test",
            team=dict(autonomous=True, cross_review=True, max_tokens=1000, max_cost_microusd=1000),
        ),
    )
    assert resp.status_code == 422 and "重叠" in resp.text


@pytest.mark.asyncio
async def test_identical_mcp_once(client, monkeypatch):
    c, root = client
    name = "mcp:weather:get_weather"
    monkeypatch.setenv("AGENT_MCP_ALLOW", name)
    mock = AsyncMock(return_value={"success": True, "answer": "ok"})
    monkeypatch.setattr(bridge, "invoke", mock)
    nodes = [
        dict(id=k, tool="mcp", params=dict(name=name, arguments={"city": "上海"}))
        for k in ("one", "two")
    ]
    path, state, _ = await submit(
        c, root, "查询", team=dict(nodes=nodes, mcp_tools=[name], tiered_approval=True)
    )
    result = await approve(c, path, state)
    assert result["status"] == "completed", result
    assert mock.await_count == 1
    assert any(
        e["data"].get("event") == "receipt_reused"
        for e in (await c.get(path + "/events")).json()["events"]
    )


@pytest.mark.asyncio
async def test_circuit_and_quota(runtime_url, monkeypatch):
    from agent.models import Session
    from agent.runtime.store import Store, database_url

    store = Store(database_url())
    await store.start()
    try:
        await store.create(Session(session_id="sess_test", user_input="demo"), {})
        sid, owner, _ = await store.claim()
        monkeypatch.setenv("MCP_FAILURE_THRESHOLD", "1")
        monkeypatch.setenv("MCP_CALLS_PER_MINUTE", "2")
        with pytest.raises(LeaseLost):
            await guard.admit(store, sid, "expired", "fixture", "x")
        generation = await guard.admit(store, sid, owner, "fixture", "first")
        await guard.settle(store, "first", "fixture", generation, None)
        with pytest.raises(ValueError, match="熔断"):
            await guard.admit(store, sid, owner, "fixture", "blocked")
        async with store.transaction() as con:
            await con.execute(guard.services.update().values(until=1))
        generation = await guard.admit(store, sid, owner, "fixture", "probe")
        with pytest.raises(ValueError, match="熔断"):
            await guard.admit(store, sid, owner, "fixture", "concurrent")
        await guard.settle(store, "probe", "fixture", generation, {"success": True})
        with pytest.raises(ValueError, match="限流"):
            await guard.admit(store, sid, owner, "fixture", "rate")
    finally:
        await store.close()


def test_evaluation_detects_drift():
    bad = dict(
        state=dict(status="completed", last_event_id=1, budget=dict(tokens=5, calls=[])), events=[]
    )
    report = evaluate([(bad, dict(files=["out.xlsx"], closed_loop=True))])
    assert report["passed"] == 0 and not report["results"][0]["checks"]["events"]


@pytest.mark.asyncio
@pytest.mark.parametrize("persisted", [True, False])
async def test_worker_loss_during_mcp(client, runtime, monkeypatch, persisted):
    c, root = client
    runtime.lease = 1
    name = "mcp:weather:get_weather"
    monkeypatch.setenv("AGENT_MCP_ALLOW", name)
    mock = AsyncMock(return_value={"success": True, "answer": "done"})
    monkeypatch.setattr(bridge, "invoke", mock)
    real = guard.settle

    async def crash(*args):
        if persisted:
            await real(*args)
        raise LeaseLost()

    monkeypatch.setattr(guard, "settle", crash)
    nodes = [dict(id="lookup", tool="mcp", params=dict(name=name, arguments={"city": "上海"}))]
    path, state, _ = await submit(c, root, "查询", team=dict(nodes=nodes, mcp_tools=[name]))
    done = await approve(c, path, state)
    assert done["status"] == ("completed" if persisted else "needs_review"), done
    assert mock.await_count == 1
    if not persisted:
        response = await c.post(
            path + "/resume", json=dict(last_event_id=done["last_event_id"], accept_reserved_cost=True)
        )
        assert response.status_code == 409


@pytest.mark.asyncio
async def test_replanned_draft_same_name_needs_new_approval(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "1")

    def proposal(content):
        return json.dumps(
            dict(
                criteria=["检查内容"],
                nodes=[
                    dict(id="write", tool="write", params=dict(file_path="report.md", content=content)),
                    dict(
                        id="pick",
                        tool="present-files",
                        dependencies=["write"],
                        params=dict(files=["report.md"], summary="报告"),
                    ),
                ],
            )
        )

    model = AsyncMock(
        side_effect=[
            (proposal("old"), 10),
            (json.dumps(dict(passed=False, reason="修订")), 10),
            (proposal("new"), 10),
            (json.dumps(dict(passed=True, reason="完成")), 10),
        ]
    )
    monkeypatch.setattr(team, "complete", model)
    path, state, _ = await submit(
        c,
        root,
        "报告",
        auto_match=False,
        team=dict(
            autonomous=True,
            closed_loop=True,
            auto_rework=True,
            max_tokens=90000,
            max_cost_microusd=100000,
        ),
    )
    second = await approve(c, path, state)
    assert second["status"] == "waiting_approval" and state["plan_id"] != second["plan_id"]
    assert not (await c.get(path + "/artifacts")).json()
    done = await approve(c, path, second)
    assert done["status"] == "completed", done
    (artifact,) = done["result"]["artifacts"]
    assert artifact["version"] == 2 and (await c.get(artifact["download_url"])).text == "new"

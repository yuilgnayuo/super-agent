import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from agent.office.tools import OfficeTool
from agent.runtime import team
from .test_library import API, client, submit, approve, upload, post


def write(key, **kw):
    return dict(id=key, agent="writer", tool="write", params=dict(file_path=key+".txt", content=key), **kw)


async def test_department_report(client, monkeypatch):
    c, root = client
    ids = [await upload(c, root, "east.csv"), await upload(c, root, "west.csv")]
    await post(c, root + "/knowledge", dict(name="制度", text="销售周报合并统计"))
    await post(c, root + "/memories", dict(name="口径", category="rule",
               settings=dict(deduplicate_by="单号", exclude_groups=["测试"])))
    original = OfficeTool.execute
    entered = set()
    barrier = asyncio.Event()

    async def concurrent(self, params, *, task_id):
        if self.name == "read":
            entered.add(task_id)
            if len(entered) == 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), 3)
        return await original(self, params, task_id=task_id)

    monkeypatch.setattr(OfficeTool, "execute", concurrent)
    path, state, _ = await submit(c, root, "多部门销售周报", ids, team={},
                                  skill_params=dict(group_by="城市", column="实收"))
    done = await approve(c, path, state)
    assert done["status"] == "completed", done
    data = done["result"]
    assert data["nodes"]["audit"]["status"] == "completed"
    assert data["budget"]["tokens"] == 0
    proof = data["nodes"]["final_review"]["result"]["reconciliation"]["step_0"]
    assert sum(f["source_data_rows"] for f in proof["sources"]) == proof["rows"] == 10
    assert proof["output_group_count"] == 2
    assert proof["included"] + proof["excluded"] + proof["duplicates"] == 10
    md = next(a for a in data["artifacts"] if a["name"].endswith(".md"))
    report = (await c.get(md["preview_url"])).json()["text"]
    assert "160.00" in report and "制度" in report
    events = (await c.get(path + "/events")).json()["events"]
    assert any(e["data"].get("agent") == "reviewer" for e in events)


@pytest.mark.parametrize("nodes", [
    [write("a", dependencies=["a"])], [write("a", dependencies=["b"])],
    [write("a"), write("a")], [dict(write("a"), agent="reader")],
    [write("a"), dict(id="b", agent="reader", tool="read", params={"file_path":"a.txt"})],
])
async def test_invalid_graph(client, nodes):
    c, root = client
    r = await c.post(API + "/sessions", json=dict(workspace_id=root.split("/")[-1],
                     user_input="test", team=dict(nodes=nodes)))
    assert r.status_code == 422, r.text


async def test_retry_failure_skip(client, monkeypatch):
    c, root = client
    original = OfficeTool.execute
    calls = []

    async def flaky(self, params, *, task_id):
        calls.append(task_id)
        result = await original(self, params, task_id=task_id)
        if task_id == "ok":
            raise OSError("response lost")
        return result

    monkeypatch.setattr(OfficeTool, "execute", flaky)
    nodes = [write("ok"), write("bad", required=["missing"]), write("blocked", dependencies=["bad"])]
    path, state, _ = await submit(c, root, "测试", team=dict(nodes=nodes))
    result = await approve(c, path, state)
    assert result["status"] == "failed"
    graph = result["result"]["nodes"]
    assert graph["ok"]["retries"] == 1 and graph["ok"]["status"] == "completed"
    assert graph["blocked"]["status"] == "skipped"
    assert sorted(calls) == ["bad", "ok"]


async def test_advisor_context(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "3")
    mock = AsyncMock(return_value=("评估完成", 32))
    monkeypatch.setattr(team, "complete", mock)
    options = dict(agents={"finance":dict(description="财务", tools=["analyze"])},
                   max_tokens=5000, max_cost_microusd=15000, nodes=[
                       write("doc"),dict(id="check", agent="finance", tool="analyze",
                                         params=dict(instruction="复核"), dependencies=["doc"])])
    path, state, _ = await submit(c, root, "测试", team=options)
    result = await approve(c, path, state)
    assert result["status"] == "completed", result
    assert json.loads(mock.call_args.args[1])["upstream"]["doc"]["artifact"]["name"] == "doc.txt"
    assert result["result"]["budget"]["cost_microusd"] == 96


@pytest.mark.parametrize("tokens,cost", [(1000, 20000), (10000, 2000)])
async def test_parallel_budget(client, monkeypatch, tokens, cost):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "2")
    async def delay(*args):
        await asyncio.sleep(.2)
        return "ok", 65
    mock = AsyncMock(side_effect=delay)
    monkeypatch.setattr(team, "complete", mock)
    nodes = [dict(id=i, agent="advisor", tool="analyze", params=dict(instruction="分析")) for i in "ab"]
    path, state, _ = await submit(c, root, "测试", team=dict(nodes=nodes, max_tokens=tokens,
                                                         max_cost_microusd=cost))
    result = await approve(c, path, state)
    assert result["status"] == "failed" and mock.await_count == 1
    assert "预算" in result["final_answer"]


async def test_timeout(client, monkeypatch):
    c, root = client
    async def delay(*args, **kwargs):
        await asyncio.sleep(5)
    monkeypatch.setattr(OfficeTool, "execute", delay)
    path, state, _ = await submit(c, root, "测试", team=dict(nodes=[write("a")], timeout_seconds=.15))
    assert (await approve(c, path, state))["status"] == "timeout"


async def test_team_reclaim_after_publish(client, runtime, monkeypatch):
    from agent.office.files import publish
    from agent.runtime.store import LeaseLost
    c, root = client
    runtime.lease = 1

    async def crash(*args, **kw):
        await publish(*args, **kw)
        raise LeaseLost()

    save = AsyncMock(side_effect=crash)
    monkeypatch.setattr("agent.office.tools.publish", save)
    nodes = [write("doc"), dict(id="check", agent="reader", tool="read",
                                params=dict(file_path="doc.txt"), dependencies=["doc"])]
    path, state, _ = await submit(c, root, "恢复", team=dict(nodes=nodes))
    done = await approve(c, path, state)
    assert done["status"] == "completed", done
    assert done["result"]["nodes"]["check"]["result"]["content"] == "doc"
    save.assert_awaited_once()


async def test_review_negative(client):
    c, root = client
    fid = await upload(c, root, content="区域,销售额\n西区,-10\n")
    path, state, _ = await submit(c, root, "销售汇总", [fid], team={})
    result = await approve(c, path, state)
    assert "西区 净额为负" in result["final_answer"]


async def test_reject_model_with_no_budget(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "1")
    mock = AsyncMock()
    monkeypatch.setattr(team, "complete", mock)
    nodes = [dict(id="advice", agent="advisor", tool="analyze", params=dict(instruction="分析"))]
    path, state, _ = await submit(c, root, "测试", team=dict(nodes=nodes))
    assert (await approve(c, path, state))["status"] == "failed"
    mock.assert_not_called()

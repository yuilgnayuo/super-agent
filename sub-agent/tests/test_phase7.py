import asyncio
import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from docx import Document
from openpyxl import Workbook, load_workbook
from pptx import Presentation

from agent.office.comparison import compare, verify
from agent.office.formats import decode
from agent.office.reports import render
from agent.office.tools import Compare, OfficeStep
from agent.runtime import team
from agent.runtime.budget import Account

from .test_library import API, approve, submit, upload
from .test_library import client as client  # pytest fixture

PARAMS = dict(
    files=["a.csv", "b.csv"], group_by="地区", column="实收", target="目标", output="out.xlsx"
)
SALES = [["地区", "实收"], ["甲", 9], ["甲", -2], ["乙", 5], ["丙", 20]]
GOALS = [["地区", "目标"], ["甲", 10], ["乙", 0], ["丁", 30]]


def test_comparison_join_and_tamper():
    p = Compare(**PARAMS)
    raw = compare([SALES, GOALS], p)
    assert decode(p.output, raw)["rows"][1:] == [
        ["丙", 20, None, None, None, "缺目标"],
        ["甲", 7, 10, -3, 0.7, "未达标"],
        ["乙", 5, 0, 5, None, "零目标"],
        ["丁", 0, 30, -30, 0, "未达标"],
    ]
    coverage = verify([SALES, GOALS], raw, p)["coverage"]
    assert coverage["target_only"] == ["丁"] and coverage["actual_only"] == ["丙"]
    assert coverage["targets_included"] == 3 and coverage["source_target_total"] == "40"
    assert coverage["largest_gap"]["shortfall"] == 30
    book = load_workbook(BytesIO(raw))
    book.active["D3"] = 500
    buf = BytesIO()
    book.save(buf)
    with pytest.raises(ValueError):
        verify([SALES, GOALS], buf.getvalue(), p)


@pytest.mark.parametrize("extra", [["甲", 10], [" ", 1], ["己", "bad"], ["己", -1], ["己", "NaN"]])
def test_bad_target(extra):
    with pytest.raises(ValueError):
        compare([SALES, GOALS + [extra]], Compare(**PARAMS))


def test_multiple_pages():
    p = Compare(**PARAMS)
    raw = compare([SALES, GOALS + [[str(i), 4] for i in range(12)]], p)
    rows = decode(p.output, raw)["rows"]
    slides = Presentation(BytesIO(render(rows, "业绩", p.output, ".pptx"))).slides
    assert len(slides) == 4 and any(s.has_chart for s in slides[0].shapes)
    assert len(Document(BytesIO(render(rows, "业绩", p.output, ".docx"))).tables[0].rows) == 17


@pytest.mark.asyncio
async def test_multisheet_report_release(client):
    c, root = client
    buf = BytesIO()
    book = Workbook()
    book.remove(book.active)
    for name, rows in [("部门一", SALES), ("部门二", [SALES[0], ["甲", 1]]), ("预算", GOALS)]:
        sheet = book.create_sheet(name)
        for row in rows:
            sheet.append(row)
    book.save(buf)
    fid = (await c.post(root + "/files", files={"file": ("sales.xlsx", buf.getvalue())})).json()["id"]
    p = dict(PARAMS, files=["sales.xlsx"] * 3, sheets=book.sheetnames)
    nodes = [dict(id="join", tool="compare", params=p)]
    for ext in ["docx", "pptx"]:
        nodes.append(
            dict(
                id=ext,
                tool="report",
                params=dict(files=["out.xlsx"], title="简报", output="out." + ext),
                dependencies=["join"],
            )
        )
    path, state, _ = await submit(c, root, "分析", [fid], team=dict(nodes=nodes))
    done = await approve(c, path, state)
    assert done["status"] == "completed", done
    assert len(done["result"]["artifacts"]) == 3
    assert done["result"]["nodes"]["final_review"]["result"]["reconciliation"]["join"]["total"] == "33"
    for item in done["result"]["artifacts"]:
        raw = (await c.get(item["download_url"])).content
        if not item["name"].endswith("xlsx"):
            assert "33.00" in decode(item["name"], raw)["text"]
            assert (
                await c.post(root + "/files", files={"file": (item["name"], raw)})
            ).status_code == 422
    with pytest.raises(ValueError):
        OfficeStep(tool="write", params={"file_path": "evil.docx", "content": "text"})


@pytest.mark.asyncio
async def test_mcp_management(client, monkeypatch, tmp_path):
    c, _ = client
    path = API + "/admin/mcp"
    token = "x" * 32
    monkeypatch.setenv("AGENT_MCP_ADMIN_TOKEN", token)
    monkeypatch.setenv("AGENT_MCP_STATE_DIR", str(tmp_path))
    assert (await c.get(path)).status_code == 403
    c.headers["Authorization"] = "Bearer " + token
    assert all(set(s) == {"name", "transport", "enabled"} for s in (await c.get(path)).json())
    path += "/weather"
    assert (await c.put(path, json=dict(enabled=False))).json()["enabled"] is False
    assert (await c.post(path + "/health")).json()["status"] == "disabled"
    assert (await c.put(path, json=dict(enabled=True))).json()["enabled"] is True
    assert (await c.post(path + "/health")).json()["status"] == "healthy"


@pytest.mark.asyncio
async def test_route_cache(monkeypatch):
    mock = AsyncMock(return_value=("answer", 123))
    monkeypatch.setattr(team, "complete", mock)
    cfg = dict(
        model="base",
        rate=5,
        timeout_seconds=60,
        max_tokens=5000,
        routes={"analysis": {"model": "light", "rate": 2}},
    )
    journal = SimpleNamespace(
        snapshot={"options": {"limits": cfg}},
        session=SimpleNamespace(plan_id="a"),
        emit_thought_chunk=AsyncMock(),
    )
    await Account(journal).generate("analysis", "a", "input", 500)
    recovered = Account(journal)
    assert await recovered.generate("analysis", "a", "input", 500) == ("answer", 0)
    assert recovered.usage["cost_microusd"] == 246
    mock.assert_awaited_once_with("light", "input", 500)
    journal.session.plan_id = "b"
    await recovered.generate("analysis", "a", "input", 500)
    assert mock.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("accepted", [False, True])
async def test_rounds_cross_review(client, monkeypatch, accepted):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "3")
    monkeypatch.setenv("LLM_MODEL", "main")
    monkeypatch.setenv("TEAM_MODELS", json.dumps({"cross": {"model": "independent", "rate": 1}}))
    nodes = [
        dict(id="join", tool="compare", params=PARAMS),
        dict(id="check", tool="analyze", dependencies=["join"], params=dict(instruction="缺口")),
        dict(
            id="select",
            tool="present-files",
            dependencies=["join"],
            params=dict(files=["out.xlsx"], summary="对照"),
        ),
    ]
    model = AsyncMock(
        side_effect=[
            (json.dumps(dict(nodes=nodes)), 10),
            ('{"findings":"需核对","focus":"gap","follow_up":"查最大缺口"}', 10),
            ("缺口3", 10),
            ('{"passed":true,"reason":"ok"}', 10),
            (json.dumps(dict(passed=accepted, reason="second")), 10),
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
        "对照",
        ids,
        auto_match=False,
        team=dict(
            autonomous=True,
            analysis_rounds=2,
            cross_review=True,
            max_replans=0,
            max_tokens=60000,
            max_cost_microusd=200000,
        ),
    )
    done = await approve(c, path, state)
    assert done["status"] == ("completed" if accepted else "failed"), done
    assert len((await c.get(path + "/artifacts")).json()) == int(accepted)
    assert done["budget"]["cost_microusd"] == 130
    assert json.loads(model.await_args_list[2].args[1])["trail"][0]["views"]["out.xlsx"]["matches"] == 1
    assert model.await_args_list[-1].args[0] == "independent"
    assert model.await_args_list[-1].args[1] == model.await_args_list[-2].args[1]


@pytest.mark.asyncio
async def test_interrupted_model_needs_explicit_resume(client, runtime, monkeypatch):
    from agent.runtime.store import LeaseLost

    c, root = client
    runtime.lease = 1
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "1")
    model = AsyncMock(side_effect=[LeaseLost(), ("恢复后的结论", 30)])
    monkeypatch.setattr(team, "complete", model)
    nodes = [dict(id="advice", tool="analyze", params={"instruction": "分析"})]
    path, state, _ = await submit(
        c, root, "中断恢复", team=dict(nodes=nodes, max_tokens=5000, max_cost_microusd=5000)
    )
    waiting = await approve(c, path, state)
    assert waiting["status"] == "needs_review"
    seq = waiting["last_event_id"]
    for event, accepted in [(seq - 1, True), (seq, False)]:
        assert (
            await c.post(
                path + "/resume", json=dict(last_event_id=event, accept_reserved_cost=accepted)
            )
        ).status_code == 409
    data = dict(last_event_id=seq, accept_reserved_cost=True)
    assert (await c.post(path + "/resume", json=data)).is_success
    assert (await c.post(path + "/resume", json=data)).status_code == 409
    await asyncio.wait_for(c.get(path + "/stream"), 10)
    done = (await c.get(path)).json()
    assert done["status"] == "completed", done
    assert [v["status"] for v in done["budget"]["calls"]] == ["unknown", "settled"]
    assert done["budget"]["tokens"] == waiting["budget"]["tokens"] + 30


@pytest.mark.asyncio
async def test_cross_review_requires_distinct_models(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "1")
    monkeypatch.setenv("TEAM_MODELS", "{}")
    response = await c.post(
        API + "/sessions",
        json=dict(
            user_input="分析",
            workspace_id=root.split("/")[-1],
            team=dict(autonomous=True, cross_review=True, max_tokens=1000, max_cost_microusd=2000),
        ),
    )
    assert response.status_code == 422


def test_renamed_lookup_keeps_only_same_contract():
    from agent.models import TaskStatus
    from agent.runtime.planning import reuse_completed

    name = "mcp:office:lookup_target"
    catalog = {name: {"fingerprint": "old"}}

    def graph(key, status, value="华东"):
        task = SimpleNamespace(
            task_id=key,
            params=dict(name=name, arguments={"region": value}),
            tool="mcp",
            dependencies=[],
            required_result_fields=[],
            description="lookup",
            session_id="job",
            status=status,
            result={"success": True} if status == TaskStatus.COMPLETED else None,
        )
        return SimpleNamespace(session_id="job", tasks=[task])

    old = graph("lookup", TaskStatus.COMPLETED)
    new = graph("mcp", TaskStatus.PENDING)
    assert reuse_completed(old, new, catalog, {name: {"fingerprint": "new"}}) == []
    assert reuse_completed(old, graph("mcp", TaskStatus.PENDING, "华南"), catalog, catalog) == []
    assert reuse_completed(old, new, catalog, catalog) == ["mcp"]
    assert new.tasks[0].result["success"]


def test_report_rejects_forged_indicator():
    p = Compare(**PARAMS)
    rows = decode(p.output, compare([SALES, GOALS], p))["rows"]
    rows[1][5] = "达标"
    with pytest.raises(ValueError):
        render(rows, "简报", p.output, ".docx")

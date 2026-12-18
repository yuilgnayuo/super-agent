"""Phase three acceptance tests against the real WASI image, database and API."""
import asyncio
import hashlib
import io
from unittest.mock import patch, AsyncMock

import httpx
import pytest
import pytest_asyncio
from openpyxl import Workbook, load_workbook

from agent.api.main import app
from agent.office.files import files, publish
from agent.runtime.store import LeaseLost
from agent.office.formats import decode, extension, workbook
from agent.office.sandbox import run_python


@pytest_asyncio.fixture
async def office(runtime):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://agent") as http:
        result = (await http.post("/api/v1/workspaces")).raise_for_status().json()
        http.headers["Authorization"] = "Bearer " + result["token"]
        yield http, result["workspace_id"]


async def upload(http, wid, name, data):
    response = await http.post(f"/api/v1/workspaces/{wid}/files", files={"file": (name, data)})
    return response.raise_for_status().json()


async def submit(http, wid, steps, ids=(), per=True, react=True):
    creation = await http.post("/api/v1/sessions", json={
        "workspace_id": wid, "input_ids": ids, "steps": steps, "enable_per": per,
        "use_react_executor": react, "user_input": "处理工作区文件",
    })
    job = creation.raise_for_status().json()
    url = "/api/v1/sessions/" + job["session_id"]
    waiting = (await http.get(url + "/stream")).raise_for_status()
    assert "tool_call" not in waiting.text
    state = (await http.get(url)).json()
    assert state["status"] == "waiting_approval", state
    assert (await http.get(url + "/artifacts")).json() == []
    ok = await http.post(url + "/approve", json={"plan_id": state["plan_id"], "action": "approve"})
    ok.raise_for_status()
    resumed = await http.get(url + "/stream", headers={"Last-Event-ID": str(state["last_event_id"])})
    assert "tool_call" in resumed.text, resumed.text[-500:]
    return url, (await http.get(url)).json()


@pytest.mark.asyncio
async def test_excel_python_delivery(office):
    http, wid = office
    a = await upload(http, wid, "一月.csv", "区域,销售额\n华东,100\n华南,80\n".encode())
    b = await upload(http, wid, "二月.xlsx", workbook([["区域", "销售额"], ["华东", -20]], "明细"))
    steps = [
        {"tool": "excel", "params": {"operation": "merge", "files": ["一月.csv", "二月.xlsx"],
                                     "output": "明细.xlsx"}},
        {"tool": "excel", "params": {"operation": "sum", "files": ["明细.xlsx"],
                     "group_by": "区域", "column": "销售额", "output": "汇总.xlsx"}},
        {"tool": "execute", "params": {"files": ["汇总.xlsx"], "output": "周报.md",
          "code": "print('合计', sum(row[1] for row in inputs['汇总.xlsx'][1:]))"}},
        {"tool": "present-files", "params": {"files": ["汇总.xlsx", "周报.md"], "summary": "已完成"}},
    ]
    url, state = await submit(http, wid, steps, [a["id"], b["id"]])
    assert state["status"] == "completed", state
    items = {x["name"]: x for x in (await http.get(url + "/artifacts")).json()}
    assert set(items) == {"汇总.xlsx", "周报.md"} and len(state["result"]["artifacts"]) == 2
    report = items["周报.md"]
    assert (await http.get(report["preview_url"])).json()["text"].strip() == "合计 160"
    xlsx = items["汇总.xlsx"]
    preview = (await http.get(xlsx["preview_url"], params={"start": 1, "limit": 1})).json()
    assert preview["total_rows"] == 3 and preview["rows"] == [["华东", 80]]
    download = await http.get(xlsx["download_url"])
    assert hashlib.sha256(download.content).hexdigest() == xlsx["digest"]
    assert "attachment" in download.headers["content-disposition"]
    book = load_workbook(io.BytesIO(download.content))
    assert list(book.active.values) == [("区域", "销售额"), ("华东", 80), ("华南", 80)]
    assert (await http.get(url + "/stream")).status_code == 200
    assert len((await http.get(url + "/artifacts")).json()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("per,react", [(False, False), (True, False), (True, True)])
async def test_versions_and_isolation(office, per, react):
    http, wid = office
    first = await upload(http, wid, "a.txt", b"first")
    second = await upload(http, wid, "a.txt", b"second")
    assert second["version"] == 2
    assert (await http.get(first["download_url"])).content == b"first"
    url, state = await submit(http, wid, [
        {"tool": "read", "params": {"file_path": "a.txt"}},
        {"tool": "write", "params": {"file_path": "result.txt", "content": "ok"}},
    ], [first["id"]], per, react)
    assert state["status"] == "completed" and "first" in state["final_answer"]
    assert "second" not in state["final_answer"]
    output = state["result"]["artifacts"][0]
    assert output["name"] == "result.txt"
    assert (await http.get(output["download_url"])).content == b"ok"
    other = (await http.post("/api/v1/workspaces")).json()
    http.headers["Authorization"] = "Bearer " + other["token"]
    for path in [url, url+"/events", url+"/stream", url+"/artifacts", url+"/per-stats",
                 first["preview_url"], second["download_url"]]:
        assert (await http.get(path)).status_code == 403
    assert (await http.post(url+"/cancel")).status_code == 403
    assert (await http.post(url+"/approve", json={"plan_id": "p", "action": "approve"})).status_code == 403
    assert (await http.get(first["download_url"].replace(wid, other["workspace_id"]))).status_code == 404
    denied = await http.post("/api/v1/sessions", json={"workspace_id": other["workspace_id"],
                             "input_ids": [first["id"]], "user_input": "x"})
    assert denied.status_code == 422


@pytest.mark.asyncio
async def test_fail_closed(office, runtime):
    http, wid = office
    item = await upload(http, wid, "private.txt", b"file")
    for step in [{"tool": "read", "params": {"file_path": "private.txt"}},
                 {"tool": "present-files", "params": {"files": ["missing.txt"], "summary": "ok"}},
                 {"tool": "write", "params": {"file_path": "bad.json", "content": "oops"}}]:
        _, state = await submit(http, wid, [step])
        assert state["status"] == "failed"
        assert not state["result"]["artifacts"]
    async with runtime.transaction() as conn:
        await conn.execute(files.update().where(files.c.id == item["id"]).values(body=b"fake"))
    assert (await http.get(item["download_url"])).status_code == 409
    assert (await http.get(item["preview_url"])).status_code == 409


@pytest.mark.parametrize("name", ["../a.txt", "C:/temp/x.txt", ".env", "a.txt:foo", "NUL.txt",
                                  "folder\\file.csv", "a.xlsm", "abc.html", "bad\n.txt"])
def test_no_paths(name):
    with pytest.raises(ValueError):
        extension(name)


def test_formula_and_invalid_workbooks():
    book = Workbook()
    book.active.append(["=1+1"])
    buf = io.BytesIO()
    book.save(buf)
    for name, payload in [("x.xlsx", buf.getvalue()), ("x.xlsx", b"not an excel"),
                          ("x.csv", b"field\n=1+1"), ("x.txt", b"x\x00")]:
        with pytest.raises(ValueError):
            decode(name, payload)
    safe = workbook([["label"], ["=1+1"]], "Sheet")
    assert load_workbook(io.BytesIO(safe)).active["A2"].data_type == "s"


@pytest.mark.asyncio
async def test_guest_isolation_and_limits(monkeypatch):
    monkeypatch.setenv("AGENT_PRIVATE_SENTINEL", "secret")
    code = """
import os
print(os.getenv('AGENT_PRIVATE_SENTINEL'))
try:
    open('agent/api/main.py').read()
except OSError:
    print('denied')
try:
    import socket
    socket.create_connection(('127.0.0.1', 1))
except Exception:
    print('no network')
"""
    assert (await run_python(code, {})).splitlines() == ["None", "denied", "no network"]
    for code in ("while True: pass", "print('a'*300000)", "print(1/0)", "x=bytearray(250000000)"):
        with pytest.raises(ValueError):
            await run_python(code, {})


@pytest.mark.asyncio
async def test_restart_in_publication_window(office, runtime):
    http, wid = office
    runtime.lease = 1

    async def crash_after_commit(*args, **kwargs):
        await publish(*args, **kwargs)
        raise LeaseLost()

    with patch("agent.office.tools.publish", AsyncMock(side_effect=crash_after_commit)) as save:
        url, state = await asyncio.wait_for(submit(http, wid, [
            {"tool": "write", "params": {"file_path": "report.md", "content": "report"}},
            {"tool": "present-files", "params": {"files": ["report.md"], "summary": "finished"}},
        ]), 12)
        assert state["status"] == "completed", state
        assert state["tasks_completed"] == 2
        save.assert_awaited_once()
        assert len((await http.get(url + "/artifacts")).json()) == 1


@pytest.mark.asyncio
async def test_model_planning_and_guest_excel(office, monkeypatch):
    http, wid = office
    monkeypatch.setenv("LLM_API_KEY", "test")
    with patch("agent.llm_client.get_llm_client") as llm, patch("agent.api.main.get_llm_client") as answer:
        llm.return_value.generate_plan = AsyncMock(return_value=[{
            "description": "新建表格", "tool": "execute",
            "params": {"output": "demo.xlsx", "code": "import json\nprint(json.dumps([['value'], [3*4]]))"}
        }])
        answer.return_value.generate_answer = AsyncMock(return_value="完成")
        job = (await http.post("/api/v1/sessions", json={
            "workspace_id": wid, "user_input": "帮我生成表格", "enable_reflection": False,
        })).raise_for_status().json()
        url = "/api/v1/sessions/" + job["session_id"]
        await http.get(url + "/stream")
        state = (await http.get(url)).json()
        assert state["status"] == "waiting_approval"
        assert (await http.post(url + "/approve",
                json={"action": "approve", "plan_id": state["plan_id"]})).status_code == 200
        await http.get(url + "/stream")
        items = (await http.get(url + "/artifacts")).json()
        assert len(items) == 1
        assert (await http.get(items[0]["preview_url"])).json()["rows"] == [["value"], [12]]
        llm.return_value.generate_plan.assert_awaited_once()


@pytest.mark.asyncio
async def test_http_input_boundaries(office):
    http, wid = office
    invalid = await http.post(f"/api/v1/workspaces/{wid}/files", files={"file": ("../file.txt", b"no")})
    assert invalid.status_code == 422
    malicious = {"tool": "write", "params": {"file_path": "../a.txt", "content": "oops"}}
    response = await http.post("/api/v1/sessions", json={
        "user_input": "bad", "workspace_id": wid, "steps": [malicious]})
    assert response.status_code == 422
    del http.headers["Authorization"]
    assert (await http.get(f"/api/v1/workspaces/{wid}/artifacts")).status_code == 403
    assert (await http.post("/api/v1/sessions", json={
        "user_input": "x", "workspace_id": wid})).status_code == 403

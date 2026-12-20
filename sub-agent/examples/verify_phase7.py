"""Isolated QA exercise. Interrupt only the designated QA job at a durable checkpoint."""

import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path

import httpx
from docx import Document
from openpyxl import load_workbook
from pptx import Presentation

from examples.gpt_gateway import configure
from examples.verify_phase6 import check


def crash_worker(phase8=False):
    from agent.runtime.worker import Journal, standalone

    if phase8:
        from agent.runtime import budget, team
        real = team.complete
        injected = False

        async def once(model, prompt, limit):
            nonlocal injected
            if not injected and budget.current.get().journal.session_id == os.environ["INTERRUPT_JOB"]:
                injected = True
                raise ConnectionError("QA injected connection failure")
            return await real(model,prompt,limit)

        team.complete = once
    original = Journal.publish

    async def intercept(self, payload):
        result = await original(self, payload)
        info = payload["data"]
        if (
            info.get("event") == "analysis_round"
            and info.get("index") == 1
            and self.session_id == os.environ["INTERRUPT_JOB"]
        ):
            os._exit(77)
        return result

    Journal.publish = intercept
    asyncio.run(standalone())


def exercise(c, out, url, schema, processes, phase8=False):
    def post(path, **body):
        return c.post(path, json=body).raise_for_status().json()

    admin = "/api/v1/admin/mcp/office"
    headers = {"Authorization": "Bearer " + os.environ["AGENT_MCP_ADMIN_TOKEN"]}
    assert c.get("/api/v1/admin/mcp").status_code == 403
    for enabled in [False, True]:
        assert (
            c.put(admin, headers=headers, json={"enabled": enabled})
            .raise_for_status()
            .json()["enabled"]
            == enabled
        )
        health = c.post(admin + "/health", headers=headers).raise_for_status().json()
        assert health["status"] == ("healthy" if enabled else "disabled"), health
    assert "mcp:office:lookup_target" in health["tools"]
    w = post("/api/v1/workspaces")
    wid = w["workspace_id"]
    c.headers["Authorization"] = "Bearer " + w["token"]
    root = "/api/v1/workspaces/" + wid
    ids = []
    for name, data in [
        ("sales.csv", "地区,实收\n" + "华东,10\n" * 24 + "华南,160\n华南,-10\n"),
        ("goals.csv", "地区,目标\n华东,180\n华南,200\n"),
    ]:
        ids.append(
            c.post(root + "/files", files={"file": (name, data.encode())})
            .raise_for_status()
            .json()["id"]
        )
    tool = "mcp:office:lookup_target"
    job = post(
        "/api/v1/sessions",
        workspace_id=wid,
        input_ids=ids,
        auto_match=False,
        user_input="生成地区经营周报。对 sales.csv 的地区、实收与 goals.csv 的地区、目标做全量对照，"
        "生成对照表 weekly.xlsx。调用 mcp:office:lookup_target 参数 region=华东 复核华东目标。"
        "用一个 analyze 节点综合对照表和查询结果，分两轮检查最大缺口的金额构成，最终简述实际合计、目标合计、华南缺口和建议。只用现有数据，不猜测业务原因。"
        "从 weekly.xlsx 分别用 report 生成 weekly.docx 和 weekly.pptx，标题为地区经营周报。"
        "用 present-files 选中这三个文件。单位均为元。信息充分，直接规划。",
        team=dict(
            autonomous=True,
            closed_loop=phase8,
            tiered_approval=phase8,
            analysis_rounds=2,
            cross_review=True,
            auto_rework=True,
            mcp_tools=[tool],
            max_tokens=110000,
            max_cost_microusd=330000,
            timeout_seconds=500,
        ),
    )
    sid = job["session_id"]
    path = "/api/v1/sessions/" + sid
    os.environ["INTERRUPT_JOB"] = sid
    module = "examples.verify_phase8" if phase8 else "examples.verify_phase7"
    worker = subprocess.Popen([sys.executable,"-B","-m",module,"interrupt"])
    processes.append(worker)
    cursor = 0
    restarted = False
    deadline = time.monotonic() + 600
    for _ in range(7):
        while time.monotonic() < deadline:
            if worker.poll() is not None:
                assert worker.returncode == 77 and not restarted, worker.returncode
                print("Restarting at durable analysis checkpoint", flush=True)
                worker = subprocess.Popen([sys.executable, "-B", "-m", "agent.runtime.worker"])
                restarted = True
                processes.append(worker)
            state = c.get(path).raise_for_status().json()
            if state["status"] not in ("pending", "running"):
                break
            time.sleep(0.6)
        else:
            raise TimeoutError("QA exercise timeout")
        frames = c.get(path + "/stream", headers={"Last-Event-ID": str(cursor)}).raise_for_status().text
        events = c.get(path + "/events?limit=500").json()["events"]
        cursor = state["last_event_id"]
        assert frames and events[-1]["id"] == cursor
        print(sid, state["status"], state["budget"]["tokens"], flush=True)
        evidence = dict(state=state, events=events, health=health, restarted=restarted)
        (out / (sid + ".json")).write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf8"
        )
        if state["status"] == "waiting_approval":
            tasks = events[-1]["data"]["tasks"]
            print([(n["id"], n["tool"]) for n in tasks], flush=True)
            for node in tasks:
                assert node["tool"] in {
                    "compare",
                    "report",
                    "analyze",
                    "mcp",
                    "read",
                    "present-files",
                    "review",
                }
                if node["tool"] == "mcp":
                    assert node["params"] == {"name": tool, "arguments": {"region": "华东"}}
            post(path + "/approve", action="approve", plan_id=state["plan_id"])
        elif state["status"] == "waiting_clarification":
            post(
                path + "/clarify",
                question_id=state["result"]["question"]["id"],
                answer="files 顺序是 sales.csv、goals.csv，group_by 地区，column 实收，target 目标。三种输出都要。",
            )
        else:
            break
    assert state["status"] == "completed", state.get("final_answer")
    result = state["result"]
    calls = state["budget"]["calls"]
    assert all(v["passed"] for v in result["nodes"]["final_review"]["result"]["semantic"]["votes"])
    assert len({v["model"] for v in calls if v["phase"] in ("semantic_review", "cross_review")}) == 2
    assert sum(v["tokens"] * v["rate"] for v in calls) == state["budget"]["cost_microusd"]
    assert all(v in state["final_answer"] for v in ("390", "380", "50"))
    assert restarted and any(e["data"].get("event") == "reused" for e in events)
    assert any(n["result"].get("rounds") == 2 for n in result["nodes"].values())
    assert (
        sum(
            e["data"].get("event") == "started" and e["data"].get("agent") == "connector"
            for e in events
        )
        == 1
    )
    assert set(a["name"] for a in result["artifacts"]) == {"weekly.xlsx", "weekly.pptx", "weekly.docx"}
    for item in result["artifacts"]:
        raw = c.get(item["download_url"]).raise_for_status().content
        name = item["name"]
        view = c.get(root + "/artifacts/" + item["id"] + "/preview").raise_for_status().json()
        if name.endswith(".xlsx"):
            book = load_workbook(BytesIO(raw))
            assert list(book.active.values)[1:] == [
                ("华东", 240, 180, 60, 1.333333, "达标"),
                ("华南", 150, 200, -50, 0.75, "未达标"),
            ]
            assert book.sheetnames == ["目标对照", "经营概览"] and view["total_rows"] == 3
        else:
            assert "390.00" in view["text"] and "50.00" in view["text"]
            if name.endswith(".pptx"):
                deck = Presentation(BytesIO(raw))
                assert len(deck.slides) == 2 and any(s.has_chart for s in deck.slides[0].shapes)
            else:
                assert Document(BytesIO(raw)).tables[0].cell(2, 3).text == "-50.00"
        (out / name).write_bytes(raw)
    db = asyncio.run(check(url, schema, sid))
    assert db["seq"] == db["events"] == cursor and db["released"] == 3
    if phase8:
        from agent.runtime.evaluation import score
        expected = dict(closed_loop=True,files=["weekly.xlsx","weekly.docx","weekly.pptx"],
                        events=["failover","dag_adjusted","reused"],contains=["390","380","50"],
                        max_tokens=110000,max_cost_microusd=330000)
        (out/"manifest.json").write_text(json.dumps([dict(record=sid+".json",expected=expected)]),encoding="utf8")
        evaluation = score(evidence,expected)
        assert evaluation["passed"],evaluation
        assert calls[0]["status"]=="unknown" and calls[1]["model"]!=calls[0]["model"]
    print("QA PASS", db, state["final_answer"], flush=True)


def run(phase8=False):
    import getpass

    from sqlalchemy import URL

    configure()
    schema = os.environ["AGENT_DB_SCHEMA"]
    url = URL.create(
        "postgresql",
        host=os.environ["QA_HOST"],
        port=int(os.environ.get("QA_PORT","5432")),
        database="qa",
        username=os.environ["QA_USER"],
        password=getpass.getpass("Database password: "),
    ).render_as_string(hide_password=False)
    asyncio.run(check(url, schema))
    out = Path("../验收-第八阶段" if phase8 else "../验收-第七阶段")
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        config = Path(tmp) / "mcp.json"
        config.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "office": {
                            "command": sys.executable,
                            "args": ["-B", "-m", "examples.office_mcp"],
                        }
                    }
                }
            ),
            encoding="utf8",
        )
        os.environ.update(
            AGENT_MCP_CONFIG=str(config),
            AGENT_MCP_ALLOW="mcp:office:lookup_target",
            AGENT_DATABASE_URL=url,
            AGENT_WORKERS="0",
            TEAM_MICROUSD_PER_TOKEN="2",
            AGENT_MCP_STATE_DIR=tmp,
            AGENT_MCP_ADMIN_TOKEN=secrets.token_urlsafe(32),
            TEAM_MODELS=json.dumps(
                {
                    "analysis": {"model": "gpt-6.2-sol", "rate": 1},
                    "cross": {"model": "gpt-6.2-sol", "rate": 1},
                }
            ),
        )
        if phase8:
            os.environ["TEAM_FALLBACKS"]=json.dumps({"plan":[{"model":"gpt-6.2-sol","rate":1}]})
            os.environ["AGENT_AUTO_READ"]="1"
        procs = []
        try:
            for command in [["uvicorn", "agent.api.main:app", "--port", "18377", "--no-access-log"]]:
                procs.append(subprocess.Popen([sys.executable, "-B", "-m", *command]))
            with httpx.Client(base_url="http://127.0.0.1:18377", timeout=270, trust_env=False) as c:
                for _ in range(90):
                    assert all(p.poll() is None for p in procs)
                    try:
                        if c.get("/").is_success:
                            break
                    except httpx.ConnectError:
                        time.sleep(0.3)
                exercise(c, out, url, schema, procs, phase8)
        finally:
            for p in procs:
                p.terminate()
                p.wait(10)


if __name__ == "__main__":
    crash_worker() if "interrupt" in sys.argv else run()

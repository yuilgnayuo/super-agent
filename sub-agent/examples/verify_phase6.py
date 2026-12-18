"""Run in an isolated QA database with a dedicated MCP fixture and real gateway."""
import asyncio
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import asyncpg
import httpx
from sqlalchemy import URL

from examples.gpt_gateway import configure


async def check(url, schema, sid=None):
    db = await asyncpg.connect(url, server_settings={"search_path": '"'+schema+'"'})
    try:
        assert await db.fetchval("select current_schema()") == schema
        if sid:
            return dict(await db.fetchrow("""select status,seq,
                (select count(*) from agent_events where job_id=$1) events,
                (select count(*) from agent_releases where job_id=$1) released
                from agent_jobs where id=$1""",sid))
        if await db.fetchval("select to_regclass('agent_jobs')"):
            assert not await db.fetchval("select count(*) from agent_jobs where status in ('pending','running')")
    finally:
        await db.close()


def exercise(c, out, url, schema):
    def post(path, **kw):
        return c.post(path,json=kw).raise_for_status().json()

    w=post("/api/v1/workspaces")
    wid=w["workspace_id"]
    c.headers["Authorization"]="Bearer "+w["token"]
    root="/api/v1/workspaces/"+wid
    name="mcp:office:lookup_target"
    body=("地区,实收\n"+"华东,10\n"*24+"华南,-100\n").encode()
    fid=c.post(root+"/files",files={"file":("sales.csv",body)}).raise_for_status().json()["id"]
    job=post("/api/v1/sessions",workspace_id=wid,input_ids=[fid],auto_match=False,
        user_input="按地区对 sales.csv 的实收（CNY）全量分组求和并交付一个 Excel，调用 MCP 查询华东目标，"
        "用 analyze 对照结果简短说明华东实际、目标和全公司总额。要先问我目标地区的确切参数值，我回答后再规划。",
        team=dict(autonomous=True,auto_rework=True,mcp_tools=[name],max_tokens=75000,max_cost_microusd=150000,
                  timeout_seconds=240))
    sid=job["session_id"]
    path="/api/v1/sessions/"+sid
    cursor=0
    for _ in range(8):
        c.get(path+"/stream",headers={"Last-Event-ID":str(cursor)}).raise_for_status()
        events=c.get(path+"/events?limit=500").json()["events"]
        state=c.get(path).json()
        cursor=state["last_event_id"]
        (out/(sid+".json")).write_text(json.dumps(dict(events=events,state=state),
                                       ensure_ascii=False,indent=2),encoding="utf8")
        print(sid,state["status"],state.get("final_answer"),state["budget"]["tokens"],flush=True)
        if state["status"]=="waiting_clarification":
            print(state["result"]["question"],flush=True)
            if len([e for e in events if e["data"].get("question")]) > 2:
                post(path+"/cancel")
                raise RuntimeError("Repeated clarification")
            post(path+"/clarify",question_id=state["result"]["question"]["id"],
                 answer="目标参数 region 为华东。列名是地区和实收，单位 CNY。已确认，无需再问。查询 mcp:office:lookup_target。"
                 "excel sum 结果请再 read，analyze 直接依赖结果读取和 MCP 节点，交付汇总 xlsx。")
        elif state["status"]=="waiting_approval":
            nodes=events[-1]["data"]["tasks"]
            print([(n["id"],n["tool"]) for n in nodes],flush=True)
            for n in nodes:
                assert n["tool"] in {"read","excel","mcp","analyze","review","present-files"}
                if n["tool"]=="mcp":
                    assert n["params"]==dict(name=name,arguments={"region":"华东"})
                if n["tool"]=="excel":
                    assert n["params"]["operation"]=="sum"
            post(path+"/approve",action="approve",plan_id=state["plan_id"])
        else:
            break
    assert state["status"]=="completed"
    result=state["result"]
    audit=result["nodes"]["final_review"]["result"]
    assert any(n["result"].get("publication_status")=="draft" for n in result["nodes"].values())
    assert audit["semantic"]["passed"] and any(v["total"]=="140" for v in audit["reconciliation"].values())
    assert any(n["agent"]=="connector" and "180" in str(n["result"]) for n in result["nodes"].values())
    assert all(k in state["final_answer"] for k in ("240","180","140"))
    assert len(result["artifacts"])==1
    item=result["artifacts"][0]
    raw=c.get(item["download_url"]).raise_for_status().content
    import io,openpyxl
    rows=list(openpyxl.load_workbook(io.BytesIO(raw),read_only=True).active.values)
    assert dict(rows[1:])=={"华东":240,"华南":-100}
    (out/(sid+".xlsx")).write_bytes(raw)
    db=asyncio.run(check(url,schema,sid))
    assert db["events"]==db["seq"]==cursor and db["released"]==1
    print("QA PASS",db,flush=True)


def run():
    configure()
    schema=os.environ["AGENT_DB_SCHEMA"]
    url=URL.create("postgresql",host=os.environ["QA_HOST"],database="qa",username=os.environ["QA_USER"],
                   password=getpass.getpass("Database password: ")).render_as_string(hide_password=False)
    asyncio.run(check(url,schema))
    out=Path("../验收-第六阶段")
    out.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        config=Path(tmp)/"mcp.json"
        config.write_text(json.dumps({"mcpServers":{"office":{"command":sys.executable,
                          "args":["-B","-m","examples.office_mcp"]}}}),encoding="utf8")
        os.environ.update(AGENT_MCP_CONFIG=str(config),AGENT_MCP_ALLOW="mcp:office:lookup_target",
                          AGENT_DATABASE_URL=url,AGENT_WORKERS="0",TEAM_MICROUSD_PER_TOKEN="2")
        procs=[]
        try:
            for command in [["uvicorn","agent.api.main:app","--port","18376","--no-access-log"],
                            ["agent.runtime.worker"]]:
                procs.append(subprocess.Popen([sys.executable,"-B","-m",*command]))
            with httpx.Client(base_url="http://127.0.0.1:18376",timeout=270,trust_env=False) as c:
                for _ in range(90):
                    assert all(p.poll() is None for p in procs)
                    try:
                        if c.get("/").is_success:
                            break
                    except httpx.ConnectError:
                        time.sleep(.3)
                exercise(c,out,url,schema)
        finally:
            for p in procs:
                p.terminate()
                p.wait(10)


if __name__=="__main__":
    run()

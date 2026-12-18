import json
import sys
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from agent.office.files import files
from agent.runtime import team
from .test_library import API, client, submit, approve, upload, post


async def test_truncated_input_full_coverage(client, monkeypatch):
    c, root = client
    fid = await upload(c, root, content="区域,销售额\n"+"A,1\n"*24+"B,-100\n")
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN", "2")
    model = AsyncMock(return_value=("总计 -76", 80))
    monkeypatch.setattr(team, "complete", model)
    nodes = [dict(id="data", tool="read", params={"file_path":"销售.csv"}),
             dict(id="sum", tool="analyze", dependencies=["data"], params={"instruction":"总额"})]
    path, state, _ = await submit(c, root, "总额", [fid], team=dict(nodes=nodes,max_tokens=5000,
                                                                  max_cost_microusd=10000))
    done = await approve(c,path,state)
    assert done["status"] == "completed", done
    value = json.loads(model.call_args.args[1])["upstream"]["data"]
    assert "content" not in value and value["coverage"]["numeric_totals"]["销售额"] == "-76"


async def test_draft_blocked(client, runtime):
    c,root = client
    nodes = [dict(id="write",tool="write",params=dict(file_path="draft.txt",content="draft")),
             dict(id="bad",tool="read",params=dict(file_path="draft.txt"),dependencies=["write"],required=["bad"])]
    path,state,_ = await submit(c,root,"draft",team=dict(nodes=nodes))
    done = await approve(c,path,state)
    assert done["status"]=="failed"
    async with runtime.transaction() as conn:
        fid = await conn.scalar(select(files.c.id).where(files.c.session_id==state["session_id"]))
    assert fid
    assert not (await c.get(path+"/artifacts")).json()
    assert not (await c.get(root+"/artifacts")).json()
    for action in ("preview","download"):
        assert (await c.get(root+"/artifacts/"+fid+"/"+action)).status_code == 404
    assert (await c.post(root+"/knowledge",json=dict(name="draft",artifact_id=fid))).status_code==404


async def test_real_mcp(client, monkeypatch, tmp_path):
    c,root=client
    config = tmp_path/"config.json"
    config.write_text(json.dumps({"mcpServers":{"office":{"command":sys.executable,
                              "args":["-B","-m","examples.office_mcp"]}}}))
    monkeypatch.setenv("AGENT_MCP_CONFIG",str(config))
    name="mcp:office:lookup_target"
    node=dict(id="quota",tool="mcp",params=dict(name=name,arguments={"region":"华东"}))
    options=dict(nodes=[node],mcp_tools=[name])
    body=dict(workspace_id=root.split("/")[-1],user_input="查询目标",team=options)
    monkeypatch.setenv("AGENT_MCP_ALLOW","")
    assert (await c.post(API+"/sessions",json=body)).status_code==422
    monkeypatch.setenv("AGENT_MCP_ALLOW",name)
    path,state,_=await submit(c,root,"目标",team=options)
    done=await approve(c,path,state)
    assert done["status"]=="completed",done
    assert "180" in str(done["result"]["nodes"]["quota"]["result"])


async def test_clarification_replan(client,monkeypatch):
    c,root=client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN","1")
    read=dict(id="data",tool="read",params=dict(file_path="销售.csv"))
    def proposal(text):
        return json.dumps(dict(nodes=[read,dict(id="explain",tool="analyze",
                       dependencies=["data"],params=dict(instruction=text))]))
    model=AsyncMock(side_effect=[(json.dumps({"question":"请补充数据"}),40),
        (proposal("汇总"),80),("金额 0",30),(json.dumps(dict(passed=False,reason="金额错误")),50),
        (proposal("重算"),90),("金额 5",40),(json.dumps(dict(passed=True,reason="一致")),30)])
    monkeypatch.setattr(team,"complete",model)
    job=await post(c,API+"/sessions",dict(workspace_id=root.split("/")[-1],user_input="统计",
                   team=dict(autonomous=True,max_tokens=40000,max_cost_microusd=50000)))
    path=API+"/sessions/"+job["session_id"]
    await c.get(path+"/stream")
    state=(await c.get(path)).json()
    assert state["status"]=="waiting_clarification",state
    fid=await upload(c,root,content="地区,金额\nA,5\n")
    payload=dict(question_id=state["result"]["question"]["id"],answer="已上传",input_ids=[fid])
    await post(c,path+"/clarify",payload)
    assert (await c.post(path+"/clarify",json=payload)).status_code==409
    await c.get(path+"/stream")
    first=(await c.get(path)).json()
    assert first["status"]=="waiting_approval",first
    second=await approve(c,path,first)
    assert second["status"]=="waiting_approval" and first["plan_id"]!=second["plan_id"],second
    assert (await c.post(path+"/approve",json=dict(plan_id=first["plan_id"],action="approve"))).status_code==404
    done=await approve(c,path,second)
    assert done["status"]=="completed" and "金额 5" in done["final_answer"],done
    assert done["budget"]["tokens"]==360
    events=(await c.get(path+"/events")).json()["events"]
    assert sum(e["data"].get("task_id")=="data" and e["data"].get("event")=="started" for e in events)==1


async def test_budget_ordinary_chat(client,monkeypatch):
    from agent.llm_client import LLMClient
    c,_=client
    monkeypatch.setenv("LLM_API_KEY","fixture")
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN","2")
    mock=AsyncMock(return_value={"content":"answer","total_tokens":8})
    monkeypatch.setattr(LLMClient,"_chat",mock)
    job=await post(c,API+"/sessions",dict(user_input="你好",mode="ask",budget={"max_tokens":0}))
    path=API+"/sessions/"+job["session_id"]
    await c.get(path+"/stream")
    assert (await c.get(path)).json()["status"]=="failed"
    mock.assert_not_called()


@pytest.mark.parametrize("used,expected",[(1200,"completed"),(2200,"failed")])
async def test_actual_usage_settlement(client,monkeypatch,used,expected):
    c,root=client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN","2")
    monkeypatch.setattr(team,"complete",AsyncMock(return_value=("ok",used)))
    nodes=[dict(id="a",tool="analyze",params={"instruction":"说明"})]
    path,state,_=await submit(c,root,"合计",team=dict(nodes=nodes),
                              budget=dict(max_tokens=2000,max_cost_microusd=4000))
    done=await approve(c,path,state)
    assert done["status"]==expected
    assert done["budget"]["tokens"]==used
    assert done["budget"]["calls"][0]["over_reservation"]>0


async def test_independent_reconciliation(client,monkeypatch):
    from agent.office import tools
    c,root=client
    fid=await upload(c,root,content="区域,销售额\nA,100\n")
    monkeypatch.setattr(tools,"aggregate",lambda *args,**kw:[["区域","销售额"],["A",999]])
    path,state,_=await submit(c,root,"销售汇总",[fid],team={})
    done=await approve(c,path,state)
    assert done["status"]=="failed" and "独立审查" in done["final_answer"]
    assert (await c.get(path+"/artifacts")).json()==[]


async def test_leaf_rework_within_approval(client,monkeypatch):
    c,root=client
    monkeypatch.setenv("TEAM_MICROUSD_PER_TOKEN","1")
    nodes=[dict(id="explain",tool="analyze",params={"instruction":"计算"})]
    model=AsyncMock(side_effect=[(json.dumps(dict(nodes=nodes)),50),
        ("4",10),(json.dumps(dict(passed=False,reason="计算有误")),40),
        ("5",10),(json.dumps(dict(passed=True,reason="通过")),40)])
    monkeypatch.setattr(team,"complete",model)
    path,state,_=await submit(c,root,"2+3",team=dict(autonomous=True,auto_rework=True,
                                                 max_tokens=30000,max_cost_microusd=30000))
    done=await approve(c,path,state)
    assert done["status"]=="completed" and done["budget"]["tokens"]==150
    assert done["result"]["nodes"]["explain"]["result"]["content"]=="5"
    assert json.loads(model.await_args_list[3].args[1])["review_feedback"]=="计算有误"

"""Run from sub-agent with python -m examples.team_demo. No external API calls."""
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient


def run(client, output):
    def post(url, **fields):
        return client.post(url, json=fields).raise_for_status().json()

    space = post("/api/v1/workspaces")
    client.headers["Authorization"] = "Bearer " + space["token"]
    root = "/api/v1/workspaces/" + space["workspace_id"]
    ids = []
    for dept, rows in [("华东", "A,杭州,100\nB,杭州,-20\nD,测试,1000"),
                       ("华南", "C,深圳,80\nC,深圳,80\nE,广州,-10")]:
        body = ("单号,城市,实收\n" + rows).encode()
        ids.append(client.post(root + "/files", files={"file": (dept + ".csv", body)})
                   .raise_for_status().json()["id"])
    post(root + "/knowledge", name="销售周报制度", text="销售周报按单号去重，剔除测试城市，保留退款。")
    post(root + "/memories", name="统计口径", category="rule",
         settings=dict(deduplicate_by="单号", exclude_groups=["测试"], include_refunds=True))
    job = post("/api/v1/sessions", workspace_id=space["workspace_id"], input_ids=ids,
               user_input="生成多部门销售周报", team=dict(parallelism=3),
               skill_params=dict(group_by="城市", column="实收", title="管理层销售周报"))
    path = "/api/v1/sessions/" + job["session_id"]
    client.get(path + "/stream").raise_for_status()
    state = client.get(path).json()
    assert state["status"] == "waiting_approval"
    post(path + "/approve", action="approve", plan_id=state["plan_id"])
    with client.stream("GET", path + "/stream", headers={"Last-Event-ID": str(state["last_event_id"])}) as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                event = json.loads(line[6:])["data"]
                if event.get("phase") == "team":
                    print(event["agent"], event["task_id"], event["event"])
    done = client.get(path).json()
    print(done["final_answer"])
    assert done["status"] == "completed" and "广州 净额为负" in done["final_answer"]
    output.mkdir(exist_ok=False)
    for item in done["result"]["artifacts"]:
        raw = client.get(item["download_url"]).raise_for_status().content
        assert hashlib.sha256(raw).hexdigest() == item["digest"]
        if item["name"].endswith(".md"):
            assert "150.00 CNY" in raw.decode()
        (output / item["name"]).write_bytes(raw)
    (output / "审查结果.json").write_text(json.dumps(
        done["result"]["nodes"]["final_review"], indent=2, ensure_ascii=False), encoding="utf8")


if __name__ == "__main__":
    with TemporaryDirectory() as tmp:
        os.environ["AGENT_DATABASE_URL"] = "sqlite+aiosqlite:///" + (Path(tmp) / "demo.db").as_posix()
        os.environ["AGENT_WORKERS"] = "1"
        from agent.api.main import app
        with TestClient(app) as client:
            run(client, Path("team-demo"))

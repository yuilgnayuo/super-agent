"""Live, billable checks. Only approve the exact synthetic fixture operations."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient


def exercise(client):
    def post(url, **body):
        return client.post(url, json=body).raise_for_status().json()

    def wait(path):
        client.get(path + "/stream").raise_for_status()
        return client.get(path).raise_for_status().json()

    def submit(**opts):
        path = "/api/v1/sessions/" + post("/api/v1/sessions", **opts)["session_id"]
        return path, wait(path)

    def approved(path, job):
        post(path + "/approve", action="approve", plan_id=job["plan_id"])
        done = wait(path)
        if done["status"] != "completed":
            raise RuntimeError("Execution did not complete")
        return done

    _, chat = submit(user_input="请简短回答，87 加 36 等于多少？用阿拉伯数字。", mode="ask")
    if chat["status"] != "completed" or "123" not in chat["final_answer"]:
        raise RuntimeError("Chat answer mismatch")
    print("Chat PASS", chat["final_answer"][:240], flush=True)

    w = post("/api/v1/workspaces")
    client.headers["Authorization"] = "Bearer " + w["token"]
    wid = w["workspace_id"]
    root = "/api/v1/workspaces/" + wid
    body = "城市,实收\n杭州,80\n深圳,80\n广州,-10\n".encode()
    fid = client.post(root + "/files", files={"file": ("sales.csv", body)}).raise_for_status().json()["id"]
    path, job = submit(workspace_id=wid, input_ids=[fid], auto_match=False, enable_reflection=False,
                       user_input="只用一次 read 工具读取 sales.csv。根据结果给出实收合计和负数城市，不写文件。")
    data = client.get(path + "/events").json()["events"][-1]["data"]
    tasks = data.get("tasks", [])
    if (job["status"] != "waiting_approval" or len(tasks) != 1 or tasks[0]["tool"] != "read"
            or tasks[0]["params"].get("file_path") != "sales.csv"):
        raise RuntimeError("Unexpected plan. Approval withheld.")
    done = approved(path, job)
    if "150" not in done["final_answer"] or "广州" not in done["final_answer"] or "read" not in done["tools_called"]:
        raise RuntimeError("Grounded answer mismatch")
    print("Plan + read PASS", done["final_answer"][:420], flush=True)

    nodes = [
        dict(id="input", agent="reader", tool="read", params=dict(file_path="sales.csv")),
        dict(id="summary", agent="advisor", tool="analyze", dependencies=["input"], retries=0,
             params=dict(instruction="计算实收合计，指出净额为负的城市。仅简短回答。", max_tokens=1024))]
    path, job = submit(workspace_id=wid, input_ids=[fid], user_input="复核销售实收数据",
                       team=dict(nodes=nodes, max_tokens=5000, max_cost_microusd=10000))
    if job["status"] != "waiting_approval":
        raise RuntimeError("Missing team approval")
    done = approved(path, job)
    result = done["result"]
    tokens = result["nodes"]["summary"]["result"]["tokens"]
    if ("150" not in done["final_answer"] or "广州" not in done["final_answer"]
            or not 0 < tokens <= 5000 or result["budget"]["tokens"] != tokens
            or result["budget"]["cost_microusd"] != 2 * tokens
            or result["nodes"]["final_review"]["status"] != "completed"):
        raise RuntimeError("Team result or accounting mismatch")
    print("Team PASS", done["final_answer"][:320], "tokens", tokens, flush=True)


def run():
    with TemporaryDirectory() as tmp:
        os.environ.update(AGENT_DATABASE_URL="sqlite+aiosqlite:///" + (Path(tmp)/"jobs.db").as_posix(),
                          AGENT_WORKERS="1", TEAM_MICROUSD_PER_TOKEN="2")
        from agent.api.main import app
        with TestClient(app) as client:
            exercise(client)

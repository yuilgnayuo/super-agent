"""Two independent office jobs with a saved preference, a rule and a citation."""
import hashlib
from pathlib import Path
import secrets

import httpx


def run(origin="http://127.0.0.1:8000", output=Path("library-demo"), before_approval=None):
    with httpx.Client(base_url=origin, timeout=90, trust_env=False) as client:
        def post(path, **body):
            return client.post(path, json=body).raise_for_status().json()

        def get(path):
            return client.get(path).raise_for_status().json()

        space = post("/api/v1/workspaces")
        wid = space["workspace_id"]
        client.headers.update({"Authorization": "Bearer " + space["token"],
                               "X-Memory-Key": secrets.token_urlsafe(32)})
        root = "/api/v1/workspaces/" + wid
        sales = "单号,城市,实收\nA,杭州,100\nB,深圳,80\nB,深圳,80\nC,杭州,-20\nD,测试,1000\n"
        fid = client.post(root + "/files", files={"file": (
            "销售.csv", sales.encode(), "text/csv")}).raise_for_status().json()["id"]
        post(root + "/knowledge", name="销售周报填报规范",
             text="销售周报按单号去重。排除测试城市，退款冲减实收。")
        post(root + "/memories", name="销售统计口径", category="rule",
             settings={"deduplicate_by": "单号", "exclude_groups": ["测试"], "include_refunds": True})
        settings = dict(group_by="城市", column="实收", title="城市销售周报（示例）",
                        currency="CNY", precision=2)
        for i in range(2):
            request = {"user_input": "生成销售周报", "workspace_id": wid, "input_ids": [fid]}
            if i == 0:
                request["skill_params"] = settings
            job = post("/api/v1/sessions", **request)
            path = "/api/v1/sessions/" + job["session_id"]
            client.get(path + "/stream").raise_for_status()
            state, context = get(path), get(path + "/context")
            assert state["status"] == "waiting_approval"
            assert context["skill"]["id"] == "weekly-report"
            assert all(context["settings"][k] == v for k, v in settings.items())
            print(f"Session {i+1}: {context['skill']['id']}, memories={len(context['memories'])}")
            if before_approval:
                before_approval(i)
            post(path + "/approve", action="approve", plan_id=state["plan_id"])
            client.get(path + "/stream", headers={"Last-Event-ID": str(state["last_event_id"])}).raise_for_status()
            assert get(path)["status"] == "completed"
            if i == 0:
                post(path + "/remember", category="preference", fields=list(settings), name="我的报表偏好")
        items = get(path + "/artifacts")
        if {x["name"] for x in items} != {"销售周报.md", "销售汇总.xlsx"}:
            raise RuntimeError("产物清单不匹配")
        output.mkdir(parents=True, exist_ok=True)
        for item in items:
            assert item["version"] == 2
            view = get(item["preview_url"])
            print(item["name"], view)
            if "rows" in view:
                assert view["rows"] == [["城市", "实收"], ["杭州", 80], ["深圳", 80]]
            else:
                assert "160.00 CNY" in view["text"] and "销售周报填报规范" in view["text"]
            data = client.get(item["download_url"]).raise_for_status().content
            if hashlib.sha256(data).hexdigest() != item["digest"]:
                raise RuntimeError("文件摘要不符")
            with (output / item["name"]).open("xb") as f:
                f.write(data)


if __name__ == "__main__":
    run()

"""Run against a local Agent server. Approve only the exact steps below."""
import hashlib
import json
from pathlib import Path

import httpx


def run(origin="http://127.0.0.1:8000", output=Path("office-demo")):
    with httpx.Client(base_url=origin, timeout=90, trust_env=False) as client:
        space = client.post("/api/v1/workspaces").raise_for_status().json()
        client.headers["Authorization"] = "Bearer " + space["token"]
        base = "/api/v1/workspaces/" + space["workspace_id"]
        sales = "区域,销售额\n华东,100\n华南,80\n华东,-20\n"
        source = client.post(base + "/files", files={"file": (
            "销售.csv", sales.encode(), "text/csv")}).raise_for_status().json()
        steps = [
            {"tool": "excel", "params": {"operation": "sum", "files": ["销售.csv"],
                "group_by": "区域", "column": "销售额", "output": "区域汇总.xlsx", "title": "区域汇总"}},
            {"tool": "execute", "params": {"files": ["区域汇总.xlsx"], "output": "销售周报.md",
                "code": """rows = inputs['区域汇总.xlsx'][1:]
total = sum(amount for region, amount in rows)
print('# 销售周报（示例数据）')
print(f'\\n本周净销售额为 {total:,.2f} 元，已计入退款。\\n')
for region, amount in rows:
    print(f'- {region}：{amount:,.2f} 元，占比 {amount / total:.0%}')
print('\\n数据来源：销售.csv。按区域汇总销售额，负数计为退款。')"""}},
            {"tool": "present-files", "params": {"files": ["区域汇总.xlsx", "销售周报.md"],
                                               "summary": "已校验汇总表和周报"}},
        ]
        job = client.post("/api/v1/sessions", json={
            "workspace_id": space["workspace_id"], "input_ids": [source["id"]],
            "user_input": "按区域汇总销售额，生成 Excel 和销售周报", "steps": steps,
        }).raise_for_status().json()
        url = "/api/v1/sessions/" + job["session_id"]
        stream = client.get(job["stream_url"]).raise_for_status()
        data = [json.loads(line[6:]) for line in stream.text.splitlines() if line.startswith("data: ")]
        proposal = data[-1]["data"]
        actual = [{"tool": t["tool"], "params": t["params"]} for t in proposal["tasks"]]
        if actual != steps or proposal["inputs"] != {"销售.csv": source["id"]}:
            raise RuntimeError("审批内容与示例不符")
        client.post(url + "/approve", json={"action": "approve",
                    "plan_id": proposal["plan_id"]}).raise_for_status()
        client.get(job["stream_url"]).raise_for_status()
        state = client.get(url).raise_for_status().json()
        if state["status"] != "completed":
            raise RuntimeError(state.get("final_answer"))
        items = client.get(url + "/artifacts").raise_for_status().json()
        if {item["name"] for item in items} != {"区域汇总.xlsx", "销售周报.md"}:
            raise RuntimeError("产物清单不匹配")
        output.mkdir(parents=True, exist_ok=True)
        for item in items:
            preview = client.get(item["preview_url"]).raise_for_status().json()
            print(item["name"], preview)
            body = client.get(item["download_url"]).raise_for_status().content
            if hashlib.sha256(body).hexdigest() != item["digest"]:
                raise RuntimeError("下载文件校验失败")
            with (output / item["name"]).open("xb") as dest:
                dest.write(body)


if __name__ == "__main__":
    run()

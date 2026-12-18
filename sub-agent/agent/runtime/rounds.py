"""Bounded model-directed exploration of already approved comparison results."""

import json
from typing import Literal

from pydantic import Field

from ..office.formats import decode
from ..office.tools import Params
from . import budget


class Decision(Params):
    findings: str = Field(min_length=1, max_length=16000)
    follow_up: str = Field("", max_length=500)
    focus: Literal["finish", "gap", "exceptions", "leaders", "verify"]


async def explore(coordinator, task, payload, parents, limit):
    import asyncio

    account = budget.current.get()
    history = []
    total = 0
    actions = []
    count = coordinator.cfg["analysis_rounds"]
    for index in range(1, count + 1):
        last = index == count
        body = dict(
            payload,
            trail=history,
            round=index,
            max_rounds=count,
            policy=(
                "本轮直接给最终中文结论，包含金额、异常与建议。不要 JSON。"
                if last
                else '只返回 JSON {"findings":"本轮结论","follow_up":"下一步问题","focus":"gap"}。'
                "自主选择下一步 focus 为 gap 最大缺口、exceptions 异常、leaders 领先组、verify 复核，"
                "或 finish 表示已完成且 findings 为最终答复。首轮应先探索再核对。"
            ),
        )
        prompt = json.dumps(body, ensure_ascii=False, separators=(",", ":"))
        text, tokens = await account.generate("analysis", task.task_id, prompt, limit, step=index)
        total += tokens
        if not text.strip():
            raise ValueError("分析为空")
        if last:
            decision = Decision(findings=text, focus="finish")
        else:
            decision = Decision.model_validate_json(
                text.strip().removeprefix("```json").removesuffix("```").strip()
            )
        entry = decision.model_dump()
        if decision.focus in {"gap", "exceptions", "leaders"}:
            views = {}
            for parent in parents:
                if parent.tool != "compare":
                    continue
                name = parent.params["output"]
                _, raw = await coordinator.space.load(name, generated_only=True)
                rows = (await asyncio.to_thread(decode, name, raw))["rows"]
                selected = rows[1:]
                if decision.focus == "gap":
                    selected = sorted((r for r in selected if r[5] == "未达标"), key=lambda r: r[3])
                elif decision.focus == "exceptions":
                    selected = [r for r in selected if r[5] != "达标"]
                views[name] = dict(columns=rows[0], matches=len(selected), first_ten=selected[:10])
            entry["views"] = views
        history.append(entry)
        actions.append(decision.focus)
        await coordinator.emit(
            task,
            "analysis_round",
            index=index,
            focus=decision.focus,
            follow_up=decision.follow_up,
            tokens=tokens,
        )
        if decision.focus == "finish":
            return dict(
                success=True, content=decision.findings, tokens=total, rounds=index, actions=actions
            )
    raise ValueError("分析轮次耗尽")

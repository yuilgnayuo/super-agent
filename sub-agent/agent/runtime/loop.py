"""Deterministic approval, completion checks and bounded graph changes."""

import os
import re
import uuid
from datetime import datetime, timezone

from ..core.executor import ordered_tasks
from ..models import PlanStatus, RiskLevel, SessionStatus, Task, TaskStatus


def grade(plan, config):
    risks = {}
    for task in plan.tasks:
        level = (
            "low"
            if task.tool in {"read", "review", "knowledge"}
            else "high"
            if task.tool in {"execute", "mcp"}
            else "medium"
        )
        task.risk_level = RiskLevel(level)
        risks[task.task_id] = level
    config["risk_levels"] = risks
    auto = (
        config.get("tiered_approval")
        and os.getenv("AGENT_AUTO_READ") == "1"
        and all(t.tool in {"read", "review"} for t in plan.tasks)
        and any(t.tool == "read" for t in plan.tasks)
    )
    config["approval"] = "automatic" if auto else "manual"
    if config.get("closed_loop"):
        plan.risks.append("允许在已批准对照表下新增只读核验步骤，向相关分析节点传递对账证据。")
        if config.get("auto_rework"):
            plan.risks.append("允许在相同工具和参数下重新分析、重建草稿及复核一次。")
    return auto


def approve(plan, session):
    plan.status = PlanStatus.APPROVED
    plan.user_action = "approve"
    plan.approved_at = datetime.now(timezone.utc)
    session.status = SessionStatus.PENDING


def contract(goal, inputs, cfg, standards, previous):
    selected = {
        name for n in cfg["nodes"] if n["tool"] == "present-files" for name in n["params"]["files"]
    }
    tools = {n["tool"] for n in cfg["nodes"]}
    if previous:
        if set(previous["files"]) != selected or not set(previous["required_tools"]) <= tools:
            raise ValueError("修订计划不能丢失原验收目标或改变交付清单")
        return previous
    named = set(re.findall(r"[a-zA-Z0-9_-]+\.(?:docx|pptx|xlsx)\b", goal, re.I)) - set(inputs)
    if not named <= selected:
        raise ValueError("缺少指定交付文件 " + str(sorted(named - selected)))
    required = tools & {"analyze", "mcp", "compare"}
    if "mcp:" in goal.lower() and "mcp" not in required:
        raise ValueError("缺少目标要求的 MCP 调用")
    return dict(
        goal=goal,
        criteria=standards or [goal],
        files=sorted(selected),
        required_tools=sorted(required),
        checks=["节点全部成功", "交付清单匹配", "数值计算已对账", "独立复核通过"],
    )


def evaluate(coordinator):
    cfg = coordinator.cfg
    requirements = cfg["contract"]
    tasks = list(coordinator.tasks.values())
    selected = [
        a for t in tasks if t.tool == "present-files" for a in (t.result or {}).get("artifacts", [])
    ]
    generated = {(t.result or {}).get("artifact", {}).get("id") for t in tasks}
    proof = coordinator.tasks["final_review"].result.get("reconciliation", {})
    return dict(
        nodes=all(t.status == TaskStatus.COMPLETED for t in tasks),
        capabilities=set(requirements["required_tools"]) <= {t.tool for t in tasks},
        delivery=sorted(a["name"] for a in selected) == requirements["files"]
        and all(a["id"] in generated and a["size"] > 0 for a in selected),
        reconciled=all(
            t.task_id in proof
            for t in tasks
            if t.tool == "compare" or (t.tool == "excel" and t.params.get("operation") == "sum")
        ),
    )


async def adapt(coordinator, pending):
    """Insert a local reconciliation barrier only within an approved data path."""
    c = coordinator
    if not c.cfg.get("closed_loop"):
        return
    for source in list(c.tasks.values()):
        if source.tool != "compare" or source.status != TaskStatus.COMPLETED:
            continue
        seen = c.cfg.setdefault("observed", [])
        if source.task_id in seen:
            continue
        descendants = {source.task_id}
        for task in ordered_tasks(c.plan):
            if descendants.intersection(task.dependencies):
                descendants.add(task.task_id)
        sinks = [t for t in pending if t.tool == "analyze" and t.task_id in descendants]
        if not sinks or len(c.plan.tasks) >= 33 or any(len(t.dependencies) >= 32 for t in sinks):
            continue
        proof = (await c.review([source]))["reconciliation"][source.task_id]
        seen.append(source.task_id)
        if not (proof["overview"]["未达标组数"] or proof["overview"]["缺失或零目标"]):
            continue
        key = "audit_" + uuid.uuid4().hex[:12]
        task = Task(
            task_id=key,
            session_id=c.session.session_id,
            tool="review",
            description="异常分组全量核验",
            dependencies=[source.task_id],
            risk_level=RiskLevel.LOW,
            max_retries=0,
        )
        c.plan.tasks.insert(-1, task)
        c.tasks[key] = task
        c.agents[key] = "reviewer"
        c.cfg["risk_levels"][key] = "low"
        c.cfg["nodes"].insert(
            -1, dict(id=key, tool="review", agent="reviewer", params={}, dependencies=[source.task_id])
        )
        for target in [*sinks, c.tasks["final_review"]]:
            target.dependencies.append(key)
            item = next(n for n in c.cfg["nodes"] if n["id"] == target.task_id)
            item["dependencies"] = list(target.dependencies)
        ordered_tasks(c.plan)
        pending.insert(0, task)
        await c.emit(
            task,
            "dag_adjusted",
            source=source.task_id,
            targets=[t.task_id for t in sinks],
            reason="发现缺口或缺失目标，新增只读核验",
        )


async def repair(c, verdict):
    from .planning import assess

    snap = c.journal.snapshot
    if snap.get("feedback"):
        return verdict
    affected = set(verdict.get("repair_nodes", [])) or {
        t.task_id for t in c.tasks.values() if t.tool == "analyze"
    }
    if not affected or not affected <= c.tasks.keys():
        return verdict
    for task in ordered_tasks(c.plan):
        if affected.intersection(task.dependencies):
            affected.add(task.task_id)
    if any(
        c.tasks[k].tool
        not in {"analyze", "review", "read", "present-files", "report", "compare", "excel"}
        for k in affected
    ):
        return verdict
    # A new receipt namespace lets the same approved DAG regenerate a draft without public overwrite.
    old_id = c.plan.plan_id
    c.plan.plan_id = "plan_" + uuid.uuid4().hex
    snap["feedback"] = verdict["reason"]
    snap["replace_drafts"] = {}
    for key in affected:
        task = c.tasks[key]
        artifact = (task.result or {}).get("artifact")
        if artifact:
            snap["replace_drafts"][artifact["name"]] = artifact["id"]
        task.status, task.error, task.result = TaskStatus.PENDING, None, None
        task.retry_count = 0
    snap["repair_batch"] = dict(previous=old_id, plan_id=c.plan.plan_id, nodes=sorted(affected))
    c.journal.bind_plan(c.plan)
    await c.emit(c.tasks["final_review"], "batch_rework", batch=snap["repair_batch"], verdict=verdict)
    await c.schedule()
    if c.tasks["final_review"].status != TaskStatus.COMPLETED:
        return dict(passed=False, reason="返工节点执行失败")
    return await assess(c)

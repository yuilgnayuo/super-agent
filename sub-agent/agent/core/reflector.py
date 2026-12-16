"""Evidence-based reflection for the Plan-Execute-Reflect loop."""
import json
import math
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..models import Plan, TaskStatus


# Bound the data sent to the model, not the execution or round budgets.
def bounded(value: Any, depth: int = 0) -> Any:
    if depth >= 6:
        return "[truncated]"
    if isinstance(value, str):
        return value[:2000] + ("...[truncated]" if len(value) > 2000 else "")
    if isinstance(value, dict):
        items = list(value.items())
        result = {str(k)[:200]: bounded(v, depth + 1) for k, v in items[:30]}
        if len(items) > 30:
            result["_truncated_items"] = len(items) - 30
        return result
    if isinstance(value, (list, tuple)):
        result = [bounded(v, depth + 1) for v in value[:20]]
        if len(value) > 20:
            result.append({"_truncated_items": len(value) - 20})
        return result
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)[:2000]


def task_evidence(plan: Plan) -> List[Dict[str, Any]]:
    return [{"task_id": t.task_id, "description": t.description, "tool": t.tool,
             "params": t.params, "status": t.status.value, "result": t.result,
             "error": t.error} for t in plan.tasks]


def has_evidence(rounds: List[Dict[str, Any]]) -> bool:
    """Execution success by itself is not substantive evidence."""
    def substantive(value: Any) -> bool:
        if isinstance(value, dict):
            return any(substantive(v) for k, v in value.items()
                       if k not in {"success", "status", "error", "message", "count", "total"})
        if isinstance(value, (list, tuple)):
            return any(substantive(v) for v in value)
        return value is not None and not isinstance(value, bool) and bool(str(value).strip())

    return any(task.get("status") == "completed" and isinstance(task.get("result"), dict)
               and task["result"].get("success") is not False
               and substantive(task["result"])
               for r in rounds for task in r.get("tasks", []) if isinstance(task, dict))


class ReflectionResult:
    def __init__(self, is_goal_achieved: bool, confidence: float,
                 issues: List[Dict[str, Any]], suggestions: List[str],
                 should_replan: bool, new_tasks: Optional[List[Dict[str, Any]]] = None,
                 final_answer: Optional[str] = None):
        self.is_goal_achieved = is_goal_achieved
        self.confidence = confidence
        self.issues = issues
        self.suggestions = suggestions
        self.should_replan = should_replan
        self.new_tasks = new_tasks or []
        self.final_answer = final_answer
        self.timestamp = datetime.now(timezone.utc)


class Reflector:
    def __init__(self, max_reflection_rounds: int = 3):
        self.max_reflection_rounds = max_reflection_rounds
        self.reflection_history: List[ReflectionResult] = []

    async def reflect(self, plan: Plan, user_goal: str, execution_summary: Dict[str, Any],
                      round_number: int = 1,
                      round_contexts: Optional[List[Dict[str, Any]]] = None) -> ReflectionResult:
        rounds = round_contexts if round_contexts is not None else [{"round": round_number, "tasks": task_evidence(plan)}]
        if os.getenv("LLM_API_KEY"):
            return await self._llm_reflect(plan, user_goal, execution_summary, round_number, rounds)
        return self._rule_based_reflect(plan, user_goal, execution_summary, round_number, rounds)

    async def _llm_reflect(self, plan: Plan, user_goal: str, execution_summary: Dict[str, Any],
                           round_number: int, round_contexts: Optional[List[Dict[str, Any]]] = None) -> ReflectionResult:
        from ..llm_client import get_llm_client
        rounds = round_contexts if round_contexts is not None else [{"round": round_number, "tasks": task_evidence(plan)}]
        # Limit total prompt size as well as individual fields; keep newest rounds.
        context = json.dumps(bounded(rounds[-10:]), ensure_ascii=False, default=str)
        if len(context) > 24000:
            context = context[:24000] + '...[truncated]'
        prompt = f'''请基于实际工具证据判断用户目标是否达成，不要把任务执行成功、搜索结果存在或完成率等同目标达成。
对于报价，检查品种、单位、币种、来源、报价时间与用户要求是否匹配；缺失或过期时不得断言有效报价。不得补造证据。证据不足时说明缺口，可在剩余轮次内提出具体补救任务；已足够则停止，避免浪费预算。
用户目标：{str(user_goal)[:2000]}
计划目标：{str(plan.goal)[:2000]}
执行统计：{json.dumps(bounded(execution_summary), ensure_ascii=False, default=str)[:4000]}
轮次：{round_number}/{self.max_reflection_rounds}
各轮任务证据（可能被截断）：{context}
仅返回 JSON 对象，字段 is_goal_achieved（布尔）、confidence（0到1）、issues（对象列表）、suggestions（字符串列表）、should_replan（布尔）、new_tasks（包含 description、tool、params、required_result_fields（必需的非空结果字段）、dependencies（本轮 task_1 等任务 ID）的对象列表）、final_summary（字符串或 null）。'''
        try:
            response = await get_llm_client().chat(
                messages=[{"role": "system", "content": "你是严谨的任务执行证据审查员。"},
                          {"role": "user", "content": prompt}], temperature=0.3, max_tokens=2000)
            content = response.get("content", "").strip()
            if content.startswith("```"):
                content = content.split("\n", 1)[1].rsplit("```", 1)[0].strip()
            data = json.loads(content)
            if not isinstance(data, dict) or type(data.get("is_goal_achieved")) is not bool or type(data.get("should_replan")) is not bool:
                raise ValueError("invalid reflection booleans")
            confidence = data.get("confidence")
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
                raise ValueError("invalid confidence")
            issues, suggestions, tasks = data.get("issues", []), data.get("suggestions", []), data.get("new_tasks", [])
            if not isinstance(issues, list) or not all(isinstance(x, dict) for x in issues) or not isinstance(suggestions, list) or not all(isinstance(x, str) for x in suggestions) or not isinstance(tasks, list):
                raise ValueError("invalid reflection lists")
            if not all(isinstance(t, dict) and isinstance(t.get("description"), str) and t["description"].strip() and isinstance(t.get("tool"), str) and t["tool"].strip() and isinstance(t.get("params", {}), dict) and isinstance(t.get("dependencies", []), list) and all(isinstance(d, str) for d in t.get("dependencies", [])) for t in tasks):
                raise ValueError("invalid new tasks")
            summary = data.get("final_summary")
            if summary is not None and not isinstance(summary, str):
                raise ValueError("invalid summary")
            gold_results = [task.get("result") for r in rounds for task in r.get("tasks", [])
                            if isinstance(task, dict) and task.get("tool") == "gold-quote"]
            gold_verified = not gold_results or any(
                isinstance(result, dict) and result.get("status") == "success"
                and bool(result.get("quotes")) for result in gold_results
            )
            market_results = [task.get("result") for r in rounds for task in r.get("tasks", [])
                              if isinstance(task, dict) and task.get("tool") == "market-quotes"]
            market_verified = not market_results or any(
                isinstance(result, dict) and result.get("status") == "success"
                for result in market_results
            )
            achieved = data["is_goal_achieved"] and has_evidence(rounds) and gold_verified and market_verified
            if data["is_goal_achieved"] and not achieved:
                issues.append({"issue_type": "insufficient_evidence", "description": "没有可用于支持目标达成的工具证据"})
            result = ReflectionResult(achieved, float(confidence) if achieved or not data["is_goal_achieved"] else 0.0,
                                      issues, suggestions, not achieved and data["should_replan"] and round_number < self.max_reflection_rounds,
                                      tasks, summary if achieved else None)
            self.reflection_history.append(result)
            return result
        except Exception:
            return self._rule_based_reflect(plan, user_goal, execution_summary, round_number, rounds)

    def _rule_based_reflect(self, plan: Plan, user_goal: str, execution_summary: Dict[str, Any],
                            round_number: int, round_contexts: Optional[List[Dict[str, Any]]] = None) -> ReflectionResult:
        # Without semantic assessment, completion is not proof of the user's goal.
        failed = [t for t in plan.tasks if t.status in (TaskStatus.FAILED, TaskStatus.SKIPPED, TaskStatus.PENDING, TaskStatus.RUNNING)]
        issues = [{"task_id": t.task_id, "description": t.description, "tool": t.tool,
                   "issue_type": "execution_error", "error_message": (t.error or {}).get("message", "任务未完成")}
                  for t in failed]
        issues.append({"issue_type": "unverified_goal", "description": "无法仅凭执行状态确认目标或报价有效性"})
        retry = [t for t in failed if t.status == TaskStatus.FAILED and
                 not any(x in str((t.error or {}).get("message", "")).lower() for x in ("权限", "permission"))]
        can_retry = bool(retry) and round_number < self.max_reflection_rounds
        tasks = [{"description": f"重试: {t.description}", "tool": t.tool, "params": t.params, "dependencies": []} for t in retry] if can_retry else []
        result = ReflectionResult(False, 0.0, issues, ["需要依据实际结果核实用户目标"], can_retry, tasks)
        self.reflection_history.append(result)
        return result

    def _format_tasks_for_llm(self, tasks_info: List[Dict[str, Any]]) -> str:
        return json.dumps(bounded(tasks_info), ensure_ascii=False, default=str)

    def get_reflection_summary(self) -> Dict[str, Any]:
        return {"total_rounds": len(self.reflection_history), "reflections": [
            {"round": i + 1, "goal_achieved": r.is_goal_achieved, "confidence": r.confidence,
             "issues_count": len(r.issues), "should_replan": r.should_replan,
             "timestamp": r.timestamp.isoformat()} for i, r in enumerate(self.reflection_history)]}

    def reset(self):
        self.reflection_history.clear()

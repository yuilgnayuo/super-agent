import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from agent.core.per_orchestrator import PEROrchestrator
from agent.core.reflector import Reflector, has_evidence
from agent.models import Plan, PlanStatus, RiskLevel, Task, TaskStatus


class DummyStreamer:
    async def emit_thought_chunk(self, *args, **kwargs):
        return None

    async def emit_tool_call(self, *args, **kwargs):
        return None

    async def emit_tool_result(self, *args, **kwargs):
        return None

    async def emit_tool_error(self, *args, **kwargs):
        return None


def make_plan(status=TaskStatus.COMPLETED, result=None):
    return Plan(
        plan_id="plan_test",
        session_id="session_test",
        goal="核实报价",
        status=PlanStatus.APPROVED,
        tasks=[Task(
            task_id="task_1",
            session_id="session_test",
            description="获取报价",
            tool="web-search",
            params={"query": "gold price"},
            risk_level=RiskLevel.LOW,
            status=status,
            result=result,
        )],
    )


@pytest.mark.asyncio
async def test_rule_reflection_does_not_equate_completed_task_with_valid_quote():
    plan = make_plan(result={"success": True})
    with patch.dict(os.environ, {"LLM_API_KEY": ""}):
        reflection = await Reflector().reflect(
            plan, "获取当前黄金报价", {"total_tasks": 1, "tasks_completed": 1, "tasks_failed": 0}, 1
        )
    assert reflection.is_goal_achieved is False
    assert reflection.confidence == 0.0
    assert any(issue["issue_type"] == "unverified_goal" for issue in reflection.issues)


@pytest.mark.asyncio
async def test_llm_unfounded_success_is_rejected_and_context_is_bounded():
    plan = make_plan(result={"success": True, "items": [{"title": "报价", "price": "100", "source": "x"}]})
    rounds = [{"round": i, "tasks": [{"task_id": "task_1", "status": "completed", "result": {"success": True, "text": "x" * 10000}}]} for i in range(20)]
    llm = SimpleNamespace(chat=AsyncMock(return_value={"content": '{"is_goal_achieved": true, "confidence": 0.99, "issues": [], "suggestions": [], "should_replan": false, "new_tasks": [], "final_summary": "done"}'}))
    with patch.dict(os.environ, {"LLM_API_KEY": "test"}), patch("agent.llm_client.get_llm_client", return_value=llm):
        reflection = await Reflector().reflect(
            plan, "获取当前黄金报价", {"total_tasks": 1, "tasks_completed": 1, "tasks_failed": 0}, 1, rounds
        )
    prompt = llm.chat.await_args.kwargs["messages"][1]["content"]
    assert len(prompt) < 30000
    assert reflection.is_goal_achieved is True
    assert reflection.final_answer == "done"


@pytest.mark.asyncio
async def test_llm_success_without_substantive_evidence_is_rejected():
    plan = make_plan(result={"success": True})
    llm = SimpleNamespace(chat=AsyncMock(return_value={"content": '{"is_goal_achieved": true, "confidence": 1, "issues": [], "suggestions": [], "should_replan": false, "new_tasks": [], "final_summary": "done"}'}))
    with patch.dict(os.environ, {"LLM_API_KEY": "test"}), patch("agent.llm_client.get_llm_client", return_value=llm):
        reflection = await Reflector().reflect(
            plan, "获取当前黄金报价", {"total_tasks": 1, "tasks_completed": 1, "tasks_failed": 0}, 1
        )
    assert reflection.is_goal_achieved is False
    assert reflection.final_answer is None
    assert has_evidence([{"tasks": [{"status": "completed", "result": {"success": True}}]}]) is False


def test_orchestrator_repairs_interrupted_and_malformed_state():
    orchestrator = PEROrchestrator(tool_registry=SimpleNamespace(), max_rounds=2, use_react_executor=False)
    plan = make_plan(status=TaskStatus.RUNNING)
    plan.tasks[0].result = "malformed"
    orchestrator._repair_plan_state(plan)
    task = plan.tasks[0]
    assert task.status == TaskStatus.PENDING
    assert task.error is None
    assert task.result is None


@pytest.mark.asyncio
async def test_orchestrator_passes_bounded_multi_round_context_to_reflector():
    orchestrator = PEROrchestrator(tool_registry=SimpleNamespace(), max_rounds=1, use_react_executor=False)
    plan = make_plan(result={"success": True, "value": "evidence"})
    orchestrator.executor = SimpleNamespace(execute_plan=AsyncMock(return_value={"tasks_completed": 1, "tasks_failed": 0, "total_tasks": 1, "total_time": 0.1}))
    orchestrator.reflector.reflect = AsyncMock(return_value=SimpleNamespace(
        is_goal_achieved=False, confidence=0.0, issues=[], suggestions=[], should_replan=False, new_tasks=[], final_answer=None
    ))
    result = await orchestrator.run("session_test", "核实报价", {}, "craft", DummyStreamer(), plan)
    call = orchestrator.reflector.reflect.await_args.kwargs
    assert len(call["round_contexts"]) == 1
    assert result["rounds"]
    assert result["status"] == "partial_success"
    assert plan.status == PlanStatus.COMPLETED


@pytest.mark.asyncio
async def test_multiple_rounds_and_high_confidence_without_achievement():
    from agent.core.reflector import ReflectionResult
    orchestrator = PEROrchestrator(SimpleNamespace(), max_rounds=2, use_react_executor=False)
    plan = make_plan(status=TaskStatus.PENDING)

    async def execute(plan, streamer, mode):
        plan.tasks[0].status = TaskStatus.COMPLETED
        plan.tasks[0].result = {"success": True, "content": "first" if plan.plan_id == "plan_test" else "second"}
        return {"tasks_completed": 1, "tasks_failed": 0, "total_tasks": 1, "total_time": 0.1}

    orchestrator.executor = SimpleNamespace(execute_plan=execute)
    results = [ReflectionResult(False, 0.9, [], [], True, [{"description": "继续查找", "tool": "web-search"}]),
               ReflectionResult(False, 0.99, [], [], False)]
    orchestrator.reflector.reflect = AsyncMock(side_effect=results)
    result = await orchestrator.run("session_test", "核实报价", {}, "craft", DummyStreamer(), plan)
    assert result["status"] == "partial_success"
    assert result["total_rounds"] == 2
    calls = orchestrator.reflector.reflect.await_args_list
    assert len(calls[1].kwargs["round_contexts"]) == 2
    assert calls[1].kwargs["round_contexts"][0]["tasks"][0]["result"]["content"] == "first"
    assert result["rounds"][1]["tasks"][0]["result"]["content"] == "second"


@pytest.mark.asyncio
async def test_invalid_llm_output_falls_back_without_declaring_success():
    plan = make_plan(result={"success": True, "content": "some data"})
    llm = SimpleNamespace(chat=AsyncMock(return_value={"content": '{"is_goal_achieved": "false", "should_replan": false, "confidence": 1}'}))
    with patch.dict(os.environ, {"LLM_API_KEY": "test"}), patch("agent.llm_client.get_llm_client", return_value=llm):
        result = await Reflector().reflect(plan, "报价", {}, 1)
    assert not result.is_goal_achieved
    assert any(issue["issue_type"] == "unverified_goal" for issue in result.issues)

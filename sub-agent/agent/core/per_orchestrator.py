"""
PER Orchestrator - Plan-Execute-Reflect 架构协调器
统筹三阶段：规划 → 执行 → 反思
"""

import uuid
import json
from copy import deepcopy
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone

from ..models import Plan, Task, TaskStatus, RiskLevel, ExecutionStrategy, PlanStatus
from .task_planner import TaskPlanner
from .executor import Executor, ordered_tasks
from .react_executor import ReactExecutor
from .reflector import Reflector, ReflectionResult, bounded, has_evidence
from .sse_streamer import SSEStreamer
from ..tools import ToolRegistry


def plan_signature(plan: Plan) -> str:
    # Ignore generated IDs and wording, keep dependencies and actual actions.
    positions = {t.task_id: i for i, t in enumerate(plan.tasks)}
    return json.dumps([
        (t.tool, t.params, sorted(positions[d] for d in t.dependencies))
        for t in plan.tasks
    ], sort_keys=True, ensure_ascii=False)


class PEROrchestrator:
    """
    PER 架构协调器
    
    实现完整的 Plan-Execute-Reflect 循环：
    1. Plan 阶段：使用 TaskPlanner 生成初始计划
    2. Execute 阶段：使用 Executor 执行任务（内部支持 ReAct 循环）
    3. Reflect 阶段：使用 Reflector 反思结果，决定是否重规划
    
    特点：
    - 支持多轮反思和重规划
    - 避免无限循环（最大轮次限制）
    - 集成 SSE 流式反馈
    - 完整的执行历史记录
    """
    
    def __init__(
        self,
        tool_registry: ToolRegistry,
        max_rounds: int = 3,
        enable_reflection: bool = True,
        use_react_executor: bool = True
    ):
        """
        初始化 PER 协调器
        
        Args:
            tool_registry: 工具注册表
            max_rounds: 最大 PER 循环轮次
            enable_reflection: 是否启用反思阶段
            use_react_executor: 是否使用 ReactExecutor（七步循环）
        """
        if max_rounds < 1:
            raise ValueError("max_rounds must be at least 1")
        self.tool_registry = tool_registry
        self.max_rounds = max_rounds
        self.enable_reflection = enable_reflection
        self.use_react_executor = use_react_executor
        
        # 初始化各阶段组件
        self.planner = TaskPlanner(tool_registry=tool_registry)
        if use_react_executor:
            self.executor = ReactExecutor(tool_registry)
        else:
            self.executor = Executor(tool_registry)
        self.reflector = Reflector(max_reflection_rounds=max_rounds)
        
        # 执行历史：保留统计和每轮任务级证据，供最终答案生成器使用
        self.execution_history: List[Dict[str, Any]] = []
        self.round_contexts: List[Dict[str, Any]] = []
        self._seen_plans: set[str] = set()
        self._awaiting: Optional[Plan] = None
        self._restored = False
    
    async def run(
        self,
        session_id: str,
        user_input: str,
        intent: Dict[str, Any],
        mode: str,
        streamer: SSEStreamer,
        initial_plan: Optional[Plan] = None
    ) -> Dict[str, Any]:
        """
        运行完整的 PER 循环
        
        Args:
            session_id: 会话 ID
            user_input: 用户输入
            intent: 意图识别结果
            mode: 执行模式
            streamer: SSE 流式器
            initial_plan: 初始计划（如果已经生成）
            
        Returns:
            执行结果摘要
        """
        await streamer.emit_thought_chunk(
            "🚀 启动 Plan-Execute-Reflect 架构",
            {"max_rounds": self.max_rounds, "enable_reflection": self.enable_reflection}
        )

        if initial_plan and initial_plan.session_id != session_id:
            raise ValueError("计划不属于当前会话")
        if self._restored:
            self._restored = False
        elif initial_plan is not None and initial_plan is self._awaiting:
            if initial_plan.user_action != "approve":
                raise PermissionError("重规划尚未批准")
            self._awaiting = None
        else:
            self.reset()
        current_plan = initial_plan
        round_number = len(self.round_contexts) + 1
        final_result = None
        
        # PER 循环
        while round_number <= self.max_rounds:
            await streamer.emit_thought_chunk(
                f"📍 第 {round_number}/{self.max_rounds} 轮 PER 循环",
                {"round": round_number}
            )
            
            # ==================== Phase 1: Plan 规划阶段 ====================
            if current_plan is None:
                await streamer.emit_thought_chunk(
                    "📋 Phase 1: Plan - 生成执行计划",
                    {"phase": "plan", "round": round_number}
                )
                
                current_plan = await self.planner.create_plan(
                    session_id=session_id,
                    user_input=user_input,
                    intent=intent,
                    mode=mode
                )
                
                await streamer.emit_thought_chunk(
                    f"✓ 计划生成完成：{len(current_plan.tasks)} 个任务",
                    {
                        "plan_id": current_plan.plan_id,
                        "tasks_count": len(current_plan.tasks),
                        "strategy": current_plan.execution_strategy.value,
                        "estimated_duration": current_plan.estimated_duration
                    }
                )
                
                # 如果有风险，提示用户
                if current_plan.risks:
                    await streamer.emit_thought_chunk(
                        f"⚠️ 风险提示：{'; '.join(current_plan.risks)}",
                        {"risks": current_plan.risks}
                    )
            else:
                await streamer.emit_thought_chunk(
                    f"♻️ 使用调整后的计划：{len(current_plan.tasks)} 个任务",
                    {"plan_id": current_plan.plan_id, "tasks_count": len(current_plan.tasks)}
                )
            
            # ==================== Phase 2: Execute 执行阶段 ====================
            ordered_tasks(current_plan)
            signature = plan_signature(current_plan)
            if signature in self._seen_plans:
                await streamer.emit_thought_chunk("重规划重复先前操作，已停止，需补充信息", {
                    "status": "no_progress", "plan_id": current_plan.plan_id,
                })
                round_number -= 1
                final_result = {
                    "status": "partial_success" if has_evidence(self.round_contexts) else "failed",
                    "stop_reason": "no_progress", "total_rounds": round_number,
                    "plan": last_plan, "execution_summary": execution_summary,
                    "reflection": reflection,
                }
                break
            if mode == "plan" and current_plan.user_action != "approve":
                self._awaiting = current_plan
                return {"status": "waiting_approval", "plan": current_plan,
                        "total_rounds": len(self.round_contexts), "rounds": self.round_contexts}
            if hasattr(streamer, "bind_plan"):
                streamer.bind_plan(current_plan)
            self._seen_plans.add(signature)
            last_plan = current_plan
            self._repair_plan_state(current_plan)
            current_plan.status = PlanStatus.EXECUTING
            await streamer.emit_thought_chunk(
                "⚡ Phase 2: Execute - 执行任务",
                {"phase": "execute", "round": round_number, "executor": "ReactExecutor" if self.use_react_executor else "Executor"}
            )
            
            if self.use_react_executor:
                # 使用 ReactExecutor 的七步循环
                execution_summary = await self.executor.execute_with_react_loop(
                    plan=current_plan,
                    streamer=streamer,
                    mode=mode
                )
            else:
                # 使用传统 Executor
                execution_summary = await self.executor.execute_plan(
                    plan=current_plan,
                    streamer=streamer,
                    mode=mode
                )
            
            current_plan.status = (PlanStatus.COMPLETED if current_plan.tasks and
                                   all(t.status == TaskStatus.COMPLETED for t in current_plan.tasks)
                                   else PlanStatus.FAILED)
            current_plan.completed_at = datetime.now(timezone.utc)
            await streamer.emit_thought_chunk(
                f"✓ 执行完成：{execution_summary['tasks_completed']}/{execution_summary['total_tasks']} 成功",
                execution_summary
            )
            
            # 保存任务级证据，避免重规划后最终答案只能看到最后一轮
            round_context = {
                "round": round_number,
                "plan_id": current_plan.plan_id,
                "goal": current_plan.goal,
                "tasks": [
                    {
                        "task_id": task.task_id,
                        "description": task.description,
                        "tool": task.tool,
                        "params": task.params,
                        "required_result_fields": task.required_result_fields,
                        "status": task.status.value,
                        "result": task.result,
                        "error": task.error,
                    }
                    for task in current_plan.tasks
                ],
                "execution_summary": execution_summary,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            round_context = deepcopy(round_context)
            self.round_contexts.append(round_context)
            self.execution_history.append({
                "round": round_number,
                "plan_id": current_plan.plan_id,
                "execution_summary": execution_summary,
                "tasks": round_context["tasks"],
                "timestamp": round_context["timestamp"],
            })
            
            # ==================== Phase 3: Reflect 反思阶段 ====================
            if not self.enable_reflection:
                # 如果禁用反思，直接返回结果
                await streamer.emit_thought_chunk(
                    "⏭️ 反思阶段已禁用，直接结束",
                    {"reflection_enabled": False}
                )
                final_result = {
                    "status": ("completed" if current_plan.status == PlanStatus.COMPLETED
                               else "partial_success" if has_evidence(self.round_contexts) else "failed"),
                    "total_rounds": round_number,
                    "execution_summary": execution_summary,
                    "plan": current_plan,
                    "reflection_enabled": False
                }
                break
            
            await streamer.emit_thought_chunk(
                "🤔 Phase 3: Reflect - 反思和校验",
                {"phase": "reflect", "round": round_number}
            )
            
            reflection = await self.reflector.reflect(
                plan=current_plan,
                user_goal=user_input,
                execution_summary=execution_summary,
                round_number=round_number,
                round_contexts=[bounded(item) for item in self.round_contexts[-10:]]
            )
            if reflection.is_goal_achieved and (
                current_plan.status != PlanStatus.COMPLETED or not has_evidence(self.round_contexts)
            ):
                reflection.is_goal_achieved = False
                reflection.confidence = 0.0
                reflection.final_answer = None
                reflection.issues.append({"issue_type": "incomplete_execution"})
            round_context["reflection"] = {
                "is_goal_achieved": reflection.is_goal_achieved,
                "confidence": reflection.confidence,
                "issues": reflection.issues,
                "suggestions": reflection.suggestions,
                "should_replan": reflection.should_replan,
                "final_summary": reflection.final_answer,
            }

            
            await streamer.emit_thought_chunk(
                f"📊 反思结果：目标{'已达成' if reflection.is_goal_achieved else '未达成'} (置信度: {reflection.confidence:.2%})",
                {
                    "goal_achieved": reflection.is_goal_achieved,
                    "confidence": reflection.confidence,
                    "issues_count": len(reflection.issues),
                    "should_replan": reflection.should_replan
                }
            )
            
            # 报告问题
            if reflection.issues:
                await streamer.emit_thought_chunk(
                    f"⚠️ 发现 {len(reflection.issues)} 个问题",
                    {"issues": reflection.issues}
                )
            
            # 报告建议
            if reflection.suggestions:
                await streamer.emit_thought_chunk(
                    "💡 改进建议：" + "; ".join(reflection.suggestions[:3]),
                    {"suggestions": reflection.suggestions}
                )
            
            # ==================== 决策：继续还是结束 ====================
            
            # 情况 1: 目标已达成，立即结束循环
            if reflection.is_goal_achieved:
                await streamer.emit_thought_chunk(
                    f"🎉 目标已达成！（置信度: {reflection.confidence:.2%}，第{round_number}轮）",
                    {"status": "goal_achieved", "round": round_number}
                )
                final_result = {
                    "status": "success",
                    "total_rounds": round_number,
                    "execution_summary": execution_summary,
                    "plan": current_plan,
                    "reflection": reflection,
                    "confidence": reflection.confidence
                }
                break
            
            # 情况 3: 需要重新规划且未达到最大轮次
            if reflection.should_replan and round_number < self.max_rounds:
                await streamer.emit_thought_chunk(
                    f"🔄 需要重新规划，准备第 {round_number + 1} 轮",
                    {"action": "replan", "new_tasks_count": len(reflection.new_tasks)}
                )
                
                # 生成新计划
                if reflection.new_tasks:
                    # 使用反思建议的新任务
                    new_plan_id = f"plan_{uuid.uuid4().hex[:8]}"
                    new_tasks = []
                    
                    for i, task_data in enumerate(reflection.new_tasks):
                        new_task = Task(
                            task_id=f"task_{i + 1}",
                            session_id=session_id,
                            description=task_data.get("description", ""),
                            tool=task_data.get("tool", ""),
                            params=task_data.get("params", {}),
                            dependencies=task_data.get("dependencies", []),
                            required_result_fields=task_data.get("required_result_fields", []),
                            risk_level=RiskLevel.LOW
                        )
                        new_tasks.append(new_task)
                    
                    current_plan = Plan(
                        plan_id=new_plan_id,
                        session_id=session_id,
                        goal=user_input,
                        tasks=new_tasks,
                        execution_strategy=ExecutionStrategy.SEQUENTIAL,
                        risks=self.planner._analyze_risks(new_tasks)
                    )
                else:
                    # 重新生成计划
                    current_plan = await self.planner.create_plan(
                        session_id=session_id,
                        user_input=user_input,
                        intent=intent,
                        mode=mode
                    )
                
                round_number += 1
                continue
            
            # 情况 3: 达到最大轮次或不需要重规划
            if round_number >= self.max_rounds:
                await streamer.emit_thought_chunk(
                    f"🛑 已达到最大轮次 ({self.max_rounds})，结束循环",
                    {"status": "max_rounds_reached"}
                )
            else:
                await streamer.emit_thought_chunk(
                    "✋ 不需要重规划，结束循环",
                    {"status": "no_replan_needed"}
                )
            
            final_result = {
                "status": "partial_success" if has_evidence(self.round_contexts) else "failed",
                "total_rounds": round_number,
                "execution_summary": execution_summary,
                "plan": current_plan,
                "reflection": reflection,
                "confidence": reflection.confidence
            }
            break
        
        # 将所有轮次的公开上下文交给最终答案阶段，不能只保留最后一个计划
        final_result["rounds"] = self.round_contexts
        final_result["answer_context"] = {
            "architecture": "Plan-Execute-Reflect",
            "total_rounds": round_number,
            "rounds": self.round_contexts,
            "final_reflection": (
                self.round_contexts[-1].get("reflection")
                if self.round_contexts and self.round_contexts[-1].get("reflection")
                else None
            ),
        }

        # 生成最终摘要
        await streamer.emit_thought_chunk(
            f"🏁 PER 循环完成，共 {round_number} 轮",
            {
                "total_rounds": round_number,
                "final_status": final_result["status"]
            }
        )
        
        return final_result
    
    def _repair_plan_state(self, plan: Plan) -> None:
        """Normalize stale task/plan state before a new execute phase."""
        for task in plan.tasks:
            if task.status == TaskStatus.RUNNING:
                task.status = TaskStatus.PENDING
                task.result = None
                task.error = None
                task.started_at = None
                task.completed_at = None
                task.execution_time = None
            elif task.status == TaskStatus.COMPLETED and not isinstance(task.result, dict):
                task.status = TaskStatus.FAILED
                task.error = {"message": "completed task has no structured result"}
            elif task.status == TaskStatus.FAILED and not isinstance(task.error, dict):
                task.error = {"message": str(task.error or "task failed")}
        if plan.status in (PlanStatus.COMPLETED, PlanStatus.FAILED):
            plan.status = PlanStatus.APPROVED

    def get_execution_history(self) -> List[Dict[str, Any]]:
        """获取执行历史"""
        return self.execution_history
    
    def get_reflection_summary(self) -> Dict[str, Any]:
        """获取反思摘要"""
        return self.reflector.get_reflection_summary()
    
    def restore(self, rounds, seen):
        """Restore completed rounds preceding the active checkpoint."""
        self.reset()
        self.round_contexts.extend(rounds)
        self._seen_plans.update(seen)
        for item in rounds:
            self.execution_history.append({k: item[k] for k in (
                "round", "plan_id", "execution_summary", "tasks", "timestamp")})
            data = item.get("reflection")
            if data:
                reflection = ReflectionResult(
                    data["is_goal_achieved"], data["confidence"], data["issues"],
                    data["suggestions"], data["should_replan"], final_answer=data["final_summary"])
                reflection.timestamp = datetime.fromisoformat(item["timestamp"])
                self.reflector.reflection_history.append(reflection)
        self._restored = True

    def reset(self):
        """重置状态"""
        self._restored = False
        self._seen_plans.clear()
        self._awaiting = None
        self.execution_history.clear()
        self.round_contexts.clear()
        self.reflector.reset()

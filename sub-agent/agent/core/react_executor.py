"""
ReactExecutor - 七步执行循环执行器
基于 WorkBuddy 架构实现：分析上下文 → 思考 → 选工具 → 执行 → 观察 → 迭代 → 交付
"""

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..models import Plan, Task, TaskStatus, RiskLevel, ExecutionStrategy
from ..tools import ToolRegistry
from .executor import Executor, ordered_tasks, verify_result
from .sse_streamer import SSEStreamer


class ReactExecutor(Executor):
    """
    七步循环执行器
    
    继承自 Executor，扩展为完整的七步循环：
    1. 分析上下文（Context Analysis）
    2. 思考推理（Think）
    3. 选择工具（Select Tool）
    4. 执行动作（Execute Action）
    5. 接收观察（Receive Observation）
    6. 动态调整（Dynamic Replan）
    7. 迭代判断（Iterate or Deliver）
    """
    
    def __init__(
        self,
        tool_registry: ToolRegistry,
        approved_mcp_calls=None,
        max_iterations: int = 20,
        max_adjustments: int = 10,
        max_task_retries: int = 3
    ):
        super().__init__(tool_registry, approved_mcp_calls)
        self.max_iterations = max_iterations
        self.max_adjustments = max_adjustments
        self.max_task_retries = max_task_retries
        
        # 执行上下文
        self.context: Dict[str, Any] = {}
        self.observations: List[Dict[str, Any]] = []
        self.adjustment_count = 0
        self.iteration_count = 0
    
    async def execute_with_react_loop(
        self,
        plan: Plan,
        streamer: SSEStreamer,
        mode: str
    ) -> Dict[str, Any]:
        """
        使用七步循环执行计划
        
        Args:
            plan: 执行计划
            streamer: SSE流式器
            mode: 执行模式
            
        Returns:
            执行结果摘要
        """
        ordered_tasks(plan)
        self.iteration_count = self.adjustment_count = 0
        self.observations.clear()
        for task in plan.tasks:
            if task.status == TaskStatus.COMPLETED:
                verify_result(task, task.result)
        await streamer.emit_thought_chunk(
            "🔄 启动七步执行循环 (ReactExecutor)",
            {
                "max_iterations": self.max_iterations,
                "max_adjustments": self.max_adjustments
            }
        )
        
        # Step 1: 分析上下文
        self.context = self._build_context(plan)
        await streamer.emit_thought_chunk(
            "📊 Step 1: 分析上下文",
            {
                "goal": plan.goal,
                "tasks_count": len(plan.tasks),
                "strategy": plan.execution_strategy.value
            }
        )
        
        started = datetime.now(timezone.utc)
        
        # 构建任务DAG
        task_dag = self._build_task_dag(plan.tasks)
        
        # 执行循环
        while self.iteration_count < self.max_iterations:
            # 检查是否所有任务完成
            if self._is_goal_achieved(plan, self.context):
                await streamer.emit_thought_chunk(
                    f"✅ 计划任务已执行（迭代 {self.iteration_count}/{self.max_iterations}），等待结果核验",
                    {"status": "tasks_completed"}
                )
                break
            
            # 获取下一批可执行任务（无依赖或依赖已完成）
            executable_tasks = self._get_executable_tasks(plan.tasks, task_dag)
            
            if not executable_tasks:
                # 检查是否有失败导致无法继续
                pending_tasks = [t for t in plan.tasks if t.status == TaskStatus.PENDING]
                if pending_tasks:
                    await streamer.emit_thought_chunk(
                        "⚠️ 存在待执行任务，但依赖未满足",
                        {"pending_count": len(pending_tasks)}
                    )
                break
            
            self.iteration_count += 1
            # 根据策略执行任务
            if plan.execution_strategy == ExecutionStrategy.PARALLEL and len(executable_tasks) > 1:
                # 并行执行
                await self._execute_parallel_batch(executable_tasks, plan, streamer, mode)
            else:
                for task in executable_tasks:
                    await self._execute_single_task_with_react(task, plan, streamer, mode)

        pending = [t for t in plan.tasks if t.status == TaskStatus.PENDING]
        if pending:
            limited = self.iteration_count >= self.max_iterations
            reason = "达到最大迭代次数" if limited else "依赖未完成"
            for task in pending:
                task.status = TaskStatus.SKIPPED
                task.error = {"message": reason}
            await streamer.emit_thought_chunk(reason, {
                "status": "max_iterations_reached" if limited else "blocked",
                "task_ids": [t.task_id for t in pending],
            })

        return {
            "tasks_completed": sum(t.status == TaskStatus.COMPLETED for t in plan.tasks),
            "tasks_failed": sum(t.status != TaskStatus.COMPLETED for t in plan.tasks),
            "total_tasks": len(plan.tasks),
            "total_time": (datetime.now(timezone.utc) - started).total_seconds(),
            "iterations": self.iteration_count,
            "adjustments": self.adjustment_count,
            "context": self.context
        }
    
    async def _execute_single_task_with_react(
        self,
        task: Task,
        plan: Plan,
        streamer: SSEStreamer,
        mode: str
    ) -> Dict[str, Any]:
        """
        使用七步循环执行单个任务
        """
        # Step 2: 思考推理
        reasoning = await self._think(task, self.context, streamer)
        
        # Step 3: 选择工具（已在plan中指定，但可以调整参数）
        tool, adjusted_params = await self._select_tool(task, reasoning, self.context, streamer)
        
        # Step 4: 执行动作
        observation = await self._execute_action(task, tool, adjusted_params, streamer, mode)
        
        # Step 5: 接收观察（注入上下文）
        self.context = self._inject_observation(self.context, task, observation)
        self.observations.append(observation)
        
        if await self._need_replan(task, observation, self.context, streamer):
            await self._dynamic_adjust(plan, task, observation, streamer)
        return observation

    async def _need_replan(self, task, observation, context, streamer) -> bool:
        # Never replay a potentially side-effecting tool after an ambiguous timeout.
        return bool(observation.get("retryable") and
                    task.tool in {"read", "web-fetch", "web-search", "gold-quote", "market-quotes"} and
                    task.retry_count < min(task.max_retries, self.max_task_retries) and
                    self.adjustment_count < self.max_adjustments and
                    self.iteration_count < self.max_iterations)

    async def _dynamic_adjust(self, plan, failed_task, observation, streamer):
        failed_task.retry_count += 1
        self.adjustment_count += 1
        failed_task.status = TaskStatus.PENDING
        await streamer.emit_thought_chunk("只读工具暂时失败，准备重试", {
            "task_id": failed_task.task_id, "retry": failed_task.retry_count,
        })
        await asyncio.sleep(min(0.1 * 2 ** (failed_task.retry_count - 1), 1))

    def _build_context(self, plan: Plan) -> Dict[str, Any]:
        """构建执行上下文"""
        return {
            "goal": plan.goal,
            "plan_id": plan.plan_id,
            "session_id": plan.session_id,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "task_results": {
                t.task_id: {"success": True, "tool": t.tool, "result": t.result}
                for t in plan.tasks if t.status == TaskStatus.COMPLETED
            },
            "errors": [],
            "observations": []
        }
    
    async def _think(
        self,
        task: Task,
        context: Dict[str, Any],
        streamer: SSEStreamer
    ) -> Dict[str, Any]:
        """
        Step 2: 思考推理
        分析任务和当前上下文，确定执行策略
        """
        reasoning = {
            "task_id": task.task_id,
            "description": task.description,
            "tool": task.tool,
            "dependencies_met": all(
                context.get("task_results", {}).get(dep, {}).get("success", False)
                for dep in task.dependencies
            ),
            "previous_errors": [e for e in context.get("errors", []) if e.get("task_id") == task.task_id]
        }
        
        await streamer.emit_thought_chunk(
            f"🤔 Step 2: 思考推理 - {task.description}",
            reasoning
        )
        
        return reasoning
    
    async def _select_tool(
        self,
        task: Task,
        reasoning: Dict[str, Any],
        context: Dict[str, Any],
        streamer: SSEStreamer
    ) -> tuple[Any, Dict[str, Any]]:
        """
        Step 3: 选择工具
        根据推理结果选择合适的工具和参数
        """
        tool = self.tool_registry.get(task.tool)
        adjusted_params = task.params.copy()
        
        # 智能参数填充：如果是web-fetch且URL是占位符，从前置任务中提取
        if task.tool == "web-fetch" and "url" in adjusted_params:
            url_param = adjusted_params["url"]
            if isinstance(url_param, str) and ("搜索结果" in url_param or "URL" in url_param and "选择" in url_param):
                # 从前置任务（通常是web-search）中提取第一个有效URL
                task_results = context.get("task_results", {})
                for dep_task_id in task.dependencies:
                    dep_result = task_results.get(dep_task_id, {})
                    if dep_result.get("success") and dep_result.get("tool") == "web-search":
                        search_result = dep_result.get("result", {})
                        results = search_result.get("results", [])
                        if results:
                            # 选择第一个有效的URL
                            best_url = results[0].get("url")
                            if best_url:
                                adjusted_params["url"] = best_url
                                await streamer.emit_thought_chunk(
                                    f"🔗 从搜索结果中提取URL: {best_url[:50]}...",
                                    {"extracted_from": dep_task_id, "url": best_url}
                                )
                                break
        
        await streamer.emit_thought_chunk(
            f"🛠️ Step 3: 选择工具 - {task.tool}",
            {"tool": task.tool, "params": adjusted_params}
        )
        
        return tool, adjusted_params
    
    async def _execute_action(
        self,
        task: Task,
        tool: Any,
        params: Dict[str, Any],
        streamer: SSEStreamer,
        mode: str
    ) -> Dict[str, Any]:
        """
        Step 4: 执行动作
        实际执行工具调用
        """
        tool_id = f"call_{uuid.uuid4().hex[:8]}"
        began = datetime.now(timezone.utc)
        
        await streamer.emit_thought_chunk(
            f"⚡ Step 4: 执行动作 - {task.description}",
            {"task_id": task.task_id, "tool": task.tool}
        )
        
        task.status = TaskStatus.RUNNING
        task.result = task.error = None
        task.started_at = began
        
        try:
            # 参数验证
            if tool:
                valid, error = tool.validate_params(params)
                if not valid:
                    raise ValueError(error)
            else:
                raise ValueError(f"工具 {task.tool} 不存在")

            # 使用与传统执行器一致的权限和 MCP 逐项审批检查。
            self._check_tool_permission(task.tool, params, mode, tool)
            
            # 特殊处理：web-search 改写查询
            if task.tool == "web-search":
                from ..llm_client import get_llm_client
                original_query = str(params.get("query", ""))
                try:
                    rewrite = await get_llm_client().rewrite_search_query(original_query)
                except Exception as exc:
                    rewrite = {"rewritten_query": original_query, "fallback_reason": str(exc)}
                params = {**params, "query": rewrite["rewritten_query"]}
                await streamer.emit_thought_chunk(
                    "改写搜索查询",
                    {"original": original_query, **rewrite}
                )
            
            # 发出工具调用事件
            await streamer.emit_tool_call(tool_id, task.tool, params, task.task_id)
            
            # 执行工具
            result = await asyncio.wait_for(
                self._invoke(tool, params, task.task_id),
                timeout=min(tool.metadata.timeout, 60)
            )
            
            # 检查结果
            verify_result(task, result)
            task.status = TaskStatus.COMPLETED
            
            # 发出工具结果事件
            await streamer.emit_tool_result(
                tool_id, task.tool, result,
                (datetime.now(timezone.utc) - began).total_seconds(),
                task.task_id
            )
            
            return {
                "success": True,
                "task_id": task.task_id,
                "tool": task.tool,
                "result": result,
                "duration": (datetime.now(timezone.utc) - began).total_seconds()
            }
            
        except Exception as exc:
            task.status = TaskStatus.FAILED
            message = str(exc) or type(exc).__name__
            task.error = {"message": message}
            
            await streamer.emit_tool_error(
                tool_id, task.tool, task.error, task.task_id
            )
            
            return {
                "success": False,
                "task_id": task.task_id,
                "tool": task.tool,
                "error": message,
                "retryable": isinstance(exc, (TimeoutError, ConnectionError)) or
                             (task.result or {}).get("retryable") is True,
                "duration": (datetime.now(timezone.utc) - began).total_seconds()
            }
    
        finally:
            task.completed_at = datetime.now(timezone.utc)
            task.execution_time = (task.completed_at - began).total_seconds()

    def _inject_observation(
        self,
        context: Dict[str, Any],
        task: Task,
        observation: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Step 5: 接收观察
        将工具执行结果（包括错误）注入上下文
        """
        # 保存任务结果
        context["task_results"][task.task_id] = observation
        
        # 如果失败，记录错误
        if not observation.get("success"):
            context["errors"].append({
                "task_id": task.task_id,
                "tool": task.tool,
                "message": observation.get("error"),
                "timestamp": datetime.now(timezone.utc).isoformat()
            })
        
        # 添加观察记录
        context["observations"].append({
            "task_id": task.task_id,
            "description": task.description,
            "success": observation.get("success"),
            "timestamp": datetime.now(timezone.utc).isoformat()
        })
        
        return context
    
    def _is_goal_achieved(self, plan: Plan, context: Dict[str, Any]) -> bool:
        """
        Step 7: 判断目标是否达成
        """
        # 只判断计划步骤是否全部完成，目标是否达成由反思阶段核验。
        return bool(plan.tasks) and all(t.status == TaskStatus.COMPLETED for t in plan.tasks)
    
    def _build_task_dag(self, tasks: List[Task]) -> Dict[str, List[str]]:
        """构建任务依赖图（DAG）"""
        dag = {}
        for task in tasks:
            dag[task.task_id] = task.dependencies
        return dag
    
    def _get_executable_tasks(
        self,
        tasks: List[Task],
        dag: Dict[str, List[str]]
    ) -> List[Task]:
        """获取当前可执行的任务（依赖已满足）"""
        completed = {t.task_id for t in tasks if t.status == TaskStatus.COMPLETED}
        return [task for task in tasks if task.status == TaskStatus.PENDING
                and completed.issuperset(dag[task.task_id])]

    async def _execute_parallel_batch(
        self,
        batch_tasks: List[Task],
        plan: Plan,
        streamer: SSEStreamer,
        mode: str
    ) -> List[Dict[str, Any]]:
        """
        并行执行无依赖的任务批次
        """
        await streamer.emit_thought_chunk(
            f"🚀 并行执行 {len(batch_tasks)} 个任务",
            {"task_ids": [t.task_id for t in batch_tasks]}
        )
        
        results = await asyncio.gather(
            *[
                self._execute_single_task_with_react(task, plan, streamer, mode)
                for task in batch_tasks
            ],
            return_exceptions=True
        )
        
        # 处理异常
        processed_results = []
        for i, result in enumerate(results):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, Exception):
                batch_tasks[i].status = TaskStatus.FAILED
                batch_tasks[i].error = {"message": str(result)}
                processed_results.append({
                    "success": False,
                    "task_id": batch_tasks[i].task_id,
                    "error": str(result)
                })
            else:
                processed_results.append(result)
        
        return processed_results

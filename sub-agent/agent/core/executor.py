import asyncio
import json
import os
from graphlib import TopologicalSorter, CycleError
import uuid
from datetime import datetime, timezone
from typing import Any, Dict

from ..models import Plan, TaskStatus
from ..tools import BashTool, ToolRegistry
from .sse_streamer import SSEStreamer


def ordered_tasks(plan: Plan):
    """Validate the entire dependency graph before invoking any tool."""
    tasks = {t.task_id: t for t in plan.tasks}
    if len(tasks) != len(plan.tasks) or "" in tasks:
        raise ValueError("任务 ID 重复或为空")
    graph = TopologicalSorter()
    for task in plan.tasks:
        if task.session_id != plan.session_id or not set(task.dependencies) <= tasks.keys():
            raise ValueError(f"{task.task_id} 会话不匹配或依赖不存在")
        graph.add(task.task_id, *task.dependencies)
    try:
        return [tasks[key] for key in graph.static_order()]
    except CycleError as exc:
        raise ValueError("任务存在循环依赖") from exc


def verify_result(task, result):
    task.result = result if isinstance(result, dict) else None
    if task.result is None or result.get("success") is not True:
        payload = task.result or {}
        raise ValueError(payload.get("error") or payload.get("errors") or "工具执行失败")
    missing = [name for name in task.required_result_fields
               if result.get(name) in (None, "", [], {})]
    if missing:
        raise ValueError(f"步骤验收未通过，缺少结果字段 {missing}")


class Executor:
    def __init__(self, tool_registry: ToolRegistry, approved_mcp_calls=None):
        self.tool_registry = tool_registry
        self.approved_mcp_calls = approved_mcp_calls or set()

    async def execute_plan(self, plan: Plan, streamer: SSEStreamer, mode: str) -> Dict[str, Any]:
        completed = 0
        failed = 0
        started = datetime.now(timezone.utc)
        for task in ordered_tasks(plan):
            if task.status == TaskStatus.COMPLETED:
                verify_result(task, task.result)
                completed += 1
                continue
            if task.status in (TaskStatus.FAILED, TaskStatus.SKIPPED):
                failed += 1
                continue
            if any(
                next((item.status for item in plan.tasks if item.task_id == dependency), None)
                != TaskStatus.COMPLETED
                for dependency in task.dependencies
            ):
                task.status = TaskStatus.SKIPPED
                failed += 1
                await streamer.emit_thought_chunk(
                    f"跳过 {task.description}：依赖任务未成功完成。",
                    {"task_id": task.task_id},
                )
                continue

            tool_id = f"call_{uuid.uuid4().hex[:8]}"
            await streamer.emit_thought_chunk(
                f"准备执行：{task.description}", {"task_id": task.task_id}
            )
            task.status = TaskStatus.RUNNING
            task.result = task.error = None
            began = task.started_at = datetime.now(timezone.utc)
            try:
                tool = self.tool_registry.get(task.tool)
                if tool is None:
                    raise ValueError(f"工具 {task.tool} 不存在")
                valid, error = tool.validate_params(task.params)
                if not valid:
                    raise ValueError(error)
                self._check_tool_permission(task.tool, task.params, mode, tool)
                if task.tool == "web-search":
                    from ..llm_client import get_llm_client
                    original_query = str(task.params.get("query", ""))
                    try:
                        rewrite = await get_llm_client().rewrite_search_query(original_query)
                    except Exception as exc:
                        rewrite = {"rewritten_query": original_query, "fallback_reason": str(exc)}
                    task.params = {**task.params, "query": rewrite["rewritten_query"]}
                    await streamer.emit_thought_chunk(
                        "已由大模型改写实时搜索词，下面只搜索改写后的查询。",
                        {"original_query": original_query, **rewrite, "task_id": task.task_id},
                    )
                await streamer.emit_tool_call(tool_id, task.tool, task.params, task.task_id)
                result = await asyncio.wait_for(
                    self._invoke(tool, task.params, task.task_id), timeout=min(tool.metadata.timeout, 60)
                )
                verify_result(task, result)
                task.status = TaskStatus.COMPLETED
                completed += 1
                await streamer.emit_tool_result(
                    tool_id, task.tool, result,
                    (datetime.now(timezone.utc) - began).total_seconds(), task.task_id,
                )
            except Exception as exc:
                failed += 1
                task.status = TaskStatus.FAILED
                task.error = {"message": str(exc)}
                await streamer.emit_tool_error(
                    tool_id, task.tool, {"message": str(exc)}, task.task_id
                )
            task.completed_at = datetime.now(timezone.utc)
            task.execution_time = (task.completed_at - began).total_seconds()
        return {
            "tasks_completed": completed,
            "tasks_failed": failed,
            "total_tasks": len(plan.tasks),
            "total_time": (datetime.now(timezone.utc) - started).total_seconds(),
        }

    @staticmethod
    async def _invoke(tool, params, task_id):
        from ..office.tools import OfficeTool
        if isinstance(tool, OfficeTool):
            return await tool.execute(params, task_id=task_id)
        return await tool.execute(params)

    def _check_tool_permission(
        self, name: str, params: Dict[str, Any], mode: str, tool: Any
    ) -> None:
        from ..office.tools import OfficeTool
        if isinstance(tool, OfficeTool):
            if tool.name != name:
                raise PermissionError("工具名称不匹配")
            tool.authorize(params, mode)
            return
        self._check_permission(name, params, mode)
        if not name.startswith("mcp:"):
            return
        if not getattr(tool, "config", None):
            raise PermissionError("未认证的 MCP 工具")
        if tool.config.transport == "builtin" and name != "mcp:weather:get_weather":
            raise PermissionError("未允许的内置 MCP 工具")
        if tool.config.transport != "builtin":
            signature = (name, json.dumps(params, sort_keys=True, ensure_ascii=False))
            if mode != "plan" or signature not in self.approved_mcp_calls:
                raise PermissionError("自定义 MCP 调用需逐项批准，变更参数需重新批准")

    @staticmethod
    def _check_permission(name: str, params: Dict[str, Any], mode: str) -> None:
        if name.startswith("mcp:"):
            return
        if name not in {"read", "web-search", "web-fetch", "tool-search", "bash", "write", "execute", "present-files", "gold-quote", "market-quotes"}:
            raise PermissionError("未知工具默认禁止执行")
        if mode == "ask" and name not in {"read", "web-search", "web-fetch", "tool-search", "bash", "gold-quote", "market-quotes"}:
            raise PermissionError("ask 模式仅允许只读工具")
        if mode == "ask" and name == "bash" and (params.get("command") != "ls -la" or set(params) != {"command"}):
            raise PermissionError("ask 模式仅允许列出当前工作目录")
        if name in {"write", "execute"}:
            raise PermissionError(f"{name} 尚未接入安全审批与隔离，禁止自动执行")
        if name == "read":
            path = os.path.realpath(params.get("file_path", ""))
            workspace = os.path.realpath(os.getcwd())
            if os.path.commonpath((path, workspace)) != workspace or os.path.basename(path).startswith(".env"):
                raise PermissionError("文件不在工作区内或包含敏感配置")
        if name == "bash":
            if set(params) != {"command"} or params["command"] not in BashTool.COMMANDS:
                raise PermissionError("仅允许列出当前目录或读取工作路径")

"""
API 主文件 - 集成 Plan-Execute-Reflect 架构
"""

import asyncio
import uuid
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Header, Query, Depends
from fastapi.responses import StreamingResponse, JSONResponse, Response
from pydantic import BaseModel, Field

load_dotenv()

from ..core import (
    Executor,
    IntentRecognizer,
    ModeSelector,
    SSEStreamer,
    TaskPlanner,
    PEROrchestrator,
)
from ..core.executor import ordered_tasks
from ..llm_client import get_llm_client
from ..mcp_session import approved_calls, public_config, session_tools
from ..models import Plan, PlanStatus, Session, SessionMode, SessionStatus
from ..tools import create_default_tool_registry
from .mcp_admin import router as admin_router
from .market_routes import router as market_router
from .office import router as office_router, check_workspace, protect_session
from .library import router as library_router, identity, selected_files
from ..library.catalog import Invalid
from ..library.skills import Settings, resolve
from ..office.tools import OfficeStep, Workspace, action_plan, scoped_registry, SPEC

from ..runtime.store import BOUNDARY, Store, Conflict, Missing, database_url
from ..runtime.worker import consume
from ..runtime.budget import Limits, limits
from ..runtime import planning, bridge
from ..runtime.team import Team, Coordinator, ROLES, prepare, build_plan


@asynccontextmanager
async def lifespan(app):
    store = Store(database_url())
    count = int(os.getenv("AGENT_WORKERS", "1"))
    if not 0 <= count <= 64 or (not store.pg and count == 0):
        raise ValueError("AGENT_WORKERS 必须为 0–64，SQLite 至少需要一个内置 Worker")
    await store.start()
    app.state.store = store
    tasks = [asyncio.create_task(consume(store, run_session, tool_registry)) for _ in range(count)]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await store.close()


app = FastAPI(
    lifespan=lifespan,
    title="通用 Agent API - PER 架构",
    description="支持 Plan-Execute-Reflect 架构的 AI Agent",
    version="2.0.0",
)
app.include_router(admin_router)
app.include_router(market_router)
app.include_router(office_router)
app.include_router(library_router)
tool_registry = create_default_tool_registry()
intent_recognizer = IntentRecognizer()
mode_selector = ModeSelector()
# Only for legacy in-process Python callers. HTTP jobs use isolated worker state.
sessions: Dict[str, Session] = {}
plans: Dict[str, Plan] = {}

# PER 协调器实例存储
per_orchestrators: Dict[str, PEROrchestrator] = {}


def _task_evidence(tasks) -> list[Dict[str, Any]]:
    """将任务转换成最终答案可消费的公开证据。"""
    return [
        {
            "task_id": task.task_id,
            "description": task.description,
            "tool": task.tool,
            "params": task.params,
            "status": task.status.value,
            "result": task.result,
            "error": task.error,
        }
        for task in tasks
    ]


def _runtime_capabilities() -> Dict[str, str]:
    return {
        "read": "仅限工作区用户已授权的文件",
        "bash": "仅允许只读 ls/pwd，其他命令不会自动执行",
        "write": "仅限已批准的工作区计划",
        "execute": "仅在已批准的工作区计划中运行 WASI Python",
        "web-search": "优先使用海外 DuckDuckGo；失败或无结果时回退至境内 360 搜索",
    }


class CreateSessionRequest(BaseModel):
    team: Team | None = None
    budget: Limits | None = None
    user_input: str = Field(..., min_length=1)
    mode: Optional[SessionMode] = None
    context: Dict[str, Any] = Field(default_factory=dict)
    config: Dict[str, Any] = Field(default_factory=dict)
    workspace_id: str | None = Field(default=None, pattern=r"^ws_[a-f0-9]{32}$")
    input_ids: list[str] = Field(default_factory=list, max_length=8)
    steps: list[OfficeStep] = Field(default_factory=list, max_length=20)
    skill_id: str | None = Field(None, min_length=1, max_length=64)
    skill_params: Settings = Field(default_factory=Settings)
    auto_match: bool = True
    use_memory: bool = True
    use_knowledge: bool = True
    knowledge_ids: list[str] = Field(default_factory=list, max_length=12)
    # PER 配置
    enable_per: bool = Field(default=True, description="是否启用 PER 架构")
    max_per_rounds: int = Field(default=3, ge=1, le=10, description="最大 PER 轮次")
    enable_reflection: bool = Field(default=True, description="是否启用反思阶段")
    use_react_executor: bool = Field(default=True, description="是否使用 ReactExecutor（七步循环）")


class ResumeRequest(BaseModel):
    last_event_id: int = Field(gt=0, strict=True)
    accept_reserved_cost: bool = Field(strict=True)


@app.post("/api/v1/sessions/{session_id}/resume")
async def resume(session_id: str, body: ResumeRequest, job=Depends(protect_session)):
    if not body.accept_reserved_cost:
        raise HTTPException(409, "须确认保留未知用量")
    await app.state.store.resume_model(session_id, body.last_event_id)
    return {"status":"pending"}


class ApprovePlanRequest(BaseModel):
    plan_id: str
    action: str
    modifications: Optional[Dict[str, Any]] = None
    rejection_reason: Optional[str] = None


@app.exception_handler(Invalid)
async def invalid_handler(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=422)


@app.exception_handler(Missing)
async def missing_handler(request, exc):
    return JSONResponse({"detail": "资源不存在或不可用"}, status_code=404)


@app.exception_handler(Conflict)
async def conflict_handler(request, exc):
    return JSONResponse({"detail": str(exc)}, status_code=409)


@app.get("/")
async def root():
    return {
        "name": "通用 Agent API - PER 架构",
        "version": "2.0.0",
        "status": "running",
        "tools": len(tool_registry.list_all()),
        "architecture": "Plan-Execute-Reflect",
        "features": ["team", "skills", "memory", "knowledge", "multi-round-reflection", "automatic-replanning", "react-loop"],
    }


@app.get("/tools")
async def list_tools():
    return {
        "tools": tool_registry.list_all(),
        "workspace_tools": {n: {"description": d, "params": c.model_json_schema()} for n, (c, d) in SPEC.items()},
        "mcp_servers": public_config(),
    }


@app.get("/api/v1/agents")
async def agents():
    return ROLES


@app.post("/api/v1/sessions")
async def create_session(request: CreateSessionRequest, http: Request):
    inputs, reuse, scope = {}, {}, ""
    actions = [step.model_dump(mode="json") for step in request.steps]
    wants_library = request.skill_id or request.skill_params.values() or request.knowledge_ids
    if request.team and (not request.workspace_id or actions or (request.team.nodes and wants_library)):
        raise Invalid("团队任务需要工作区，不能与 steps 混用，自定义节点不接受技能参数")
    if actions and wants_library:
        raise Invalid("显式 steps 不能与技能参数或知识库选择混用")
    if request.workspace_id:
        if request.config.get("enabledMcpServers"):
            raise HTTPException(422, "工作区 MCP 请使用 team.mcp_tools 指定授权工具")
        store = await check_workspace(http, request.workspace_id)
        inputs = await selected_files(store, request.workspace_id, request.input_ids)
        scope = identity(http)
        if not actions and not (request.team and request.team.nodes):
            reuse, actions = await resolve(store, request.workspace_id, scope, request, inputs)
        if request.mode == SessionMode.ASK:
            raise HTTPException(422, "工作区操作需要使用 plan 模式")
    elif request.input_ids or request.steps or wants_library:
        raise HTTPException(422, "文件和办公步骤需要工作区")
    session_id = f"sess_{uuid.uuid4().hex}"
    session = Session(
        session_id=session_id,
        user_input=request.user_input,
        mode=SessionMode.PLAN if request.workspace_id else request.mode,
        workspace=request.workspace_id,
        user_id=scope or None,
        context=request.context,
        config=request.config,
    )
    options = request.model_dump(include={
        "enable_per", "max_per_rounds", "enable_reflection", "use_react_executor"})
    options.update(inputs=inputs, steps=actions, reuse=reuse, limits=limits(request))
    if request.team:
        team = request.team
        if team.closed_loop and not team.autonomous:
            raise Invalid("自主闭环需要开启 autonomous")
        if request.budget:
            if request.budget.max_cost_microusd is None:
                raise Invalid("团队预算需要费用限额")
            team = team.model_copy(update=request.budget.model_dump())
        if team.autonomous:
            if team.nodes or not team.max_tokens or not team.max_cost_microusd or options["limits"]["rate"] <= 0:
                raise Invalid("自主规划需要非零预算及费率，不允许预设节点")
            options["autonomy"] = team.model_dump()
            options["steps"] = []
        else:
            config = prepare(team, actions, inputs, reuse)
            build_plan(session, config, inputs)
            try:
                tools, config["catalog"] = await bridge.discover(team.mcp_tools)
                bridge.validate_calls(config, tools)
            except ValueError as exc:
                raise Invalid("MCP 工具或参数未授权") from exc
            options["team"] = config
        options.update(enable_per=False, enable_reflection=False)
    if actions:
        # Explicit, ordered actions are deterministic and never sent to a model.
        options["enable_reflection"] = False
    await app.state.store.create(session, options)

    return {
        "session_id": session_id,
        "status": session.status,
        "stream_url": f"/api/v1/sessions/{session_id}/stream",
        "created_at": session.created_at.isoformat(),
        "team_enabled": bool(request.team),
        "per_enabled": options["enable_per"],
        "skill": reuse.get("skill"),
        "mode": session.mode, "enable_reflection": options["enable_reflection"],
        "max_per_rounds": request.max_per_rounds,
        "use_react_executor": request.use_react_executor,
    }


@app.get("/api/v1/sessions/{session_id}", dependencies=[Depends(protect_session)])
async def get_session(session_id: str):
    row = await app.state.store.get(session_id)
    return {**row["snapshot"]["session"], "last_event_id": row["seq"],
            "budget": row["snapshot"].get("budget")}


class Clarification(BaseModel):
    question_id: str
    answer: str = Field(min_length=1, max_length=2000)
    input_ids: list[str] = Field(default_factory=list, max_length=8)


@app.post("/api/v1/sessions/{session_id}/clarify")
async def clarify(session_id: str, body: Clarification, job=Depends(protect_session)):
    wid = job["snapshot"]["session"].get("workspace")
    if not wid:
        raise Invalid("仅支持工作区澄清")
    extra = await selected_files(app.state.store, wid, body.input_ids)
    await app.state.store.clarify(session_id, body.question_id, body.answer, extra)
    return {"session_id": session_id, "status": "pending"}


async def run_session(session: Session, streamer: SSEStreamer, *,
                      registry=None, tools_factory=None, client_factory=None,
                      run_plans=None, run_per=None):
    """使用 PER 架构运行会话"""
    local_plans = plans if run_plans is None else run_plans
    coordinators = per_orchestrators if run_per is None else run_per
    tools_factory = tools_factory or session_tools
    client_factory = client_factory or get_llm_client
    try:
        session.status = SessionStatus.RUNNING
        session.started_at = session.started_at or datetime.now(timezone.utc)

        await streamer.emit_thought_chunk("正在准备会话与可用工具")

        # 构建会话工具视图
        try:
            base = registry or tool_registry
            workspace = Workspace(streamer) if hasattr(streamer, "snapshot") else None
            steps = streamer.snapshot["options"].get("steps", []) if workspace else []
            reuse = streamer.snapshot["options"].get("reuse", {}) if workspace else {}
            if workspace:
                base = scoped_registry(base, workspace)
            if session.workspace:
                session_registry, mcp_failures = base, []
            else:
                session_registry, mcp_failures = await tools_factory(base, session.config)
            if mcp_failures:
                await streamer.emit_thought_chunk(
                    f"⚠️ 部分 MCP 服务不可用: {', '.join(f['server'] for f in mcp_failures)}"
                )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

        if session.workspace and streamer.snapshot["options"].get("autonomy"):
            current_plan = local_plans.get(session.plan_id)
            repair = streamer.snapshot.get("repair")
            if not current_plan or repair:
                return await planning.plan_graph(streamer, workspace, current_plan, repair)

        # 意图识别
        await streamer.emit_thought_chunk("🔍 正在分析用户意图...")
        if session.workspace:
            intent = {"intent_type": "task_execution", "entities": {}, "complexity": "high",
                      "workspace_files": sorted(workspace.inputs),
                      "saved_settings": reuse.get("settings", {})}
            if reuse.get("skill") or reuse.get("memories") or reuse.get("sources"):
                await streamer.emit_thought_chunk("已载入本次任务的技能、记忆和资料", {
                    "skill": reuse["skill"], "settings": reuse["settings"],
                    "memory_count": len(reuse["memories"]), "source_count": len(reuse["sources"])})
        else:
            intent = await intent_recognizer.recognize(session.user_input, session.context)

        # 模式选择
        mode, reason = await mode_selector.select_mode(
            intent, session.mode.value if session.mode else None
        )
        session.mode = mode
        await streamer.emit_thought_chunk(reason, {"mode": mode.value})

        # 获取或创建计划
        plan = local_plans.get(session.plan_id) if session.plan_id else None

        # 初始化规划器和执行器（注入会话工具）
        task_planner = TaskPlanner(tool_registry=session_registry)
        executor = Executor(session_registry, approved_mcp_calls=approved_calls(plan))

        # 特殊处理：纯对话场景
        local_request = any(
            term in session.user_input.lower()
            for term in (
                "当前目录",
                "当前项目",
                "本地文件",
                "这个项目",
                "项目结构",
                "文件列表",
                "workspace",
                "repository",
                "this project",
                "local file",
            )
        )
        live_request = any(
            term in session.user_input.lower()
            for term in (
                "今日",
                "实时",
                "最新",
                "当前价格",
                "行情",
                "金价",
                "黄金价格",
                "白银",
                "银价",
                "xau",
                "xag",
                "汇率",
                "usd/cny",
                "today",
                "real-time",
                "latest",
                "current price",
            )
        )

        capability_request = any(
            term in session.user_input.lower()
            for term in (
                "mcp能力",
                "mcp工具",
                "有哪些mcp",
                "哪些工具",
                "你能做什么",
                "你的功能",
                "可用工具",
            )
        )

        if (
            mode == SessionMode.ASK
            and intent.get("intent_type") in {"question", "chat"}
            and not intent.get("entities", {}).get("file_path")
            and not local_request
            and not live_request
            and not capability_request
        ):
            # 纯对话场景，不需要 PER
            plan = Plan(
                plan_id=f"plan_{uuid.uuid4().hex[:8]}",
                session_id=session.session_id,
                goal=session.user_input,
                tasks=[],
            )
            local_plans[plan.plan_id] = plan
            session.plan_id = plan.plan_id

            # 直接使用 LLM 回答
            await streamer.emit_thought_chunk("💬 纯对话场景，直接生成回答")
            try:
                answer = await client_factory().generate_answer(
                    session.user_input,
                    [],
                    answer_context={
                        "mode": mode.value,
                        "intent": intent,
                        "session_context": session.context,
                        "execution_status": "no_tools_required",
                    },
                )
            except RuntimeError as exc:
                raise RuntimeError("模型未能生成回答") from exc

            session.final_answer = answer
            session.status = SessionStatus.COMPLETED
            session.completed_at = datetime.now(timezone.utc)
            await streamer.emit_message_chunk(
                answer,
                {"status": "completed", "user_request": session.user_input},
                is_final=True,
            )
            return

        # Plan 模式需要用户批准
        if mode == SessionMode.PLAN and plan is None:
            if session.workspace and streamer.snapshot["options"].get("team"):
                plan = build_plan(session, streamer.snapshot["options"]["team"], workspace.inputs)
            elif steps:
                plan = action_plan(session, steps)
            else:
                plan = await task_planner.create_plan(
                    session.session_id, session.user_input, intent, mode.value
                )
            local_plans[plan.plan_id] = plan
            session.plan_id = plan.plan_id

        if plan is not None and plan.session_id != session.session_id:
            raise ValueError("计划不属于当前会话")
        if mode == SessionMode.PLAN and plan.user_action != "approve":
            ordered_tasks(plan)
            if session.workspace and not plan.tasks:
                raise ValueError("未生成可执行的工作区计划，请提供明确步骤或配置模型")
            if session.workspace and (streamer.snapshot["options"].get("team") or {}).get("approval")=="automatic":
                from ..runtime.loop import approve
                approve(plan,session)
                streamer.bind_plan(plan)
                return await streamer.emit_message_chunk("只读计划按策略自动批准",
                    dict(event="auto_approved",plan_id=plan.plan_id),is_final=True)
            session.status = SessionStatus.WAITING_APPROVAL
            await streamer.emit_thought_chunk(
                "已生成执行计划，等待批准，不会执行工具。"
            )
            await streamer.emit_message_chunk(
                f"关于你的问题「{session.user_input}」：以下是待确认的计划；尚未执行任何工具。",
                {
                    "plan_id": plan.plan_id,
                    "inputs": workspace.inputs if session.workspace else {},
                    "reuse": reuse,
                    "team": streamer.snapshot["options"].get("team") if session.workspace else None,
                    "tasks": [
                        {
                            "task_id": t.task_id,
                            "description": t.description,
                            "tool": t.tool,
                            "params": t.params,
                            "dependencies": t.dependencies,
                            "required_result_fields": t.required_result_fields,
                        }
                        for t in plan.tasks
                    ],
                    "risks": plan.risks,
                },
                is_final=True,
            )
            return

        if session.workspace and streamer.snapshot["options"].get("team"):
            await Coordinator(streamer, plan, session_registry, workspace).run()
            return

        # 运行 PER 架构
        orchestrator = coordinators.get(session.session_id)
        if orchestrator:
            # PER 复用本次会话的工具视图和逐项 MCP 批准集合。
            orchestrator.tool_registry = session_registry
            # 一些嵌入方提供只实现 run 的轻量协调器；真实 PER 协调器始终含有这两个组件。
            if isinstance(orchestrator, PEROrchestrator):
                orchestrator.planner.tool_registry = session_registry
                orchestrator.executor.tool_registry = session_registry
                orchestrator.executor.approved_mcp_calls = approved_calls(plan)
            # 使用 PER 协调器（保持初始化时的 ReactExecutor）
            result = await orchestrator.run(
                session_id=session.session_id,
                user_input=session.user_input,
                intent=intent,
                mode=mode.value,
                streamer=streamer,
                initial_plan=plan,
            )

            if result["status"] == "waiting_approval":
                pending = result["plan"]
                local_plans[pending.plan_id] = pending
                session.plan_id = pending.plan_id
                session.status = SessionStatus.WAITING_APPROVAL
                await streamer.emit_message_chunk(
                    "重规划产生了新的操作，请确认后继续。",
                    {"plan_id": pending.plan_id, "risks": pending.risks, "reuse": reuse,
                     "tasks": [t.model_dump(mode="json") for t in pending.tasks]},
                    is_final=True,
                )
                return

        else:
            if plan is None:
                plan = await task_planner.create_plan(
                    session.session_id, session.user_input, intent, mode.value
                )
            local_plans[plan.plan_id] = plan
            session.plan_id = plan.plan_id
            summary = await executor.execute_plan(plan, streamer, mode.value)
            plan.status = PlanStatus.COMPLETED if plan.tasks and not summary["tasks_failed"] else PlanStatus.FAILED
            plan.completed_at = datetime.now(timezone.utc)
            result = {
                "plan": plan, "execution_summary": summary, "total_rounds": 0,
                "status": "completed" if plan.tasks and not summary["tasks_failed"] else "failed",
            }

        # 提取结果
        final_plan = result.get("plan")
        local_plans[final_plan.plan_id] = final_plan
        session.plan_id = final_plan.plan_id
        execution_summary = result.get("execution_summary", {})
        reflection = result.get("reflection")

        # 汇总各轮实际工作量，避免重规划覆盖已完成的步骤。
        summaries = [r["execution_summary"] for r in result.get("rounds", [])
                     if "execution_summary" in r] or [execution_summary]
        session.tasks_completed = sum(r.get("tasks_completed", 0) for r in summaries)
        session.total_time = sum(r.get("total_time", 0) for r in summaries)

        # 生成完整的公开证据：包含所有 PER 轮次，而不只是最终计划
        evidence = []
        for round_context in result.get("rounds", []):
            evidence.extend(round_context.get("tasks", []))
        if not evidence:
            evidence = _task_evidence(final_plan.tasks)

        session.tools_called = [item["tool"] for item in evidence if item.get("result") is not None and item.get("tool")]
        if any(item.get("tool") == "tool-search" for item in evidence):
            evidence.append({
                "description": "当前运行时能力边界",
                "tool": "runtime",
                "result": _runtime_capabilities(),
            })

        answer_context = {
            "workspace_references": reuse,
            "architecture": "Plan-Execute-Reflect" if orchestrator else "Execute",
            "mode": mode.value,
            "intent": intent,
            "session_context": session.context,
            "plan": {
                "plan_id": final_plan.plan_id,
                "goal": final_plan.goal,
                "risks": final_plan.risks,
            },
            "rounds": result.get("rounds", []),
            "execution_summary": execution_summary,
            "reflection": (
                result.get("answer_context", {}).get("final_reflection")
                or getattr(reflection, "__dict__", None)
            ),
            "reflection_summary": (
                reflection.final_answer
                if reflection and getattr(reflection, "final_answer", None)
                else None
            ),
            "final_status": result.get("status"),
        }

        # 生成最终答案
        await streamer.emit_thought_chunk("📝 正在生成最终答案...")

        from ..office.files import delivery
        artifacts = (delivery(final_plan.tasks, await workspace.outputs())
                     if session.workspace and result["status"] in {"success", "completed"} else [])
        if session.workspace:
            session.result = {"artifacts": artifacts, "skill": reuse.get("skill"),
                              "sources": reuse.get("sources", [])}
        if steps:
            lines = ["已校验生成的文件" if artifacts else "工作区任务执行结果"]
            lines.extend(item["name"] for item in artifacts)
            for task in final_plan.tasks:
                if task.error:
                    lines.append(f"{task.task_id} 失败：{task.error.get('message', '')}")
                elif task.result:
                    for key in ("stdout", "summary", "content"):
                        if key in task.result:
                            lines.append(str(task.result[key])[:4096])
            answer = "\n".join(lines)
        else:
            try:
                # 反思摘要只作为证据，最终正文统一由答案生成器生成
                answer = await client_factory().generate_answer(
                    session.user_input,
                    evidence,
                    answer_context=answer_context,
                )
            except (RuntimeError, ValueError):
                # LLM 失败降级
                local_listing = next(
                    (
                        task.result.get("stdout", "")
                        for task in final_plan.tasks
                        if task.tool == "bash"
                        and task.params.get("command") == "ls -la"
                        and task.result
                        and task.result.get("success")
                    ),
                    "",
                )
                if not local_listing or execution_summary.get("tasks_failed", 0) > 0:
                    raise
                answer = (
                    "## 当前工作目录\n\n"
                    "模型未能生成分析，以下是工具实际返回的目录列表：\n\n"
                    "```text\n"
                    + local_listing.rstrip()
                    + "\n```"
                )

        session.final_answer = answer
        session.status = (
            SessionStatus.COMPLETED
            if result["status"] in ["success", "completed"]
            else SessionStatus.PARTIAL if result["status"] == "partial_success"
            else SessionStatus.FAILED
        )
        session.completed_at = datetime.now(timezone.utc)

        # 发送最终消息
        await streamer.emit_message_chunk(
            answer,
            {
                "status": session.status.value,
                "result_status": result["status"],
                "artifacts": artifacts,
                "skill": reuse.get("skill"), "sources": reuse.get("sources", []),
                "stop_reason": result.get("stop_reason"),
                "summary": execution_summary,
                "per_rounds": result.get("total_rounds", 1),
                "confidence": result.get("confidence", 0.0),
                "user_request": session.user_input,
            },
            is_final=True,
        )

    except asyncio.CancelledError:
        if run_plans is not None:
            # Shutdown leaves the lease recoverable. API cancellation is committed separately.
            raise
        session.status = SessionStatus.CANCELLED
        session.completed_at = datetime.now(timezone.utc)
        await streamer.emit_message_chunk("任务已取消", {"status": "cancelled"}, is_final=True)
        raise
    except Exception as exc:
        session.status = SessionStatus.FAILED
        session.completed_at = datetime.now(timezone.utc)
        session.final_answer = f"关于你的问题「{session.user_input}」：无法可靠回答（{exc}）。"
        await streamer.emit_message_chunk(
            session.final_answer,
            {"status": "failed", "user_request": session.user_input},
            is_final=True,
        )


@app.get("/api/v1/sessions/{session_id}/events", dependencies=[Depends(protect_session)])
async def replay_events(session_id: str, after: int = Query(0, ge=0),
                        limit: int = Query(100, ge=1, le=500)):
    return await app.state.store.page(session_id, after, limit)


@app.get("/api/v1/sessions/{session_id}/stream", dependencies=[Depends(protect_session)])
async def stream_session(session_id: str, request: Request, after: int = Query(0, ge=0),
                         last_event_id: str | None = Header(None, alias="Last-Event-ID")):
    store = request.app.state.store
    if last_event_id is not None:
        if not last_event_id.isascii() or not last_event_id.isdecimal() or len(last_event_id) > 19:
            raise HTTPException(400, "Last-Event-ID 应为非负整数")
        after = int(last_event_id)
    page = await store.page(session_id, after, 100)
    if not page["events"] and page["status"] in BOUNDARY:
        return Response(status_code=204)

    async def event_generator(batch):
        idle = 0
        while True:
            for event in batch["events"]:
                seq = event.pop("id")
                yield SSEStreamer.frame(seq, event)
            cursor = batch["next_cursor"]
            if cursor == batch["last_id"]:
                if batch["status"] in BOUNDARY:
                    return
                idle = 0 if batch["events"] else idle + 1
                if idle >= 60:
                    yield ": heartbeat\n\n"
                    idle = 0
                await asyncio.sleep(0.2)
            batch = await store.page(session_id, cursor, 100)

    return StreamingResponse(event_generator(page), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/v1/sessions/{session_id}/approve", dependencies=[Depends(protect_session)])
async def approve_plan(session_id: str, request: ApprovePlanRequest):
    if request.modifications:
        raise HTTPException(422, "当前版本不支持修改计划")
    if request.action not in {"approve", "reject"}:
        raise HTTPException(422, "action 只能是 approve 或 reject")
    status = await app.state.store.control(session_id, request.action, request.plan_id)
    return {"session_id": session_id, "status": status,
            "stream_url": f"/api/v1/sessions/{session_id}/stream"}


@app.post("/api/v1/sessions/{session_id}/cancel", dependencies=[Depends(protect_session)])
async def cancel_session(session_id: str):
    status = await app.state.store.control(session_id, "cancel")
    return {"session_id": session_id, "status": status}


@app.get("/api/v1/sessions/{session_id}/per-stats", dependencies=[Depends(protect_session)])
async def get_per_stats(session_id: str):
    row = await app.state.store.get(session_id)
    snap = row["snapshot"]
    return {"session_id": session_id, "per_enabled": snap["options"]["enable_per"],
            "execution_history": [], "reflection_summary": {"total_rounds": 0, "reflections": []},
            **snap["stats"]}

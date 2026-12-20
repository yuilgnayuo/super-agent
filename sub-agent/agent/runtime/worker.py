"""Run the same worker inside FastAPI or as a standalone PostgreSQL consumer."""
import asyncio
import json
import time
from .budget import run_metered
import logging
from datetime import datetime, timezone

from ..core import PEROrchestrator, SSEStreamer
from ..models import Plan, Session, SessionStatus, TaskStatus
from .store import LeaseLost, Store, database_url, state_event

log = logging.getLogger(__name__)
SAFE_REPLAY = {"knowledge", "read", "bash", "tool-search", "web-search", "web-fetch",
               "market-quotes", "gold-quote", "present-files"}


class Journal(SSEStreamer):
    def __init__(self, store, owner, snapshot, session, per, plans):
        super().__init__(session.session_id)
        self.store = store
        self.owner = owner
        self.snapshot = snapshot
        self.session = session
        self.per = per
        self.plans = plans
        self.lock = asyncio.Lock()

    def bind_plan(self, plan):
        self.plans[plan.plan_id] = plan
        self.session.plan_id = plan.plan_id
        # The active round can be re-entered with completed steps intact.
        if self.per:
            self.snapshot["rounds"] = list(self.per.round_contexts)
            self.snapshot["seen"] = list(self.per._seen_plans)

    async def publish(self, payload):
        async with self.lock:
            final = payload["is_final"]
            session = self.session
            plan = self.plans.get(session.plan_id)
            if plan:
                if final and session.status == SessionStatus.WAITING_APPROVAL:
                    self.bind_plan(plan)
                session.tasks_completed = sum(t.status == TaskStatus.COMPLETED for t in plan.tasks) + sum(
                    r["execution_summary"].get("tasks_completed", 0) for r in self.snapshot["rounds"])
                self.snapshot["plan"] = plan.model_dump(mode="json")
            if self.per and (final or payload["data"].get("phase") == "reflect"):
                self.snapshot["stats"] = {
                    "execution_history": self.per.get_execution_history(),
                    "reflection_summary": self.per.get_reflection_summary(),
                }
            self.snapshot["session"] = session.model_dump(mode="json")
            status = session.status.value if final else "running"
            if final and "budget" in self.snapshot:
                usage = self.snapshot["budget"]
                if status in {"waiting_approval", "waiting_clarification"} and "deadline" in usage:
                    usage["remaining"] = max(0, usage.pop("deadline") - time.time())
                payload["data"]["budget"] = usage
            if final:
                payload["data"]["status"] = status
            # Freeze nested results before other parallel steps mutate them.
            snapshot, payload = json.loads(json.dumps([self.snapshot, payload], default=str))
            try:
                seq = await self.store.save(self.session_id, self.owner, snapshot, status, payload)
            except Exception as exc:
                # Never turn an uncertain database commit into a tool failure or retry.
                log.exception("Checkpoint write failed for %s", self.session_id)
                raise LeaseLost() from exc
            return self.frame(seq, payload)


async def execute(store, claim, runner, registry):
    sid, owner, snap = claim
    session = Session.model_validate(snap["session"])
    plans = {}
    if any(call["status"] == "reserved" for call in snap.get("budget", {}).get("calls", [])):
        usage = snap["budget"]
        if "deadline" in usage:
            usage["remaining"] = max(0, usage.pop("deadline") - time.time())
        reason = "模型请求中断，用量待核对，已保留预算"
        await store.save(sid, owner, snap, "needs_review", state_event(sid, "needs_review", reason))
        return
    if snap["plan"]:
        plan = Plan.model_validate(snap["plan"])
        if plan.session_id != sid or plan.plan_id != session.plan_id:
            raise ValueError("Invalid checkpoint ownership")
        plans[plan.plan_id] = plan
        for task in plan.tasks:
            if task.status != TaskStatus.RUNNING:
                continue
            if session.workspace and task.tool in {"write", "execute", "excel", "compare", "report"}:
                # Only a fenced database insert can publish an office output.
                # A crash between publication and the result event is recoverable.
                from ..office.files import receipt
                item = await receipt(store, session.workspace, sid, plan.plan_id, task.task_id)
                if item:
                    task.result = {"success": True, "artifact": item}
                    task.status = TaskStatus.COMPLETED
                    task.error = None
                    if snap["options"].get("team"):
                        from ..core.executor import verify_result
                        try:
                            verify_result(task, task.result)
                        except ValueError as exc:
                            task.status = TaskStatus.FAILED
                            task.error = {"message": str(exc)}
                    continue
            elif task.tool == "mcp" and snap["options"].get("team"):
                from .guard import lookup
                record = await lookup(store,sid,task.params,snap["options"]["team"])
                if record and record["state"] != "done":
                    await store.save(sid,owner,snap,"needs_review",
                        state_event(sid,"needs_review","MCP 执行状态不明，禁止重复调用"))
                    return
                # Coordinator verifies the receipt against the approved call and required fields.
            elif task.tool in {"review", "analyze"} and snap["options"].get("team"):
                pass
            elif task.tool not in SAFE_REPLAY:
                reason = f"步骤 {task.task_id} 的外部操作结果未知，请核对后决定是否重新发起任务"
                await store.save(sid, owner, snap, "needs_review", state_event(sid, "needs_review", reason))
                return
            task.status = TaskStatus.PENDING
            task.error = task.result = None
    options = snap["options"]
    per = None
    if options["enable_per"]:
        per = PEROrchestrator(registry, max_rounds=options["max_per_rounds"],
                              enable_reflection=options["enable_reflection"],
                              use_react_executor=options["use_react_executor"])
        if snap["rounds"]:
            per.restore(snap["rounds"], snap["seen"])
    journal = Journal(store, owner, snap, session, per, plans)
    await run_metered(journal, lambda: runner(session, journal, run_plans=plans, run_per={sid: per}))


async def supervise(store, claim, runner, registry):
    sid, owner, snap = claim
    task = asyncio.create_task(execute(store, claim, runner, registry))
    try:
        while not task.done():
            done, _ = await asyncio.wait({task}, timeout=min(1, store.lease / 3))
            if not done and not await store.renew(sid, owner):
                return
        await task
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise
        # A fenced child (including an asyncio.gather child) must not end the consumer.
        return
    except Exception:
        log.exception("Worker failed for %s", sid)
        snap["session"]["completed_at"] = datetime.now(timezone.utc).isoformat()
        await store.save(sid, owner, snap, "failed", state_event(sid, "failed", "执行检查点异常"))
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def consume(store, runner, registry):
    while True:
        try:
            claim = await store.claim()
            if claim:
                await supervise(store, claim, runner, registry)
            else:
                await asyncio.sleep(0.2)
        except LeaseLost:
            continue
        except Exception:
            log.exception("Worker loop interrupted")
            await asyncio.sleep(1)


async def standalone():
    from ..api.main import run_session, tool_registry
    store = Store(database_url())
    if not store.pg:
        raise RuntimeError("独立 Worker 需要配置 PostgreSQL AGENT_DATABASE_URL")
    await store.start()
    try:
        await consume(store, run_session, tool_registry)
    finally:
        await store.close()


if __name__ == "__main__":
    asyncio.run(standalone())

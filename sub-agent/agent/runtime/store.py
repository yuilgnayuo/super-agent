"""Transactional job snapshots and ordered events. No external broker required."""
import asyncio
import os
import re
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import create_async_engine

from ..models import Plan, PlanStatus, Session, SessionStatus

metadata = sa.MetaData()
jobs = sa.Table(
    "agent_jobs", metadata,
    sa.Column("id", sa.String(64), primary_key=True),
    sa.Column("status", sa.String(32), nullable=False),
    sa.Column("snapshot", sa.JSON, nullable=False),
    sa.Column("seq", sa.BigInteger, nullable=False),
    sa.Column("owner", sa.String(32)),
    sa.Column("expires", sa.Float),
    sa.Column("created", sa.Float, nullable=False),
)
sa.Index("agent_claim_idx", jobs.c.status, jobs.c.expires, jobs.c.created)
events = sa.Table(
    "agent_events", metadata,
    sa.Column("job_id", sa.String(64), primary_key=True),
    sa.Column("seq", sa.BigInteger, primary_key=True),
    sa.Column("payload", sa.JSON, nullable=False),
)

TERMINAL = {"failed", "completed", "cancelled", "partial_success", "timeout"}
BOUNDARY = TERMINAL | {"waiting_clarification", "waiting_approval", "needs_review"}
TRANSITIONS = {
    "pending": {"running", "cancelled"},
    "running": BOUNDARY | {"pending", "running"},
    "waiting_clarification": {"pending", "cancelled"},
    "waiting_approval": {"pending", "cancelled"},
    "needs_review": {"cancelled", "pending"},
}


class Conflict(Exception):
    pass


class Missing(Exception):
    pass


class LeaseLost(asyncio.CancelledError):
    """Abort the entire attempt, including parallel steps, after a lost lease."""


def database_url():
    url = os.getenv("AGENT_DATABASE_URL")
    if not url and os.getenv("AGENT_DB_HOST"):
        return sa.URL.create("postgresql+asyncpg", username="agent",
                             password=os.environ["AGENT_DB_PASSWORD"],
                             host=os.environ["AGENT_DB_HOST"], database="agent")
    if not url:
        root = Path.home() / ".super-agent"
        root.mkdir(mode=0o700, exist_ok=True)
        return "sqlite+aiosqlite:///" + (root / "runtime.db").as_posix()
    return url.replace("postgresql://", "postgresql+asyncpg://", 1)


def state_event(sid, status, reason):
    return dict(method="message_chunk" if status in BOUNDARY else "thought_chunk",
                session_id=sid, timestamp=datetime.now(timezone.utc).isoformat(),
                content=reason, data={"status": status}, tool_id=None, is_final=status in BOUNDARY)


class Store:
    def __init__(self, url, lease=30):
        schema = os.getenv("AGENT_DB_SCHEMA")
        args = {}
        if schema and sa.engine.make_url(url).get_backend_name() == "postgresql":
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,62}", schema):
                raise ValueError("Invalid AGENT_DB_SCHEMA")
            args["server_settings"] = {"search_path": f'"{schema}"'}
        self.engine = create_async_engine(url, pool_pre_ping=True, hide_parameters=True, connect_args=args)
        self.pg = self.engine.dialect.name == "postgresql"
        self.lease = lease
        self._local = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self):
        # SQLite is the single-process development backend.
        if not self.pg:
            await self._local.acquire()
        try:
            async with self.engine.begin() as conn:
                yield conn
        finally:
            if not self.pg:
                self._local.release()

    async def start(self):
        from . import guard  # Register durable tool receipts and MCP counters.
        from ..library import catalog  # Register library records and knowledge chunks.
        from ..office import files  # Register workspace tables before schema bootstrap.
        async with self.transaction() as conn:
            if self.pg:
                await conn.execute(sa.text("SELECT pg_advisory_xact_lock(75248361)"))
            first = not await conn.run_sync(lambda sync: sa.inspect(sync).has_table("agent_releases"))
            await conn.run_sync(metadata.create_all)
            if first:
                for sid, snap in await conn.execute(sa.select(jobs.c.id, jobs.c.snapshot).where(
                        jobs.c.status == "completed", jobs.c.id.in_(sa.select(files.files.c.session_id)))):
                    if snap["session"].get("workspace"):
                        await files.release(conn, sid, snap)

    async def close(self):
        await self.engine.dispose()

    @property
    def now(self):
        if self.pg:
            return sa.extract("epoch", sa.func.clock_timestamp()).cast(sa.Float)
        return (sa.func.julianday("now") - 2440587.5) * 86400

    async def create(self, session, options):
        sid = session.session_id
        snapshot = {"session": session.model_dump(mode="json"), "options": options,
                    "plan": None, "rounds": [], "seen": [], "stats": {}}
        async with self.transaction() as conn:
            await conn.execute(jobs.insert().values(id=sid, status="pending", snapshot=snapshot,
                                                    seq=1, created=self.now))
            await conn.execute(events.insert().values(job_id=sid, seq=1,
                payload=state_event(sid, "pending", "任务已入队")))

    async def _row(self, conn, sid, lock=False):
        query = sa.select(jobs).where(jobs.c.id == sid)
        row = (await conn.execute(query.with_for_update() if lock else query)).mappings().first()
        if not row:
            raise Missing(sid)
        return row

    async def get(self, sid):
        async with self.transaction() as conn:
            return await self._row(conn, sid)

    async def page(self, sid, after, limit):
        async with self.transaction() as conn:
            row = (await conn.execute(sa.select(jobs.c.status, jobs.c.seq)
                                      .where(jobs.c.id == sid))).first()
            if not row:
                raise Missing(sid)
            if after > row.seq:
                raise Conflict("事件游标超出当前范围")
            query = sa.select(events.c.seq, events.c.payload).where(
                events.c.job_id == sid, events.c.seq > after, events.c.seq <= row.seq
            ).order_by(events.c.seq).limit(limit)
            items = [{"id": seq, **payload} for seq, payload in await conn.execute(query)]
            return {"events": items, "last_id": row.seq, "status": row.status,
                    "next_cursor": items[-1]["id"] if items else after}

    async def _commit(self, conn, row, snapshot, status, payload, owner=None):
        if status not in TRANSITIONS.get(row["status"], set()):
            raise Conflict("当前状态不允许该操作")
        if status == "completed" and snapshot["session"].get("workspace"):
            from ..office.files import release
            await release(conn, row["id"], snapshot)
        seq = row["seq"] + 1
        sid = row["id"]
        snapshot["session"]["status"] = status
        await conn.execute(jobs.update().where(jobs.c.id == sid).values(
            snapshot=snapshot, status=status, seq=seq, owner=owner,
            expires=self.now + self.lease if owner else None))
        await conn.execute(events.insert().values(job_id=sid, seq=seq, payload=payload))
        return seq

    async def claim(self):
        eligible = sa.or_(jobs.c.status == "pending",
                          sa.and_(jobs.c.status == "running", jobs.c.expires <= self.now))
        async with self.transaction() as conn:
            query = (sa.select(jobs).where(eligible).order_by(jobs.c.created)
                     .limit(1).with_for_update(skip_locked=True))
            row = (await conn.execute(query)).mappings().first()
            if not row:
                return None
            owner = uuid.uuid4().hex
            snap = row["snapshot"]
            sid = row["id"]
            reason = "从检查点恢复" if row["status"] == "running" or snap["plan"] else "开始执行"
            await self._commit(conn, row, snap, "running", state_event(sid, "running", reason), owner)
            return sid, owner, snap

    def owned(self, sid, owner):
        return sa.and_(jobs.c.id == sid, jobs.c.owner == owner, jobs.c.status == "running",
                       jobs.c.expires > self.now)

    async def renew(self, sid, owner):
        async with self.transaction() as conn:
            result = await conn.execute(jobs.update().where(self.owned(sid, owner))
                                        .values(expires=self.now + self.lease))
            return result.rowcount == 1

    async def save(self, sid, owner, snapshot, status, payload):
        async with self.transaction() as conn:
            query = sa.select(jobs.c.id, jobs.c.status, jobs.c.seq).where(
                self.owned(sid, owner)).with_for_update()
            row = (await conn.execute(query)).mappings().first()
            if row is None:
                raise LeaseLost()
            return await self._commit(conn, row, snapshot, status, payload,
                                      owner if status == "running" else None)

    async def resume_model(self, sid, seq):
        async with self.transaction() as conn:
            row = await self._row(conn, sid, lock=True)
            snap = row["snapshot"]
            reserved = [c for c in snap.get("budget", {}).get("calls", []) if c["status"] == "reserved"]
            running = [t["tool"] for t in (snap.get("plan") or {}).get("tasks", []) if t["status"] == "running"]
            if (row["status"] != "needs_review" or row["seq"] != seq or not reserved
                    or not snap["session"].get("workspace")
                    or not (snap["options"].get("team") or snap["options"].get("autonomy"))
                    or "mcp" in running):
                raise Conflict("版本失效或存在无法安全重放的外部操作")
            for call in reserved:
                call["status"] = "unknown"
            await self._commit(conn, row, snap, "pending", state_event(sid, "pending", "保留中断调用预扣，从检查点恢复"))

    async def clarify(self, sid, question_id, answer, inputs):
        async with self.transaction() as conn:
            row = await self._row(conn, sid, lock=True)
            snap = row["snapshot"]
            if row["status"] != "waiting_clarification" or snap["question"]["id"] != question_id:
                raise Conflict("澄清已处理或版本失效")
            previous = snap["options"]["inputs"]
            if previous.keys() & inputs.keys() or len(previous) + len(inputs) > 8:
                raise Conflict("补充文件重名或数量超限")
            previous.update(inputs)
            snap.setdefault("answers", []).append(dict(question=snap.pop("question"), answer=answer))
            snap["session"]["result"] = None
            await self._commit(conn, row, snap, "pending", state_event(sid, "pending", "已补充材料"))

    async def control(self, sid, action, plan_id=None):
        async with self.transaction() as conn:
            row = await self._row(conn, sid, lock=True)
            snap = row["snapshot"]
            session = Session.model_validate(snap["session"])
            now = datetime.now(timezone.utc)
            if action in ("approve", "reject"):
                if row["status"] != "waiting_approval" or not snap["plan"]:
                    raise Conflict("计划不处于待批准状态")
                plan = Plan.model_validate(snap["plan"])
                if plan.session_id != sid or plan.plan_id != plan_id or session.plan_id != plan_id:
                    raise Missing(plan_id)
                plan.user_action = action
                if action == "approve":
                    plan.approved_at = now
                    plan.status = PlanStatus.APPROVED
                else:
                    plan.status = PlanStatus.REJECTED
                snap["plan"] = plan.model_dump(mode="json")
            elif action == "cancel" and row["status"] == "cancelled":
                return "cancelled"
            elif action != "cancel":
                raise Conflict("未知操作")
            status = "pending" if action == "approve" else "cancelled"
            if status == "cancelled":
                session.completed_at = now
                session.status = SessionStatus.CANCELLED
                snap["session"] = session.model_dump(mode="json")
            message = {"approve": "计划已批准，任务重新入队", "reject": "计划已拒绝",
                       "cancel": "任务已取消"}[action]
            event = state_event(sid, status, message)
            event["data"].update(action=action, plan_id=plan_id)
            await self._commit(conn, row, snap, status, event)
            return status

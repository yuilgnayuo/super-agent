"""Database-backed MCP admission and job-local durable call receipts."""

import hashlib
import json
import os

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .store import LeaseLost, jobs, metadata

receipts = sa.Table(
    "agent_tool_receipts",
    metadata,
    sa.Column("key", sa.String(64), primary_key=True),
    sa.Column("job_id", sa.String(64), nullable=False, index=True),
    sa.Column("state", sa.String(16), nullable=False),
    sa.Column("response", sa.JSON),
)
services = sa.Table(
    "agent_mcp_limits",
    metadata,
    sa.Column("name", sa.String(64), primary_key=True),
    sa.Column("window", sa.Float, nullable=False),
    sa.Column("calls", sa.Integer, nullable=False),
    sa.Column("failures", sa.Integer, nullable=False),
    sa.Column("until", sa.Float, nullable=False),
    sa.Column("generation", sa.Integer, nullable=False),
)


def key(sid, params, cfg):
    fingerprint = cfg["catalog"][params["name"]]["fingerprint"]
    return hashlib.sha256(
        json.dumps(
            [sid, params["name"], params.get("arguments", {}), fingerprint],
            sort_keys=True,
            allow_nan=False,
        ).encode()
    ).hexdigest()


async def lookup(store, sid, params, cfg):
    async with store.transaction() as conn:
        return (
            (await conn.execute(sa.select(receipts).where(receipts.c.key == key(sid, params, cfg))))
            .mappings()
            .first()
        )


async def admit(store, sid, owner, server, identity):
    limit = max(1, int(os.getenv("MCP_CALLS_PER_MINUTE", "60")))
    cooldown = max(1, int(os.getenv("MCP_COOLDOWN_SECONDS", "30")))
    async with store.transaction() as conn:
        if not await conn.scalar(sa.select(jobs.c.id).where(store.owned(sid, owner)).with_for_update()):
            raise LeaseLost()
        insert = pg_insert if store.pg else sqlite_insert
        now = await conn.scalar(sa.select(store.now))
        await conn.execute(
            insert(services)
            .values(name=server, window=now, calls=0, failures=0, until=0, generation=0)
            .on_conflict_do_nothing()
        )
        row = (
            (await conn.execute(sa.select(services).where(services.c.name == server).with_for_update()))
            .mappings()
            .one()
        )
        if row["until"] > now:
            raise ValueError("MCP 熔断中，稍后再试")
        calls, window = (0, now) if now - row["window"] >= 60 else (row["calls"], row["window"])
        if calls >= limit:
            raise ValueError("MCP 服务限流")
        probing = bool(row["until"])
        generation = row["generation"] + int(probing)
        await conn.execute(
            services.update()
            .where(services.c.name == server)
            .values(
                window=window,
                calls=calls + 1,
                until=now + cooldown if probing else 0,
                generation=generation,
            )
        )
        await conn.execute(receipts.insert().values(key=identity, job_id=sid, state="started"))
        return generation


async def settle(store, identity, server, generation, response):
    async with store.transaction() as conn:
        await conn.execute(
            receipts.update()
            .where(receipts.c.key == identity, receipts.c.state == "started")
            .values(state="done" if response else "unknown", response=response)
        )
        row = (
            (await conn.execute(sa.select(services).where(services.c.name == server).with_for_update()))
            .mappings()
            .one()
        )
        if row["generation"] != generation:
            return
        failures = 0 if response else row["failures"] + 1
        opens = failures >= max(1, int(os.getenv("MCP_FAILURE_THRESHOLD", "3")))
        until = store.now + max(1, int(os.getenv("MCP_COOLDOWN_SECONDS", "30"))) if opens else 0
        await conn.execute(
            services.update()
            .where(services.c.name == server)
            .values(failures=failures, until=until, generation=generation + int(opens))
        )


async def invoke(coordinator, task):
    import asyncio

    from . import bridge

    space, cfg = coordinator.space, coordinator.cfg
    server = task.params["name"].split(":")[1]
    identity = key(space.sid, task.params, cfg)
    async with coordinator.call_locks.setdefault(identity, asyncio.Lock()):
        previous = await lookup(space.store, space.sid, task.params, cfg)
        if previous:
            if previous["state"] != "done":
                raise ValueError("外部操作结果未知，禁止自动重放")
            await coordinator.emit(task, "receipt_reused")
            return previous["response"]
        generation = await admit(space.store, space.sid, space.owner, server, identity)
        try:
            result = await bridge.invoke(task, cfg)
        except Exception:
            await settle(space.store, identity, server, generation, None)
            raise
        await settle(space.store, identity, server, generation, result)
        return result

"""Immutable, versioned workspace files. File names never become OS paths."""
import asyncio
import hashlib
import secrets
import uuid
from datetime import datetime, timezone

import sqlalchemy as sa

from ..runtime.store import Conflict, Missing, LeaseLost, jobs, metadata
from .formats import decode, extension, MIME

spaces = sa.Table("agent_workspaces", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("token_hash", sa.String(64), nullable=False))
files = sa.Table("agent_artifacts", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("workspace", sa.String(40), nullable=False, index=True),
    sa.Column("session_id", sa.String(64), index=True),
    sa.Column("plan_id", sa.String(64)),
    sa.Column("task_id", sa.String(128)),
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("digest", sa.String(64), nullable=False),
    sa.Column("size", sa.Integer, nullable=False),
    sa.Column("created", sa.String(40), nullable=False),
    sa.Column("body", sa.LargeBinary, nullable=False),
    sa.UniqueConstraint("workspace", "name", "version"),
    sa.UniqueConstraint("session_id", "plan_id", "task_id"),
    sa.UniqueConstraint("session_id", "name"))
INFO = [c for c in files.c if c.name != "body"]


def describe(row):
    base = f"/api/v1/workspaces/{row['workspace']}/artifacts/{row['id']}"
    return {**{c.name: row[c.name] for c in INFO}, "media_type": MIME[extension(row["name"])],
            "download_url": base + "/download", "preview_url": base + "/preview"}


def digest(body):
    return hashlib.sha256(body).hexdigest()


async def create_space(store):
    wid, token = "ws_" + uuid.uuid4().hex, secrets.token_urlsafe(32)
    async with store.transaction() as conn:
        await conn.execute(spaces.insert().values(id=wid, token_hash=digest(token.encode())))
    return {"workspace_id": wid, "token": token}


async def authorized(store, wid, auth):
    if not auth or not auth.startswith("Bearer "):
        return False
    async with store.transaction() as conn:
        expected = await conn.scalar(sa.select(spaces.c.token_hash).where(spaces.c.id == wid))
    return bool(expected and secrets.compare_digest(expected, digest(auth[7:].encode())))


releases = sa.Table("agent_releases", metadata,
    sa.Column("artifact_id", sa.String(40), primary_key=True),
    sa.Column("job_id", sa.String(64), nullable=False, index=True))


def visible(internal_sid):
    return sa.or_(files.c.session_id.is_(None), files.c.session_id == internal_sid,
                  files.c.id.in_(sa.select(releases.c.artifact_id)))


def delivery(tasks, outputs):
    selected = [t for t in tasks if t.tool == "present-files"]
    if not selected:
        return outputs
    ids = {a["id"] for t in selected for a in (t.result or {}).get("artifacts", [])}
    return [a for a in outputs if a["id"] in ids]


async def release(conn, sid, snapshot):
    result = snapshot["session"].get("result") or {}
    ids = {a["id"] for a in result.get("artifacts", [])}
    if ids:
        rows = await conn.scalars(sa.select(files.c.id).where(files.c.session_id == sid,
            files.c.workspace == snapshot["session"]["workspace"], files.c.id.in_(ids)))
        if set(rows) != ids:
            raise Conflict("交付文件不属于该会话")
        await conn.execute(releases.insert(), [{"artifact_id": fid, "job_id": sid} for fid in ids])


async def listing(store, wid, sid=None, ids=None, offset=0, limit=100, *, internal_sid=None):
    query = sa.select(*INFO).where(files.c.workspace == wid, visible(internal_sid), ~files.c.name.startswith("."))
    if sid:
        query = query.where(files.c.session_id == sid)
    if ids is not None:
        query = query.where(files.c.id.in_(ids))
    async with store.transaction() as conn:
        rows = (await conn.execute(query.order_by(files.c.created.desc(), files.c.id)
                                   .offset(offset).limit(limit))).mappings()
        return [describe(item) for item in rows]


async def fetch(store, wid, fid, *, internal_sid=None):
    async with store.transaction() as conn:
        row = (await conn.execute(sa.select(files).where(
            files.c.workspace == wid, files.c.id == fid, visible(internal_sid)))).mappings().first()
    if not row:
        raise Missing(fid)
    if digest(row["body"]) != row["digest"] or len(row["body"]) != row["size"]:
        raise Conflict("文件内容校验失败")
    return describe(row), row["body"]


async def receipt(store, wid, sid, plan_id, task_id):
    async with store.transaction() as conn:
        fid = await conn.scalar(sa.select(files.c.id).where(
            files.c.workspace == wid, files.c.session_id == sid,
            files.c.plan_id == plan_id, files.c.task_id == task_id))
    if fid:
        meta, _ = await fetch(store, wid, fid, internal_sid=sid)
        return meta


async def publish(store, wid, name, body, *, sid=None, owner=None, task_id=None):
    plan_id = None
    if extension(name) in {".docx", ".pptx"} and not sid:
        raise ValueError("仅允许平台生成的简报")
    await asyncio.to_thread(decode, name, body)
    async with store.transaction() as conn:
        if not await conn.scalar(sa.select(spaces.c.id).where(spaces.c.id == wid).with_for_update()):
            raise Missing(wid)
        if sid:
            snapshot = await conn.scalar(sa.select(jobs.c.snapshot).where(
                store.owned(sid, owner)).with_for_update())
            if not snapshot or snapshot["session"]["workspace"] != wid:
                raise LeaseLost()
            if (snapshot.get("plan") or {}).get("user_action") != "approve":
                raise PermissionError("计划尚未批准")
            plan = snapshot["plan"]
            plan_id = plan["plan_id"]
            if not any(t["task_id"] == task_id and t["status"] == "running" for t in plan["tasks"]):
                raise PermissionError("产物必须关联当前执行步骤")
            old = await conn.scalar(sa.select(files.c.id).where(
                    files.c.session_id == sid, files.c.name == name))
            if old:
                if (snapshot.get("replace_drafts",{}).get(name)!=old or
                    await conn.scalar(sa.select(releases.c.artifact_id).where(releases.c.artifact_id==old))):
                    raise Conflict("同一任务内不可重复生成同名文件")
        previous = await conn.scalar(sa.select(sa.func.max(files.c.version)).where(
            files.c.workspace == wid, files.c.name == name))
        if sid and old:
            await conn.execute(files.update().where(files.c.id==old).values(name=".retired_"+old))
        row = dict(plan_id=plan_id, task_id=task_id, id="art_" + uuid.uuid4().hex, workspace=wid, name=name, session_id=sid,
                   version=(previous or 0) + 1, digest=digest(body), size=len(body),
                   created=datetime.now(timezone.utc).isoformat())
        await conn.execute(files.insert().values(**row, body=body))
    return describe(row)

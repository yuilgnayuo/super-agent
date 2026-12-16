"""Versioned library records. Updates serialize on the owning workspace."""
from datetime import datetime, timezone
from hashlib import sha256
from uuid import uuid4

import sqlalchemy as sa

from ..office.files import spaces
from ..runtime.store import Conflict, Missing, metadata

entries = sa.Table("agent_library", metadata,
    sa.Column("id", sa.String(40), primary_key=True),
    sa.Column("workspace", sa.String(40), nullable=False),
    sa.Column("scope", sa.String(80), nullable=False),
    sa.Column("kind", sa.String(16), nullable=False),
    sa.Column("name", sa.String(128), nullable=False),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("updated", sa.String(40), nullable=False),
    sa.Column("body", sa.JSON, nullable=False),
    sa.UniqueConstraint("workspace", "scope", "kind", "name"))
chunks = sa.Table("agent_knowledge_chunks", metadata,
    sa.Column("workspace", sa.String(40), nullable=False, index=True),
    sa.Column("document", sa.String(40), primary_key=True),
    sa.Column("ordinal", sa.Integer, primary_key=True),
    sa.Column("content", sa.Text, nullable=False))


class Invalid(ValueError):
    """An invalid library request, safe to display to the caller."""


def profile(key):
    if key is None:
        return ""
    if not 32 <= len(key) <= 256 or not key.strip():
        raise Invalid("个人记忆密钥需要 32 至 256 个字符")
    return "profile:" + sha256(key.encode()).hexdigest()


def where(wid, kind, scope=""):
    return sa.and_(entries.c.workspace == wid, entries.c.kind == kind, entries.c.scope == scope)


def public(row):
    return {**row["body"], **{k: row[k] for k in ("id", "kind", "name", "version", "updated")}}


async def items(conn, wid, kind, scope=""):
    query = sa.select(entries).where(where(wid, kind, scope)).order_by(entries.c.name)
    return [public(row) for row in (await conn.execute(query)).mappings()]


async def list_items(store, wid, kind, scope=""):
    async with store.transaction() as conn:
        return await items(conn, wid, kind, scope)


async def lock_workspace(conn, wid):
    if not await conn.scalar(sa.select(spaces.c.id).where(spaces.c.id == wid).with_for_update()):
        raise Missing(wid)


async def save(store, wid, kind, body, *, scope="", eid=None, version=None, parts=None):
    name = body["name"].strip()
    if not name or "\0" in name:
        raise Invalid("名称不能为空")
    body = {k: v for k, v in body.items() if k != "name"}
    async with store.transaction() as conn:
        await lock_workspace(conn, wid)
        group = where(wid, kind, scope)
        current = None
        if eid:
            current = (await conn.execute(sa.select(entries).where(group, entries.c.id == eid))).mappings().first()
            if not current:
                raise Missing(eid)
            if version != current["version"]:
                raise Conflict("版本已变化，请刷新后重试")
        elif await conn.scalar(sa.select(sa.func.count()).select_from(entries).where(group)) >= 100:
            raise Conflict("该类别已达到 100 条上限")
        prefix = "pref" if kind == "preference" else kind
        eid = eid or prefix + "_" + uuid4().hex
        if await conn.scalar(sa.select(entries.c.id).where(group, entries.c.name == name, entries.c.id != eid)):
            raise Conflict("名称已存在，请更新原记录")
        row = dict(id=eid, workspace=wid, kind=kind, scope=scope, name=name, body=body,
                   version=current["version"] + 1 if current else 1,
                   updated=datetime.now(timezone.utc).isoformat())
        if current:
            await conn.execute(entries.update().where(group, entries.c.id == eid).values(**row))
        else:
            await conn.execute(entries.insert().values(**row))
        if parts is not None:
            await conn.execute(chunks.delete().where(chunks.c.workspace == wid, chunks.c.document == eid))
            await conn.execute(chunks.insert(), [
                dict(workspace=wid, document=eid, ordinal=n, content=part)
                for n, part in enumerate(parts, 1)])
    return public(row)


async def remove(store, wid, kind, eid, version, scope=""):
    async with store.transaction() as conn:
        await lock_workspace(conn, wid)
        target = sa.and_(where(wid, kind, scope), entries.c.id == eid)
        previous = await conn.scalar(sa.select(entries.c.version).where(target))
        if previous is None:
            raise Missing(eid)
        if previous != version:
            raise Conflict("版本已变化，请刷新后重试")
        if kind == "doc":
            await conn.execute(chunks.delete().where(chunks.c.workspace == wid, chunks.c.document == eid))
        await conn.execute(entries.delete().where(target))
    return {"deleted": eid}

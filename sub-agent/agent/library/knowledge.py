"""Local lexical search over explicitly indexed, bounded document excerpts."""
import asyncio
from collections import Counter
import math
import re
import unicodedata

import sqlalchemy as sa
from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..office.files import digest, fetch
from ..office.formats import decode
from ..runtime.store import Missing
from .catalog import Invalid, chunks, entries, save, where


CHUNK_SIZE = 640
OVERLAP = 80


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    text: str | None = Field(default=None, min_length=1, max_length=64000)
    artifact_id: str | None = Field(default=None, pattern=r"^art_[0-9a-f]{32}$")
    sheet: str | None = Field(default=None, max_length=31)

    @model_validator(mode="after")
    def source(self):
        if bool(self.text) == bool(self.artifact_id) or (self.sheet and not self.artifact_id):
            raise ValueError("必须选择正文或一个工作区文件作为来源")
        return self


def parse_file(name, raw, sheet):
    if sheet and not name.lower().endswith(".xlsx"):
        raise Invalid("仅 Excel 支持指定工作表")
    try:
        parsed = decode(name, raw, sheet)
    except ValueError as exc:
        raise Invalid("知识文件或工作表无法读取") from exc
    if "text" in parsed:
        return parsed["text"], None
    rows = parsed["rows"]
    header = rows[0]
    lines = [" | ".join(str(v) for v in header)]
    for n, row in enumerate(rows[1:], 2):
        lines.append(f"行 {n} " + " | ".join(
            f"{header[i] if i < len(header) else i+1}={v}" for i, v in enumerate(row)))
    return "\n".join(lines), parsed.get("sheet")


async def index(store, wid, doc, eid=None, version=None):
    text = doc.text
    source = {}
    if doc.artifact_id:
        meta, raw = await fetch(store, wid, doc.artifact_id)
        text, sheet = await asyncio.to_thread(parse_file, meta["name"], raw, doc.sheet)
        source = {"artifact_id": meta["id"], "file": meta["name"], "file_version": meta["version"],
                  "file_digest": meta["digest"], "sheet": sheet}
    if not text.strip() or "\0" in text or len(text) > 64000:
        raise Invalid("知识正文需为 1 至 64000 个非空文本字符")
    parts = []
    for start in range(0, len(text), CHUNK_SIZE - OVERLAP):
        parts.append(text[start:start + CHUNK_SIZE])
        if start + CHUNK_SIZE >= len(text):
            break
    body = {"name": doc.name, "source": source, "digest": digest(text.encode()),
            "characters": len(text), "chunks": len(parts)}
    return await save(store, wid, "doc", body, parts=parts, eid=eid, version=version)


def normalize(text):
    return unicodedata.normalize("NFKC", text).casefold()


def terms(text):
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9_]+", normalize(text)):
        if "\u3400" <= word[0] <= "\u9fff" and len(word) > 1:
            for i in range(len(word) - 1):
                yield word[i:i+2]
        else:
            yield word


def rank(query, rows, limit):
    query_terms = set(terms(query[:512]))
    if not query_terms:
        return []
    frequency, hits = Counter(), []
    for row in rows:
        counts = Counter(word for word in terms(row["content"]) if word in query_terms)
        if row["ordinal"] == 1:
            counts.update({word: 2 for word in set(terms(row["name"])) & query_terms})
        if counts:
            frequency.update(counts.keys())
            hits.append((row, counts))
    results = []
    for row, counts in hits:
        score = sum(math.log(1 + (len(rows)+1)/(frequency[t]+1)) * n/(n+1.2)
                    for t, n in counts.items())
        if normalize(query.strip()[:512]) in normalize(row["content"]):
            score += 3
        results.append({"document_id": row["document"], "name": row["name"],
                        "version": row["version"], "chunk": row["ordinal"],
                        "source": row["body"]["source"], "digest": row["body"]["digest"],
                        "text": row["content"], "score": round(score, 5)})
    return sorted(results, key=lambda h: (-h["score"], h["document_id"], h["chunk"]))[:limit]


async def document(store, wid, eid):
    query = (sa.select(entries.c.name, entries.c.version, entries.c.body, chunks.c.content)
             .join(chunks, entries.c.id == chunks.c.document)
             .where(where(wid, "doc"), entries.c.id == eid, chunks.c.workspace == wid)
             .order_by(chunks.c.ordinal))
    async with store.transaction() as conn:
        rows = (await conn.execute(query)).mappings().all()
    if not rows:
        raise Missing(eid)
    first = rows[0]
    text = first["content"] + "".join(r["content"][OVERLAP:] for r in rows[1:])
    if digest(text.encode()) != first["body"]["digest"]:
        raise Invalid("知识文档摘要校验失败")
    return {**first["body"], "id": eid, "name": first["name"],
            "version": first["version"], "text": text}


async def search(store, wid, query, limit=3, ids=None):
    target = where(wid, "doc")
    async with store.transaction() as conn:
        if ids:
            target = sa.and_(target, entries.c.id.in_(ids))
            if await conn.scalar(sa.select(sa.func.count()).select_from(entries).where(target)) != len(set(ids)):
                raise Missing("knowledge")
        stmt = (sa.select(chunks, entries.c.name, entries.c.version, entries.c.body)
                .join(entries, entries.c.id == chunks.c.document)
                .where(target, chunks.c.workspace == wid))
        rows = (await conn.execute(stmt)).mappings().all()
    return await asyncio.to_thread(rank, query, rows, limit)

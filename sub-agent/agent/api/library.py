"""Workspace library management and frozen execution context."""
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field

from .office import check_workspace, protect_session
from ..library.catalog import Conflict, Invalid, list_items, profile, remove, save
from ..library.knowledge import Document, document, index, search
from ..library.skills import (Label, Memory, Model, Preset, Selection, Settings,
                              catalog, memories, resolve)
from ..office.files import listing

router = APIRouter(prefix="/api/v1")
root = "/workspaces/{workspace_id}"


def identity(request: Request):
    return profile(request.headers.get("X-Memory-Key"))


async def selected_files(store, wid, ids):
    selected = await listing(store, wid, ids=ids)
    names = {item["id"]: item["name"] for item in selected}
    if len(set(names.values())) != len(ids):
        raise Invalid("输入文件不可用、重复或存在同名的多个版本")
    return {names[fid]: fid for fid in ids}


@router.get(root + "/skills")
async def skills(workspace_id: str, store=Depends(check_workspace)):
    return await catalog(store, workspace_id)


@router.post(root + "/skills/match")
async def match(workspace_id: str, body: Selection, request: Request, store=Depends(check_workspace)):
    inputs = await selected_files(store, workspace_id, body.input_ids)
    reuse, actions = await resolve(store, workspace_id, identity(request), body, inputs)
    return {**reuse, "steps": actions}


@router.post(root + "/skills", status_code=201)
async def create_skill(workspace_id: str, body: Preset, store=Depends(check_workspace)):
    return await save(store, workspace_id, "skill", body.model_dump(exclude_none=True))


@router.put(root + "/skills/{eid}")
async def update_skill(workspace_id: str, eid: str, body: Preset, version: int = Query(ge=1),
                       store=Depends(check_workspace)):
    return await save(store, workspace_id, "skill", body.model_dump(exclude_none=True),
                      eid=eid, version=version)


@router.delete(root + "/skills/{eid}")
async def delete_skill(workspace_id: str, eid: str, version: int = Query(ge=1),
                       store=Depends(check_workspace)):
    return await remove(store, workspace_id, "skill", eid, version)


@router.get(root + "/memories")
async def get_memories(workspace_id: str, request: Request, store=Depends(check_workspace)):
    async with store.transaction() as conn:
        return await memories(conn, workspace_id, identity(request))


def memory_scope(request, category):
    return identity(request) if category == "preference" else ""


@router.post(root + "/memories", status_code=201)
async def create_memory(workspace_id: str, request: Request, body: Memory, store=Depends(check_workspace)):
    return await save(store, workspace_id, body.category, body.model_dump(exclude_none=True),
                      scope=memory_scope(request, body.category))


@router.put(root + "/memories/{eid}")
async def update_memory(workspace_id: str, eid: str, request: Request, body: Memory,
                        version: int = Query(ge=1), store=Depends(check_workspace)):
    return await save(store, workspace_id, body.category, body.model_dump(exclude_none=True),
                      scope=memory_scope(request, body.category), eid=eid, version=version)


@router.delete(root + "/memories/{eid}")
async def delete_memory(workspace_id: str, eid: str, request: Request, version: int = Query(ge=1),
                        store=Depends(check_workspace)):
    category = "rule" if eid.startswith("rule_") else "preference"
    return await remove(store, workspace_id, category, eid, version, memory_scope(request, category))


@router.get(root + "/knowledge")
async def documents(workspace_id: str, store=Depends(check_workspace)):
    return await list_items(store, workspace_id, "doc")


@router.post(root + "/knowledge", status_code=201)
async def add_document(workspace_id: str, body: Document, store=Depends(check_workspace)):
    return await index(store, workspace_id, body)


@router.put(root + "/knowledge/{eid}")
async def replace_document(workspace_id: str, eid: str, body: Document,
                           version: int = Query(ge=1), store=Depends(check_workspace)):
    return await index(store, workspace_id, body, eid, version)


@router.delete(root + "/knowledge/{eid}")
async def delete_document(workspace_id: str, eid: str, version: int = Query(ge=1),
                          store=Depends(check_workspace)):
    return await remove(store, workspace_id, "doc", eid, version)


@router.get(root + "/knowledge/search")
async def lookup(workspace_id: str, q: str = Query(min_length=1, max_length=512),
                 limit: int = Query(3, ge=1, le=10), store=Depends(check_workspace)):
    return await search(store, workspace_id, q, limit)


@router.get(root + "/knowledge/{eid}")
async def get_document(workspace_id: str, eid: str, store=Depends(check_workspace)):
    return await document(store, workspace_id, eid)


@router.get("/sessions/{session_id}/context")
async def context(job=Depends(protect_session)):
    return job["snapshot"]["options"].get("reuse", {})


class Remember(Model):
    name: Label
    category: Literal["preference", "rule"]
    fields: list[str] = Field(min_length=1, max_length=12)


@router.post("/sessions/{session_id}/remember", status_code=201)
async def remember(request: Request, body: Remember, job=Depends(protect_session)):
    snap = job["snapshot"]
    wid = snap["session"]["workspace"]
    reuse = snap["options"].get("reuse", {})
    if not wid or job["status"] != "completed" or not reuse.get("skill"):
        raise Conflict("仅可保存已成功执行的工作区技能参数")
    if not set(body.fields) <= reuse["settings"].keys():
        raise Invalid("只能选择本轮实际使用的参数")
    settings = Settings.model_validate({k: reuse["settings"][k] for k in body.fields})
    entry = Memory(name=body.name, category=body.category, settings=settings,
                   applies_to=reuse["skill"]["base"])
    record = entry.model_dump(exclude_none=True)
    record["source_session_id"] = job["id"]
    return await save(request.app.state.store, wid, body.category, record,
                      scope=memory_scope(request, body.category))

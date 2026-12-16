"""Workspace capability authentication and artifact endpoints."""
import asyncio
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, UploadFile

from ..library.catalog import profile
from ..office.files import authorized, create_space, fetch, listing, publish
from ..office.formats import MAX_BYTES, preview

router = APIRouter(prefix="/api/v1")


async def check_workspace(request: Request, workspace_id: str):
    if not await authorized(request.app.state.store, workspace_id, request.headers.get("authorization")):
        raise HTTPException(403, "工作区凭证无效")
    return request.app.state.store


async def protect_session(request: Request, session_id: str):
    row = await request.app.state.store.get(session_id)
    wid = row["snapshot"]["session"].get("workspace")
    if wid:
        await check_workspace(request, wid)
        owner = row["snapshot"]["session"].get("user_id") or ""
        if owner.startswith("profile:") and owner != profile(request.headers.get("X-Memory-Key")):
            raise HTTPException(403, "个人记忆凭证无效")
    return row


@router.post("/workspaces", status_code=201)
async def create(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    return await create_space(request.app.state.store)


@router.post("/workspaces/{workspace_id}/files", status_code=201)
async def upload(workspace_id: str, file: UploadFile, store=Depends(check_workspace)):
    data = await file.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "文件超过 4 MiB")
    try:
        return await publish(store, workspace_id, file.filename, data)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(422, "文件名、格式或内容校验失败") from exc


@router.get("/workspaces/{workspace_id}/artifacts")
async def index(workspace_id: str, offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=200),
                store=Depends(check_workspace)):
    return await listing(store, workspace_id, offset=offset, limit=limit)


@router.get("/sessions/{session_id}/artifacts")
async def outputs(request: Request, session_id: str, job=Depends(protect_session)):
    wid = job["snapshot"]["session"].get("workspace")
    return await listing(request.app.state.store, wid, sid=session_id) if wid else []


@router.get("/workspaces/{workspace_id}/artifacts/{fid}/preview")
async def show(workspace_id: str, fid: str, response: Response, sheet: str | None = None,
               start: int = Query(0, ge=0), limit: int = Query(20, ge=1, le=100),
               store=Depends(check_workspace)):
    meta, data = await fetch(store, workspace_id, fid)
    response.headers["Cache-Control"] = "no-store"
    try:
        return await asyncio.to_thread(preview, meta["name"], data, sheet, start, limit)
    except ValueError as exc:
        raise HTTPException(422, "预览失败，请检查工作表名称") from exc


@router.get("/workspaces/{workspace_id}/artifacts/{fid}/download")
async def download(workspace_id: str, fid: str, store=Depends(check_workspace)):
    meta, data = await fetch(store, workspace_id, fid)
    return Response(data, media_type=meta["media_type"], headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(meta["name"], safe=""),
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
        "ETag": '"' + meta["digest"] + '"'})

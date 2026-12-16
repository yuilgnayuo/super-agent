"""Use a disposable SQLite file or a dedicated PostgreSQL test database."""
import os
import uuid

import asyncpg
import pytest_asyncio

from agent.api import main


@pytest_asyncio.fixture
async def runtime_url(tmp_path, monkeypatch):
    url = os.getenv("AGENT_TEST_DATABASE_URL")
    monkeypatch.setenv("AGENT_WORKERS", "1")
    if not url:
        url = "sqlite+aiosqlite:///" + (tmp_path / "jobs.db").as_posix()
        monkeypatch.setenv("AGENT_DATABASE_URL", url)
        yield url
        return
    from sqlalchemy.engine import make_url
    name = "agent_test_" + uuid.uuid4().hex
    admin = await asyncpg.connect(url)
    try:
        await admin.execute(f"CREATE DATABASE {name}")
        try:
            db = make_url(url).set(database=name).render_as_string(hide_password=False)
            monkeypatch.setenv("AGENT_DATABASE_URL", db)
            yield db
        finally:
            await admin.execute(f"DROP DATABASE {name} WITH (FORCE)")
    finally:
        await admin.close()


@pytest_asyncio.fixture
async def runtime(runtime_url):
    async with main.lifespan(main.app):
        yield main.app.state.store

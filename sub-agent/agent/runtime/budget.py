"""Per-job model accounting shared by ordinary, PER and graph execution."""
import asyncio
import json
import os
import time
from contextvars import ContextVar

from pydantic import Field
from ..office.tools import Params

current = ContextVar("job_account", default=None)


class Limits(Params):
    max_tokens: int = Field(100000, ge=0, le=1000000)
    max_cost_microusd: int | None = Field(None, ge=0, le=100000000)
    timeout_seconds: float = Field(300, gt=0, le=3600)


class BudgetError(ValueError):
    pass


def limits(request):
    team = request.team
    cfg = request.budget or (Limits(max_tokens=team.max_tokens,
        max_cost_microusd=team.max_cost_microusd, timeout_seconds=team.timeout_seconds) if team else Limits())
    from ..library.catalog import Invalid
    try:
        rate = int(os.getenv("TEAM_MICROUSD_PER_TOKEN", "0"))
        if rate < 0:
            raise ValueError()
    except ValueError as exc:
        raise Invalid("模型费率配置错误") from exc
    return dict(**cfg.model_dump(), rate=rate, model=os.getenv("LLM_MODEL", "grok-4.7"))


class Account:
    def __init__(self, journal):
        self.journal = journal
        snap = journal.snapshot
        self.cfg = snap["options"].get("limits") or snap["options"].get("team") or Limits().model_dump()
        self.usage = snap.setdefault("budget", dict(tokens=0, cost_microusd=0))
        self.usage.setdefault("calls", [])
        self.usage.setdefault("deadline", time.time() + self.usage.pop("remaining", self.cfg["timeout_seconds"]))

    async def charge(self, phase, messages, limit, call):
        cfg, usage = self.cfg, self.usage
        rate = cfg.get("rate", 0)
        reserve = len(json.dumps(messages, ensure_ascii=False, default=str).encode()) + 256 + limit
        cost = cfg.get("max_cost_microusd")
        if usage["tokens"] + reserve > cfg["max_tokens"]:
            raise BudgetError("Token 预算不足")
        if cost is not None and (rate <= 0 or usage["cost_microusd"] + reserve * rate > cost):
            raise BudgetError("费用预算不足或费率未配置")
        entry = dict(phase=phase, reserved=reserve, tokens=reserve, status="reserved",
                     model=cfg.get("model"), rate=rate)
        usage["calls"].append(entry)
        usage["tokens"] += reserve
        usage["cost_microusd"] += reserve * rate
        await self.journal.emit_thought_chunk("预留模型额度", dict(phase="budget", event="reserved",
            purpose=phase, tokens=reserve))
        try:
            value, used = await call()
        except Exception:
            entry["status"] = "unknown"
            raise
        if isinstance(used, int) and used > 0:
            usage["tokens"] += used - reserve
            usage["cost_microusd"] += (used - reserve) * rate
            entry.update(tokens=used, status="settled")
            if used > reserve:
                entry["over_reservation"] = used - reserve
            if usage["tokens"] > cfg["max_tokens"] or (
                    cost is not None and usage["cost_microusd"] > cost):
                raise BudgetError("实际用量超过任务预算，已停止后续调用")
        else:
            entry["status"] = "estimated"
        return value, entry["tokens"]


async def run_metered(journal, runner):
    account = Account(journal)
    token = current.set(account)
    try:
        await asyncio.wait_for(runner(), max(0, account.usage["deadline"] - time.time()))
    except asyncio.TimeoutError:
        from ..models import SessionStatus
        from datetime import datetime, timezone
        journal.session.status = SessionStatus.TIMEOUT
        journal.session.completed_at = datetime.now(timezone.utc)
        journal.session.final_answer = "任务执行超时"
        await journal.emit_message_chunk("任务执行超时", {"budget": account.usage}, is_final=True)
    finally:
        current.reset(token)

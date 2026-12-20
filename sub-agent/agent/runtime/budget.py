"""Per-job model accounting shared by ordinary, PER and graph execution."""
import asyncio
import hashlib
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


class Route(Params):
    model: str = Field(pattern=r"^[a-zA-Z0-9._:/-]{1,100}$")
    rate: int = Field(gt=0, le=1000000)


def routes(team, default):
    from ..library.catalog import Invalid
    try:
        config = json.loads(os.getenv("TEAM_MODELS") or "{}")
        if not isinstance(config, dict) or set(config) - {"plan", "analysis", "review", "cross"}:
            raise ValueError()
        mapping = {k: Route.model_validate(v).model_dump() for k,v in config.items()}
    except ValueError as exc:
        raise Invalid("TEAM_MODELS 配置无效") from exc
    if team.cross_review:
        if not team.autonomous or mapping.get("cross", {}).get("model", default) == mapping.get("review", {}).get("model", default):
            raise Invalid("交叉审查需要自主模式和两个不同的审查模型")
    return mapping


def fallbacks(team, primary, default):
    from ..library.catalog import Invalid
    try:
        data = json.loads(os.getenv("TEAM_FALLBACKS") or "{}")
        if not isinstance(data, dict) or set(data) - {"plan","analysis","review","cross"}:
            raise ValueError()
        chains = {}
        for role, items in data.items():
            if not isinstance(items,list) or len(items)>2:
                raise ValueError()
            chains[role] = [Route.model_validate(x).model_dump() for x in items]
        def models(role):
            names = [primary.get(role,{}).get("model",default)] + [x["model"] for x in chains.get(role,[])]
            if len(set(names)) != len(names):
                raise ValueError()
            return set(names)
        for role in chains:
            models(role)
        if team.cross_review and models("review") & models("cross"):
            raise ValueError()
        return chains
    except ValueError as exc:
        raise Invalid("备用路由无效或交叉审查模型重叠") from exc


def transient(error):
    from openai import APIConnectionError
    import httpx
    status = getattr(error,"status_code",None)
    return (isinstance(error,(TimeoutError,ConnectionError,APIConnectionError,httpx.TransportError))
            or status in {408,429} or isinstance(status,int) and 500<=status<600)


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
    model = os.getenv("LLM_MODEL", "grok-4.7")
    primary = routes(team,model) if team else {}
    return dict(**cfg.model_dump(), rate=rate, model=model, routes=primary,
                fallbacks=fallbacks(team,primary,model) if team else {})


class Account:
    def __init__(self, journal):
        self.journal = journal
        snap = journal.snapshot
        self.cfg = snap["options"].get("limits") or snap["options"].get("team") or Limits().model_dump()
        self.usage = snap.setdefault("budget", dict(tokens=0, cost_microusd=0))
        self.usage.setdefault("calls", [])
        self.usage.setdefault("deadline", time.time() + self.usage.pop("remaining", self.cfg["timeout_seconds"]))

    async def generate(self, role, phase, prompt, limit, step=0):
        from . import team
        route = self.cfg.get("routes", {}).get(role, self.cfg)
        model = route["model"]
        snap = self.journal.snapshot
        # Same job, plan revision, role and input only. No shared cache across workspaces.
        key = hashlib.sha256(json.dumps([self.journal.session.plan_id, model, role, phase,
            prompt, limit, step], ensure_ascii=False).encode()).hexdigest()
        cache = snap.setdefault("model_results", {})
        if key in cache:
            await self.journal.emit_thought_chunk("复用模型检查点",
                dict(phase="budget", event="reused", purpose=phase, model=model, step=step))
            return cache[key][0], 0
        chain = [route, *self.cfg.get("fallbacks",{}).get(role,[])]
        for pos, candidate in enumerate(chain):
            model = candidate["model"]
            try:
                raw, cost = await self.charge(phase, prompt, limit,
                    lambda: team.complete(model, prompt, limit), route=candidate)
                break
            except Exception as error:
                if pos+1 == len(chain) or not transient(error):
                    raise
                await self.journal.emit_thought_chunk("模型暂不可用，切换备用模型",
                    dict(phase="budget",event="failover",purpose=phase,model=model,
                         fallback=chain[pos+1]["model"],reason=type(error).__name__))
        if isinstance(raw, str) and raw.strip() and len(raw) <= 32000:
            cache[key] = [raw, cost]
            await self.journal.emit_thought_chunk("保存模型检查点",
                dict(phase="budget", event="settled", purpose=phase, model=model, step=step, tokens=cost))
        return raw, cost

    async def charge(self, phase, messages, limit, call, route=None):
        cfg, usage = self.cfg, self.usage
        route = route or cfg
        rate = route.get("rate", 0)
        reserve = len(json.dumps(messages, ensure_ascii=False, default=str).encode()) + 256 + limit
        cost = cfg.get("max_cost_microusd")
        if usage["tokens"] + reserve > cfg["max_tokens"]:
            raise BudgetError("Token 预算不足")
        if cost is not None and (rate <= 0 or usage["cost_microusd"] + reserve * rate > cost):
            raise BudgetError("费用预算不足或费率未配置")
        entry = dict(phase=phase, reserved=reserve, tokens=reserve, status="reserved",
                     model=route.get("model"), rate=rate)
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

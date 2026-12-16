"""Standalone gold quote tool.

The tool is intentionally not registered in the shared application registry.
Callers can instantiate it directly with providers or environment configuration.
"""

from __future__ import annotations

import asyncio
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, Optional, Tuple

from .base import BaseTool, ToolMetadata
from .gold_quote_providers import (
    GoldQuoteProvider,
    ProviderError,
    providers_from_environment,
    validate_quote_record,
)


_SYMBOL_REGION = {
    "XAU": "international",
    "HF_GC": "international",
    "COMEX_GC": "international",
    "AU9999": "domestic",
    "AU99.99": "domestic",
    "AU_TD": "domestic",
    "AUTD": "domestic",
    "AU(T+D)": "domestic",
}


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def _resolve_request(params: Dict[str, Any]) -> Tuple[Optional[str], Optional[str], Optional[Dict[str, Any]]]:
    """Resolve explicit symbol/region or parse planner's ``query`` payload.

    Ambiguous natural language is rejected. In particular, generic "gold" is
    not silently mapped to XAU, and ``hf_GC`` is never treated as domestic.
    """
    raw_query = params.get("query")
    query = str(raw_query).strip() if raw_query is not None else ""
    symbol_value = params.get("symbol")
    symbol = str(symbol_value).strip().upper() if symbol_value is not None and str(symbol_value).strip() else None
    region_value = params.get("region")
    region = str(region_value).strip().lower() if region_value is not None and str(region_value).strip() else None

    if region is not None and region not in {"all", "domestic", "international"}:
        return None, None, {"provider": None, "code": "invalid_region", "message": "市场必须是 all、domestic 或 international"}

    text = query.lower()
    query_symbol = None
    if re.search(r"\bhf[_-]?gc\b", text):
        query_symbol = "HF_GC"
    elif _contains_any(text, ("comex", "纽约黄金", "comex黄金", "comex gold")):
        query_symbol = "COMEX_GC"
    elif re.search(r"\bxau\b", text) or _contains_any(text, ("国际现货黄金", "国际黄金现货", "spot gold", "gold spot")):
        query_symbol = "XAU"
    elif re.search(r"au\s*99\.99|au9999", text):
        query_symbol = "AU9999"
    elif re.search(r"au\s*\(t\s*\+\s*d\)|au[_ -]?td|autd", text):
        query_symbol = "AU_TD"

    domestic_mentioned = _contains_any(text, ("国内", "中国", "上海黄金交易所", "sge", "domestic"))
    international_mentioned = _contains_any(text, ("国际", "海外", "international", "comex", "纽约", "xau", "spot gold", "gold spot"))
    if domestic_mentioned and international_mentioned:
        return None, None, {"provider": None, "code": "ambiguous_region", "message": "查询同时包含国内与国际市场口径"}

    if query_symbol:
        aliases = ({"AU9999", "AU99.99"}, {"AU_TD", "AUTD", "AU(T+D)"})
        if symbol and symbol != query_symbol and not any({symbol, query_symbol} <= group for group in aliases):
            return None, None, {"provider": None, "code": "symbol_mismatch", "message": "query 与 symbol 指定的品种不一致"}
        inferred_region = _SYMBOL_REGION.get(query_symbol)
        if region and region != "all" and inferred_region and region != inferred_region:
            return None, None, {"provider": None, "code": "market_symbol_mismatch", "message": f"品种 {query_symbol} 属于 {inferred_region} 市场，不能按 {region} 市场查询"}
        if domestic_mentioned and inferred_region != "domestic":
            return None, None, {"provider": None, "code": "market_symbol_mismatch", "message": f"品种 {query_symbol} 不是国内品种"}
        if international_mentioned and inferred_region != "international":
            return None, None, {"provider": None, "code": "market_symbol_mismatch", "message": f"品种 {query_symbol} 不是国际品种"}
        symbol = query_symbol
        region = inferred_region if region in (None, "all") else region
    elif query and not symbol:
        # Only an unqualified gold-price question receives the documented
        # two-market default. Explicit market/product words must not be guessed.
        generic = re.fullmatch(r"(?:今日|今天|目前|现在|当前|最新|实时|查询|查看|多少|价格|行情|金价|黄金|的|是|多少钱|today|current|latest|gold|price|quote|\s|[?？!！,，。:：])+", text)
        if generic and not domestic_mentioned and not international_mentioned and region in (None, "all"):
            return "__DEFAULT_BOTH__", "all", None
        return None, None, {"provider": None, "code": "ambiguous_symbol", "message": "查询未明确黄金品种，请指定 XAU、hf_GC、COMEX_GC、Au99.99 或 Au(T+D)"}

    if symbol is None:
        return None, None, {"provider": None, "code": "missing_symbol", "message": "必须指定明确品种；不会把泛称黄金自动映射为某个市场报价"}

    if symbol == "HF_GC":
        inferred_region = "international"
    else:
        inferred_region = _SYMBOL_REGION.get(symbol)
    if inferred_region and region in (None, "all"):
        region = inferred_region
    if inferred_region and region and region != "all" and region != inferred_region:
        return None, None, {"provider": None, "code": "market_symbol_mismatch", "message": f"品种 {symbol} 属于 {inferred_region} 市场，不能按 {region} 市场查询"}
    return symbol, region or "all", None


class GoldQuoteTool(BaseTool):
    """Fetch strictly validated quotes from selected market regions."""

    def __init__(
        self,
        providers: Optional[Iterable[GoldQuoteProvider]] = None,
        timeout: float = 15.0,
        max_age_seconds: float = 300.0,
    ):
        self.providers = list(providers) if providers is not None else providers_from_environment()
        self.provider_timeout = timeout
        self.max_age_seconds = max_age_seconds
        super().__init__()

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="gold-quote",
            display_name="黄金行情",
            description="按国内或国际市场及指定品种获取严格校验的黄金报价；支持 query 识别查询口径",
            category="market-data",
            version="1.2.0",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "规划器传入的原始查询，可包含明确市场和品种", "required": False},
                    "symbol": {"type": "string", "description": "明确品种，如 XAU、hf_GC、COMEX_GC、Au99.99、Au(T+D)", "required": False},
                    "region": {"type": "string", "enum": ["all", "domestic", "international"], "default": "all", "required": False},
                },
            },
            returns={
                "type": "object",
                "properties": {
                    "status": {"type": "string", "enum": ["success", "partial", "failure"]},
                    "quotes": {"type": "array"},
                    "errors": {"type": "array"},
                },
            },
            risk_level="low",
            requires_approval=False,
            timeout=max(1, int(self.provider_timeout)),
        )

    @staticmethod
    def _error(provider: Any, code: str, message: str) -> Dict[str, Any]:
        return {"provider": getattr(provider, "name", provider.__class__.__name__), "code": code, "message": message}

    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        symbol, region, request_error = _resolve_request(params)
        if request_error:
            return {"success": False, "status": "failure", "quotes": [], "errors": [request_error]}
        assert symbol is not None and region is not None
        if symbol == "__DEFAULT_BOTH__":
            legs = await asyncio.gather(
                self.execute({"symbol": "Au99.99", "region": "domestic"}),
                self.execute({"symbol": "XAU", "region": "international"}),
            )
            quotes = [quote for leg in legs for quote in leg.get("quotes", [])]
            errors = [dict(error, region=leg["region"], symbol=leg["symbol"]) for leg in legs for error in leg.get("errors", [])]
            return {
                "success": bool(quotes),
                "status": "partial" if quotes and errors else "success" if quotes else "failure",
                "region": "all",
                "quotes": quotes,
                "errors": errors,
                "markets": legs,
                "provider_count": sum(leg.get("provider_count", 0) for leg in legs),
                "quote_count": len(quotes),
            }

        candidates = [provider for provider in self.providers if region == "all" or getattr(provider, "region", None) == region]
        if not candidates:
            return {
                "success": False,
                "status": "failure",
                "symbol": symbol,
                "region": region,
                "quotes": [],
                "errors": [{"provider": None, "code": "no_matching_provider", "message": f"没有配置市场 {region} 的行情来源"}],
            }

        quotes = []
        errors = []
        started = time.monotonic()
        for provider in candidates:
            supports_symbol = getattr(provider, "supports_symbol", lambda value: True)
            if not supports_symbol(symbol):
                if region != "all":
                    errors.append(self._error(provider, "unsupported_symbol", f"来源不支持品种 {symbol}"))
                continue
            try:
                quote = await asyncio.wait_for(asyncio.to_thread(provider.fetch, symbol), timeout=self.provider_timeout)
                validate_quote_record(quote, max_age_seconds=self.max_age_seconds, now=datetime.now(timezone.utc))
                returned_symbol = str(quote.get("symbol", "")).upper()
                aliases = ({"AU9999", "AU99.99"}, {"AU_TD", "AUTD", "AU(T+D)"})
                if returned_symbol != symbol and not any({symbol, returned_symbol} <= group for group in aliases):
                    raise ProviderError("symbol_mismatch", "来源返回的品种与请求不一致")
                if str(quote.get("region", "")).lower() != getattr(provider, "region", "").lower():
                    raise ProviderError("region_mismatch", "来源返回的市场与 provider 不一致")
                quotes.append(quote)
            except asyncio.TimeoutError:
                errors.append(self._error(provider, "timeout", "行情来源请求超时"))
            except ProviderError as exc:
                error = self._error(provider, exc.code, exc.message)
                if exc.status is not None:
                    error["status"] = exc.status
                errors.append(error)
            except Exception as exc:
                errors.append(self._error(provider, "provider_error", str(exc)))

        if quotes and errors:
            status = "partial"
        elif quotes:
            status = "success"
        else:
            status = "failure"
            if not errors:
                errors.append({"provider": None, "code": "no_matching_symbol", "message": f"没有来源支持品种 {symbol}"})
        return {
            "success": bool(quotes),
            "status": status,
            "symbol": symbol,
            "region": region,
            "quotes": quotes,
            "errors": errors,
            "provider_count": len(candidates),
            "quote_count": len(quotes),
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }


__all__ = ["GoldQuoteTool"]

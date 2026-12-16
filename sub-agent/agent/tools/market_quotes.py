"""Configured market quote service for gold, silver, and USD/CNY."""

from __future__ import annotations

import asyncio
import json
import math
import os
import ipaddress
import socket
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .base import BaseTool, ToolMetadata

DEFAULT_XAU_URL = "https://api.gold-api.com/price/XAU"
DEFAULT_XAG_URL = "https://api.gold-api.com/price/XAG"
DEFAULT_USD_CNY_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=CNY"
UNKNOWN = "unknown"


class MarketDataError(Exception):
    def __init__(self, code: str, message: str, *, status: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _positive_number(value: Any, field: str) -> float:
    if isinstance(value, bool):
        raise MarketDataError("invalid_number", f"{field} 必须是正数")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise MarketDataError("invalid_number", f"{field} 不是数字") from exc
    if not math.isfinite(number) or number <= 0:
        raise MarketDataError("invalid_number", f"{field} 必须是正数")
    return number


def _parse_timestamp(value: Any) -> datetime:
    if value in (None, "", UNKNOWN):
        raise MarketDataError("missing_timestamp", "行情缺少更新时间")
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise MarketDataError("invalid_timestamp", "更新时间格式无效") from exc
    if parsed.tzinfo is None:
        raise MarketDataError("invalid_timestamp", "更新时间缺少时区")
    return parsed.astimezone(timezone.utc)


def _validate_endpoint(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise MarketDataError("invalid_endpoint", "行情地址必须是 http/https URL")
    if parsed.username or parsed.password or any(ord(char) < 32 for char in url):
        raise MarketDataError("invalid_endpoint", "行情地址包含不安全字符")
    if parsed.scheme == "http" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise MarketDataError("invalid_endpoint", "公网行情地址必须使用 HTTPS；HTTP 仅允许本机代理")
    return url


def _query_symbols(params: Mapping[str, Any]) -> tuple[list[str], bool]:
    raw_symbols = params.get("symbols")
    symbols: list[str] = []
    if isinstance(raw_symbols, (list, tuple)):
        symbols = [str(item).strip().upper() for item in raw_symbols if str(item).strip()]
    query = str(params.get("query", "")).strip().lower()
    if not symbols:
        if any(term in query for term in ("贵金属", "黄金白银", "黄金和白银", "gold and silver")):
            symbols = ["XAU", "XAG"]
        else:
            if any(term in query for term in ("白银", "银价", "xag", "silver")):
                symbols.append("XAG")
            if any(term in query for term in ("黄金", "金价", "xau", "gold")):
                symbols.append("XAU")
    if not symbols and (params.get("include_fx") or any(term in query for term in ("汇率", "美元兑人民币", "usd/cny", "usd cny", "人民币汇率"))):
        return [], True
    if not symbols:
        raise MarketDataError("missing_symbol", "请指定黄金、白银、XAU 或 XAG")
    invalid = sorted(set(symbols) - {"XAU", "XAG"})
    if invalid:
        raise MarketDataError("unsupported_symbol", f"不支持的品种: {', '.join(invalid)}")
    include_fx = bool(params.get("include_fx") or any(term in query for term in ("人民币", "cny", "美元兑人民币", "usd/cny")))
    return list(dict.fromkeys(symbols)), include_fx


class MarketQuotesService:
    """Fetch configured upstreams and return provenance-preserving results."""

    def __init__(self, *, opener=None, clock=_now, timeout: float = 15.0):
        self._opener = opener
        self._local_opener = build_opener(_NoRedirect())
        self._clock = clock
        self.timeout = timeout

    @property
    def xau_url(self) -> str:
        explicit = os.getenv("GOLD_API_XAU_URL")
        legacy = os.getenv("GOLD_QUOTE_INTERNATIONAL_URL")
        return explicit or (legacy.format(symbol="XAU") if legacy else DEFAULT_XAU_URL)

    @property
    def xag_url(self) -> str:
        explicit = os.getenv("GOLD_API_XAG_URL")
        legacy = os.getenv("GOLD_QUOTE_INTERNATIONAL_URL")
        return explicit or (legacy.format(symbol="XAG") if legacy else DEFAULT_XAG_URL)

    @property
    def fx_url(self) -> str:
        return os.getenv("FRANKFURTER_USD_CNY_URL", DEFAULT_USD_CNY_URL)

    def _request_json(self, url: str) -> tuple[Mapping[str, Any], datetime]:
        url = _validate_endpoint(url)
        request = Request(url, headers={"Accept": "application/json", "User-Agent": "sub-agent-market-quotes/1.0"})
        try:
            host = urlparse(url).hostname
            trusted_hosts = {"api.gold-api.com", "api.frankfurter.dev"}
            if self._opener is None and host not in trusted_hosts | {"localhost", "127.0.0.1", "::1"}:
                # Validate all DNS answers and pin a public IPv4 connection.
                # IPv6 answers must also be global, even though they are not used.
                from .web_fetch import WebFetchTool, _HTTPConnection, _HTTPSConnection
                scheme, hostname, port, target = WebFetchTool._validate_url(url)
                records = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
                addresses = []
                for family, _, _, _, sockaddr in records:
                    address = ipaddress.ip_address(sockaddr[0])
                    if not address.is_global or address.is_multicast:
                        raise MarketDataError("unsafe_endpoint", "行情来源解析到非公网地址")
                    if family == socket.AF_INET:
                        addresses.append(str(address))
                if not addresses:
                    raise MarketDataError("unsafe_endpoint", "行情来源没有可用公网 IPv4 地址")
                connection = (_HTTPSConnection if scheme == "https" else _HTTPConnection)(hostname, port, addresses[0])
                try:
                    connection.request("GET", target, headers={"Host": hostname, "Accept": "application/json", "Accept-Encoding": "identity", "Connection": "close"})
                    response = connection.getresponse()
                    if not 200 <= response.status < 300:
                        raise MarketDataError("http_error", f"上游返回 HTTP {response.status}", status=response.status)
                    encoding = response.getheader("Content-Encoding")
                    if encoding and encoding.lower() != "identity":
                        raise MarketDataError("invalid_response", "不支持压缩响应")
                    body = response.read(1_000_001)
                finally:
                    connection.close()
            else:
                opener = self._opener or self._local_opener
                with opener.open(request, timeout=self.timeout) as response:
                    body = response.read(1_000_001)
            if len(body) > 1_000_000:
                raise MarketDataError("response_too_large", "行情响应超过 1 MB")
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, Mapping):
                raise MarketDataError("invalid_response", "上游响应不是 JSON 对象")
            return payload, self._clock()
        except HTTPError as exc:
            raise MarketDataError("http_error", f"上游返回 HTTP {exc.code}", status=exc.code) from exc
        except URLError as exc:
            raise MarketDataError("network_error", f"上游网络请求失败: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise MarketDataError("invalid_response", "上游未返回有效 JSON") from exc
        except MarketDataError:
            raise
        except Exception as exc:
            raise MarketDataError("provider_error", str(exc)) from exc

    async def fetch_metal(self, symbol: str) -> Dict[str, Any]:
        url = self.xau_url if symbol == "XAU" else self.xag_url
        try:
            payload, retrieved_at = await asyncio.wait_for(asyncio.to_thread(self._request_json, url), timeout=self.timeout + 1)
            returned_symbol = str(payload.get("symbol", "")).upper()
            if returned_symbol != symbol:
                raise MarketDataError("symbol_mismatch", f"上游返回 {returned_symbol or UNKNOWN}，请求为 {symbol}")
            price = _positive_number(payload.get("price"), "price")
            updated_at = _parse_timestamp(payload.get("updatedAt"))
            unit = os.getenv(f"GOLD_API_{symbol}_UNIT", os.getenv("GOLD_API_METAL_UNIT", UNKNOWN)).strip() or UNKNOWN
            age = (retrieved_at - updated_at).total_seconds()
            if age < 0:
                raise MarketDataError("future_quote", "行情更新时间晚于接收时间")
            stale_after = float(os.getenv("MARKET_QUOTE_STALE_SECONDS", "900"))
            currency = str(payload.get("currency") or UNKNOWN).upper()
            status = "success" if unit != UNKNOWN and currency == "USD" and age <= stale_after else "unverified"
            return {
                "provider": "gold-api", "symbol": symbol,
                "name": payload.get("name") or symbol, "price": price,
                "currency": currency,
                "unit": unit,
                "unit_source": "environment" if unit != UNKNOWN else UNKNOWN,
                "updated_at": _iso(updated_at), "updated_at_timezone": "UTC",
                "retrieved_at": _iso(retrieved_at), "age_seconds": round(age, 3),
                "source_url": url, "status": status,
                "raw": {key: payload.get(key) for key in ("symbol", "name", "price", "currency", "currencySymbol", "exchangeRate", "updatedAt", "updatedAtReadable") if key in payload},
            }
        except asyncio.TimeoutError:
            return {"symbol": symbol, "status": "failure", "error": {"code": "timeout", "message": "行情请求超时", "source_url": url}}
        except MarketDataError as exc:
            error = {"code": exc.code, "message": exc.message, "source_url": url}
            if exc.status is not None:
                error["http_status"] = exc.status
            return {"symbol": symbol, "status": "failure", "error": error}

    async def fetch_fx(self) -> Dict[str, Any]:
        url = self.fx_url
        try:
            payload, retrieved_at = await asyncio.wait_for(asyncio.to_thread(self._request_json, url), timeout=self.timeout + 1)
            base = str(payload.get("base") or "").upper()
            rates = payload.get("rates")
            quote = "CNY"
            if isinstance(rates, Mapping):
                rate_value = rates.get(quote)
            else:
                quote = str(payload.get("quote") or "").upper()
                rate_value = payload.get("rate")
            if base != "USD" or quote != "CNY":
                raise MarketDataError("currency_mismatch", f"汇率返回 {base}/{quote}，请求 USD/CNY")
            rate = _positive_number(rate_value, "rate")
            as_of_date = str(payload.get("date") or "")
            date.fromisoformat(as_of_date)
            return {"provider": "frankfurter", "base": base, "quote": quote, "rate": rate,
                    "as_of_date": as_of_date, "retrieved_at": _iso(retrieved_at),
                    "source_url": url, "status": "daily_reference"}
        except asyncio.TimeoutError:
            return {"status": "failure", "error": {"code": "timeout", "message": "汇率请求超时", "source_url": url}}
        except (ValueError, MarketDataError) as exc:
            error = ({"code": exc.code, "message": exc.message, "source_url": url}
                     if isinstance(exc, MarketDataError)
                     else {"code": "invalid_date", "message": "汇率日期格式无效", "source_url": url})
            return {"status": "failure", "error": error}

    async def fetch(self, symbols: Iterable[str], include_fx: bool = False) -> Dict[str, Any]:
        metal_results = await asyncio.gather(*(self.fetch_metal(symbol) for symbol in dict.fromkeys(symbols)))
        quotes = [item for item in metal_results if item.get("status") in {"success", "unverified"}]
        errors = [item for item in metal_results if item.get("status") == "failure"]
        fx = await self.fetch_fx() if include_fx else None
        if fx and fx.get("status") == "failure":
            errors.append({"symbol": "USD/CNY", **fx["error"]})
        conversions = []
        if fx and fx.get("status") == "daily_reference":
            for item in quotes:
                if item.get("currency") != "USD" or item.get("status") != "success": 
                    continue
                conversions.append({"symbol": item["symbol"], "price_usd": item["price"],
                    "usd_cny_rate": fx["rate"], "price_cny": round(item["price"] * fx["rate"], 8),
                    "formula": "price_usd * usd_cny_rate", "unit": item["unit"],
                    "status": "unverified" if item["status"] == "unverified" else "daily_reference_conversion"})
        status = "success" if quotes and not errors and all(q["status"] == "success" for q in quotes) else "partial" if quotes or fx and fx.get("status") == "daily_reference" else "failure"
        return {"success": status != "failure", "status": status, "quotes": quotes,
                "errors": errors, "fx": fx, "conversions": conversions}


class MarketQuotesTool(BaseTool):
    """Agent tool backed by environment-configured metal and FX endpoints."""

    def __init__(self, service: Optional[MarketQuotesService] = None):
        self.service = service or MarketQuotesService()
        super().__init__()

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(name="market-quotes", display_name="贵金属与汇率行情",
            description="从环境配置的 XAU、XAG 和 USD/CNY 接口获取结构化行情", category="market-data",
            version="1.0.0", parameters={"type": "object", "properties": {
                "query": {"type": "string"}, "symbols": {"type": "array", "items": {"type": "string"}},
                "include_fx": {"type": "boolean", "default": False}},}, risk_level="low",
            requires_approval=False, timeout=30)

    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            symbols, include_fx = _query_symbols(params)
            if not symbols:
                fx = await self.service.fetch_fx()
                ok = fx.get("status") == "daily_reference"
                return {"success": ok, "status": "success" if ok else "failure", "quotes": [],
                        "fx": fx, "conversions": [], "errors": [] if ok else [fx.get("error", {})]}
            return await self.service.fetch(symbols, include_fx=include_fx)
        except MarketDataError as exc:
            return {"success": False, "status": "failure", "quotes": [], "fx": None,
                    "conversions": [], "errors": [{"code": exc.code, "message": exc.message}]}


__all__ = ["MarketDataError", "MarketQuotesService", "MarketQuotesTool"]

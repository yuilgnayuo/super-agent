"""Configurable gold quote providers with strict provenance handling.

A quote is valid only when its source supplies the instrument, positive price,
currency, unit, timezone-aware quote time, and a fresh timestamp. Unknown values
are never promoted to valid quote data.
"""

from __future__ import annotations

import json
import math
import os
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Mapping, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


UNKNOWN = "unknown"
Clock = Callable[[], datetime]
REQUIRED_QUOTE_FIELDS = (
    "provider",
    "region",
    "source",
    "symbol",
    "instrument",
    "price",
    "currency",
    "unit",
    "quote_time",
    "quote_time_timezone",
    "retrieved_at",
)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _parse_price(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError("报价不是正数")
    try:
        price = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("报价不是数字") from exc
    if not math.isfinite(price) or price <= 0:
        raise ValueError("报价必须为正数")
    return price


def _parse_timestamp(value: Any) -> datetime:
    if value in (None, "", UNKNOWN):
        raise ValueError("缺少报价时间")
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("报价时间格式无效") from exc
    if parsed.tzinfo is None:
        raise ValueError("报价时间缺少时区")
    return parsed.astimezone(timezone.utc)


def _latency(quote_time: str, retrieved_at: datetime, max_age_seconds: float) -> float:
    parsed = _parse_timestamp(quote_time)
    seconds = (retrieved_at.astimezone(timezone.utc) - parsed).total_seconds()
    if seconds < 0:
        raise ProviderError("future_quote", "报价时间晚于抓取时间")
    if seconds > max_age_seconds:
        raise ProviderError("stale_quote", f"报价已超过 {max_age_seconds:g} 秒新鲜度窗口")
    return round(seconds, 3)


def validate_quote_record(record: Mapping[str, Any], *, max_age_seconds: float = 300.0, now: Optional[datetime] = None) -> None:
    """Validate the normalized quote contract without inferring missing fields."""
    missing = [field for field in REQUIRED_QUOTE_FIELDS if field not in record]
    if missing:
        raise ProviderError("missing_field", "行情缺少字段: " + ", ".join(missing))
    for field in ("provider", "region", "source", "symbol", "instrument", "currency", "unit", "quote_time", "quote_time_timezone", "retrieved_at"):
        value = record[field]
        if not isinstance(value, str) or value.strip().lower() in ("", UNKNOWN):
            raise ProviderError("incomplete_quote", f"行情字段 {field} 未由来源明确提供")
    try:
        _parse_price(record["price"])
        quote_time = _parse_timestamp(record["quote_time"])
        retrieved_at = _parse_timestamp(record["retrieved_at"])
    except ValueError as exc:
        raise ProviderError("invalid_quote", str(exc)) from exc
    if str(record["quote_time_timezone"]).strip().lower() in {"unknown", ""}:
        raise ProviderError("incomplete_quote", "报价时间时区未由来源明确提供")
    _latency(str(record["quote_time"]), retrieved_at, max_age_seconds)
    if now is not None:
        _latency(str(record["quote_time"]), now, max_age_seconds)
        if retrieved_at > now:
            raise ProviderError("future_quote", "抓取时间晚于当前时间")


class ProviderError(Exception):
    """A source or validation failure represented in the aggregate result."""

    def __init__(self, code: str, message: str, *, status: Optional[int] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class GoldQuoteProvider(ABC):
    """Synchronous provider contract used by ``GoldQuoteTool``."""

    name: str
    region: str

    def supports_symbol(self, symbol: str) -> bool:
        return True

    @abstractmethod
    def fetch(self, symbol: str) -> Dict[str, Any]:
        raise NotImplementedError


class _HttpProvider(GoldQuoteProvider):
    def __init__(
        self,
        endpoint: str,
        *,
        timeout: float = 10.0,
        max_age_seconds: float = 300.0,
        opener: Callable[..., Any] = urlopen,
        clock: Clock = _utc_now,
    ):
        self.endpoint = endpoint
        self.timeout = timeout
        self.max_age_seconds = max_age_seconds
        self._opener = opener
        self._clock = clock

    def _request(self, url: str) -> tuple[bytes, datetime]:
        request = Request(url, headers={"Accept": "application/json, text/plain", "User-Agent": "sub-agent-gold-quote/1.0"})
        self._clock()
        try:
            with self._opener(request, timeout=self.timeout) as response:
                body = response.read(2_000_001)
                if len(body) > 2_000_000:
                    raise ProviderError("response_too_large", "来源响应超过 2 MB")
                return body, self._clock()
        except HTTPError as exc:
            raise ProviderError("http_error", f"来源返回 HTTP {exc.code}", status=exc.code) from exc
        except URLError as exc:
            raise ProviderError("network_error", f"来源网络请求失败: {exc.reason}") from exc
        except TimeoutError as exc:
            raise ProviderError("timeout", "来源请求超时") from exc
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError("provider_error", str(exc)) from exc

    def _quote(
        self,
        *,
        symbol: str,
        instrument: Any,
        price: Any,
        currency: Any,
        unit: Any,
        quote_time: Any,
        quote_time_timezone: Any,
        retrieved_at: datetime,
        source_url: str,
    ) -> Dict[str, Any]:
        record = {
            "provider": self.name,
            "region": self.region,
            "source": source_url,
            "symbol": str(symbol).strip(),
            "instrument": str(instrument).strip() if instrument not in (None, "") else UNKNOWN,
            "price": price,
            "currency": str(currency).strip() if currency not in (None, "") else UNKNOWN,
            "unit": str(unit).strip() if unit not in (None, "") else UNKNOWN,
            "quote_time": str(quote_time).strip() if quote_time not in (None, "") else UNKNOWN,
            "quote_time_timezone": str(quote_time_timezone).strip() if quote_time_timezone not in (None, "") else UNKNOWN,
            "retrieved_at": _iso(retrieved_at),
        }
        try:
            record["price"] = _parse_price(record["price"])
            record["latency_seconds"] = _latency(record["quote_time"], retrieved_at, self.max_age_seconds)
            validate_quote_record(record, max_age_seconds=self.max_age_seconds)
        except ProviderError:
            raise
        except ValueError as exc:
            raise ProviderError("invalid_quote", str(exc)) from exc
        return record


class InternationalGoldApiProvider(_HttpProvider):
    """Provider for gold-api.com; its quote must contain complete fields."""

    name = "gold-api"
    region = "international"
    SUPPORTED_SYMBOLS = {"XAU"}

    def __init__(self, endpoint: str = "https://api.gold-api.com/price/{symbol}", **kwargs: Any):
        super().__init__(endpoint, **kwargs)

    def supports_symbol(self, symbol: str) -> bool:
        return symbol.upper() in self.SUPPORTED_SYMBOLS

    def fetch(self, symbol: str) -> Dict[str, Any]:
        symbol = symbol.strip().upper()
        if not self.supports_symbol(symbol):
            raise ProviderError("unsupported_symbol", f"国际来源不支持品种 {symbol}")
        source_url = self.endpoint.format(symbol=quote(symbol, safe=""))
        body, retrieved_at = self._request(source_url)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("invalid_response", "国际来源未返回有效 JSON") from exc
        if not isinstance(payload, Mapping):
            raise ProviderError("invalid_response", "国际来源响应不是对象")
        if str(payload.get("symbol", "")).upper() != symbol:
            raise ProviderError("symbol_mismatch", "来源返回的品种与请求不一致")
        return self._quote(
            symbol=symbol,
            instrument=payload.get("name"),
            price=payload.get("price"),
            currency=payload.get("currency"),
            unit=payload.get("unit"),
            quote_time=payload.get("updatedAt"),
            quote_time_timezone="UTC" if str(payload.get("updatedAt", "")).endswith("Z") else UNKNOWN,
            retrieved_at=retrieved_at,
            source_url=source_url,
        )


class DomesticSgeProvider(_HttpProvider):
    """Domestic SGE adapter for actual domestic symbols.

    No default public endpoint is assumed. Without an explicitly configured and
    contract-compatible endpoint, it fails instead of treating COMEX ``hf_GC``
    as a domestic quote.
    """

    name = "sge-domestic"
    region = "domestic"
    SYMBOLS = {
        "AU9999": "Au99.99",
        "AU99.99": "Au99.99",
        "AU_TD": "Au(T+D)",
        "AUTD": "Au(T+D)",
        "AU(T+D)": "Au(T+D)",
    }

    def __init__(self, endpoint: Optional[str] = None, **kwargs: Any):
        super().__init__(endpoint or "", **kwargs)
        self.endpoint = endpoint

    def supports_symbol(self, symbol: str) -> bool:
        return symbol.upper() in self.SYMBOLS

    def fetch(self, symbol: str) -> Dict[str, Any]:
        requested = symbol.strip().upper()
        if requested.lower() == "hf_gc" or requested == "XAU":
            raise ProviderError("wrong_market", "hf_GC 是 COMEX 黄金期货，不是国内品种")
        if not self.supports_symbol(requested):
            raise ProviderError("unsupported_symbol", f"国内来源不支持品种 {requested}，可选 {sorted(self.SYMBOLS)}")
        if not self.endpoint:
            raise ProviderError("no_reliable_source", "未配置可靠的国内 SGE 行情来源，拒绝返回估算或错误口径报价")
        canonical = self.SYMBOLS[requested]
        source_url = self.endpoint.format(symbol=quote(canonical, safe=""))
        body, retrieved_at = self._request(source_url)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProviderError("invalid_response", "国内来源未返回有效 JSON") from exc
        if not isinstance(payload, Mapping):
            raise ProviderError("invalid_response", "国内来源响应不是对象")
        if str(payload.get("symbol", "")).upper() not in {requested, canonical.upper()}:
            raise ProviderError("symbol_mismatch", "国内来源返回的品种与请求不一致")
        return self._quote(
            symbol=canonical,
            instrument=payload.get("instrument"),
            price=payload.get("price"),
            currency=payload.get("currency"),
            unit=payload.get("unit"),
            quote_time=payload.get("quote_time"),
            quote_time_timezone=payload.get("quote_time_timezone"),
            retrieved_at=retrieved_at,
            source_url=source_url,
        )


def providers_from_environment() -> list[GoldQuoteProvider]:
    """Build providers from ``GOLD_QUOTE_PROVIDERS`` without guessing sources."""
    selected = [item.strip().lower() for item in os.getenv("GOLD_QUOTE_PROVIDERS", "international,domestic").split(",") if item.strip()]
    providers: list[GoldQuoteProvider] = []
    for item in selected:
        if item in {"international", "gold-api", "gold_api"}:
            providers.append(InternationalGoldApiProvider(os.getenv("GOLD_QUOTE_INTERNATIONAL_URL", "https://api.gold-api.com/price/{symbol}")))
        elif item in {"domestic", "sge", "sge-domestic", "sge_domestic"}:
            providers.append(DomesticSgeProvider(os.getenv("GOLD_QUOTE_DOMESTIC_URL") or None))
    return providers


__all__ = [
    "DomesticSgeProvider",
    "GoldQuoteProvider",
    "InternationalGoldApiProvider",
    "ProviderError",
    "UNKNOWN",
    "validate_quote_record",
    "providers_from_environment",
]

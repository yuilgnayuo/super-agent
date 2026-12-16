import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from agent.api import main, main_per
from agent.tools.market_quotes import (
    DEFAULT_XAG_URL,
    DEFAULT_XAU_URL,
    DEFAULT_USD_CNY_URL,
    MarketQuotesService,
    MarketQuotesTool,
)


class FakeResponse:
    def __init__(self, payload):
        self.body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, limit=-1):
        return self.body[:limit]


class FakeOpener:
    def __init__(self, payloads):
        self.payloads = payloads
        self.urls = []

    def open(self, request, timeout):
        self.urls.append(request.full_url)
        for key, payload in self.payloads.items():
            if key in request.full_url:
                if isinstance(payload, Exception):
                    raise payload
                return FakeResponse(payload)
        raise AssertionError(f"Unexpected URL: {request.full_url}")


NOW = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc)
XAU = {"symbol": "XAU", "name": "Gold", "price": 2600, "currency": "USD", "updatedAt": "2026-11-16T11:59:30Z"}
XAG = {"symbol": "XAG", "name": "Silver", "price": 31, "currency": "USD", "updatedAt": "2026-11-16T11:59:30Z"}
FX = {"amount": 1, "base": "USD", "date": "2026-11-16", "rates": {"CNY": 7.1}}


class MarketQuotesServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_defaults_and_environment_overrides(self):
        service = MarketQuotesService(opener=FakeOpener({}))
        self.assertEqual(service.xau_url, DEFAULT_XAU_URL)
        self.assertEqual(service.xag_url, DEFAULT_XAG_URL)
        self.assertEqual(service.fx_url, DEFAULT_USD_CNY_URL)
        with patch.dict(os.environ, {"GOLD_API_XAU_URL": "https://local.example/xau", "GOLD_API_XAG_URL": "https://local.example/xag", "FRANKFURTER_USD_CNY_URL": "https://local.example/fx"}):
            self.assertEqual(service.xau_url, "https://local.example/xau")
            self.assertEqual(service.xag_url, "https://local.example/xag")
            self.assertEqual(service.fx_url, "https://local.example/fx")

    async def test_gold_silver_fx_and_conversion_preserve_sources(self):
        opener = FakeOpener({"XAU": XAU, "XAG": XAG, "frankfurter": FX})
        service = MarketQuotesService(opener=opener, clock=lambda: NOW)
        with patch.dict(os.environ, {"GOLD_API_METAL_UNIT": "troy_ounce"}):
            result = await service.fetch(["XAU", "XAG"], include_fx=True)
        self.assertEqual(result["status"], "success")
        self.assertEqual({q["symbol"] for q in result["quotes"]}, {"XAU", "XAG"})
        self.assertEqual(result["fx"]["status"], "daily_reference")
        self.assertEqual(result["fx"]["as_of_date"], "2026-11-16")
        self.assertEqual(result["conversions"][0]["price_cny"], 18460)
        self.assertEqual(result["conversions"][0]["formula"], "price_usd * usd_cny_rate")
        self.assertTrue(all(q["source_url"].startswith("https://") for q in result["quotes"]))

    async def test_unknown_unit_is_unverified_and_not_converted(self):
        service = MarketQuotesService(opener=FakeOpener({"XAU": XAU, "frankfurter": FX}), clock=lambda: NOW)
        result = await service.fetch(["XAU"], include_fx=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["quotes"][0]["status"], "unverified")
        self.assertEqual(result["quotes"][0]["unit"], "unknown")
        self.assertEqual(result["conversions"], [])

    async def test_fx_failure_keeps_metal_quote_as_partial(self):
        opener = FakeOpener({"XAU": XAU, "frankfurter": RuntimeError("offline")})
        service = MarketQuotesService(opener=opener, clock=lambda: NOW)
        with patch.dict(os.environ, {"GOLD_API_METAL_UNIT": "troy_ounce"}):
            result = await service.fetch(["XAU"], include_fx=True)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["quotes"][0]["price"], 2600)
        self.assertEqual(result["errors"][0]["symbol"], "USD/CNY")

    async def test_bad_symbol_and_unknown_currency_are_rejected(self):
        bad = dict(XAU, symbol="XAG")
        service = MarketQuotesService(opener=FakeOpener({"XAU": bad}), clock=lambda: NOW)
        result = await service.fetch(["XAU"])
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["errors"][0]["error"]["code"], "symbol_mismatch")
        service = MarketQuotesService(opener=FakeOpener({"frankfurter": dict(FX, base="EUR")}), clock=lambda: NOW)
        fx = await service.fetch_fx()
        self.assertEqual(fx["error"]["code"], "currency_mismatch")

    async def test_planner_query_parsing(self):
        tool = MarketQuotesTool(MarketQuotesService(opener=FakeOpener({}), clock=lambda: NOW))
        result = await tool.execute({"query": "某个未知报价"})
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["errors"][0]["code"], "missing_symbol")
        symbols, include_fx = __import__("agent.tools.market_quotes", fromlist=["_query_symbols"])._query_symbols({"query": "今日黄金白银人民币价格"})
        self.assertEqual(symbols, ["XAU", "XAG"])
        self.assertTrue(include_fx)


class MarketRoutesTests(unittest.TestCase):
    def test_both_apis_mount_market_routes(self):
        for app in (main.app, main_per.app):
            paths = set(app.openapi()["paths"])
            self.assertTrue({"/api/v1/market/gold", "/api/v1/market/silver", "/api/v1/market/usd-cny", "/api/v1/market/precious-metals"} <= paths)

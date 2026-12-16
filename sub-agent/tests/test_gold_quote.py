import json
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from agent.tools.gold_quote import GoldQuoteTool
from agent.tools.gold_quote_providers import (
    DomesticSgeProvider,
    InternationalGoldApiProvider,
    ProviderError,
    providers_from_environment,
)


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self, limit=-1):
        return self.body


class GoldQuoteProviderTests(unittest.TestCase):
    def _international(self, payload, now=None, max_age_seconds=300):
        now = now or datetime(2026, 11, 12, 10, 0, tzinfo=timezone.utc)
        return InternationalGoldApiProvider(
            endpoint="https://example.test/price/{symbol}",
            opener=lambda request, timeout: FakeResponse(json.dumps(payload).encode()),
            clock=lambda: now,
            max_age_seconds=max_age_seconds,
        )

    def test_comex_hf_gc_is_not_a_domestic_symbol(self):
        provider = DomesticSgeProvider()
        with self.assertRaises(ProviderError) as context:
            provider.fetch("hf_GC")
        self.assertEqual(context.exception.code, "wrong_market")

    def test_domestic_actual_symbol_without_reliable_source_fails(self):
        provider = DomesticSgeProvider()
        self.assertTrue(provider.supports_symbol("Au99.99"))
        with self.assertRaises(ProviderError) as context:
            provider.fetch("Au99.99")
        self.assertEqual(context.exception.code, "no_reliable_source")

    def test_international_unknown_unit_is_not_valid_quote(self):
        provider = self._international({
            "currency": "USD",
            "name": "Gold",
            "price": 2345.6,
            "symbol": "XAU",
            "updatedAt": "2026-11-12T09:59:00Z",
        }, now=datetime(2026, 11, 12, 9, 59, 1, tzinfo=timezone.utc))
        with self.assertRaises(ProviderError) as context:
            provider.fetch("XAU")
        self.assertEqual(context.exception.code, "incomplete_quote")
        self.assertIn("unit", context.exception.message)

    def test_complete_international_quote_preserves_provenance_and_latency(self):
        provider = self._international({
            "currency": "USD",
            "name": "Gold spot",
            "price": 2345.6,
            "symbol": "XAU",
            "unit": "troy ounce",
            "updatedAt": "2026-11-12T09:59:00Z",
        }, now=datetime(2026, 11, 12, 9, 59, 1, tzinfo=timezone.utc))
        result = provider.fetch("XAU")
        self.assertEqual(result["provider"], "gold-api")
        self.assertEqual(result["region"], "international")
        self.assertEqual(result["source"], "https://example.test/price/XAU")
        self.assertEqual(result["symbol"], "XAU")
        self.assertEqual(result["currency"], "USD")
        self.assertEqual(result["unit"], "troy ounce")
        self.assertEqual(result["quote_time_timezone"], "UTC")
        self.assertEqual(result["latency_seconds"], 1.0)

    def test_non_positive_price_is_rejected(self):
        provider = self._international({
            "currency": "USD", "name": "Gold", "price": 0, "symbol": "XAU",
            "unit": "troy ounce", "updatedAt": "2026-11-12T09:59:00Z",
        })
        with self.assertRaises(ProviderError) as context:
            provider.fetch("XAU")
        self.assertEqual(context.exception.code, "invalid_quote")

    def test_stale_quote_is_rejected(self):
        provider = self._international({
            "currency": "USD", "name": "Gold", "price": 2345.6, "symbol": "XAU",
            "unit": "troy ounce", "updatedAt": "2026-11-12T09:50:00Z",
        }, max_age_seconds=300)
        with self.assertRaises(ProviderError) as context:
            provider.fetch("XAU")
        self.assertEqual(context.exception.code, "stale_quote")

    def test_environment_selects_domestic_adapter_without_faking_endpoint(self):
        with patch.dict(os.environ, {
            "GOLD_QUOTE_PROVIDERS": "domestic,international",
            "GOLD_QUOTE_DOMESTIC_URL": "",
            "GOLD_QUOTE_INTERNATIONAL_URL": "https://international.test/{symbol}",
        }, clear=False):
            providers = providers_from_environment()
        self.assertEqual([provider.name for provider in providers], ["sge-domestic", "gold-api"])
        self.assertIsNone(providers[0].endpoint)
        self.assertEqual(providers[1].endpoint, "https://international.test/{symbol}")


class GoldQuoteToolTests(unittest.IsolatedAsyncioTestCase):
    class GoodProvider:
        name = "good"
        region = "international"

        def supports_symbol(self, symbol):
            return symbol == "XAU"

        def fetch(self, symbol):
            now = datetime.now(timezone.utc).isoformat()
            return {
                "provider": self.name,
                "region": self.region,
                "source": "https://good.test/xau",
                "symbol": "XAU",
                "instrument": "Gold spot",
                "price": 2345.6,
                "currency": "USD",
                "unit": "troy ounce",
                "quote_time": now,
                "quote_time_timezone": "UTC",
                "retrieved_at": now,
                "latency_seconds": 0.0,
            }

    async def test_query_identifies_comex_and_does_not_use_domestic(self):
        result = await GoldQuoteTool([self.GoodProvider()]).execute({"query": "查询 COMEX 黄金期货 hf_GC"})
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "failure")
        self.assertEqual(result["symbol"], "HF_GC") if "symbol" in result else None
        self.assertTrue(any(error["code"] == "unsupported_symbol" for error in result["errors"]))

    async def test_query_identifies_international_xau(self):
        result = await GoldQuoteTool([self.GoodProvider()]).execute({"query": "国际现货黄金 XAU"})
        self.assertTrue(result["success"])
        self.assertEqual(result["region"], "international")
        self.assertEqual(result["symbol"], "XAU")

    async def test_generic_gold_query_reports_both_markets_and_partial(self):
        result = await GoldQuoteTool([self.GoodProvider(), DomesticSgeProvider()]).execute({"query": "今日黄金价格"})
        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["quotes"][0]["symbol"], "XAU")
        self.assertEqual(result["errors"][0]["code"], "no_reliable_source")
        self.assertEqual(result["errors"][0]["region"], "domestic")
        self.assertEqual(result["errors"][0]["symbol"], "AU99.99")
        self.assertEqual(len(result["markets"]), 2)

    async def test_domestic_international_conflict_is_rejected(self):
        result = await GoldQuoteTool([self.GoodProvider()]).execute({
            "query": "国内国际 XAU 黄金",
        })
        self.assertFalse(result["success"])
        self.assertEqual(result["errors"][0]["code"], "ambiguous_region")

    async def test_explicit_market_symbol_mismatch_is_rejected(self):
        result = await GoldQuoteTool([self.GoodProvider()]).execute({"symbol": "hf_GC", "region": "domestic"})
        self.assertFalse(result["success"])
        self.assertEqual(result["errors"][0]["code"], "market_symbol_mismatch")

    async def test_partial_success_keeps_failure_details(self):
        class BadProvider:
            name = "bad"
            region = "international"

            def supports_symbol(self, symbol):
                return True

            def fetch(self, symbol):
                raise ProviderError("http_error", "upstream unavailable", status=503)

        result = await GoldQuoteTool([self.GoodProvider(), BadProvider()]).execute({"symbol": "XAU"})
        self.assertTrue(result["success"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["quote_count"], 1)
        self.assertEqual(result["errors"][0]["status"], 503)

    async def test_no_domestic_provider_is_explicit_failure(self):
        result = await GoldQuoteTool([DomesticSgeProvider()]).execute({"symbol": "Au99.99", "region": "domestic"})
        self.assertFalse(result["success"])
        self.assertEqual(result["errors"][0]["code"], "no_reliable_source")

    async def test_empty_symbol_is_rejected(self):
        result = await GoldQuoteTool([]).execute({"symbol": "   "})
        self.assertFalse(result["success"])
        self.assertEqual(result["errors"][0]["code"], "missing_symbol")


if __name__ == "__main__":
    unittest.main()

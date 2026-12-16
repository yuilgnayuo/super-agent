import asyncio
import unittest
from unittest.mock import patch

from agent.tools.web_search import WebSearchTool


class WebSearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_missing_dependency_is_explicit_failure(self):
        with patch.object(WebSearchTool, "_search", side_effect=ImportError("ddgs missing")), \
             patch.object(WebSearchTool, "_search_domestic", return_value=[]):
            result = await WebSearchTool().execute({"query": "今日黄金", "max_results": 3})
        self.assertFalse(result["success"])
        self.assertEqual(result["error"]["code"], "SearchDependencyMissing")
        self.assertNotIn("example.com", str(result))

    async def test_live_result_contains_provenance(self):
        with patch.object(WebSearchTool, "_search", return_value=[{"title": "Gold", "url": "https://example.com/gold", "snippet": "price"}]):
            result = await WebSearchTool().execute({"query": "gold price today", "max_results": 3})
        self.assertTrue(result["success"])
        self.assertTrue(result["is_live"])
        self.assertEqual(result["provider"], "duckduckgo")
        self.assertTrue(result["searched_at"])
        self.assertEqual(result["results"][0]["url"], "https://example.com/gold")


if __name__ == "__main__":
    unittest.main()

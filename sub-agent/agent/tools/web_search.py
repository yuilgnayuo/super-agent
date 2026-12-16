import asyncio
import time
from datetime import datetime, timezone
from typing import Any, Dict
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from .base import BaseTool, ToolMetadata


class WebSearchTool(BaseTool):
    """Search overseas first, then use a mainland China search source if needed."""

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="web-search",
            display_name="实时网络搜索",
            description="优先使用海外搜索源；失败或无结果时使用中国境内搜索源，返回来源和检索时间",
            category="network",
            version="2.1.0",
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "已由 LLM 改写的搜索词", "required": True},
                    "max_results": {"type": "integer", "default": 5, "required": False},
                    "region": {"type": "string", "default": "cn-zh", "required": False},
                },
            },
            returns={"type": "object", "properties": {"results": {"type": "array"}}},
            risk_level="low",
            requires_approval=False,
            timeout=30,
        )

    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        query = str(params.get("query", "")).strip()
        max_results = max(1, min(int(params.get("max_results", 5)), 10))
        if not query:
            return {"success": False, "error": {"code": "InvalidQuery", "message": "搜索词为空"}}

        started = time.monotonic()
        attempts = []
        for provider, search, args, timeout in (
            ("duckduckgo", self._search, (query, max_results, params.get("region", "cn-zh")), 8),
            ("360-search", self._search_domestic, (query, max_results), 15),
        ):
            try:
                results = await asyncio.wait_for(asyncio.to_thread(search, *args), timeout=timeout)
                if not results:
                    attempts.append({"provider": provider, "error": "无搜索结果"})
                    continue
                return {
                    "success": True,
                    "provider": provider,
                    "is_live": True,
                    "searched_at": datetime.now(timezone.utc).isoformat(),
                    "query": query,
                    "results": results,
                    "total_results": len(results),
                    "search_time": round(time.monotonic() - started, 3),
                    "attempts": attempts,
                }
            except asyncio.TimeoutError:
                attempts.append({"provider": provider, "error": "搜索超时"})
            except ImportError as exc:
                attempts.append({"provider": provider, "error": f"搜索依赖未安装: {exc}"})
            except Exception as exc:
                attempts.append({"provider": provider, "error": str(exc)})

        timed_out = any(attempt["error"] == "搜索超时" for attempt in attempts)
        missing_dependency = any("搜索依赖未安装" in attempt["error"] for attempt in attempts)
        code = "SearchTimeout" if timed_out else "SearchDependencyMissing" if missing_dependency else "SearchError"
        return {
            "success": False,
            "error": {"code": code, "message": "海外及境内搜索源均未返回可用结果", "attempts": attempts},
        }

    @staticmethod
    def _search(query: str, max_results: int, region: str) -> list[Dict[str, Any]]:
        from ddgs import DDGS

        rows = []
        with DDGS(timeout=6) as client:
            for row in client.text(query, region=region, safesearch="moderate", max_results=max_results, backend="duckduckgo"):
                rows.append({
                    "title": row.get("title", ""),
                    "url": row.get("href", "") or row.get("url", ""),
                    "snippet": row.get("body", "") or row.get("snippet", ""),
                })
        return rows

    @staticmethod
    def _search_domestic(query: str, max_results: int) -> list[Dict[str, Any]]:
        from lxml import html

        url = "https://www.so.com/s?" + urlencode({"q": query})
        request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urlopen(request, timeout=12) as response:
            if urlparse(response.url).hostname != "www.so.com":
                raise ValueError("境内搜索源返回了非搜索结果页面")
            page = response.read(2_000_001)
        if len(page) > 2_000_000:
            raise ValueError("境内搜索页面超过大小限制")
        tree = html.fromstring(page)
        if "安全验证" in tree.xpath("string(//title)"):
            raise ValueError("境内搜索源要求安全验证")

        rows = []
        for result in tree.xpath('//*[@data-result-type="normal" or @data-result-type="richsum"]'):
            anchors = result.xpath('.//h3//a[@href]')
            if not anchors:
                continue
            anchor = anchors[0]
            target = anchor.get("data-mdurl") or anchor.get("href", "")
            parsed = urlparse(target)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                continue
            title = " ".join(" ".join(anchor.itertext()).split())
            if not title:
                continue
            snippets = result.xpath('.//p[not(contains(@class,"feedback"))]')
            snippet = " ".join(" ".join(snippets[0].itertext()).split()) if snippets else ""
            rows.append({"title": title, "url": target, "snippet": snippet})
            if len(rows) >= max_results:
                break
        return rows

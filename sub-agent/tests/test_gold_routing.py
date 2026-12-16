import unittest
from unittest.mock import patch, AsyncMock

from agent.core.task_planner import TaskPlanner
from agent.tools.registry import ToolRegistry
from agent.tools.market_quotes import MarketQuotesTool


class GoldRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_gold_request_uses_dedicated_tool(self):
        registry = ToolRegistry()
        registry.register(MarketQuotesTool())
        planner = TaskPlanner(registry)
        with patch.dict('os.environ', {'LLM_API_KEY': ''}):
            plan = await planner.create_plan('session', '今日黄金价格', {'intent_type': 'query'}, 'craft')
        self.assertEqual(len(plan.tasks), 1)
        self.assertEqual(plan.tasks[0].tool, 'market-quotes')
        self.assertEqual(plan.tasks[0].params['query'], '今日黄金价格')

    async def test_non_gold_search_keeps_search_route(self):
        planner = TaskPlanner(ToolRegistry())
        with patch.dict('os.environ', {'LLM_API_KEY': ''}):
            plan = await planner.create_plan('session', '最新天气情况以外的新闻', {'intent_type': 'query'}, 'craft')
        self.assertEqual(plan.tasks[0].tool, 'web-search')

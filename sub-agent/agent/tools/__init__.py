"""
工具模块
"""

from .base import BaseTool, ToolMetadata
from .registry import ToolRegistry
from .read import ReadTool
from .write import WriteTool
from .web_search import WebSearchTool
from .web_fetch import WebFetchTool
from .tool_search import ToolSearchTool
from .bash import BashTool
from .execute import ExecuteTool
from .gold_quote import GoldQuoteTool
from .market_quotes import MarketQuotesTool
from .present_files import PresentFilesTool


def create_default_tool_registry() -> ToolRegistry:
    """Build the tool set shared by both API entry points."""
    registry = ToolRegistry()
    for tool in (
        ReadTool(),
        WriteTool(),
        WebSearchTool(),
        WebFetchTool(),
        BashTool(),
        ExecuteTool(),
        PresentFilesTool(),
        GoldQuoteTool(),
        MarketQuotesTool(),
    ):
        registry.register(tool)
    registry.register(ToolSearchTool(registry=registry))
    return registry

__all__ = [
    "BaseTool",
    "ToolMetadata",
    "ToolRegistry",
    "ReadTool",
    "WriteTool",
    "WebSearchTool",
    "WebFetchTool",
    "ToolSearchTool",
    "BashTool",
    "ExecuteTool",
    "GoldQuoteTool",
    "MarketQuotesTool",
    "PresentFilesTool",
    "create_default_tool_registry",
]

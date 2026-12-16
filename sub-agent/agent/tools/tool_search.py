from typing import Dict, Any, Optional
from .base import BaseTool, ToolMetadata
from .registry import ToolRegistry


class ToolSearchTool(BaseTool):
    """工具检索工具"""
    
    def __init__(self, registry: Optional[ToolRegistry] = None):
        super().__init__()
        self.registry = registry
    
    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="tool-search",
            display_name="工具检索",
            description="在工具注册中心搜索合适的工具",
            category="meta",
            version="1.0.0",
            parameters={
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "自然语言描述需求",
                        "required": True
                    },
                    "category": {
                        "type": "string",
                        "description": "工具分类",
                        "required": False
                    },
                    "max_results": {
                        "type": "integer",
                        "default": 5,
                        "required": False
                    }
                }
            },
            returns={
                "type": "object",
                "properties": {
                    "tools": {"type": "array"}
                }
            },
            risk_level="low",
            requires_approval=False,
            timeout=5
        )
    
    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """执行工具检索"""
        if not self.registry:
            return {
                "success": False,
                "error": {
                    "code": "RegistryNotSet",
                    "message": "工具注册中心未设置",
                    "details": {}
                }
            }
        
        query = params.get("query")
        category = params.get("category")
        max_results = params.get("max_results", 100)
        
        try:
            # 如果查询是"所有工具"或为空，返回所有工具
            if not query or query in ["所有工具", "全部工具", "所有", "all"] or any(term in query for term in ["你能做什么", "能做什么", "你的功能", "可用工具", "MCP能力", "MCP工具"]):
                results = self.registry.list_all()[:max_results]
            else:
                results = self.registry.search(query, category)
                # 限制结果数量
                results = results[:max_results]
            
            return {
                "success": True,
                "tools": results,
                "total_count": len(results)
            }
        
        except Exception as e:
            return {
                "success": False,
                "error": {
                    "code": "SearchError",
                    "message": str(e),
                    "details": {}
                }
            }

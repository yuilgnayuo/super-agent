import logging
from typing import Dict, List, Optional
from .base import BaseTool


class ToolRegistry:
    """工具注册中心"""
    
    def __init__(self):
        self._tools: Dict[str, BaseTool] = {}
    
    def register(self, tool: BaseTool) -> None:
        """
        注册工具
        
        Args:
            tool: 工具实例
        """
        tool_name = tool.metadata.name
        if tool_name in self._tools:
            raise ValueError(f"工具 {tool_name} 已存在")
        
        self._tools[tool_name] = tool
        logging.getLogger(__name__).debug("Registered tool %s", tool_name)
    
    def get(self, name: str) -> Optional[BaseTool]:
        """
        获取工具
        
        Args:
            name: 工具名称
            
        Returns:
            工具实例，如果不存在返回 None
        """
        return self._tools.get(name)
    
    def list_all(self) -> List[Dict]:
        """
        列出所有工具
        
        Returns:
            工具元数据列表
        """
        return [
            {
                "name": tool.metadata.name,
                "display_name": tool.metadata.display_name,
                "description": tool.metadata.description,
                "category": tool.metadata.category,
                "risk_level": tool.metadata.risk_level
            }
            for tool in self._tools.values()
        ]
    
    def search(self, query: str, category: Optional[str] = None) -> List[Dict]:
        """
        搜索工具
        
        Args:
            query: 搜索关键词
            category: 工具分类
            
        Returns:
            匹配的工具列表
        """
        results = []
        query_lower = query.lower()
        
        for tool in self._tools.values():
            # 分类过滤
            if category and tool.metadata.category != category:
                continue
            
            # 关键词匹配
            score = 0.0
            if query_lower in tool.metadata.name.lower():
                score += 1.0
            if query_lower in tool.metadata.display_name.lower():
                score += 0.8
            if query_lower in tool.metadata.description.lower():
                score += 0.5
            
            if score > 0:
                results.append({
                    "name": tool.metadata.name,
                    "display_name": tool.metadata.display_name,
                    "description": tool.metadata.description,
                    "match_score": score,
                    "usage_example": f"{tool.metadata.name}({{'param': 'value'}})"
                })
        
        # 按匹配分数排序
        results.sort(key=lambda x: x["match_score"], reverse=True)
        return results
    
    def validate_params(self, tool_name: str, params: Dict) -> tuple[bool, Optional[str]]:
        """
        校验工具参数
        
        Args:
            tool_name: 工具名称
            params: 参数
            
        Returns:
            (是否有效, 错误信息)
        """
        tool = self.get(tool_name)
        if not tool:
            return False, f"工具 {tool_name} 不存在"
        
        return tool.validate_params(params)

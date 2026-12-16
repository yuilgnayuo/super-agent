from abc import ABC, abstractmethod
from typing import Dict, Any, Optional
from pydantic import BaseModel, Field


class ToolMetadata(BaseModel):
    """工具元数据"""
    name: str = Field(..., description="工具名称")
    display_name: str = Field(..., description="显示名称")
    description: str = Field(..., description="工具描述")
    category: str = Field(..., description="工具分类")
    version: str = Field(default="1.0.0", description="版本号")
    
    # 参数定义
    parameters: Dict[str, Any] = Field(default_factory=dict, description="参数 JSON Schema")
    returns: Dict[str, Any] = Field(default_factory=dict, description="返回值 JSON Schema")
    
    # 安全配置
    risk_level: str = Field(default="low", description="风险等级: low/medium/high")
    requires_approval: bool = Field(default=False, description="是否需要用户批准")
    
    # 执行配置
    timeout: int = Field(default=30, description="超时时间（秒）")
    max_retries: int = Field(default=3, description="最大重试次数")
    
    # 权限
    permissions: list = Field(default_factory=list, description="所需权限列表")


class BaseTool(ABC):
    """工具基类"""
    
    def __init__(self):
        self.metadata = self.get_metadata()
    
    @abstractmethod
    def get_metadata(self) -> ToolMetadata:
        """获取工具元数据"""
        pass
    
    @abstractmethod
    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """
        执行工具
        
        Args:
            params: 工具参数
            
        Returns:
            执行结果，格式：
            {
                "success": bool,
                "data": Any,
                "error": Optional[str],
                "metadata": Dict
            }
        """
        pass
    
    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        """
        校验参数
        
        Args:
            params: 待校验的参数
            
        Returns:
            (是否有效, 错误信息)
        """
        # 简单的必填参数检查
        required_params = []
        
        if "properties" in self.metadata.parameters:
            for param_name, param_info in self.metadata.parameters["properties"].items():
                if param_info.get("required", False):
                    required_params.append(param_name)
        
        for param in required_params:
            if param not in params:
                return False, f"缺少必填参数: {param}"
        
        return True, None

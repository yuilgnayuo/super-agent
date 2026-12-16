"""
PresentFilesTool - 交付工具
显式标记任务完成并交付成果
"""

from typing import Dict, Any
from .base import BaseTool, ToolMetadata


class PresentFilesTool(BaseTool):
    """
    交付成果工具
    
    用于明确标记任务完成，并将产物文件和最终结论交付给用户。
    避免"嘴上说完了但没生成实际文件"的幻觉。
    """
    
    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="present-files",
            display_name="交付成果",
            description="将产物文件和最终结论交付给用户，标记任务完成",
            category="delivery",
            parameters={
                "type": "object",
                "properties": {
                    "files": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "交付的文件路径列表"
                    },
                    "summary": {
                        "type": "string",
                        "description": "任务执行摘要"
                    },
                    "conclusion": {
                        "type": "string",
                        "description": "最终结论或关键发现"
                    },
                    "deliverables": {
                        "type": "object",
                        "description": "结构化交付物清单",
                        "additionalProperties": True
                    }
                },
                "required": ["summary"]
            },
            risk_level="low",
            timeout=5
        )
    
    def validate_params(self, params: Dict[str, Any]) -> tuple[bool, str]:
        """验证参数"""
        if not isinstance(params, dict):
            return False, "参数必须是字典"
        
        summary = params.get("summary")
        if not summary or not isinstance(summary, str):
            return False, "summary 必须是非空字符串"
        
        files = params.get("files")
        if files is not None:
            if not isinstance(files, list):
                return False, "files 必须是数组"
            if not all(isinstance(f, str) for f in files):
                return False, "files 数组元素必须是字符串"
        
        conclusion = params.get("conclusion")
        if conclusion is not None and not isinstance(conclusion, str):
            return False, "conclusion 必须是字符串"
        
        return True, ""
    
    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # A manifest alone cannot prove that a file exists.
        return {"success": False, "is_final_delivery": False,
                "error": "请在工作区中使用已批准的 present-files 校验实际产物"}

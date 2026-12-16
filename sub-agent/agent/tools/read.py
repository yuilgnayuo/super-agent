import os
import aiofiles
from typing import Dict, Any
from .base import BaseTool, ToolMetadata


class ReadTool(BaseTool):
    """文件读取工具"""
    
    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="read",
            display_name="文件读取",
            description="读取指定路径的文件内容，支持文本和二进制文件",
            category="file_operation",
            version="1.0.0",
            parameters={
                "type": "object",
                "properties": {
                    "file_path": {
                        "type": "string",
                        "description": "文件绝对路径或相对路径",
                        "required": True
                    },
                    "encoding": {
                        "type": "string",
                        "enum": ["utf-8", "gbk", "binary"],
                        "default": "utf-8",
                        "required": False
                    },
                    "max_size": {
                        "type": "integer",
                        "description": "最大读取字节数，默认 10MB",
                        "default": 10485760,
                        "required": False
                    }
                }
            },
            returns={
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "size": {"type": "integer"},
                    "encoding": {"type": "string"},
                    "last_modified": {"type": "string"}
                }
            },
            risk_level="low",
            requires_approval=False,
            timeout=30
        )
    
    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """执行文件读取"""
        try:
            file_path = params.get("file_path")
            encoding = params.get("encoding", "utf-8")
            max_size = params.get("max_size", 10485760)
            
            # 检查文件是否存在
            if not os.path.exists(file_path):
                return {
                    "success": False,
                    "error": {
                        "code": "FileNotFound",
                        "message": f"文件 {file_path} 不存在",
                        "details": {"path": file_path}
                    }
                }
            
            # 检查文件大小
            file_size = os.path.getsize(file_path)
            if file_size > max_size:
                return {
                    "success": False,
                    "error": {
                        "code": "FileTooLarge",
                        "message": f"文件大小 {file_size} 超过限制 {max_size}",
                        "details": {"size": file_size, "limit": max_size}
                    }
                }
            
            # 读取文件
            if encoding == "binary":
                async with aiofiles.open(file_path, mode='rb') as f:
                    content = await f.read()
                    content = content.hex()  # 转为十六进制字符串
            else:
                async with aiofiles.open(file_path, mode='r', encoding=encoding) as f:
                    content = await f.read()
            
            # 获取文件元数据
            stat = os.stat(file_path)
            last_modified = stat.st_mtime
            
            return {
                "success": True,
                "content": content,
                "metadata": {
                    "size": file_size,
                    "lines": content.count('\n') + 1 if encoding != "binary" else 0,
                    "encoding": encoding,
                    "last_modified": last_modified
                }
            }
        
        except PermissionError:
            return {
                "success": False,
                "error": {
                    "code": "PermissionDenied",
                    "message": "没有读取文件的权限",
                    "details": {"path": file_path}
                }
            }
        
        except UnicodeDecodeError:
            return {
                "success": False,
                "error": {
                    "code": "EncodingError",
                    "message": f"无法使用 {encoding} 编码读取文件",
                    "details": {"encoding": encoding}
                }
            }
        
        except Exception as e:
            return {
                "success": False,
                "error": {
                    "code": "UnknownError",
                    "message": str(e),
                    "details": {}
                }
            }

"""Compatibility adapter for read-only workspace commands, without a shell."""
import asyncio
from pathlib import Path
from typing import Any, Dict
from .base import BaseTool, ToolMetadata


class BashTool(BaseTool):
    COMMANDS = {"ls", "ls -la", "pwd"}

    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="bash",
            display_name="只读目录查询",
            description="仅支持当前工作目录 ls、ls -la 或 pwd",
            category="system",
            version="1.0.0",
            parameters={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "要执行的命令",
                        "required": True
                    },
                }
            },
            returns={
                "type": "object",
                "properties": {
                    "exit_code": {"type": "integer"},
                    "stdout": {"type": "string"},
                    "stderr": {"type": "string"},
                    "execution_time": {"type": "number"}
                }
            },
            risk_level="low",
            requires_approval=False,
            timeout=300
        )
    
    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        command = params.get("command")
        if set(params) != {"command"} or command not in self.COMMANDS:
            raise PermissionError("仅支持当前工作目录的 ls、ls -la 或 pwd")
        output = await asyncio.to_thread(self._list, command)
        return {"success": True, "exit_code": 0, "stdout": output, "stderr": ""}

    @staticmethod
    def _list(command: str) -> str:
        root = Path.cwd()
        if command == "pwd":
            return str(root) + "\n"
        names = sorted(p.name for p in root.iterdir()
                       if command == "ls -la" or not p.name.startswith("."))
        return "".join(name + "\n" for name in names)

"""Registration-only descriptor. A job-bound OfficeTool replaces this in a workspace."""
from .base import BaseTool, ToolMetadata


class ExecuteTool(BaseTool):
    def get_metadata(self):
        from ..office.tools import SPEC
        model, desc = SPEC["execute"]
        return ToolMetadata(name="execute", display_name="execute", category="office",
                            description=desc, parameters=model.model_json_schema(),
                            requires_approval=True, risk_level="high")

    async def execute(self, params):
        raise PermissionError("需要已批准的工作区计划")

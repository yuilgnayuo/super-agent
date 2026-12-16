"""
基础测试
"""
import pytest
import asyncio
from agent.core import IntentRecognizer, ModeSelector, TaskPlanner
from agent.tools import ToolRegistry, ReadTool, WriteTool
from agent.models import SessionMode


class TestIntentRecognizer:
    """测试意图识别"""
    
    @pytest.mark.asyncio
    async def test_question_intent(self):
        """测试问答意图"""
        recognizer = IntentRecognizer()
        result = await recognizer.recognize("什么是 Python？")
        
        assert result["intent_type"] == "question"
        assert result["complexity"] in ["low", "medium"]
    
    @pytest.mark.asyncio
    async def test_task_execution_intent(self):
        """测试任务执行意图"""
        recognizer = IntentRecognizer()
        result = await recognizer.recognize("读取 data.json 文件")
        
        assert result["intent_type"] in ["task_execution", "query"]
        assert "file_path" in result["entities"]


class TestModeSelector:
    """测试模式选择"""
    
    @pytest.mark.asyncio
    async def test_ask_mode_selection(self):
        """测试 Ask 模式选择"""
        selector = ModeSelector()
        intent = {
            "intent_type": "question",
            "complexity": "low"
        }
        
        mode, reason = await selector.select_mode(intent)
        assert mode == SessionMode.ASK
    
    @pytest.mark.asyncio
    async def test_plan_mode_selection(self):
        """测试 Plan 模式选择"""
        selector = ModeSelector()
        intent = {
            "intent_type": "batch_operation",
            "complexity": "high"
        }
        
        mode, reason = await selector.select_mode(intent)
        assert mode == SessionMode.PLAN


class TestToolRegistry:
    """测试工具注册中心"""
    
    def test_register_tool(self):
        """测试工具注册"""
        registry = ToolRegistry()
        tool = ReadTool()
        
        registry.register(tool)
        assert registry.get("read") is not None
    
    def test_search_tool(self):
        """测试工具搜索"""
        registry = ToolRegistry()
        registry.register(ReadTool())
        registry.register(WriteTool())
        
        results = registry.search("读取")
        assert len(results) > 0
        assert results[0]["name"] == "read"


class TestTools:
    """测试工具执行"""
    
    @pytest.mark.asyncio
    async def test_read_tool(self):
        """测试文件读取工具"""
        tool = ReadTool()
        
        # 创建测试文件
        import tempfile
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("test content")
            test_file = f.name
        
        # 执行读取
        result = await tool.execute({"file_path": test_file})
        
        assert result["success"] is True
        assert "test content" in result["content"]
        
        # 清理
        import os
        os.unlink(test_file)
    
    @pytest.mark.asyncio
    async def test_write_tool_requires_workspace(self, tmp_path):
        """No raw host write without a workspace and an approved plan."""
        target = tmp_path / "test_write.txt"
        with pytest.raises(PermissionError):
            await WriteTool().execute({"file_path": str(target), "content": "Hello, World!"})
        assert not target.exists()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])

#!/usr/bin/env python3
"""
快速测试脚本 - 测试各个模块是否正常工作
"""

import asyncio
import sys
import os

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


async def test_intent_recognizer():
    """测试意图识别"""
    print("\n" + "="*50)
    print("测试 1: 意图识别")
    print("="*50)
    
    from agent.core import IntentRecognizer
    
    recognizer = IntentRecognizer()
    
    test_cases = [
        "什么是 Python？",
        "读取 data.json 文件",
        "删除所有 .log 文件",
        "搜索最新的 AI 技术"
    ]
    
    for text in test_cases:
        result = await recognizer.recognize(text)
        print(f"\n输入: {text}")
        print(f"  意图类型: {result['intent_type']}")
        print(f"  复杂度: {result['complexity']}")
        print(f"  实体: {result['entities']}")
        print(f"  置信度: {result['confidence']}")


async def test_mode_selector():
    """测试模式选择"""
    print("\n" + "="*50)
    print("测试 2: 模式选择")
    print("="*50)
    
    from agent.core import ModeSelector
    
    selector = ModeSelector()
    
    test_intents = [
        {"intent_type": "question", "complexity": "low"},
        {"intent_type": "task_execution", "complexity": "medium"},
        {"intent_type": "batch_operation", "complexity": "high"}
    ]
    
    for intent in test_intents:
        mode, reason = await selector.select_mode(intent)
        print(f"\n意图: {intent}")
        print(f"  选择模式: {mode.value}")
        print(f"  原因: {reason}")


async def test_tools():
    """测试工具"""
    print("\n" + "="*50)
    print("测试 3: 工具系统")
    print("="*50)
    
    from agent.tools import (
        ToolRegistry, ReadTool, WriteTool, 
        WebSearchTool, ToolSearchTool, BashTool, ExecuteTool
    )
    
    # 创建注册中心
    registry = ToolRegistry()
    
    # 注册工具
    tools = [
        ReadTool(),
        WriteTool(),
        WebSearchTool(),
        BashTool(),
        ExecuteTool()
    ]
    
    for tool in tools:
        registry.register(tool)
    
    # 列出所有工具
    print(f"\n已注册 {len(registry.list_all())} 个工具:")
    for tool in registry.list_all():
        print(f"  - {tool['name']}: {tool['description']}")
    
    # 测试搜索
    print("\n搜索 '读取' 相关工具:")
    results = registry.search("读取")
    for r in results:
        print(f"  - {r['name']} (匹配分数: {r['match_score']})")


async def test_sse_streamer():
    """测试 SSE 流"""
    print("\n" + "="*50)
    print("测试 4: SSE 流式输出")
    print("="*50)
    
    from agent.core import SSEStreamer
    
    streamer = SSEStreamer("test_session")
    
    # 测试各种事件
    await streamer.emit_thought_chunk("正在处理...", {"mode": "craft"})
    await streamer.emit_message_chunk("这是一条消息", {"status": "completed"}, is_final=True)
    events = streamer.get_all_events()
    assert [event["method"] for event in events] == ["thought_chunk", "message_chunk"]
    assert events[-1]["is_final"]
    for event in events:
        print(f"  - {event['method']}: {event['content']}")


async def test_task_planner():
    """测试任务规划"""
    print("\n" + "="*50)
    print("测试 5: 任务规划")
    print("="*50)
    
    from agent.core import TaskPlanner, IntentRecognizer
    
    planner = TaskPlanner()
    recognizer = IntentRecognizer()
    
    user_input = "读取 data.json 并统计记录数"
    intent = await recognizer.recognize(user_input)
    
    plan = await planner.create_plan("test_session", user_input, intent, "auto")
    
    print(f"\n目标: {plan.goal}")
    print(f"任务数: {len(plan.tasks)}")
    print(f"执行策略: {plan.execution_strategy.value}")
    print(f"预估时间: {plan.estimated_duration}秒")
    print(f"\n任务列表:")
    for task in plan.tasks:
        print(f"  {task.task_id}: {task.description}")
        print(f"    工具: {task.tool}")
        print(f"    风险: {task.risk_level.value}")


async def main():
    """主函数"""
    print("\n" + "🔍 开始测试通用 Agent 基础功能" + "\n")
    
    try:
        await test_intent_recognizer()
        await test_mode_selector()
        await test_tools()
        await test_sse_streamer()
        await test_task_planner()
        
        print("\n" + "="*50)
        print("✅ 所有测试通过！")
        print("="*50)
        print("\n提示: 运行 './start.sh' 或 'python3 -m uvicorn agent.api.main:app --reload' 启动服务")
        print("然后访问: http://localhost:8000/docs\n")
        
        return 0
    
    except Exception as e:
        print("\n" + "="*50)
        print(f"❌ 测试失败: {e}")
        print("="*50)
        import traceback
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    exit_code = asyncio.run(main())
    sys.exit(exit_code)

"""
PER 架构测试脚本
测试 Plan-Execute-Reflect 架构的基本功能
"""

import asyncio
import sys
import os

# 添加项目路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agent.core import PEROrchestrator, SSEStreamer
from agent.tools import ToolRegistry, ReadTool, BashTool, WebSearchTool, ToolSearchTool
from dotenv import load_dotenv

load_dotenv()


async def test_per_basic():
    """测试 PER 基础功能"""
    print("=" * 60)
    print("测试 1: PER 基础功能 - 简单文件操作")
    print("=" * 60)
    
    # 初始化工具注册表
    tool_registry = ToolRegistry()
    tool_registry.register(ReadTool())
    tool_registry.register(BashTool())
    tool_registry.register(WebSearchTool())
    tool_registry.register(ToolSearchTool(registry=tool_registry))
    
    # 创建 PER 协调器
    orchestrator = PEROrchestrator(
        tool_registry=tool_registry,
        max_rounds=3,
        enable_reflection=True
    )
    
    # 创建 SSE 流式器（简化版，打印到控制台）
    class ConsoleStreamer(SSEStreamer):
        async def emit_thought_chunk(self, content, metadata=None):
            print(f"💭 {content}")
            if metadata:
                print(f"   元数据: {metadata}")
        
        async def emit_tool_call(self, tool_id, tool_name, params, task_id):
            print(f"🔧 调用工具: {tool_name}")
            print(f"   参数: {params}")
        
        async def emit_tool_result(self, tool_id, tool_name, result, duration, task_id):
            success = result.get("success", False)
            status = "✅ 成功" if success else "❌ 失败"
            print(f"{status} 工具: {tool_name} (耗时: {duration:.2f}s)")
        
        async def emit_tool_error(self, tool_id, tool_name, error, task_id):
            print(f"❌ 工具错误: {tool_name}")
            print(f"   {error}")
        
        async def emit_message_chunk(self, content, metadata=None, is_final=False):
            if is_final:
                print(f"\n🎯 最终答案:")
                print(f"{content}\n")
    
    streamer = ConsoleStreamer(session_id="test_session")
    
    # 模拟意图
    intent = {
        "intent_type": "task_execution",
        "entities": {},
        "confidence": 0.9
    }
    
    # 测试用例 1: 列出当前目录
    print("\n📋 测试用例: 列出当前目录")
    result = await orchestrator.run(
        session_id="sess_test_001",
        user_input="列出当前目录",
        intent=intent,
        mode="auto",
        streamer=streamer
    )
    
    print(f"\n✅ 测试完成")
    print(f"状态: {result['status']}")
    print(f"总轮次: {result['total_rounds']}")
    print(f"置信度: {result.get('confidence', 'N/A')}")
    
    # 查看执行历史
    print("\n📊 执行历史:")
    history = orchestrator.get_execution_history()
    for i, record in enumerate(history):
        print(f"  轮次 {record['round']}: "
              f"{record['execution_summary']['tasks_completed']}/{record['execution_summary']['total_tasks']} 成功")
    
    # 查看反思摘要
    print("\n🤔 反思摘要:")
    reflection_summary = orchestrator.get_reflection_summary()
    print(f"  总轮次: {reflection_summary['total_rounds']}")
    for refl in reflection_summary['reflections']:
        print(f"  - 轮次 {refl['round']}: "
              f"目标{'达成' if refl['goal_achieved'] else '未达成'} "
              f"(置信度: {refl['confidence']:.2%})")


async def test_per_multi_round():
    """测试 PER 多轮反思"""
    print("\n" + "=" * 60)
    print("测试 2: PER 多轮反思 - 模拟失败场景")
    print("=" * 60)
    
    # 初始化
    tool_registry = ToolRegistry()
    tool_registry.register(BashTool())
    
    orchestrator = PEROrchestrator(
        tool_registry=tool_registry,
        max_rounds=3,
        enable_reflection=True
    )
    
    class ConsoleStreamer(SSEStreamer):
        async def emit_thought_chunk(self, content, metadata=None):
            print(f"💭 {content}")
        
        async def emit_tool_call(self, tool_id, tool_name, params, task_id):
            print(f"🔧 {tool_name}: {params}")
        
        async def emit_tool_result(self, tool_id, tool_name, result, duration, task_id):
            status = "✅" if result.get("success") else "❌"
            print(f"{status} {tool_name}")
        
        async def emit_tool_error(self, tool_id, tool_name, error, task_id):
            print(f"❌ {tool_name}: {error}")
        
        async def emit_message_chunk(self, content, metadata=None, is_final=False):
            if is_final:
                print(f"\n🎯 {content}\n")
    
    streamer = ConsoleStreamer(session_id="test_session_2")
    
    intent = {
        "intent_type": "question",
        "entities": {},
        "confidence": 0.8
    }
    
    # 这个测试会触发多轮，因为某些命令可能失败
    result = await orchestrator.run(
        session_id="sess_test_002",
        user_input="查看系统信息",
        intent=intent,
        mode="auto",
        streamer=streamer
    )
    
    print(f"✅ 测试完成")
    print(f"状态: {result['status']}")
    print(f"总轮次: {result['total_rounds']}")


async def test_reflection_only():
    """测试纯反思功能"""
    print("\n" + "=" * 60)
    print("测试 3: 反思模块独立测试")
    print("=" * 60)
    
    from agent.core import Reflector
    from agent.models import Plan, Task, TaskStatus, RiskLevel
    
    # 创建反思器
    reflector = Reflector(max_reflection_rounds=3)
    
    # 模拟一个计划
    plan = Plan(
        plan_id="plan_test",
        session_id="sess_test",
        goal="读取并分析文件",
        tasks=[
            Task(
                task_id="task_1",
                session_id="sess_test",
                description="读取文件",
                tool="read",
                params={"file_path": "test.txt"},
                risk_level=RiskLevel.LOW,
                status=TaskStatus.COMPLETED,
                result={"success": True, "content": "文件内容"}
            ),
            Task(
                task_id="task_2",
                session_id="sess_test",
                description="分析数据",
                tool="execute",
                params={"code": "print('分析')"},
                risk_level=RiskLevel.HIGH,
                status=TaskStatus.FAILED,
                error={"message": "权限不足"}
            )
        ]
    )
    
    # 执行摘要
    execution_summary = {
        "total_tasks": 2,
        "tasks_completed": 1,
        "tasks_failed": 1,
        "total_time": 2.5
    }
    
    # 执行反思
    print("\n🤔 开始反思...")
    reflection = await reflector.reflect(
        plan=plan,
        user_goal="读取并分析文件",
        execution_summary=execution_summary,
        round_number=1
    )
    
    print(f"\n📊 反思结果:")
    print(f"  目标达成: {reflection.is_goal_achieved}")
    print(f"  置信度: {reflection.confidence:.2%}")
    print(f"  问题数: {len(reflection.issues)}")
    print(f"  建议数: {len(reflection.suggestions)}")
    print(f"  需要重规划: {reflection.should_replan}")
    
    if reflection.issues:
        print(f"\n⚠️ 发现的问题:")
        for issue in reflection.issues:
            print(f"  - {issue.get('task_id', 'plan')}: {issue['description']}")
    
    if reflection.suggestions:
        print(f"\n💡 改进建议:")
        for suggestion in reflection.suggestions:
            print(f"  - {suggestion}")


async def main():
    """运行所有测试"""
    print("🚀 开始 PER 架构测试\n")
    
    try:
        # 测试 1: 基础功能
        await test_per_basic()
        
        # 测试 2: 多轮反思
        # await test_per_multi_round()
        
        # 测试 3: 纯反思
        await test_reflection_only()
        
        print("\n" + "=" * 60)
        print("✅ 所有测试完成！")
        print("=" * 60)
        
    except Exception as e:
        print(f"\n❌ 测试失败: {e}")
        import traceback
        traceback.print_exc()


if __name__ == "__main__":
    asyncio.run(main())

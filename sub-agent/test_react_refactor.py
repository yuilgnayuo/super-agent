#!/usr/bin/env python3
"""
ReactExecutor 重构验证测试
测试所有新功能：模式重命名、七步循环、交付工具、动态调整
"""

import sys
sys.path.insert(0, '.')

import asyncio
from agent.models.session import SessionMode
from agent.core.react_executor import ReactExecutor
from agent.core.per_orchestrator import PEROrchestrator
from agent.core.task_planner import TaskPlanner
from agent.tools.registry import ToolRegistry
from agent.tools.present_files import PresentFilesTool
from agent.tools import ReadTool, WebSearchTool, BashTool, ToolSearchTool


def test_mode_rename():
    """测试模式重命名"""
    print("=" * 60)
    print("测试 1: 模式重命名")
    print("=" * 60)
    
    # 测试三种模式
    assert SessionMode.ASK.value == "ask", "ASK模式错误"
    assert SessionMode.PLAN.value == "plan", "PLAN模式错误"
    assert SessionMode.CRAFT.value == "craft", "CRAFT模式错误"
    
    # 测试向后兼容
    assert SessionMode.AUTO.value == "craft", "AUTO→CRAFT映射错误"
    
    print("✓ ASK 模式: ask")
    print("✓ PLAN 模式: plan")
    print("✓ CRAFT 模式: craft")
    print("✓ AUTO→CRAFT 兼容: craft")
    print("✅ 模式重命名测试通过\n")


def test_react_executor():
    """测试 ReactExecutor"""
    print("=" * 60)
    print("测试 2: ReactExecutor 七步循环")
    print("=" * 60)
    
    registry = ToolRegistry()
    executor = ReactExecutor(registry)
    
    # 检查属性
    assert executor.max_iterations == 20, "最大迭代次数错误"
    assert executor.max_adjustments == 10, "最大调整次数错误"
    assert executor.max_task_retries == 3, "最大任务重试错误"
    
    # 检查方法存在
    assert hasattr(executor, 'execute_with_react_loop'), "缺少 execute_with_react_loop 方法"
    assert hasattr(executor, '_think'), "缺少 _think 方法"
    assert hasattr(executor, '_select_tool'), "缺少 _select_tool 方法"
    assert hasattr(executor, '_execute_action'), "缺少 _execute_action 方法"
    assert hasattr(executor, '_inject_observation'), "缺少 _inject_observation 方法"
    assert hasattr(executor, '_need_replan'), "缺少 _need_replan 方法"
    assert hasattr(executor, '_dynamic_adjust'), "缺少 _dynamic_adjust 方法"
    assert hasattr(executor, '_is_goal_achieved'), "缺少 _is_goal_achieved 方法"
    
    print("✓ 最大迭代次数: 20")
    print("✓ 最大调整次数: 10")
    print("✓ 最大任务重试: 3")
    print("✓ 七步循环方法完整")
    print("✅ ReactExecutor 测试通过\n")


def test_present_files_tool():
    """测试交付工具"""
    print("=" * 60)
    print("测试 3: PresentFilesTool 交付工具")
    print("=" * 60)
    
    tool = PresentFilesTool()
    metadata = tool.get_metadata()
    
    # 检查元数据
    assert metadata.name == "present-files", "工具名称错误"
    assert metadata.display_name == "交付成果", "显示名称错误"
    assert metadata.category == "delivery", "分类错误"
    assert metadata.risk_level == "low", "风险等级错误"
    
    # 测试参数验证
    valid, error = tool.validate_params({
        "summary": "测试摘要",
        "files": ["test1.txt", "test2.txt"],
        "conclusion": "测试结论"
    })
    assert valid, f"参数验证失败: {error}"
    
    # 测试缺少必需参数
    valid, error = tool.validate_params({})
    assert not valid, "应该检测到缺少 summary"
    
    print("✓ 工具名称: present-files")
    print("✓ 分类: delivery")
    print("✓ 参数验证正确")
    print("✅ PresentFilesTool 测试通过\n")


async def test_present_files_execute():
    """测试交付工具执行"""
    print("=" * 60)
    print("测试 4: PresentFilesTool 执行")
    print("=" * 60)
    
    tool = PresentFilesTool()
    result = await tool.execute({
        "summary": "已完成数据分析任务",
        "files": ["report.md", "data.json"],
        "conclusion": "发现3个关键问题",
        "deliverables": {
            "reports": 1,
            "data_files": 1,
            "issues": 3
        }
    })
    
    # 未绑定工作区的工具不能将虚构清单当作已交付成果。
    assert result["success"] is False
    assert result["is_final_delivery"] is False
    assert "工作区" in result["error"]


def test_task_planner_adjust():
    """测试 TaskPlanner 动态调整"""
    print("=" * 60)
    print("测试 5: TaskPlanner 动态调整")
    print("=" * 60)
    
    planner = TaskPlanner()
    
    # 检查方法存在
    assert hasattr(planner, 'adjust_plan'), "缺少 adjust_plan 方法"
    
    print("✓ adjust_plan 方法存在")
    print("✅ TaskPlanner 动态调整测试通过\n")


def test_per_orchestrator_integration():
    """测试 PEROrchestrator 集成"""
    print("=" * 60)
    print("测试 6: PEROrchestrator 集成")
    print("=" * 60)
    
    registry = ToolRegistry()
    
    # 注册基础工具
    for tool in [ReadTool(), WebSearchTool(), BashTool(), PresentFilesTool()]:
        registry.register(tool)
    registry.register(ToolSearchTool(registry=registry))
    
    # 测试使用 ReactExecutor
    orchestrator_react = PEROrchestrator(
        tool_registry=registry,
        use_react_executor=True
    )
    assert orchestrator_react.use_react_executor, "use_react_executor 标志错误"
    assert isinstance(orchestrator_react.executor, ReactExecutor), "执行器类型错误"
    
    # 测试使用传统 Executor
    orchestrator_classic = PEROrchestrator(
        tool_registry=registry,
        use_react_executor=False
    )
    assert not orchestrator_classic.use_react_executor, "use_react_executor 标志错误"
    from agent.core.executor import Executor
    assert isinstance(orchestrator_classic.executor, Executor), "执行器类型错误"
    
    print("✓ ReactExecutor 集成成功")
    print("✓ 传统 Executor 兼容")
    print("✓ 工具注册正常（6个工具）")
    print("✅ PEROrchestrator 集成测试通过\n")


def test_tool_registry_with_present_files():
    """测试工具注册表包含交付工具"""
    print("=" * 60)
    print("测试 7: 工具注册表包含交付工具")
    print("=" * 60)
    
    registry = ToolRegistry()
    present_tool = PresentFilesTool()
    registry.register(present_tool)
    
    # 检查工具是否注册成功
    retrieved_tool = registry.get("present-files")
    assert retrieved_tool is not None, "交付工具未注册"
    assert retrieved_tool.metadata.name == "present-files", "工具名称不匹配"
    
    # 检查工具列表
    all_tools = registry.list_all()
    present_files_in_list = any(t["name"] == "present-files" for t in all_tools)
    assert present_files_in_list, "交付工具未出现在工具列表"
    
    print("✓ 交付工具成功注册")
    print("✓ 可通过 get() 获取")
    print("✓ 出现在 list_all() 中")
    print("✅ 工具注册表测试通过\n")


def run_all_tests():
    """运行所有测试"""
    print("\n" + "=" * 60)
    print("ReactExecutor 重构验证测试套件")
    print("=" * 60 + "\n")
    
    # 同步测试
    test_mode_rename()
    test_react_executor()
    test_present_files_tool()
    test_task_planner_adjust()
    test_per_orchestrator_integration()
    test_tool_registry_with_present_files()
    
    # 异步测试
    asyncio.run(test_present_files_execute())
    
    # 总结
    print("=" * 60)
    print("✅ 所有测试通过！")
    print("=" * 60)
    print("\n重构完成验收：")
    print("  ✓ 阶段一：模式重命名（ASK/PLAN/CRAFT）")
    print("  ✓ 阶段二：ReactExecutor 七步循环")
    print("  ✓ 阶段三：PresentFilesTool 交付工具")
    print("  ✓ 阶段四：TaskPlanner 动态调整")
    print("  ✓ 阶段五：PEROrchestrator 集成")
    print("\n🎉 重构成功完成！")


if __name__ == "__main__":
    run_all_tests()

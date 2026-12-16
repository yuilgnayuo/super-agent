# Plan-Execute-Reflect (PER) 架构实现文档

## 📋 概述

本项目已成功重构为支持 **Plan-Execute-Reflect (PER)** 架构的 AI Agent 系统。PER 是 ReAct 的增强版本，通过三阶段循环实现更智能、更可靠的任务执行。

## 🏗️ 架构设计

### 核心三阶段

```
用户请求
    ↓
┌─────────────────────────────────────────┐
│  Phase 1: Plan (规划)                   │
│  - 分析用户意图                          │
│  - 拆解为子任务                          │
│  - 识别依赖关系                          │
│  - 评估风险                              │
└─────────────────────────────────────────┘
    ↓
┌─────────────────────────────────────────┐
│  Phase 2: Execute (执行)                │
│  - 按计划执行任务                        │
│  - 支持 ReAct 循环 (Thought-Action-Obs) │
│  - 收集执行结果                          │
│  - 记录失败信息                          │
└─────────────────────────────────────────┘
    ↓
┌─────────────────────────────────────────┐
│  Phase 3: Reflect (反思)                │
│  - 校验目标是否达成                      │
│  - 诊断失败原因                          │
│  - 决定是否重规划                        │
│  - 生成新任务或输出答案                  │
└─────────────────────────────────────────┘
    ↓
   是否需要重规划？
    ├─ 是 → 回到 Phase 1 (最多 N 轮)
    └─ 否 → 输出最终结果
```

## 📁 项目结构

### 新增核心模块

```
agent/
├── core/
│   ├── reflector.py              # 反思模块 (Reflect)
│   ├── per_orchestrator.py       # PER 协调器
│   ├── task_planner_enhanced.py  # 增强的规划器
│   ├── task_planner.py           # 原规划器 (兼容)
│   ├── executor.py               # 执行器 (Execute)
│   └── __init__.py
├── models/
│   ├── reflection.py             # 反思数据模型
│   ├── plan.py                   # 计划模型
│   ├── task.py                   # 任务模型
│   └── __init__.py
└── api/
    ├── main_per.py               # PER 架构 API (新)
    └── main.py                   # 原 API (兼容)
```

## 🎯 核心组件说明

### 1. Reflector (反思模块)

**位置**: `agent/core/reflector.py`

**职责**:
- ✅ 校验执行结果是否满足原始目标
- 🧐 诊断失败原因（参数错误、工具不可用、权限拒绝等）
- 🔁 决定是否需要重新规划
- 💡 生成改进建议和新任务
- 🛑 判断终止条件

**关键方法**:
```python
async def reflect(
    plan: Plan,
    user_goal: str,
    execution_summary: Dict[str, Any],
    round_number: int
) -> ReflectionResult
```

**反思策略**:
- **LLM 反思**: 使用大模型深度分析执行结果（优先）
- **规则反思**: 基于规则的降级方案

### 2. PEROrchestrator (PER 协调器)

**位置**: `agent/core/per_orchestrator.py`

**职责**:
- 统筹完整的 Plan-Execute-Reflect 循环
- 控制最大轮次，避免无限循环
- 集成 SSE 流式反馈
- 记录完整执行历史

**关键特性**:
- 支持多轮反思和重规划（默认最多 3 轮）
- 可配置是否启用反思阶段
- 完整的执行历史记录
- 实时流式进度反馈

### 3. TaskPlanner (增强规划器)

**位置**: `agent/core/task_planner_enhanced.py`

**增强特性**:
- 支持 ReAct 思维链（Thought）生成
- 优先使用 LLM 生成计划
- 支持基于上下文的重规划
- 细粒度的风险评估

### 4. 数据模型

#### Reflection 模型
```python
class Reflection(BaseModel):
    reflection_id: str
    plan_id: str
    round_number: int
    is_goal_achieved: bool       # 目标是否达成
    confidence: float            # 置信度 (0-1)
    issues: List[Issue]          # 问题列表
    suggestions: List[str]       # 改进建议
    should_replan: bool          # 是否需要重规划
    new_tasks: List[Dict]        # 新任务
    final_answer: Optional[str]  # 最终答案
```

#### Issue 模型
```python
class Issue(BaseModel):
    task_id: str
    issue_type: IssueType        # 问题类型
    description: str             # 问题描述
    error_message: Optional[str] # 错误信息
    suggestion: Optional[str]    # 建议
```

**问题类型**:
- `PARAMETER_ERROR`: 参数错误
- `TOOL_UNAVAILABLE`: 工具不可用
- `PERMISSION_DENIED`: 权限拒绝
- `LOGIC_ERROR`: 逻辑错误
- `TIMEOUT`: 超时
- `DEPENDENCY_FAILED`: 依赖失败

## 🚀 使用方式

### 方式 1: 使用新的 PER API (推荐)

启动 PER 架构 API:
```bash
uvicorn agent.api.main_per:app --host 0.0.0.0 --port 8000 --reload
```

创建会话并启用 PER:
```bash
curl -X POST "http://localhost:8000/api/v1/sessions" \
  -H "Content-Type: application/json" \
  -d '{
    "user_input": "分析当前项目的代码结构",
    "enable_per": true,
    "max_per_rounds": 3,
    "enable_reflection": true
  }'
```

### 方式 2: 使用原 API (兼容模式)

```bash
uvicorn agent.api.main:app --host 0.0.0.0 --port 8000 --reload
```

原 API 保持不变，向后兼容。

### 方式 3: 直接使用 PEROrchestrator

```python
from agent.core import PEROrchestrator
from agent.tools import ToolRegistry

# 初始化
tool_registry = ToolRegistry()
orchestrator = PEROrchestrator(
    tool_registry=tool_registry,
    max_rounds=3,
    enable_reflection=True
)

# 运行
result = await orchestrator.run(
    session_id="sess_123",
    user_input="用户请求",
    intent=intent_data,
    mode="auto",
    streamer=streamer
)

# 查看结果
print(f"状态: {result['status']}")
print(f"轮次: {result['total_rounds']}")
print(f"置信度: {result['confidence']}")
```

## 📊 API 端点

### 新增端点

#### GET `/api/v1/sessions/{session_id}/per-stats`
获取 PER 架构执行统计

**响应示例**:
```json
{
  "session_id": "sess_abc123",
  "per_enabled": true,
  "execution_history": [
    {
      "round": 1,
      "plan_id": "plan_def456",
      "execution_summary": {
        "total_tasks": 3,
        "tasks_completed": 2,
        "tasks_failed": 1
      }
    }
  ],
  "reflection_summary": {
    "total_rounds": 2,
    "reflections": [
      {
        "round": 1,
        "goal_achieved": false,
        "confidence": 0.6,
        "should_replan": true
      }
    ]
  }
}
```

### 现有端点增强

#### POST `/api/v1/sessions`
新增 PER 配置参数:
- `enable_per`: 是否启用 PER (默认 true)
- `max_per_rounds`: 最大轮次 (默认 3, 范围 1-10)
- `enable_reflection`: 是否启用反思 (默认 true)

## 🔄 执行流程示例

### 示例 1: 成功场景（单轮）

```
用户: "读取 README.md 文件"

Round 1:
  📋 Plan: 生成 1 个任务
    - Task 1: 读取文件 README.md (工具: read)
  
  ⚡ Execute: 执行任务
    ✓ Task 1: 成功读取文件
  
  🤔 Reflect: 反思结果
    ✓ 目标已达成 (置信度: 95%)
    - 无问题
    - 不需要重规划
  
🎉 最终结果: 成功 (1 轮)
```

### 示例 2: 失败后重规划（多轮）

```
用户: "统计项目中所有 Python 文件的行数"

Round 1:
  📋 Plan: 生成 2 个任务
    - Task 1: 查找所有 .py 文件
    - Task 2: 统计行数
  
  ⚡ Execute: 执行任务
    ✓ Task 1: 成功找到 15 个文件
    ✗ Task 2: 失败 (权限不足)
  
  🤔 Reflect: 反思结果
    ✗ 目标未达成 (置信度: 50%)
    - 问题: 权限拒绝
    - 建议: 使用其他工具
    ✓ 需要重规划

Round 2:
  📋 Plan: 调整计划
    - Task 1: 使用 bash 统计
  
  ⚡ Execute: 执行任务
    ✓ Task 1: 成功统计
  
  🤔 Reflect: 反思结果
    ✓ 目标已达成 (置信度: 85%)
    - 无问题
    - 不需要重规划

🎉 最终结果: 成功 (2 轮)
```

## ⚙️ 配置选项

### 环境变量

保持原有配置，新增:
```bash
# LLM 配置 (用于深度反思)
LLM_API_KEY=your_api_key
LLM_BASE_URL=https://api.example.com/v1
LLM_MODEL=gpt-4
```

### 运行时配置

```python
# PER 协调器配置
orchestrator = PEROrchestrator(
    tool_registry=tool_registry,
    max_rounds=3,              # 最大 PER 轮次
    enable_reflection=True     # 是否启用反思
)
```

## 🎨 特性对比

| 特性 | 原架构 | PER 架构 |
|------|--------|----------|
| 规划阶段 | ✅ 单次规划 | ✅ 多轮规划 |
| 执行阶段 | ✅ 顺序执行 | ✅ ReAct 循环 |
| 反思阶段 | ❌ 无 | ✅ 智能反思 |
| 自动重规划 | ❌ 不支持 | ✅ 支持 |
| 失败诊断 | ⚠️ 基础 | ✅ 深度分析 |
| 置信度评估 | ❌ 无 | ✅ 有 |
| LLM 集成 | ✅ 部分 | ✅ 全面 |
| 执行历史 | ⚠️ 简单 | ✅ 完整 |

## 🔧 扩展点

### 1. 自定义反思策略

```python
class CustomReflector(Reflector):
    async def reflect(self, plan, user_goal, execution_summary, round_number):
        # 自定义反思逻辑
        ...
        return ReflectionResult(...)
```

### 2. 自定义终止条件

```python
orchestrator = PEROrchestrator(...)

# 在 per_orchestrator.py 中修改终止逻辑
if custom_termination_condition():
    break
```

### 3. 集成外部知识库

```python
# 在反思阶段查询外部知识
async def reflect_with_knowledge(self, ...):
    external_knowledge = await query_knowledge_base(user_goal)
    # 结合知识进行反思
    ...
```

## 📈 性能优化

### 1. 减少 LLM 调用

- 使用规则反思作为降级方案
- 缓存常见的反思结果
- 批量处理任务

### 2. 并行执行

```python
plan.execution_strategy = ExecutionStrategy.PARALLEL
```

### 3. 提前终止

- 设置合理的最大轮次
- 使用置信度阈值提前终止

## 🐛 调试

### 查看详细日志

```python
import logging
logging.basicConfig(level=logging.DEBUG)
```

### 获取执行历史

```python
history = orchestrator.get_execution_history()
print(json.dumps(history, indent=2))
```

### 获取反思摘要

```python
summary = orchestrator.get_reflection_summary()
print(json.dumps(summary, indent=2))
```

## 📝 最佳实践

1. **合理设置最大轮次**: 3-5 轮通常足够，避免过多浪费
2. **启用 LLM 反思**: 获得更智能的诊断和建议
3. **监控置信度**: 低置信度可能需要人工介入
4. **记录执行历史**: 用于调试和优化
5. **渐进式启用**: 先在非关键场景测试

## 🔗 相关资源

- [ReAct 论文](https://arxiv.org/abs/2210.03622)
- [PER 架构设计文档](./docs/Plan-Execute-Reflect%20架构.md)
- [HuggingFace Smolagents](https://github.com/huggingface/smolagents)

## 📄 许可

保持原项目许可不变。

## 🤝 贡献

欢迎提交 Issue 和 Pull Request！

---

**重构完成时间**: 2026-11-03  
**架构版本**: PER v2.0  
**向后兼容**: ✅ 是

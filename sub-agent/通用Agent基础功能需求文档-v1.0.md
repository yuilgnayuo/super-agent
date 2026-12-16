# 通用 Agent 基础功能需求文档 v1.0

## 文档信息

| 项目 | 内容 |
|------|------|
| 文档版本 | v1.0 |
| 创建日期 | 2026-10-26 |
| 文档状态 | 初稿 |
| 适用范围 | 通用 Agent 基础功能 MVP |

---

## 一、项目概述

### 1.1 项目目标

构建一个**轻量级、高可扩展**的通用 Agent 基础框架，支持：
- 三种工作模式：ask（问答）、plan（规划）、auto（自动决策）
- 基础工具集成：文件操作、命令执行、网络搜索、工具检索
- SSE 流式输出：实时返回执行过程和结果
- 工具调用编排：支持串行、并行、条件分支

### 1.2 核心设计原则

1. **简单优先**：MVP 阶段只保留核心能力，避免过度设计
2. **可观测性**：所有执行步骤通过 SSE 流实时输出，方便调试和监控
3. **可扩展性**：工具注册采用插件化设计，便于后续扩展
4. **安全可控**：危险操作需用户确认，所有工具调用可审计

---

## 二、核心功能需求

### 2.1 三种工作模式

#### 2.1.1 Ask 模式（问答模式）

**触发条件：**
- 用户显式指定：`{"mode": "ask"}`
- 自动识别：单轮问答、信息查询、知识问答

**行为特征：**
- 只回答问题，不执行任何写操作或外部调用
- 可调用只读工具：`read`、`web-search`、`tool-search`
- 禁止调用：`write`、`bash`、`execute`
- 响应速度优先，直接返回答案

**输出格式：**
```json
{
  "mode": "ask",
  "status": "completed",
  "answer": "这是回答内容...",
  "sources": [
    {"type": "knowledge", "content": "背景知识"},
    {"type": "web", "url": "https://example.com", "title": "搜索结果"}
  ]
}
```

**示例场景：**
```
用户: "什么是 RAG？"
Agent: [Ask 模式] → 直接回答，可能调用 web-search 补充最新信息

用户: "解释一下这段代码"
Agent: [Ask 模式] → 调用 read 读取代码 → 解释
```

---

#### 2.1.2 Plan 模式（规划模式）

**触发条件：**
- 用户显式指定：`{"mode": "plan"}`
- 自动识别：多步骤任务、复杂操作、用户要求"先别执行，给我看看计划"

**行为特征：**
- 不立即执行，先生成详细执行计划
- 计划包含：目标拆解、工具选择、参数预填充、依赖关系、风险提示
- 等待用户确认后，才进入执行阶段
- 执行阶段可切换为 auto 模式

**计划生成流程：**
```
1. 意图识别 → 2. 任务拆解 → 3. 工具选择 → 4. 参数预填充 → 5. 依赖分析 → 6. 生成计划
```

**计划输出格式：**
```json
{
  "mode": "plan",
  "status": "pending_approval",
  "plan": {
    "goal": "用户原始请求描述",
    "tasks": [
      {
        "id": "task_1",
        "description": "读取配置文件",
        "tool": "read",
        "params": {
          "file_path": "/path/to/config.json"
        },
        "dependencies": [],
        "risk_level": "low"
      },
      {
        "id": "task_2",
        "description": "修改配置项",
        "tool": "write",
        "params": {
          "file_path": "/path/to/config.json",
          "content": "{{task_1.result.modified}}"
        },
        "dependencies": ["task_1"],
        "risk_level": "medium",
        "confirmation_required": true
      }
    ],
    "execution_strategy": "sequential",
    "estimated_duration": "10s",
    "risks": [
      "task_2 会修改配置文件，建议备份"
    ]
  }
}
```

**用户交互：**
```json
// 用户确认
{"action": "approve", "plan_id": "plan_xxx"}

// 用户修改
{"action": "modify", "plan_id": "plan_xxx", "changes": {"task_2.params.content": "新内容"}}

// 用户拒绝
{"action": "reject", "plan_id": "plan_xxx", "reason": "不需要修改配置"}
```

**示例场景：**
```
用户: "把项目里所有的 console.log 改成 logger.info"
Agent: [Plan 模式]
  → 生成计划:
    1. 搜索所有 .js/.ts 文件
    2. 找出包含 console.log 的文件
    3. 逐个替换（每个文件单独确认）
  → 等待用户批准
```

---

#### 2.1.3 Auto 模式（自动模式，默认）

**触发条件：**
- 未指定模式时的默认行为
- 根据任务复杂度自动决策

**行为特征：**
- 简单任务直接执行（类似 ask）
- 复杂任务自动生成隐式计划（内部 plan，不展示给用户，但记录日志）
- 中等风险操作：执行前简短告知用户
- 高风险操作：自动切换到 plan 模式，等待确认

**复杂度判断规则：**
| 任务类型 | 复杂度 | 行为 |
|---------|--------|------|
| 单个文件读取/查询 | 低 | 直接执行 |
| 单个文件写入 | 中 | 告知后执行 |
| 批量文件操作 | 高 | 切换 plan 模式 |
| 删除/覆盖操作 | 高 | 切换 plan 模式 |
| 执行 bash 命令 | 高 | 根据命令危险性判断 |
| 调用外部 API | 中 | 告知后执行 |

**内部计划格式（不返回给用户，仅日志）：**
```json
{
  "internal_plan": {
    "complexity": "medium",
    "steps": [
      {"action": "read", "target": "file.txt"},
      {"action": "analyze", "method": "regex"},
      {"action": "write", "target": "file.txt"}
    ],
    "mode_decision": "auto_execute"
  }
}
```

**示例场景：**
```
用户: "读取 data.json 并告诉我有多少条记录"
Agent: [Auto → 直接执行] → read → 分析 → 返回结果

用户: "把这个文件里的日期格式改成 YYYY-MM-DD"
Agent: [Auto → 中等风险] → "我将修改 file.txt 中的日期格式" → 执行

用户: "删除所有 .log 文件"
Agent: [Auto → 高风险 → 切换 Plan] → 生成删除计划 → 等待确认
```

---

### 2.2 工具集成（基础工具集）

#### 2.2.1 工具注册规范

每个工具必须包含以下元数据：

```json
{
  "name": "read",
  "display_name": "文件读取",
  "description": "读取指定路径的文件内容，支持文本和二进制文件",
  "category": "file_operation",
  "version": "1.0.0",
  "parameters": {
    "type": "object",
    "properties": {
      "file_path": {
        "type": "string",
        "description": "文件绝对路径或相对路径",
        "required": true
      },
      "encoding": {
        "type": "string",
        "enum": ["utf-8", "gbk", "binary"],
        "default": "utf-8",
        "required": false
      },
      "max_size": {
        "type": "integer",
        "description": "最大读取字节数，默认 10MB",
        "default": 10485760,
        "required": false
      }
    }
  },
  "returns": {
    "type": "object",
    "properties": {
      "content": {"type": "string"},
      "size": {"type": "integer"},
      "encoding": {"type": "string"},
      "last_modified": {"type": "string", "format": "iso8601"}
    }
  },
  "risk_level": "low",
  "requires_approval": false,
  "timeout": 30,
  "retry": {
    "max_attempts": 3,
    "backoff": "exponential"
  },
  "permissions": ["read:file"]
}
```

---

#### 2.2.2 工具详细定义

##### Tool 1: `read` - 文件读取

**功能：** 读取本地文件内容

**参数：**
```json
{
  "file_path": "string, required",
  "encoding": "string, optional, default=utf-8",
  "line_range": "object, optional, {start: int, end: int}",
  "max_size": "integer, optional, default=10MB"
}
```

**返回：**
```json
{
  "success": true,
  "content": "文件内容...",
  "metadata": {
    "size": 1024,
    "lines": 50,
    "encoding": "utf-8",
    "last_modified": "2026-10-26T10:00:00Z"
  }
}
```

**异常处理：**
- 文件不存在 → `{"error": "FileNotFound", "path": "..."}`
- 权限不足 → `{"error": "PermissionDenied"}`
- 文件过大 → `{"error": "FileTooLarge", "size": 104857600, "limit": 10485760}`
- 编码错误 → 尝试自动检测编码，失败则返回 `{"error": "EncodingError"}`

**使用场景：**
- 读取配置文件
- 查看日志
- 分析代码

---

##### Tool 2: `write` - 文件写入

**功能：** 创建或覆盖文件内容

**参数：**
```json
{
  "file_path": "string, required",
  "content": "string, required",
  "mode": "enum[overwrite, append], default=overwrite",
  "encoding": "string, default=utf-8",
  "create_dirs": "boolean, default=true",
  "backup": "boolean, default=false"
}
```

**返回：**
```json
{
  "success": true,
  "file_path": "/absolute/path/to/file.txt",
  "bytes_written": 2048,
  "backup_path": "/path/to/file.txt.backup_20261026_100000"
}
```

**前置检查：**
- 如果文件已存在且 `backup=true`，先备份
- 如果父目录不存在且 `create_dirs=true`，自动创建
- 如果磁盘空间不足，提前拒绝

**异常处理：**
- 权限不足 → `{"error": "PermissionDenied"}`
- 磁盘空间不足 → `{"error": "DiskFull"}`
- 路径非法 → `{"error": "InvalidPath"}`

**使用场景：**
- 生成代码文件
- 保存处理结果
- 创建配置

---

##### Tool 3: `web-search` - 网络搜索

**功能：** 调用搜索引擎查询信息

**参数：**
```json
{
  "query": "string, required",
  "engine": "enum[google, bing, duckduckgo], default=google",
  "max_results": "integer, default=5, max=20",
  "language": "string, default=zh-CN",
  "date_range": "enum[day, week, month, year, all], default=all"
}
```

**返回：**
```json
{
  "success": true,
  "query": "原始查询词",
  "results": [
    {
      "title": "结果标题",
      "url": "https://example.com",
      "snippet": "摘要内容...",
      "published_date": "2026-10-20",
      "relevance_score": 0.95
    }
  ],
  "total_results": 1580000,
  "search_time": 0.35
}
```

**异常处理：**
- 网络超时 → 自动重试 3 次
- API 限流 → `{"error": "RateLimitExceeded", "retry_after": 60}`
- 无结果 → `{"results": [], "message": "No results found"}`

**使用场景：**
- 补充最新信息
- 查找技术文档
- 验证事实

---

##### Tool 4: `tool-search` - 工具检索

**功能：** 在工具注册中心搜索合适的工具

**参数：**
```json
{
  "query": "string, required, 自然语言描述需求",
  "category": "string, optional, enum[file_operation, network, database, ...]",
  "max_results": "integer, default=5"
}
```

**返回：**
```json
{
  "success": true,
  "tools": [
    {
      "name": "read",
      "display_name": "文件读取",
      "description": "读取文件内容",
      "match_score": 0.92,
      "usage_example": "read({file_path: '/path/to/file.txt'})"
    }
  ]
}
```

**匹配算法：**
- 基于语义相似度（embedding）
- 考虑工具调用频率
- 考虑工具成功率

**使用场景：**
- 用户询问："我想读取 Excel 文件，用什么工具？"
- Agent 内部：不确定用哪个工具时，先搜索

---

##### Tool 5: `bash` - Shell 命令执行

**功能：** 执行 shell 命令

**参数：**
```json
{
  "command": "string, required",
  "cwd": "string, optional, 工作目录",
  "timeout": "integer, default=30, max=300",
  "env": "object, optional, 环境变量",
  "capture_output": "boolean, default=true"
}
```

**返回：**
```json
{
  "success": true,
  "exit_code": 0,
  "stdout": "命令输出...",
  "stderr": "",
  "execution_time": 1.23
}
```

**安全限制：**
- 危险命令需确认：`rm -rf`, `dd`, `mkfs`, `:(){ :|:& };:`
- 禁止命令：`sudo`, `su`, `chmod +s`
- 沙箱模式：可选的 Docker 容器隔离

**异常处理：**
- 命令不存在 → `{"error": "CommandNotFound"}`
- 超时 → 自动 kill 进程
- 非零退出码 → 返回 stderr

**使用场景：**
- 执行构建命令
- 运行脚本
- 系统操作

---

##### Tool 6: `execute` - 代码执行（沙箱）

**功能：** 在隔离环境中执行 Python/JavaScript 代码

**参数：**
```json
{
  "language": "enum[python, javascript, required]",
  "code": "string, required",
  "timeout": "integer, default=10, max=60",
  "dependencies": "array, optional, 需要安装的包",
  "stdin": "string, optional"
}
```

**返回：**
```json
{
  "success": true,
  "stdout": "执行输出...",
  "stderr": "",
  "return_value": "最后表达式的值",
  "execution_time": 0.5,
  "memory_used": 25600
}
```

**沙箱限制：**
- 无网络访问（除非明确允许）
- 文件系统只读（除了 /tmp）
- CPU 限制：1 核
- 内存限制：256MB
- 禁止的模块：`os.system`, `subprocess`, `eval`, `exec`（Python）

**异常处理：**
- 运行时错误 → 返回完整 traceback
- 超时 → `{"error": "ExecutionTimeout"}`
- 内存超限 → `{"error": "MemoryLimitExceeded"}`

**使用场景：**
- 数据分析
- 快速验证算法
- 生成图表

---

### 2.3 工具调用编排

#### 2.3.1 执行策略

**串行执行（Sequential）：**
```json
{
  "strategy": "sequential",
  "tasks": [
    {"tool": "read", "params": {...}},
    {"tool": "execute", "params": {"code": "process({{task_0.result.content}})"}}
  ]
}
```

**并行执行（Parallel）：**
```json
{
  "strategy": "parallel",
  "tasks": [
    {"tool": "web-search", "params": {"query": "A"}},
    {"tool": "web-search", "params": {"query": "B"}},
    {"tool": "web-search", "params": {"query": "C"}}
  ],
  "wait_all": true
}
```

**条件分支（Conditional）：**
```json
{
  "strategy": "conditional",
  "tasks": [
    {
      "tool": "read",
      "params": {"file_path": "config.json"},
      "on_success": "task_2",
      "on_error": "task_3"
    },
    {
      "id": "task_2",
      "tool": "write",
      "condition": "{{task_0.result.content}} contains 'enabled: true'"
    },
    {
      "id": "task_3",
      "tool": "bash",
      "params": {"command": "echo 'fallback'"}
    }
  ]
}
```

#### 2.3.2 参数传递

**变量引用：**
```
{{task_id.result.field_name}}
```

**示例：**
```json
{
  "tasks": [
    {
      "id": "read_config",
      "tool": "read",
      "params": {"file_path": "config.json"}
    },
    {
      "id": "modify_config",
      "tool": "execute",
      "params": {
        "language": "python",
        "code": "import json\nconfig = json.loads('{{read_config.result.content}}')\nconfig['port'] = 8080\nprint(json.dumps(config))"
      }
    },
    {
      "id": "save_config",
      "tool": "write",
      "params": {
        "file_path": "config.json",
        "content": "{{modify_config.result.stdout}}"
      }
    }
  ]
}
```

#### 2.3.3 错误处理策略

**重试机制：**
```json
{
  "tool": "web-search",
  "retry": {
    "max_attempts": 3,
    "backoff": "exponential",
    "retry_on": ["NetworkError", "Timeout"],
    "ignore_on": ["InvalidParams"]
  }
}
```

**降级策略：**
```json
{
  "tool": "web-search",
  "fallback": {
    "tool": "tool-search",
    "params": {"query": "{{original_query}}"}
  }
}
```

**异常捕获：**
```json
{
  "tool": "bash",
  "error_handling": {
    "on_error": "continue",
    "capture_error": true,
    "notify_user": true
  }
}
```

---

## 三、SSE 流式输出协议

### 3.1 SSE 事件类型

| 事件类型 | 说明 | 触发时机 |
|---------|------|---------|
| `session.start` | 会话开始 | Agent 接收到请求 |
| `mode.decision` | 模式决策 | 确定使用哪种模式 |
| `plan.generated` | 计划生成 | Plan 模式生成计划 |
| `plan.approved` | 计划批准 | 用户批准计划 |
| `task.start` | 任务开始 | 开始执行某个子任务 |
| `tool.call` | 工具调用 | 调用工具前 |
| `tool.result` | 工具返回 | 工具执行完成 |
| `tool.error` | 工具错误 | 工具执行失败 |
| `thinking` | 思考过程 | Agent 推理中 |
| `message` | 普通消息 | 向用户展示信息 |
| `progress` | 进度更新 | 长时间任务进度 |
| `session.end` | 会话结束 | 任务完成或终止 |
| `error` | 系统错误 | 发生严重错误 |

---

### 3.2 SSE 消息格式

**基础格式：**
```
event: <event_type>
data: <json_payload>
id: <message_id>

```

**示例：会话开始**
```
event: session.start
data: {"session_id": "sess_abc123", "timestamp": "2026-10-26T10:00:00Z", "mode": "auto"}
id: msg_001

```

---

### 3.3 详细事件定义

#### 3.3.1 `session.start` - 会话开始

```json
{
  "event": "session.start",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:00Z",
    "user_request": "读取 data.json 并统计记录数",
    "mode": null,
    "context": {
      "conversation_id": "conv_xyz",
      "user_id": "user_456"
    }
  }
}
```

---

#### 3.3.2 `mode.decision` - 模式决策

```json
{
  "event": "mode.decision",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:01Z",
    "mode": "auto",
    "reason": "任务复杂度为 low，直接执行",
    "complexity_analysis": {
      "task_count": 2,
      "risk_level": "low",
      "estimated_duration": 3
    }
  }
}
```

---

#### 3.3.3 `plan.generated` - 计划生成

```json
{
  "event": "plan.generated",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:02Z",
    "plan_id": "plan_def789",
    "plan": {
      "goal": "读取 data.json 并统计记录数",
      "tasks": [
        {
          "id": "task_1",
          "description": "读取文件 data.json",
          "tool": "read",
          "params": {"file_path": "data.json"},
          "dependencies": [],
          "risk_level": "low"
        },
        {
          "id": "task_2",
          "description": "解析 JSON 并统计",
          "tool": "execute",
          "params": {
            "language": "python",
            "code": "import json\ndata = json.loads('{{task_1.result.content}}')\nprint(len(data))"
          },
          "dependencies": ["task_1"],
          "risk_level": "low"
        }
      ],
      "execution_strategy": "sequential",
      "estimated_duration": 3
    }
  }
}
```

---

#### 3.3.4 `task.start` - 任务开始

```json
{
  "event": "task.start",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:03Z",
    "task_id": "task_1",
    "description": "读取文件 data.json",
    "tool": "read",
    "params": {"file_path": "data.json"}
  }
}
```

---

#### 3.3.5 `tool.call` - 工具调用

```json
{
  "event": "tool.call",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:03.100Z",
    "task_id": "task_1",
    "tool": "read",
    "params": {
      "file_path": "data.json",
      "encoding": "utf-8"
    },
    "call_id": "call_001"
  }
}
```

---

#### 3.3.6 `tool.result` - 工具返回

```json
{
  "event": "tool.result",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:03.500Z",
    "task_id": "task_1",
    "tool": "read",
    "call_id": "call_001",
    "result": {
      "success": true,
      "content": "[{\"id\": 1, \"name\": \"Alice\"}, {\"id\": 2, \"name\": \"Bob\"}]",
      "metadata": {
        "size": 58,
        "lines": 1,
        "encoding": "utf-8"
      }
    },
    "execution_time": 0.4
  }
}
```

---

#### 3.3.7 `tool.error` - 工具错误

```json
{
  "event": "tool.error",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:03.500Z",
    "task_id": "task_1",
    "tool": "read",
    "call_id": "call_001",
    "error": {
      "code": "FileNotFound",
      "message": "文件 data.json 不存在",
      "details": {
        "path": "/absolute/path/data.json",
        "cwd": "/current/dir"
      }
    },
    "retry": {
      "attempt": 1,
      "max_attempts": 3,
      "next_retry_in": 1.0
    }
  }
}
```

---

#### 3.3.8 `thinking` - 思考过程

```json
{
  "event": "thinking",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:04Z",
    "content": "JSON 解析成功，共有 2 条记录，现在准备返回结果",
    "internal": false
  }
}
```

**注意：** `internal: true` 的 thinking 事件不发送给前端，仅记录日志

---

#### 3.3.9 `message` - 普通消息

```json
{
  "event": "message",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:05Z",
    "content": "文件 data.json 包含 **2 条记录**",
    "format": "markdown",
    "level": "info"
  }
}
```

---

#### 3.3.10 `progress` - 进度更新

```json
{
  "event": "progress",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:04Z",
    "current": 1,
    "total": 2,
    "percentage": 50,
    "message": "正在执行任务 1/2: 读取文件"
  }
}
```

---

#### 3.3.11 `session.end` - 会话结束

```json
{
  "event": "session.end",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:06Z",
    "status": "completed",
    "summary": {
      "tasks_completed": 2,
      "tools_called": 2,
      "total_time": 3.2,
      "final_answer": "文件 data.json 包含 2 条记录"
    }
  }
}
```

**status 枚举：**
- `completed`：成功完成
- `failed`：失败
- `cancelled`：用户取消
- `timeout`：超时

---

#### 3.3.12 `error` - 系统错误

```json
{
  "event": "error",
  "data": {
    "session_id": "sess_abc123",
    "timestamp": "2026-10-26T10:00:05Z",
    "error": {
      "code": "InternalError",
      "message": "工具调用框架异常",
      "details": {
        "traceback": "...",
        "context": "..."
      }
    },
    "recoverable": false
  }
}
```

---

### 3.4 完整流程示例

**用户请求：** "读取 data.json 并统计记录数"

**SSE 流输出：**

```
event: session.start
data: {"session_id":"sess_001","timestamp":"2026-10-26T10:00:00Z","user_request":"读取 data.json 并统计记录数","mode":null}
id: msg_001

event: mode.decision
data: {"session_id":"sess_001","mode":"auto","reason":"任务复杂度为 low，直接执行","complexity_analysis":{"task_count":2,"risk_level":"low","estimated_duration":3}}
id: msg_002

event: task.start
data: {"session_id":"sess_001","task_id":"task_1","description":"读取文件 data.json","tool":"read"}
id: msg_003

event: tool.call
data: {"session_id":"sess_001","task_id":"task_1","tool":"read","params":{"file_path":"data.json"},"call_id":"call_001"}
id: msg_004

event: tool.result
data: {"session_id":"sess_001","task_id":"task_1","tool":"read","call_id":"call_001","result":{"success":true,"content":"[{...}]","metadata":{"size":58}},"execution_time":0.4}
id: msg_005

event: thinking
data: {"session_id":"sess_001","content":"文件读取成功，准备解析 JSON"}
id: msg_006

event: task.start
data: {"session_id":"sess_001","task_id":"task_2","description":"解析 JSON 并统计","tool":"execute"}
id: msg_007

event: tool.call
data: {"session_id":"sess_001","task_id":"task_2","tool":"execute","params":{"language":"python","code":"..."},"call_id":"call_002"}
id: msg_008

event: tool.result
data: {"session_id":"sess_001","task_id":"task_2","tool":"execute","call_id":"call_002","result":{"success":true,"stdout":"2"},"execution_time":0.5}
id: msg_009

event: message
data: {"session_id":"sess_001","content":"文件 data.json 包含 **2 条记录**","format":"markdown","level":"info"}
id: msg_010

event: session.end
data: {"session_id":"sess_001","status":"completed","summary":{"tasks_completed":2,"tools_called":2,"total_time":3.2,"final_answer":"文件 data.json 包含 2 条记录"}}
id: msg_011

```

---

## 四、技术架构设计

### 4.1 系统架构图

```
┌─────────────────────────────────────────────────────────────┐
│                         用户层                               │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐   │
│  │ Web UI   │  │ CLI      │  │ API      │  │ SDK      │   │
│  └─────┬────┘  └─────┬────┘  └─────┬────┘  └─────┬────┘   │
└────────┼─────────────┼─────────────┼─────────────┼─────────┘
         │             │             │             │
         └─────────────┴─────────────┴─────────────┘
                          │ (HTTP/SSE)
         ┌────────────────┴────────────────┐
         │      Agent 核心调度层            │
         │  ┌────────────────────────┐    │
         │  │  意图识别 & 模式选择    │    │
         │  └───────────┬────────────┘    │
         │              │                  │
         │  ┌───────────┴────────────┐    │
         │  │   任务拆解 & 计划生成   │    │
         │  └───────────┬────────────┘    │
         │              │                  │
         │  ┌───────────┴────────────┐    │
         │  │   工具选择 & 编排       │    │
         │  └───────────┬────────────┘    │
         └──────────────┼─────────────────┘
                        │
         ┌──────────────┴─────────────────┐
         │      工具执行层                 │
         │  ┌─────┐ ┌─────┐ ┌──────────┐ │
         │  │ read│ │write│ │web-search│ │
         │  └─────┘ └─────┘ └──────────┘ │
         │  ┌──────────┐ ┌──────┐ ┌─────┐│
         │  │tool-search│ │bash │ │exec │││
         │  └──────────┘ └──────┘ └─────┘│
         └────────────────────────────────┘
                        │
         ┌──────────────┴─────────────────┐
         │      基础设施层                 │
         │  ┌──────┐ ┌──────┐ ┌────────┐ │
         │  │ 日志 │ │ 监控 │ │ 存储   │ │
         │  └──────┘ └──────┘ └────────┘ │
         └────────────────────────────────┘
```

---

### 4.2 核心模块

#### 4.2.1 IntentRecognizer - 意图识别模块

**职责：**
- 识别用户请求类型（问答、查询、执行、多步骤）
- 提取关键实体（文件路径、查询条件、操作对象）
- 判断任务复杂度

**输入：**
```python
{
  "user_input": "读取 data.json 并统计记录数",
  "context": {
    "conversation_history": [...],
    "current_directory": "/project"
  }
}
```

**输出：**
```python
{
  "intent_type": "task_execution",
  "entities": {
    "file_path": "data.json",
    "action": "read_and_analyze"
  },
  "complexity": "low",
  "confidence": 0.95
}
```

---

#### 4.2.2 ModeSelector - 模式选择模块

**职责：**
- 根据意图和复杂度选择模式
- 应用用户偏好（如果用户指定模式）

**决策逻辑：**
```python
def select_mode(intent, complexity, user_mode):
    if user_mode:
        return user_mode
    
    if intent == "question":
        return "ask"
    
    if complexity == "high" or intent == "batch_operation":
        return "plan"
    
    return "auto"
```

---

#### 4.2.3 TaskPlanner - 任务规划模块

**职责：**
- 将复杂任务拆解为子任务
- 识别任务依赖关系
- 生成执行计划

**输入：**
```python
{
  "goal": "读取 data.json 并统计记录数",
  "intent": {...},
  "mode": "auto"
}
```

**输出：**
```python
{
  "tasks": [
    {"id": "task_1", "tool": "read", ...},
    {"id": "task_2", "tool": "execute", "dependencies": ["task_1"], ...}
  ],
  "execution_strategy": "sequential"
}
```

---

#### 4.2.4 ToolRegistry - 工具注册中心

**职责：**
- 管理所有工具的元数据
- 提供工具搜索、匹配功能
- 校验工具参数

**接口：**
```python
class ToolRegistry:
    def register(self, tool: Tool) -> None
    def get(self, name: str) -> Tool
    def search(self, query: str) -> List[Tool]
    def validate_params(self, tool_name: str, params: dict) -> bool
```

---

#### 4.2.5 Executor - 执行器

**职责：**
- 按照执行策略调用工具
- 处理参数传递和变量替换
- 捕获异常并执行重试/降级策略

**接口：**
```python
class Executor:
    async def execute_task(self, task: Task) -> Result
    async def execute_plan(self, plan: Plan) -> FinalResult
    def handle_error(self, error: Error, task: Task) -> Action
```

---

#### 4.2.6 SSEStreamer - 流式输出模块

**职责：**
- 将执行过程实时推送给客户端
- 管理 SSE 连接
- 格式化事件消息

**接口：**
```python
class SSEStreamer:
    async def emit(self, event: str, data: dict) -> None
    async def emit_tool_call(self, tool: str, params: dict) -> None
    async def emit_error(self, error: Error) -> None
    def close(self) -> None
```

---

### 4.3 数据流

```
用户请求
    ↓
IntentRecognizer (意图识别)
    ↓
ModeSelector (模式选择)
    ↓
TaskPlanner (任务规划)
    ↓
[Plan 模式] → 等待用户确认
    ↓
Executor (执行器)
    ↓
ToolRegistry (工具调用)
    ↓
SSEStreamer (实时推送)
    ↓
返回结果
```

---

## 五、API 接口设计

### 5.1 RESTful API

#### 5.1.1 创建会话

**请求：**
```http
POST /api/v1/sessions
Content-Type: application/json

{
  "user_input": "读取 data.json 并统计记录数",
  "mode": "auto",
  "context": {
    "user_id": "user_123",
    "workspace": "/project"
  },
  "config": {
    "stream": true,
    "timeout": 300
  }
}
```

**响应：**
```http
HTTP/1.1 201 Created
Content-Type: application/json

{
  "session_id": "sess_abc123",
  "status": "running",
  "stream_url": "/api/v1/sessions/sess_abc123/stream",
  "created_at": "2026-10-26T10:00:00Z"
}
```

---

#### 5.1.2 获取会话状态

**请求：**
```http
GET /api/v1/sessions/sess_abc123
```

**响应：**
```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "session_id": "sess_abc123",
  "status": "completed",
  "mode": "auto",
  "user_input": "读取 data.json 并统计记录数",
  "result": {
    "final_answer": "文件 data.json 包含 2 条记录",
    "tasks_completed": 2,
    "tools_called": ["read", "execute"],
    "total_time": 3.2
  },
  "created_at": "2026-10-26T10:00:00Z",
  "completed_at": "2026-10-26T10:00:06Z"
}
```

---

#### 5.1.3 批准计划（Plan 模式）

**请求：**
```http
POST /api/v1/sessions/sess_abc123/approve
Content-Type: application/json

{
  "plan_id": "plan_def789",
  "action": "approve",
  "modifications": []
}
```

**响应：**
```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "session_id": "sess_abc123",
  "status": "executing",
  "message": "计划已批准，开始执行"
}
```

---

#### 5.1.4 取消会话

**请求：**
```http
POST /api/v1/sessions/sess_abc123/cancel
```

**响应：**
```http
HTTP/1.1 200 OK
Content-Type: application/json

{
  "session_id": "sess_abc123",
  "status": "cancelled",
  "message": "会话已取消"
}
```

---

### 5.2 SSE 流式接口

**请求：**
```http
GET /api/v1/sessions/sess_abc123/stream
Accept: text/event-stream
```

**响应：**
```http
HTTP/1.1 200 OK
Content-Type: text/event-stream
Cache-Control: no-cache
Connection: keep-alive

event: session.start
data: {"session_id":"sess_abc123",...}
id: msg_001

event: mode.decision
data: {"mode":"auto",...}
id: msg_002

...
```

---

### 5.3 WebSocket 接口（可选）

**连接：**
```javascript
const ws = new WebSocket('ws://api.example.com/v1/ws');

ws.send(JSON.stringify({
  "action": "create_session",
  "data": {
    "user_input": "读取 data.json 并统计记录数",
    "mode": "auto"
  }
}));

ws.onmessage = (event) => {
  const message = JSON.parse(event.data);
  console.log(message);
};
```

**消息格式：**
```json
{
  "type": "event",
  "event": "tool.result",
  "data": {...}
}
```

---

## 六、非功能性需求

### 6.1 性能要求

| 指标 | 目标 | 测量方法 |
|------|------|----------|
| 首次响应时间 | < 500ms | 从接收请求到返回第一个 SSE 事件 |
| 工具调用延迟 | < 2s | read/write 等本地操作 |
| 网络搜索延迟 | < 5s | web-search 平均响应时间 |
| 并发会话数 | 1000+ | 同时运行的会话数 |
| SSE 推送延迟 | < 100ms | 事件生成到客户端接收 |

---

### 6.2 可靠性要求

| 指标 | 目标 |
|------|------|
| 系统可用性 | 99.9% |
| 工具调用成功率 | > 95% |
| 错误恢复时间 | < 5s |
| 数据一致性 | 所有写操作事务性保证 |

---

### 6.3 安全性要求

1. **认证授权**
   - 所有 API 请求必须携带有效 token
   - 支持 API Key、OAuth 2.0
   - 工具调用基于 RBAC 权限控制

2. **沙箱隔离**
   - `bash` 和 `execute` 工具必须在隔离环境中运行
   - 限制文件系统访问范围
   - 限制网络访问（可配置白名单）

3. **审计日志**
   - 记录所有工具调用及其参数
   - 记录所有用户操作
   - 日志保留至少 90 天

4. **敏感信息保护**
   - API Key、密码等敏感信息脱敏
   - 日志中不记录完整敏感信息
   - 支持参数加密传输

---

### 6.4 可维护性要求

1. **日志规范**
   - 结构化日志（JSON 格式）
   - 统一日志级别：DEBUG、INFO、WARN、ERROR
   - 每条日志包含：timestamp、session_id、level、message、context

2. **监控指标**
   - 会话成功率
   - 工具调用成功率
   - 平均响应时间
   - 并发会话数
   - 系统资源使用率

3. **告警规则**
   - 系统可用性 < 99%
   - 工具调用失败率 > 10%
   - 响应时间 > 10s
   - 磁盘使用率 > 90%

---

## 七、测试策略

### 7.1 单元测试

**覆盖率要求：** > 80%

**测试重点：**
- IntentRecognizer：各种用户输入的意图识别准确率
- TaskPlanner：复杂任务拆解正确性
- ToolRegistry：参数校验逻辑
- Executor：错误处理、重试机制

---

### 7.2 集成测试

**测试场景：**
1. 端到端流程：从用户请求到结果返回
2. 工具调用链路：read → execute → write
3. 异常场景：工具超时、网络错误、文件不存在
4. Plan 模式：计划生成 → 用户确认 → 执行

---

### 7.3 性能测试

**测试指标：**
- 并发 100 会话，平均响应时间 < 3s
- 并发 1000 会话，系统不崩溃
- 长时间运行（24 小时）无内存泄漏

---

### 7.4 安全测试

**测试项：**
- SQL 注入测试（如果有数据库操作）
- 命令注入测试（bash 工具）
- 路径遍历测试（read/write 工具）
- 权限绕过测试

---

## 八、部署方案

### 8.1 技术栈

| 组件 | 技术选型 |
|------|---------|
| 后端框架 | FastAPI / Flask |
| 异步任务 | asyncio / Celery |
| 消息队列 | Redis / RabbitMQ |
| 数据库 | PostgreSQL（会话存储）|
| 缓存 | Redis |
| 日志 | ELK Stack / Loki |
| 监控 | Prometheus + Grafana |
| 容器化 | Docker + Docker Compose |

---

### 8.2 部署架构

```
┌────────────┐
│   Nginx    │ (负载均衡 + SSL)
└──────┬─────┘
       │
   ┌───┴────┬────────┬────────┐
   │        │        │        │
┌──▼───┐ ┌─▼────┐ ┌─▼────┐ ┌─▼────┐
│Agent │ │Agent │ │Agent │ │Agent │
│ API  │ │ API  │ │ API  │ │ API  │
└──┬───┘ └──┬───┘ └──┬───┘ └──┬───┘
   │        │        │        │
   └────────┴────────┴────────┘
            │
   ┌────────┴────────┐
   │                 │
┌──▼────────┐ ┌─────▼────┐
│  Redis    │ │PostgreSQL│
│  (缓存)   │ │  (存储)  │
└───────────┘ └──────────┘
```

---

### 8.3 Docker 部署

**docker-compose.yml：**
```yaml
version: '3.8'

services:
  agent-api:
    build: .
    ports:
      - "8000:8000"
    environment:
      - DATABASE_URL=postgresql://user:pass@postgres:5432/agent
      - REDIS_URL=redis://redis:6379/0
    depends_on:
      - postgres
      - redis
    volumes:
      - ./workspace:/workspace
    deploy:
      replicas: 4
      resources:
        limits:
          cpus: '1'
          memory: 1G

  postgres:
    image: postgres:15
    environment:
      - POSTGRES_USER=user
      - POSTGRES_PASSWORD=pass
      - POSTGRES_DB=agent
    volumes:
      - postgres_data:/var/lib/postgresql/data

  redis:
    image: redis:7
    volumes:
      - redis_data:/data

  nginx:
    image: nginx:alpine
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./nginx.conf:/etc/nginx/nginx.conf
    depends_on:
      - agent-api

volumes:
  postgres_data:
  redis_data:
```

---

## 九、项目实施计划

### 9.1 阶段划分

#### 第一阶段：核心框架（2 周）

**任务：**
- [ ] IntentRecognizer 实现
- [ ] ModeSelector 实现
- [ ] TaskPlanner 基础版
- [ ] ToolRegistry 实现
- [ ] Executor 基础版（串行执行）
- [ ] SSEStreamer 实现

**交付物：**
- 可运行的 MVP，支持 ask 和 auto 模式
- 集成 read、write 两个工具
- SSE 流式输出

---

#### 第二阶段：工具集成（1 周）

**任务：**
- [ ] 实现 web-search 工具
- [ ] 实现 tool-search 工具
- [ ] 实现 bash 工具（含安全限制）
- [ ] 实现 execute 工具（沙箱）
- [ ] 工具参数校验
- [ ] 工具错误处理

**交付物：**
- 6 个基础工具全部可用
- 工具调用成功率 > 90%

---

#### 第三阶段：Plan 模式（1 周）

**任务：**
- [ ] 计划生成逻辑
- [ ] 用户确认流程
- [ ] 计划修改功能
- [ ] Plan → Auto 模式切换

**交付物：**
- Plan 模式完整可用
- 支持复杂任务拆解

---

#### 第四阶段：高级特性（2 周）

**任务：**
- [ ] 并行执行
- [ ] 条件分支
- [ ] 异常重试机制
- [ ] 参数传递优化
- [ ] 性能优化

**交付物：**
- 支持复杂编排逻辑
- 性能指标达标

---

#### 第五阶段：测试与文档（1 周）

**任务：**
- [ ] 单元测试覆盖率 > 80%
- [ ] 集成测试
- [ ] 性能测试
- [ ] 安全测试
- [ ] 用户文档
- [ ] API 文档

**交付物：**
- 完整测试报告
- 用户手册
- 开发者文档

---

### 9.2 里程碑

| 里程碑 | 日期 | 交付内容 |
|--------|------|----------|
| M1: MVP | Week 2 | 核心框架 + 2 个工具 |
| M2: 工具完备 | Week 3 | 6 个工具全部可用 |
| M3: Plan 模式 | Week 4 | 三种模式全部可用 |
| M4: 高级特性 | Week 6 | 并行、条件、重试 |
| M5: 发布 | Week 7 | 测试完成，正式发布 |

---

## 十、风险管理

### 10.1 技术风险

| 风险 | 影响 | 概率 | 缓解措施 |
|------|------|------|----------|
| LLM 能力不足 | 高 | 中 | 使用 GPT-4 级别模型，准备备用 prompt |
| 工具调用延迟 | 中 | 高 | 设置合理超时，实现异步调用 |
| 沙箱逃逸 | 高 | 低 | 使用成熟的沙箱方案（Docker/gVisor）|
| SSE 连接不稳定 | 中 | 中 | 实现断线重连，支持 WebSocket 降级 |

---

### 10.2 业务风险

| 风险 | 影响 | 概率 | 缓解措施 |
|------|------|------|----------|
| 用户体验不佳 | 高 | 中 | 充分测试，收集用户反馈 |
| 安全漏洞 | 高 | 低 | 安全测试，定期审计 |
| 成本超支 | 中 | 中 | 控制 LLM 调用次数，优化提示词 |

---

## 十一、成功指标

### 11.1 技术指标

- 系统可用性：> 99.9%
- 平均响应时间：< 3s
- 工具调用成功率：> 95%
- 单元测试覆盖率：> 80%

### 11.2 业务指标

- 用户满意度：> 4.0/5.0
- 任务完成率：> 85%
- 日活跃用户数：> 100（第一个月）
- 用户留存率：> 60%（7 天）

---

## 附录

### A. 术语表

| 术语 | 定义 |
|------|------|
| Agent | 智能代理，能理解用户意图并自动执行任务 |
| Tool | 工具，Agent 调用的原子能力单元 |
| Task | 任务，用户请求拆解后的子目标 |
| Plan | 计划，任务执行的详细步骤 |
| SSE | Server-Sent Events，服务器推送技术 |
| Sandbox | 沙箱，隔离的代码执行环境 |

---

### B. 参考资料

1. **ReAct 论文：** https://arxiv.org/abs/2210.03629
2. **LangChain 文档：** https://python.langchain.com/
3. **SSE 规范：** https://html.spec.whatwg.org/multipage/server-sent-events.html
4. **OpenAI Function Calling：** https://platform.openai.com/docs/guides/function-calling

---

### C. 变更记录

| 版本 | 日期 | 变更内容 | 作者 |
|------|------|----------|------|
| v1.0 | 2026-10-26 | 初始版本 | Agent Team |

---

**文档结束**

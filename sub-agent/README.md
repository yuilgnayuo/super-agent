## 第六阶段 · 自主规划、MCP 和成果发布

通过 `team.autonomous` 启用模型拆解与独立复核。支持带附件的澄清、版本化重规划、已完成节点复用、完整数据核对、任务级预算和发布清单。配置、接口与兼容说明见 [第六阶段手册](docs/phase6.md)。

## 真实 GPT 网关验证

在 sub-agent 目录运行 `python -m examples.gpt_gateway verify`，按提示输入密钥即可使用合成数据进行真实调用。启动服务、独立 Worker 与费用配置见 [GPT 网关接入](docs/gpt.md)。

## 第五阶段 · 多 Agent 协作与任务编排

创建工作区任务时传入 `team: {}` 开启团队调度。查看 [配置与恢复手册](docs/team.md) 和 [多部门周报示例](examples/team_demo.py)。

## 第四阶段 · 技能、长期记忆与知识库

工作区支持自动匹配技能、保存报表偏好和业务规则、检索资料并引用来源。查看 [使用手册](docs/library.md) 和 [双会话示例](examples/library_demo.py)。

## 第三阶段 · 工作区与办公文件

已支持工作区、文件版本、WASI Python、Excel 汇总以及成果预览和下载。查看 [工作区操作手册](docs/office.md) 和 [可运行的办公示例](examples/office_demo.py)。

在 sub-agent 目录中安装依赖和固定版本的沙箱镜像。每个 Worker 账号均需安装。Dockerfile 构建时自动安装。

    python -m pip install -r requirements.txt
    python -m agent.office.sandbox install
    python -m uvicorn agent.api.main:app --port 8000

另开终端运行 python examples/office_demo.py。示例不需要模型密钥，验证计划后自动批准固定示例步骤，下载到 office-demo 目录，不覆盖已有文件。

## 第二阶段运行说明

统一入口为 `python -m uvicorn agent.api.main:app`，旧模块 `agent.api.main_per` 仍引用同一应用。HTTP 创建会话后直接入队，Worker 执行任务，SSE 只读取事件。关闭页面不会取消任务。

- 本地单进程不设置 `AGENT_DATABASE_URL` 时，使用用户目录下的 `.super-agent/runtime.db`。SQLite 仅用于单进程开发。
- 多进程将 `AGENT_DATABASE_URL` 设置为 PostgreSQL 连接串，例如 `postgresql://agent:<URL编码后的密码>@localhost:5432/agent`。API 与 Worker 必须连接同一个库。启动时自动创建表和索引，连接失败不会自动降级。
- 默认每个 API 进程自带 1 个 Worker。设置 `AGENT_WORKERS=0` 可仅运行 API，在另一进程执行 `python -m agent.runtime.worker`。独立 Worker 要求 PostgreSQL。
- Compose 需要设置 `AGENT_DB_PASSWORD`，执行 `docker compose up --build -d` 启动 PostgreSQL、API 和独立 Worker。可用 `docker compose up -d --scale worker=2` 增加消费者。
- 断线重连使用 `Last-Event-ID` 请求头或 `?after=事件序号`。分页回放使用 `GET /api/v1/sessions/{session_id}/events?after=0&limit=100`。详见 [持久执行和恢复手册](docs/runtime.md)。

创建会话示例，禁用模型反思和外部 MCP 以便检查本地目录和审批。

    {"user_input":"列出当前项目结构","mode":"plan","enable_per":true,"enable_reflection":false,"use_react_executor":true,"config":{"enabledMcpServers":[]}}

收到待批计划后，向 `POST /api/v1/sessions/{session_id}/approve` 发送 `{"plan_id":"实际计划ID","action":"approve"}`，系统自动重新入队。重规划产生的新计划需要再次批准。用 `POST /api/v1/sessions/{session_id}/cancel` 取消，已提交到外部的操作不会因此撤销。

- 默认启用 PER、ReAct 和反思，纯对话有快速路径。设置 `enable_per=false` 选择单次普通执行。设置 `use_react_executor=false` 在 PER 内使用顺序执行器。
- `partial_success` 表示有部分证据但目标未完全核验。重复计划停止时返回 `stop_reason=no_progress`。任务可用 `required_result_fields` 指定必需的非空顶层结果字段。
- 自定义 MCP 仅允许已逐项批准的 Plan 调用。HTTP 的 bash 只列出虚拟目录，write 和 execute 仅在已批准的工作区内启用。
- 在 sub-agent 目录运行 `python -m pytest -q`。本地不配置模型密钥即可运行离线回归。天气服务使用 MCP 2.x。

---

# 通用 Agent - 基础功能 MVP

一个轻量级、高可扩展的通用 Agent 基础框架。

## 特性

### 三种工作模式
- **Ask 模式**：问答模式，只读操作
- **Plan 模式**：规划模式，生成计划等待用户确认
- **Auto 模式**：自动模式，根据复杂度自动决策

### 六个基础工具
1. **read** - 文件读取
2. **write** - 文件写入
3. **web-search** - 网络搜索
4. **tool-search** - 工具检索
5. **bash** - Shell 命令执行
6. **execute** - 代码执行（WASI Python）

### MCP 集成
- **内置天气服务**：默认启用，支持全球城市实时天气查询
- **可扩展架构**：通过 `config/mcp_servers.json` 配置自定义 MCP 服务
- **安全隔离**：按会话发现工具，自定义 MCP 工具需计划批准

### SSE 流式输出
实时推送执行过程和结果，支持 12 种事件类型。

## 快速开始

### 安装依赖

```bash
pip install -r requirements.txt
```

### 启动服务

```bash
# 方式 1：直接启动
python -m agent.api.main

# 方式 2：使用 uvicorn
uvicorn agent.api.main:app --reload

# 方式 3：使用 Docker
docker-compose up
```

### 访问 API

- API 文档：http://localhost:8000/docs
- 健康检查：http://localhost:8000/
- 工具列表：http://localhost:8000/tools

## 使用示例

### 1. 创建会话

```bash
curl -X POST http://localhost:8000/api/v1/sessions \
  -H "Content-Type: application/json" \
  -d '{
    "user_input": "读取 data.json 并统计记录数",
    "mode": "auto"
  }'
```

响应：
```json
{
  "session_id": "sess_abc123",
  "status": "pending",
  "stream_url": "/api/v1/sessions/sess_abc123/stream",
  "created_at": "2026-10-26T10:00:00Z"
}
```

### 2. 连接 SSE 流

```bash
curl http://localhost:8000/api/v1/sessions/sess_abc123/stream
```

### 3. 查询会话状态

```bash
curl http://localhost:8000/api/v1/sessions/sess_abc123
```

### 4. 天气查询示例

```bash
# 创建天气查询会话
curl -X POST http://localhost:8000/api/v1/sessions \
  -H "Content-Type: application/json" \
  -d '{
    "user_input": "上海天气",
    "enable_per": true
  }'

# 响应包含 session_id，连接 SSE 流查看实时天气数据
```

内置天气服务使用 Open-Meteo API，无需配置密钥即可查询全球城市天气。

## MCP 服务配置

项目通过 `config/mcp_servers.json` 管理 MCP 服务。内置天气服务默认启用。

### 配置格式

```json
{
  "mcpServers": {
    "weather": {
      "transport": "builtin",
      "enabled": true,
      "timeout": 15
    },
    "custom-tool": {
      "transport": "stdio",
      "enabled": true,
      "command": "/absolute/path/to/mcp-server",
      "args": ["--config", "config.json"],
      "env": {},
      "timeout": 30
    }
  }
}
```

### 配置说明

- **transport**: `builtin`（内置）、`stdio`（标准输入输出）、`streamable-http`（HTTP 流）
- **enabled**: 是否启用服务
- **timeout**: 连接和调用超时（秒）
- **command**: stdio 模式的服务可执行文件绝对路径
- **args**: 命令行参数
- **env**: 环境变量（敏感信息不会暴露给 LLM）
- **url**: streamable-http 模式的服务地址

### 安全约束

- MCP 服务**仅可在项目配置文件中定义**，会话请求不能动态启动服务
- 自定义 MCP 工具默认需要 `plan` 模式的计划批准
- 内置天气服务作为只读工具可在 `ask`/`auto` 模式自动调用
- 每个会话按需发现工具，不跨会话共享连接
- 敏感配置（env、密钥）不进入 SSE 流或 LLM 上下文

### 会话级工具选择

创建会话时可通过 `config.enabledMcpServers` 选择要使用的 MCP 服务：

```json
{
  "user_input": "查询天气",
  "config": {
    "enabledMcpServers": ["weather"]
  }
}
```

省略该字段时使用所有已启用的 MCP 服务。

## 项目结构

```
ai-workspace/
├── agent/
│   ├── __init__.py
│   ├── core/                 # 核心模块
│   │   ├── intent_recognizer.py
│   │   ├── mode_selector.py
│   │   ├── task_planner.py
│   │   ├── executor.py
│   │   └── sse_streamer.py
│   ├── tools/                # 工具集
│   │   ├── base.py
│   │   ├── registry.py
│   │   ├── read.py
│   │   ├── write.py
│   │   ├── web_search.py
│   │   ├── tool_search.py
│   │   ├── bash.py
│   │   └── execute.py
│   ├── models/               # 数据模型
│   │   ├── session.py
│   │   ├── task.py
│   │   └── plan.py
│   └── api/                  # API 接口
│       └── main.py
├── tests/                    # 测试
├── requirements.txt
├── docker-compose.yml
├── Dockerfile
└── README.md
```

## API 接口

### 会话管理

- `POST /api/v1/sessions` - 创建会话
- `GET /api/v1/sessions/{session_id}` - 查询会话状态
- `GET /api/v1/sessions/{session_id}/stream` - SSE 流式输出
- `POST /api/v1/sessions/{session_id}/approve` - 批准计划
- `POST /api/v1/sessions/{session_id}/cancel` - 取消会话

### 工具管理

- `GET /tools` - 列出所有工具

## 工作模式说明

### Ask 模式
- 只回答问题，不执行写操作
- 适用场景：信息查询、代码解释、知识问答

### Plan 模式
- 生成详细执行计划
- 等待用户确认后执行
- 适用场景：批量操作、高风险操作、复杂任务

### Auto 模式（默认）
- 根据任务复杂度自动决策
- 简单任务直接执行
- 复杂任务自动切换到 Plan 模式

## 配置

### 环境变量

```bash
# 服务配置
HOST=0.0.0.0
PORT=8000

# 工作目录
WORKSPACE=/workspace

# 日志级别
LOG_LEVEL=INFO
```

## 开发

### 添加新工具

1. 继承 `BaseTool` 类
2. 实现 `get_metadata()` 和 `execute()` 方法
3. 在 `agent/api/main.py` 中注册工具

示例：
```python
from agent.tools.base import BaseTool, ToolMetadata

class MyTool(BaseTool):
    def get_metadata(self) -> ToolMetadata:
        return ToolMetadata(
            name="my-tool",
            display_name="我的工具",
            description="工具描述",
            category="custom",
            risk_level="low"
        )
    
    async def execute(self, params: Dict[str, Any]) -> Dict[str, Any]:
        # 实现工具逻辑
        return {"success": True, "result": "..."}

# 注册工具
tool_registry.register(MyTool())
```

### 运行测试

```bash
pytest tests/
```

## 注意事项

### 安全性
- `bash` 工具有危险命令检查
- `execute` 工具只在获批后使用 WASI Python 沙箱
- 生产环境建议添加认证授权

### 性能
- 通过 PostgreSQL 保存执行状态、检查点和事件，开发可使用单进程 SQLite
- SSE 连接数受服务器限制
- 工具执行有超时保护

## 后续规划

- [x] 添加数据库持久化
- [x] 实现 WASI Python 沙箱
- [ ] 支持 WebSocket
- [ ] 添加认证授权
- [ ] 工具市场
- [ ] 监控面板

## 许可证

MIT

## 贡献

欢迎提交 Issue 和 Pull Request！

## 第七阶段

[多轮分析、跨表对照、Word / PPT / Excel 周报、MCP 服务管理、模型路由与恢复说明](docs/phase7.md)

## 第八阶段

[自主闭环、分级审批、工具幂等、模型故障转移和评测说明](docs/phase8.md)

# 持久执行和恢复手册

## 启动

在 sub-agent 目录安装 requirements.txt。Python 3.11 及以上。首次启动时服务账号需要建表权限。默认开发数据库为用户主目录下的 .super-agent/runtime.db。在多进程、独立 Worker 和多实例部署中使用 PostgreSQL。数据库无法连接时启动会失败，避免写进错误的数据库。

PowerShell 运行示例。连接串中的占位符应换成实际配置，特殊字符需要 URL 编码。API 和每个 Worker 必须得到相同数据库连接、MCP 配置及可访问的工作文件。

    $env:AGENT_DATABASE_URL = "postgresql://agent:<password>@localhost:5432/agent"
    $env:AGENT_WORKERS = "0"
    python -m uvicorn agent.api.main:app

另开终端，配置相同的 AGENT_DATABASE_URL，然后启动独立消费者。

    python -m agent.runtime.worker

也可以仅设置 AGENT_DATABASE_URL，省略 AGENT_WORKERS 和独立消费者。此时 API 进程内自动启动一个消费者。每个独立消费者同时处理一个会话，单个会话内仍可以并行调用工具。

Compose 自动连接 postgres 服务，设置环境变量 AGENT_DB_PASSWORD 后执行 docker compose up --build -d。PostgreSQL 数据保存在 agent-data 命名卷中。API 仅绑定本机 8000 端口。不要将真实凭证明文提交到仓库。删除卷会删除历史记录。

## 数据一致性与生命周期

agent_jobs 每个会话一行，包含执行配置、会话、当前计划、任务结果、PER 轮次、已见计划签名、统计和租约。agent_events 以 job_id 和 seq 组成主键，事件从 1 开始。所有关联使用普通列，应用层校验会话及计划归属。状态、检查点和对应事件同事务提交。事件用于客户端回放，恢复执行依赖快照。

| 当前状态 | 允许的操作 |
| --- | --- |
| pending | Worker 领取，或取消 |
| running | 正常执行、完成、失败、部分成功、等待审批、取消，或租约失效后重新领取 |
| waiting_approval | 提交匹配的 plan_id，通过后重新入队，拒绝或取消则结束 |
| needs_review | 外部调用结果未知，停止自动续跑。人工核对外部系统后取消旧任务，必要时创建新的任务 |
| completed / failed / partial_success / cancelled / timeout | 终态，允许查询和回放。重复取消已取消任务是幂等操作 |

PostgreSQL 使用 FOR UPDATE SKIP LOCKED 领取任务，实例通过随机令牌独占本次执行。默认租约 30 秒，运行时每秒续租，写事件时也会续租。异常退出后，其他 Worker 在租约到期后自动接手。旧令牌过期后不能写入结果。取消在数据库中立即生效，Worker 在下一次写入或心跳时停止。已发出的外部请求无法保证撤回。

检查点精度为步骤。已完成的工具不会再次调用。正在执行的已知只读工具可重试；未知的外部调用转入 needs_review。模型推理、反思和最终答复生成若在中途被打断，可能重新计算并产生模型费用。审批完成后的恢复保留之前的轮次和计划历史。系统不承诺任意外部系统中的操作恰好执行一次。

## HTTP 与 SSE

1. POST /api/v1/sessions 创建会话。返回 pending 和 stream_url，前端无需连接才开始工作。
2. GET /api/v1/sessions/{id} 查询状态、plan_id 和 last_event_id。后者表示服务端最新事件，不代表客户端已消费的位置。
3. GET /api/v1/sessions/{id}/stream 先回放，再追踪最新事件。事件名 data，id 为会话内递增整数。客户端处理成功后保存 id。重连请求头 Last-Event-ID 优先于查询参数 after，均为排他游标。没有游标时从头回放。
4. GET /api/v1/sessions/{id}/events?after=0&limit=100 返回 events、next_cursor、last_id、status。每页 1 至 500 条，下一页使用 next_cursor。无效请求头返回 400，超前游标返回 409。
5. 当前状态已到待批、待核对或终态且事件已读完时关闭流；再次从末尾连接返回 HTTP 204。历史中可包含多个 is_final，例如先待批再批准。审批后携带上次处理的游标重新订阅。客户端应按会话和事件 ID 去重。
6. POST /api/v1/sessions/{id}/approve 请求体包含 plan_id 和 action，取 approve 或 reject。旧计划、重复审批及终态更改会被拒绝。POST /api/v1/sessions/{id}/cancel 显式取消。GET /api/v1/sessions/{id}/per-stats 查询已保存的 PER 统计。

## 运维与验证

- 运行 python -m pytest -q。默认每个相关测试使用独立临时 SQLite 文件。设置 AGENT_TEST_DATABASE_URL 为专用 PostgreSQL 测试库连接串后运行相同命令。测试账号需要创建数据库的权限，测试会创建随机名称的临时数据库并在结束时移除。不要使用生产账号。
- 观察队列积压可执行 SELECT status, count(*) FROM agent_jobs GROUP BY status。若一直 pending，确认有消费者、数据库相同、配置 AGENT_WORKERS 大于零或已启动独立 Worker。
- 工具输入、输出和会话内容会进入数据库。当前未实现用户认证、租户隔离或自动清理历史，请限制 API 和数据库访问并安排备份和保留策略。不要通过 session.config 传入明文凭证。
- 此前仅存在于旧进程内存中的会话不会自动迁移。仅通过 HTTP 入口提交的会话进入持久运行时，直接调用 Python run_session 仍可用于内存测试。

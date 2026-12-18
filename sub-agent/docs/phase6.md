# 第六阶段 · 自主工作区任务

在原来的工作区接口中上传文件，携带工作区令牌和对应的个人记忆密钥。提交 `POST /api/v1/sessions`。模型规划需要在 API 和 Worker 端配置同一型号、网关、密钥、流式开关和每 Token 整数微美元费率。网关接入见 [接入说明](gpt.md)。使用 PostgreSQL 时可指定已存在的 `AGENT_DB_SCHEMA`，例如 db-test。

```json
{
  "workspace_id":"替换为工作区 ID",
  "input_ids":["替换为授权文件 ID"],
  "user_input":"按地区汇总实收，交付 Excel。用 MCP 查华东目标，比较差额。",
  "team":{"autonomous":true,"max_replans":2,"mcp_tools":["mcp:office:lookup_target"]},
  "budget":{"max_tokens":60000,"max_cost_microusd":120000,"timeout_seconds":300}
}
```

自主模式与预设 nodes、steps 互斥。省略 autonomous 时走原有技能或自定义 DAG。自主模式会向模型发送目标、输入文件名、可用工具、选中的设置和澄清内容。审批后分析与语义复核会发送上游结果，可能包含表格预览、报告和 MCP 返回值。使用合成数据进行首次验证。

1. 订阅 `/api/v1/sessions/{id}/stream`。若状态为 `waiting_clarification`，从会话 `result.question` 读取问题及 ID，向 `/api/v1/sessions/{id}/clarify` 提交 `{"question_id":"原 ID","answer":"目标地区为华东","input_ids":[]}`。可补充同一工作区的文件 ID。旧回答不能覆盖新问题。
2. 收到 `waiting_approval` 后核对每个节点、参数、代码、数据范围、外发目标和预算，再调用原 approve 接口。审批与澄清后用 Last-Event-ID 续传。审批等待不占用执行时限，调用额度跨轮累计。
3. 失败或语义审查拒绝时，自动生成修订图并再次请求批准。revisions 给出原因和复用节点。只复用 ID、角色描述、工具、参数、依赖和必要返回字段均匹配且依赖也已复用的成功节点。修订文件使用新文件名。MCP 调用失败不自动重放。出现 needs_review 时先核对外部结果。
4. 最终审查包含独立的源表核对和自主模式的模型复核。模型复核是一次独立请求，默认与规划共用模型。读取表预览被截断时，分析器只传覆盖信息与完整原始数值列合计。涉及分组、去重和过滤时应使用 excel sum，分析节点可直接依赖汇总节点。超范围报告会停止审查。

## MCP

工作区采用双重选择。管理员通过 `AGENT_MCP_CONFIG` 指向仅管理员可写的标准 MCP 配置，通过 `AGENT_MCP_ALLOW` 指定逗号分隔的完整工具名。调用者通过 `team.mcp_tools` 选择子集。支持项目的 builtin、stdio、streamable-http 适配器。工作区不接受用户提供服务器路径或 REST 元数据伪装的 MCP。只开放经确认的只读工具。服务发现发生在计划审批之前，实际调用在批准之后，再核对配置、Schema、参数和审批签名。配置指纹变化应重新创建任务。工具结果上限 64 KiB。

显式 DAG 节点示例为 `{"id":"quota","tool":"mcp","params":{"name":"mcp:office:lookup_target","arguments":{"region":"华东"}}}`。若不指定 agent，调度器根据工具匹配角色。示例服务 `examples.office_mcp` 是本地 stdio 进程，返回固定目标 180 元，不访问业务系统。配置方式见 [QA 示例](../examples/verify_phase6.py)。

## 发布和预算

- 上传文件立即可用。任务生成文件先作为内部草稿，只有本任务可读。成功事务写入 agent_releases。存在 present-files 时按选择的文件交付，否则沿用成功任务输出。列表、预览、下载、新任务输入和知识导入都按发布记录过滤。失败草稿保留以便排障和恢复。历史成功记录首次启动时按原结果清单迁移。
- 统一使用 budget。旧团队请求可继续用 team 内的限额。顶层预算优先；团队需指定费用上限。普通任务默认 100000 Token、300 秒，未设置费用上限时只执行 Token 和时间限制。费用按 TEAM_MICROUSD_PER_TOKEN 估算，未配置费率时普通调用没有真实价格信息。
- 每次模型调用先预留并记录，优先按响应 usage 结算。缺失用量或请求失败保留预扣。供应商上报量可能高于预留，系统按实耗记录并检查任务总限额，无法撤回已发生的费用。模型调用中断且用量未知时暂停，避免自动重复计费。

## 自动返工与人工复核

设置 `team.auto_rework=true` 可授权一次原计划内的分析返工。只有一项符合条件的末端 analyze 且没有下游业务操作时，语义审查拒绝会向它补充审查意见并重算，再独立复审。不会用这个开关重放 MCP 或写入。原计划内的返工消耗同一额度。无法修复时进入图修订和重新审批，max_replans 默认 2。收到澄清时，在请求里给出缺失的具体值；缺文件还需提交文件 ID，仅回答“已上传”无效。

## 验证

在 sub-agent 下执行 `python -m pytest tests/test_phase6.py`。真实环境示例使用独立 API、Worker 与示例 MCP 子进程，需事先设置 QA_HOST、QA_USER、AGENT_DB_SCHEMA，目标库为 qa。运行 `python -m examples.verify_phase6` 后根据提示输入网关密钥和数据库密码。该验收会产生真实用量并保留合成数据，请使用隔离的空闲 QA 环境。脚本只审批限定工具与示例地区参数，会将会话证据和下载结果写入上级目录的验收文件夹。

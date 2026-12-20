# 第八阶段 · 任务闭环、恢复与评测

沿用[第七阶段接口](phase7.md)上传授权文件，并在工作区创建会话。旧请求默认保留人工审批和原有编排。示例中使用合成数据。

```json
{
  "workspace_id":"工作区 ID",
  "input_ids":["销售明细 ID","目标表 ID"],
  "auto_match":false,
  "user_input":"将 sales.csv 的地区、实收与 goals.csv 的地区、目标对照，核对最大缺口，交付 weekly.xlsx 和 weekly.docx。",
  "team":{"autonomous":true,"closed_loop":true,"tiered_approval":true,"auto_rework":true,"analysis_rounds":2,"max_replans":2},
  "budget":{"max_tokens":110000,"max_cost_microusd":330000,"timeout_seconds":500}
}
```

## 验收与审批

- 开启 closed_loop 需要 autonomous。规划器同时提出可检查的 criteria。未提供时保留用户原始目标。系统从目标及首份计划提取交付要求和核心工具，锁定交付清单，修订图不能丢弃。审批事件的 team.contract、risk_levels 和 approval 展示范围。文件名自动识别覆盖以英文、数字、下划线或短横线命名的常用 Office 输出。其他格式依赖交付清单及模型复核。
- 服务端检查任务状态、工具能力、实际草稿与清单、汇总或目标对照的独立核算。模型检查目标和语义标准。全部通过才提交发布记录。result.checks 和 result.contract 可用于审计。
- 风险由服务端的工具类型确定。read、knowledge、review 属低风险，生成文件、分析和选择草稿属中风险，execute、mcp 属高风险。仅当 AGENT_AUTO_READ=1 且请求声明 tiered_approval 时，包含 read 且仅含 read 和 review 的计划可自动批准。其余一律人工审批。自主任务的语义复核仍会向模型发送证据，请仅对允许外发的数据开启自动审批。
- compare 完成后，若存在未达标分组或缺失、零目标，调度器在下游待执行的分析节点前加入一次本地核验，并向最终复核增加依赖。事件 dag_adjusted 记录触发源和目标。只在既有数据依赖路径内增加核验，受 DAG 容量限制。新增外部能力走原有重新规划与审批流程。
- 语义否决可返回 repair_nodes。开启 auto_rework 后，按依赖关系计算所有受影响的下游节点，最多一次沿用原审批的工具和参数重新运行。允许分析、读取、汇总、对照、报告、草稿选择和复核。涉及 MCP、Python、新参数或不支持的操作时回到重规划。未指定时默认从分析节点开始。batch_rework 事件与 result.batch 对应前后计划 ID，未受影响的结果保留。
- 同名草稿重建时，仅能替换当前任务明确记录的未发布旧版本。事务内保留旧文件内容、隔离旧名字，成功才在原名下保存新版本。上传及已发布文件不会被此机制覆盖。若重做相同参数无法解决问题，仍需修改计划。

## 运行控制

在 API 和 Worker 端共享配置。下例沿用已配置的网关，价格仅用于测试。每阶段最多两个备用型号，按顺序尝试。跨审模型池必须互斥。

```json
{"plan":[{"model":"gpt-6.2-sol","rate":1}]}
```

上例填入 TEAM_FALLBACKS，键为 plan、analysis、review 或 cross，格式与 TEAM_MODELS 中单个路由一致。仅团队模型请求在超时、传输中断、408、429 或 5xx 后切换。校验或预算拒绝不会触发切换。未知用量保留预扣，每次尝试单独计量。failover 事件记录型号及异常类型。成功响应检查点可跨 Worker 恢复。

工作区团队的 MCP 实际调用使用数据库回执。以任务、工具、规范化参数和已审批服务指纹为键，同一任务中的相同查询共享一次结果。外部调用前先写入占位，成功后记录响应。Worker 在结果未知时中断会进入 needs_review，不自动重放。此机制不能替第三方系统保证跨任务的严格一次执行。注册工具应以只读查询为主。常规发现、健康检查和非团队 MCP 不计入此配额。

|变量|默认|用途|
|---|---:|---|
|MCP_CALLS_PER_MINUTE|60|同一数据库 schema、同服务名的 60 秒固定窗口额度|
|MCP_FAILURE_THRESHOLD|3|连续失败达到阈值时熔断|
|MCP_COOLDOWN_SECONDS|30|冷却及半开探测租期，成功关闭，失败重新开启|

启动时增建 agent_tool_receipts 和 agent_mcp_limits。未设置数据库外键。工具响应与会话数据按同等敏感级别管理。Worker 租约、非确定模型调用人工确认和 SSE 续传沿用第七阶段。

## 自动化评测

在 sub-agent 下执行 `python -m pytest tests/test_phase8.py`。真实验收执行 `python -m examples.verify_phase8`。仅使用独立空闲 QA 环境，配置 QA_HOST、QA_USER、AGENT_DB_SCHEMA 和可选 QA_PORT。脚本在本次任务的测试 Worker 内模拟第一次规划连接失败，后续使用真实网关；在首次分析检查点提交后终止该进程并启动新 Worker。需要网关密钥、数据库凭据并产生模型费用。

可用 `python -m agent.runtime.evaluation ../验收-第八阶段/manifest.json` 离线重放，返回逐项结果、成功率、已记 Token 与费用，任一失败退出码非零。清单中的 record 是相对路径，文件包含 state 和从第 1 条开始的完整 events。多个案例可放在同一个数组。

```json
[{"record":"job.json","expected":{"status":"completed","closed_loop":true,"events":["dag_adjusted"],"files":["weekly.docx","weekly.xlsx"],"contains":["390"],"max_tokens":110000}}]
```

评测验证记录、账本与预设期望。内容真实性仍需通过源表和独立下载程序核对。单个场景通过不能推算整体成功率。

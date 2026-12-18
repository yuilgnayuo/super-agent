# 第七阶段 · 多轮分析与办公报告

沿用[第六阶段接口](phase6.md)上传文件、审批计划、订阅事件和下载成果。安装 requirements.txt 中的 python-docx 与 python-pptx。API 和 Worker 使用同一配置。新功能通过团队参数启用，不改变默认单轮分析和单模型审查。

## 经营周报

向 POST /api/v1/sessions 提交工作区任务。例如，先上传 sales.csv（地区、实收）与 goals.csv（地区、目标）。

```json
{
  "workspace_id": "工作区 ID",
  "input_ids": ["明细文件 ID", "目标文件 ID"],
  "auto_match": false,
  "user_input": "按地区对照销售实收与目标，复核华东目标，追查最大缺口，交付 Excel 对照表、Word 和 PPT 周报。",
  "team": {
    "autonomous": true,
    "analysis_rounds": 2,
    "cross_review": true,
    "mcp_tools": ["mcp:office:lookup_target"]
  },
  "budget": {"max_tokens": 110000, "max_cost_microusd": 330000, "timeout_seconds": 500}
}
```

模型按授权生成图。节点可采用下列参数。直接指定节点时关闭 autonomous 和 cross_review，并通过 dependencies 声明文件和数据依赖。

|工具|参数示例|语义|
|---|---|---|
|compare|`{"files":["sales.csv","goals.csv"],"group_by":"地区","column":"实收","target":"目标","output":"weekly.xlsx"}`|前面各表为实际明细，最后一表为唯一目标。先按公共键汇总，再按两边全部分组对照。|
|report|`{"files":["weekly.xlsx"],"title":"地区经营周报","output":"weekly.docx"}`|每个节点生成一种简报，PPT 使用 weekly.pptx。|
|analyze|`{"instruction":"比较合计和各地区缺口，提出核查建议","max_tokens":1200}`|直接依赖 compare 和需要的 MCP 结果。|
|present-files|`{"files":["weekly.xlsx","weekly.docx","weekly.pptx"],"summary":"本期周报"}`|依赖三个生成节点，正式发布由服务端在终审通过后提交。|

- 跨 Sheet 时使用 `"files":["经营.xlsx","经营.xlsx","经营.xlsx"],"sheets":["一部","二部","目标"]`。每个实际明细行计入一次，包括负数。不会自动去重。目标缺失时差额和达成率留空，目标为零时仅达成率留空。只有目标的组按零实际展示。重复目标、负目标、无效字段和重复工作表拒绝执行。
- 工作簿提供目标对照、概览、筛选、冻结表头和数据条。Word 提供摘要、缺口提示、重复表头和口径。PPT 提供实际前六组的可编辑图表与每页七组的明细。报告保留两位显示精度。最多 100 组，组名和标题各限 24 字。简报只允许平台生成，预览返回提取文本。报告使用固定模板，模型的业务建议随会话结果返回。
- 每个分析节点由 analysis_rounds 限定 1 至 5 轮。模型可提前结束或要求查看缺口、异常、领先分组、再次复核。初始证据包含汇总及前 20 组，按需查询基于已批准对照表全量扫描，每轮最多附上 10 个匹配分组。SSE 事件 analysis_round 给出轮次和下一步。新增工具或改变计划仍需重新审批。

## 路由和恢复

TEAM_MODELS 是管理员配置的 JSON。支持 plan、analysis、review、cross 四个阶段。未指定阶段沿用 LLM_MODEL 和 TEAM_MICROUSD_PER_TOKEN。下例费率仅演示计量单位，每 Token 整数微美元，部署时应换成实际估算值。

```json
{"analysis":{"model":"gpt-6.2-sol","rate":1},"cross":{"model":"gpt-6.2-sol","rate":1}}
```

LLM_MODEL 例如 gpt-6.2-astra。两个审查阶段必须使用不同模型标识。两次请求各自看到同一份证据，任何否决都会阻止发布。所有型号共用当前网关。通过独立费率、按需证据、精简审查元数据和同任务检查点复用控制成本。预算记录模型、费率、预留和结算，供应商上报量可能超过预留。

Worker 租约失效后接管已审批计划。同任务同计划、同模型、同用途、同轮次、相同提示与上限时复用持久化响应。检查点随任务快照保存，包含报告及模型输出，需要按工作区敏感数据保护。模型调用中断且用量未知时进入 needs_review。核对账单并同意保留预扣后，携工作区凭证 POST /api/v1/sessions/{id}/resume，提交 `{"last_event_id":42,"accept_reserved_cost":true}`，将 42 替换为最新事件号。旧版本和未确认请求会被拒绝。无法确认 MCP 外部执行状态时禁止通过此接口重放。

## MCP 运维

使用 AGENT_MCP_CONFIG 注册服务、AGENT_MCP_ALLOW 许可工具。设置至少 24 字符的随机 AGENT_MCP_ADMIN_TOKEN 和 API、Worker 共享的持久目录 AGENT_MCP_STATE_DIR。通过管理员 Bearer 凭证访问以下接口。

|路径|功能|
|---|---|
|GET /api/v1/admin/mcp|枚举名称、传输方式与启用状态|
|POST /api/v1/admin/mcp/{name}/health|执行工具发现，返回状态、时延和工具名称|
|PUT /api/v1/admin/mcp/{name}|提交 `{"enabled":false}` 暂停后续发现，true 解除暂停|

仅管理已安装的标准 MCP 服务。禁用不会强制终止进行中的外部调用。解除暂停不会越过静态配置的禁用状态。注册和删除由运维修改配置，禁止通过 HTTP 上传启动命令。

## 验收

运行 python -m pytest tests/test_phase7.py。真实联调脚本为 python -m examples.verify_phase7。仅在独立空闲的 QA schema 使用，设置 QA_HOST、QA_USER、AGENT_DB_SCHEMA 并按提示输入凭据。脚本会调用真实付费模型、启动本地 MCP 示例进程，并仅对本轮指定会话在首轮分析保存后中断 Worker。新进程接管后检查复用事件、双模型结果、账本、数据库发布数量、三个下载文件和文本预览。

# 第五阶段 · 多 Agent 协作

在 sub-agent 下安装项目依赖并按 [工作区手册](office.md) 安装 WASI 环境。执行 `python -m examples.team_demo`，示例使用临时 SQLite、内置 Worker 和模拟业务数据，自动审批本地示例计划，向新目录 `team-demo` 写入周报、Excel 和审查 JSON。重复运行前请另存原目录。示例无需模型。

## 自动调度

用工作区 Bearer 令牌和原有个人密钥调用 `POST /api/v1/sessions`，替换下面的工作区和文件 ID。

```json
{
  "user_input": "生成多部门销售周报",
  "workspace_id": "替换为工作区 ID",
  "input_ids": ["华东文件 ID", "华南文件 ID"],
  "skill_params": {"group_by":"城市","column":"实收"},
  "team": {"parallelism":3,"timeout_seconds":300}
}
```

省略 `team` 继续使用原有执行路径。传 `team: {}` 时主调度器按 [技能、偏好和规则](library.md) 解析目标。自动模式支持现有五类技能，未命中返回 422。不能混用显式 steps。销售周报会并行读取各文件和匹配的制度片段，汇总节点按结构化规则处理完整源表，报告节点读取汇总文件，再由审查和交付节点处理。制度正文作为引用，须将需要执行的口径明确录入规则。审批前检查输入文件、团队角色、代码和预算。

## 注册与自定义 DAG

`GET /api/v1/agents` 返回内置角色及能力。可在一次任务的 `team.agents` 注册额外角色，配置随任务存档。工具限于注册的工作区能力、文本分析与审查。下例用作请求中的 `team` 对象，不需要输入文件。

```json
{
  "agents": {"editor":{"description":"编写业务摘要","tools":["write"]}},
  "nodes":[
    {"id":"draft","agent":"editor","tool":"write","params":{"file_path":"摘要.md","content":"# 经营摘要"},"required":["artifact"],"retries":2},
    {"id":"inspect","agent":"reader","tool":"read","dependencies":["draft"],"params":{"file_path":"摘要.md"}},
    {"id":"audit","agent":"reviewer","tool":"review","dependencies":["draft","inspect"]},
    {"id":"deliver","agent":"publisher","tool":"present-files","dependencies":["audit"],"params":{"files":["摘要.md"],"summary":"交付摘要"}}
  ]
}
```

自定义节点使用显式参数，不自动合并技能、知识和偏好。每次最多 32 个自定义节点，单 Worker 会话内并发 1 至 8，默认 4。文件按授权名或上游产物名传递，引用生成文件必须依赖生产者或其后继。禁止循环、未知依赖、覆盖输入和重复输出。调度器自动追加 `final_review`，检查必需字段、文件 ID 和摘要，并按相同统计逻辑重算汇总表。净额为负发出警告。审查不判断文字报告的事实正确性。已写入的工作区文件仍可访问，失败任务不会把它们列入最终交付清单。

## 预算与模型

内置办公和审查节点没有模型费用。需要模型时，配置 Worker 的 `LLM_API_KEY`、`LLM_BASE_URL`，并在 API 端配置 `LLM_MODEL` 和 `TEAM_MICROUSD_PER_TOKEN`（每 Token 的整数微美元，建议按输入、输出中较高单价向上取整）。审批会展示模型和费率。以下节点可添加到上述示例，读取直接上游的预览结果。

```json
{"id":"advice","agent":"advisor","tool":"analyze","dependencies":["inspect"],"params":{"instruction":"找出缺少的数据","max_tokens":512}}
```

在 team 中同时指定 `max_tokens` 和 `max_cost_microusd`，例如 10000 和 100000（0.10 美元）。两者默认均为零。分析节点会向外部服务发送任务目标、指令和直接依赖的结果，文件内容需先经 read 预览。请先确认数据授权。

每次调用前将提示 UTF-8 字节数、256 余量和最大输出之和预留并持久化。按返回的 total_tokens 和配置费率结算，无用量信息或请求异常保留预扣。超出预留则节点失败。该控制基于估算，无法撤回供应商已产生的费用。仅适用于团队分析节点。执行时限从批准后开始调度时算起，包括恢复等待，默认 300 秒。

## 观察和恢复

沿用 [运行接口](runtime.md)。先订阅 `GET /api/v1/sessions/{id}/stream`，检查计划后向 `/api/v1/sessions/{id}/approve` 提交 plan_id 和 action=approve。携带 Last-Event-ID 重连。`data.phase=team` 时按 task_id、agent、event、dependencies 和 budget 更新进度。事件包括 started、reserved、retry、completed、failed 和 skipped。可用同一会话的 /events 回放，最终状态查看 result.nodes、result.budget 和 result.artifacts。

短暂异常按节点指数退避，默认一次重试，上限三次。参数、权限、验收或预算错误直接失败，跳过依赖分支，独立分支继续。租约丢失后复用已完成节点和文件发布回执。模型请求执行中断且结果不确定时会话进入 needs_review，需人工核实后决定是否重新发起，避免重复计费。

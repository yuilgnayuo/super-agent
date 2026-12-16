# 技能、长期记忆与知识库

## 本地验证

按 [工作区操作手册](office.md) 安装依赖并配置服务。在 sub-agent 目录执行以下命令。

```powershell
python -m agent.office.sandbox install
python -m uvicorn agent.api.main:app --port 8000
```

在另一终端执行 `python examples/library_demo.py`。示例会创建工作区，写入测试数据、规则与规范，自动批准两次示例任务，并下载到 `library-demo/`。请使用空的输出目录。第一次完成后显式保存偏好，第二次只传原文件 ID 和“生成销售周报”。检查城市分组、合计 160.00 CNY 和规范引用。内置流程无需模型密钥。独立 Worker 部署见 [运行说明](runtime.md)。

## 访问与共享

下文工作区接口以 `/api/v1/workspaces/{workspace_id}` 为前缀，携带 `Authorization: Bearer <工作区令牌>`。每位用户可另设 32 至 256 字符的随机密钥，创建会话、访问会话和管理个人偏好时保持 `X-Memory-Key` 一致。缺省时使用共享默认偏好。请在客户端安全保管密钥。

同一工作区的规则、技能、知识和文件由成员共享。个人密钥只区分偏好并保护关联会话。需要隔离成果时请分配不同工作区。接入外部模型前应确认允许向其提供任务设置和审批后检索到的资料。

## 配置与复用

以下三个集合均支持 GET 列表与 POST 新增。修改用 `PUT /集合名/{id}?version=1` 并提供完整对象，删除用相同地址的 DELETE。将 1 替换为最新版本，冲突时先重新读取。

### 技能 /skills

```json
{"name":"城市经营例报","base":"weekly-report","keywords":["城市经营例报"],"defaults":{"group_by":"城市","column":"实收"}}
```

可选基础技能包括合并至少两张表的 `merge-tables`、销售汇总 `sales-summary`、生成 Excel 和 Markdown 的 `weekly-report`、文件预览 `preview` 和资料查询 `knowledge-search`。自定义技能通过关键词和默认参数复用基础技能，可用 `enabled` 停用。

### 记忆 /memories

分别提交以下对象，按需用 `applies_to` 限定基础技能。

```json
{"name":"报表偏好","category":"preference","applies_to":"weekly-report","settings":{"group_by":"城市","column":"实收","precision":1,"currency":"CNY","title":"城市经营周报"}}
```

```json
{"name":"销售统计口径","category":"rule","settings":{"deduplicate_by":"单号","exclude_groups":["测试"],"include_refunds":true}}
```

设置按内置默认值、个人偏好、技能预设、本次 `skill_params` 依次覆盖。规则优先。同类记忆中同一字段取值冲突，或显式参数违反规则时返回 409。`note` 仅供参考。汇总和周报支持 `required_columns` 校验、跨表去重、排除分组及负数退款处理。同一去重键对应不同分组或金额时任务报错。周报币种只影响标注，不换算汇率。

也可在技能成功后调用 `POST /api/v1/sessions/{session_id}/remember` 保存选定字段，系统不会自动将对话写成长期偏好。

```json
{"name":"我的周报","category":"preference","fields":["group_by","column","precision","currency","title"]}
```

### 资料 /knowledge

```json
{"name":"销售周报填报规范","text":"销售周报按城市汇总实收，退款计入当期。"}
```

也可用 `artifact_id` 代替 `text`，支持 TXT、Markdown、JSON、CSV 和 XLSX，工作表可用 `sheet` 指定。每份提取文本最多 64000 字符，按 640 字符分片，相邻重叠 80 字符。`GET /knowledge/{id}` 读取正文，`GET /knowledge/search?q=销售周报&limit=3` 检索片段。采用本地中文双字和英文数字词项匹配，适合小型资料库。文件更新后需显式更新知识条目。

## 创建与审查任务

先用 `POST /skills/match` 预览匹配、上下文和步骤。

```json
{"user_input":"生成销售周报","input_ids":["替换为已授权的文件ID"]}
```

向同一请求体添加 `workspace_id` 并提交到 `POST /api/v1/sessions`，按工作区流程审批。系统结合关键词和输入文件筛选技能。候选并列时按 409 提示指定 `skill_id`。`auto_match=false` 可关闭自动选择。未命中时沿用模型规划流程。显式 `steps` 直接执行原有步骤流程，不与 `skill_id`、`skill_params` 或 `knowledge_ids` 混用。

`use_memory=false` 同时关闭偏好和规则，因此规则不能承担权限控制。`use_knowledge=false` 关闭资料检索，也可用 `knowledge_ids` 限定来源。任务最多引用三个片段。`GET /api/v1/sessions/{session_id}/context` 可核对任务创建时保存的设置和来源。修改或删除条目仅影响后续任务，已保存的快照、事件和成果仍然保留。

# GPT 网关接入与验收

在 sub-agent 目录使用以下入口。每条命令交互读取密钥，也可由密钥管理器设置进程变量 WORKBUDDY_GPT_KEY。原来的 .env 和普通启动命令保持原配置。不要把密钥写进命令行、日志或版本库。

- `python -m examples.gpt_gateway verify` 使用临时 SQLite 和内置 Worker 调用真实模型，验证问答、规划后读取合成 CSV、团队分析和预算结算。运行会产生模型用量，脚本只批准示例读取和指定的分析任务。
- `python -m examples.gpt_gateway api` 在本机 8000 端口启动 API。默认使用项目原有存储设置，建议新环境指定独立 AGENT_DATABASE_URL，避免处理其他环境的任务。
- `python -m examples.gpt_gateway worker` 运行独立 PostgreSQL Worker。独立部署时两个进程应使用同一 PostgreSQL 和相同模型配置，API 的 AGENT_WORKERS 设为 0。目标 schema 应在数据库连接层配置，启动入口不会自动选取 QA 库。

入口固定使用 https://hk2.e6t.cn/v1 ，默认选择网关列出的 gpt-6.2-astra。可用 WORKBUDDY_GPT_MODEL 指定其他已开通的模型。自有部署也可直接设置 LLM_BASE_URL、LLM_MODEL、LLM_API_KEY 和 LLM_STREAM=1。应用将流式片段合并为完整结果后再执行 JSON 解析和审查。任务 SSE 展示的是任务事件。

团队分析需要在 API 端设置 TEAM_MICROUSD_PER_TOKEN 和请求内的 team.max_tokens、team.max_cost_microusd。verify 使用每 Token 2 微美元的模拟费率，仅验证计算。日常部署请根据实际报价配置。普通问答、规划、反思不受团队节点的费用限额约束。

网关会收到提示和参与分析的上下文。对真实企业资料使用前请核对数据授权。模型标识以网关返回为准，不代表已独立验证底层模型身份。

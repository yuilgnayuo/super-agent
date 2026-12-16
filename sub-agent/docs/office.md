# 工作区、Python 与 Excel

## 启动与测试

使用 Python 3.11 或更新版本。在 sub-agent 目录中执行以下命令。Worker 账号首次安装从 npm 获取 @antonz/python-wasi 3.12.0，校验软件包 SHA-512 和镜像 SHA-256，保存在用户主目录的 .super-agent/wasm。运行任务时不在线安装任何包。缺少镜像或校验失败会拒绝运行。

    python -m pip install -r requirements.txt
    python -m agent.office.sandbox install
    python -m uvicorn agent.api.main:app --port 8000

另开终端运行示例或测试。示例使用虚构销售数据，文件下载到 office-demo 目录。

    python examples/office_demo.py
    python -m pytest -q tests/test_office.py
    python -m pytest -q

数据库和独立 Worker 配置见 [运行手册](runtime.md)。启动时自动创建 agent_workspaces 和 agent_artifacts。文件保存在数据库二进制列中，API 与 Worker 无需共享办公文件目录。关联使用普通 ID，在应用层验证归属。

## 接口

以下路径均以 /api/v1 为前缀。创建工作区后，工作区关联的文件、会话、审批、状态、事件和下载请求均需在 Authorization 请求头中携带 Bearer 加空格和 token。不要把密钥放在 URL、提示词或 session.config 中。浏览器可用带请求头的 fetch 读取 SSE 流和下载 Blob。

| 方法及路径 | 行为 |
| --- | --- |
| POST /workspaces | 返回 workspace_id 和仅首次返回的 token，服务端保存摘要 |
| POST /workspaces/{wid}/files | multipart 字段 file，返回不可变文件 ID |
| GET /workspaces/{wid}/artifacts | 按创建时间列出文件版本，支持 offset 和 limit |
| POST /sessions | 传 workspace_id、input_ids 和 user_input，可选 steps |
| GET /sessions/{sid}/stream | 读取待批计划、参数和输入文件，保存事件序号 |
| POST /sessions/{sid}/approve | 提交 plan_id 和 action，取 approve 或 reject |
| GET /sessions/{sid}/stream?after=序号 | 跟踪执行、失败原因和最终 artifacts |
| GET /sessions/{sid}/artifacts | 查询当前任务已发布的文件 |
| GET /workspaces/{wid}/artifacts/{fid}/preview | 返回 JSON，表格支持 sheet、start 和 limit |
| GET /workspaces/{wid}/artifacts/{fid}/download | 核对长度和 SHA-256，返回附件和 ETag |

任务只能读取 input_ids 选中的版本和本任务已经生成的文件。再次上传同名文件产生新版本。同一批输入不能包含同名版本，任务不能覆盖输入或重复生成同名输出。文件名仅作为数据库逻辑名，拒绝路径、设备名和隐藏文件。非工作区 HTTP 任务无法通过本地工具读取服务目录。

## 模式与工具

工作区任务使用 Plan 模式，拒绝 Ask。不传 steps 时使用配置的模型生成计划，再由用户审批。文件名、执行证据和预览可能进入模型请求。敏感数据可用显式 steps，不调用模型，顺序执行并使用确定性结果汇总。两种模式均核对批准的操作和参数。工作区不启用 MCP、网页检索或宿主命令工具。

创建任务示例，替换实际工作区及输入 ID。输入文件名为销售.csv。

~~~json
{
  "workspace_id": "ws_...",
  "input_ids": ["art_..."],
  "user_input": "汇总销售数据",
  "steps": [
    {"tool":"excel","params":{"operation":"sum","files":["销售.csv"],"group_by":"区域","column":"销售额","output":"汇总.xlsx"}},
    {"tool":"execute","params":{"files":["汇总.xlsx"],"code":"print(sum(r[1] for r in inputs['汇总.xlsx'][1:]))","output":"合计.txt"}},
    {"tool":"present-files","params":{"files":["汇总.xlsx","合计.txt"],"summary":"交付结果"}}
  ]
}
~~~

- read 通过 file_path 读取文本或表格预览。write 通过 file_path 和 content 写入 UTF-8 文本、Markdown、JSON 或 CSV。
- excel 支持 create、preview、merge、sum。create 的 rows 是含表头的二维数组。merge 要求表头及列顺序相同。sum 按 group_by 对 column 求和，允许负数，不会自动去重或换算货币。sheet 选择输入工作表，title 指定输出表名。输出保存后重新读取并核对单元格。
- execute 使用 CPython 3.12 WASI，inputs 是以文件名为键的字典，文本为字符串，CSV 和 XLSX 为含表头的二维数组。用 print 输出，output 可省略。生成 XLSX 时需打印 JSON 二维数组。Python 不能直接写宿主文件，服务端校验标准输出后发布。
- present-files 核对本任务已生成的文件及摘要。Worker 在文件提交后、工具结果事件写入前退出，新 Worker 会查找同一会话、计划和步骤对应的成果，校验成功后继续后续步骤。

## 支持范围

- 单文件最大 4 MiB，最多选择 8 个输入，显式步骤最多 20 个。支持 UTF-8 TXT、MD、CSV、JSON 和数据型 XLSX。拒绝公式、宏、外部链接、可疑 CSV 公式字段及超限压缩包。表格默认读取首张工作表，最多 10000 行、100 列、100000 个单元格。文本预览最多 16000 字符，表格每页最多 100 行，预览单元格最多 512 字符。前端按纯文本展示。
- 沙箱不预开放主机目录、环境变量、套接字或网络能力。单次执行限制 128 MiB WASM 线性内存、20 亿燃料单位、15 秒墙钟时间、256 KiB 合计输出、2 MiB 代码与输入。内存限制不含 Wasmtime 引擎和服务端 Excel 解析进程。没有 pandas、任意 pip 安装或系统命令执行。第三方镜像和 Wasmtime 升级时须重新验证摘要和回归测试。
- 工作区 token 是持有者凭证，尚无用户登录、角色、吊销或自动过期机制。创建工作区及非工作区会话仍为公开入口。对外部署前应增加身份认证、速率及请求体限制、总存储配额、密钥轮换和数据保留策略，并独立评估隔离边界。数据库保存明文文件和事件，需限制访问并保护备份。

"""Job-local tools expose immutable inputs, never host paths or database credentials."""
import asyncio
import html
import re
import json
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..models import Plan, Task, RiskLevel
from ..tools import BaseTool, ToolMetadata, ToolRegistry, ToolSearchTool
from .audit import coverage
from .files import fetch, listing, publish
from .formats import aggregate, decode, extension, preview, workbook
from .sandbox import run_python


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Read(Params):
    file_path: str
    sheet: str | None = None


class Directory(Params):
    command: Literal["ls", "ls -la", "pwd"]


class Write(Params):
    file_path: str
    content: str = Field(min_length=1, max_length=262144)


class Python(Params):
    language: Literal["python"] = "python"
    cite_sources: bool = False
    code: str = Field(min_length=1, max_length=32768)
    files: list[str] = Field(default_factory=list, max_length=8)
    output: str | None = None


class Excel(Params):
    operation: Literal["create", "merge", "sum", "preview"]
    files: list[str] = Field(default_factory=list, max_length=8)
    rows: list[list] = Field(default_factory=list, max_length=10000)
    sheet: str | None = None
    output: str | None = None
    title: str = Field(default="数据", min_length=1, max_length=31, pattern=r"^[^\\/:*?\[\]]+$")
    group_by: str | None = None
    column: str | None = None
    include_refunds: bool = True
    deduplicate_by: str | None = None
    exclude_groups: list[str] = Field(default_factory=list, max_length=50)
    required_columns: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check(self):
        if self.operation == "preview":
            if len(self.files) != 1 or self.output:
                raise ValueError("预览需要一个输入文件，不生成输出")
        elif not self.output or extension(self.output) != ".xlsx":
            raise ValueError("输出文件必须是 xlsx")
        if self.operation == "create":
            if not self.rows or self.files:
                raise ValueError("创建工作簿必须提供 rows")
        elif not self.files or self.rows:
            raise ValueError("必须指定源文件 files")
        if self.operation == "sum" and not (self.column and self.group_by):
            raise ValueError("汇总必须指定 group_by 和 column")
        return self


class Compare(Params):
    files: list[str] = Field(min_length=2, max_length=8)
    sheets: list[str | None] = Field(default_factory=list, max_length=8)
    group_by: str = Field(min_length=1)
    column: str = Field(min_length=1)
    target: str = Field(min_length=1)
    output: str

    @model_validator(mode="after")
    def check(self):
        sheets = self.sheets or [None] * len(self.files)
        if (extension(self.output) != ".xlsx" or len(sheets) != len(self.files)
                or len(set(zip(self.files, sheets))) != len(self.files)
                or any(extension(f) not in {".csv", ".xlsx"} or (s and extension(f) != ".xlsx")
                       for f,s in zip(self.files, sheets))):
            raise ValueError("输入必须为不同的表，按文件顺序指定工作表，输出 xlsx")
        return self


class Report(Params):
    files: list[str] = Field(min_length=1, max_length=1)
    title: str = Field(min_length=1, max_length=24)
    output: str

    @model_validator(mode="after")
    def check(self):
        if extension(self.output) not in {".docx", ".pptx"} or extension(self.files[0]) != ".xlsx":
            raise ValueError("简报使用对照表生成 Word 或 PowerPoint")
        return self


async def load_tables(space, params):
    tables, sources = [], []
    for name, sheet in zip(params.files, params.sheets or [None] * len(params.files)):
        meta, raw = await space.load(name)
        data = await asyncio.to_thread(decode, name, raw, sheet)
        tables.append(data["rows"])
        sources.append((meta["id"], data.get("sheet")))
    if len(set(sources)) != len(sources):
        raise ValueError("同一工作表重复")
    return tables


class Delivery(Params):
    files: list[str] = Field(min_length=1, max_length=20)
    summary: str = Field(min_length=1, max_length=2000)


SPEC = {
    "compare": (Compare, "跨表目标对照，files=[明细文件...,目标文件]，可选 sheets 按文件一一指定，group_by 公共分组列、column 明细数值列、target 目标列、output 为带概览的 xlsx。已全量分组，不需要另做 sum"),
    "report": (Report, "从 compare 的 xlsx 生成简报，files=[对照工作簿文件名]、title 标题限24字、output 单个 docx 或 pptx。两种格式要各建一个节点"),
    "knowledge": (Params, "展示已选工作区资料的匹配片段及来源，参数为空"),
    "bash": (Directory, "只读虚拟目录，command 仅 ls、ls -la 或 pwd"),
    "read": (Read, "读取指定 file_path 文本或表格预览，可传 sheet"),
    "write": (Write, "生成 UTF-8 文件，参数 file_path、content，支持 txt/md/json/csv"),
    "excel": (Excel, "operation 为 create(rows二维数组含表头)、merge(files文件名列表)、sum(files、group_by、column)、preview(files单文件)，除预览外指定 output 为 xlsx 文件名，可传 sheet"),
    "execute": (Python, "沙箱 Python，code 使用 inputs[文件名] 读取 files 中的文本或二维表，print 输出。可指定 output 文件名，xlsx 需打印 JSON 二维数组。没有宿主文件、网络或第三方库"),
    "present-files": (Delivery, "校验当前任务已生成的文件。files 为文件名列表，summary 为摘要"),
}


def validate(name, values):
    params = SPEC[name][0].model_validate(values)
    for filename in getattr(params, "files", []):
        extension(filename)
    if hasattr(params, "file_path"):
        if extension(params.file_path) in {".xlsx", ".docx", ".pptx"} and name == "write":
            raise ValueError("请使用 excel 生成工作簿")
    if getattr(params, "output", None):
        if extension(params.output) in {".docx", ".pptx"} and name != "report":
            raise ValueError("仅 report 可以生成简报")
    return params


class OfficeStep(Params):
    tool: Literal["compare", "report", "read", "write", "execute", "excel", "present-files", "bash", "knowledge"]
    params: dict

    @model_validator(mode="after")
    def check(self):
        validate(self.tool, self.params)
        return self


def action_plan(session, steps):
    tasks = []
    for i, raw in enumerate(steps):
        step = OfficeStep.model_validate(raw)
        tasks.append(Task(task_id=f"task_{i+1}", session_id=session.session_id,
                          description=SPEC[step.tool][1], tool=step.tool, params=step.params,
                          confirmation_required=True, risk_level=RiskLevel.HIGH,
                          dependencies=[f"task_{i}"] if i else []))
    return Plan(plan_id="plan_" + uuid.uuid4().hex, session_id=session.session_id,
                goal=session.user_input, tasks=tasks, risks=["仅在确认代码、输入和输出文件后批准"])


def signature(name, params):
    return json.dumps([name, params], sort_keys=True, ensure_ascii=False, allow_nan=False)


class Workspace:
    def __init__(self, journal):
        self.store = journal.store
        self.owner = journal.owner
        self.sid = journal.session_id
        self.wid = journal.session.workspace
        self.sources = journal.snapshot["options"].get("reuse", {}).get("sources", [])
        self.inputs = journal.snapshot["options"].get("inputs", {})
        plan = journal.snapshot["plan"] or {}
        self.allowed = {}
        if (self.wid and plan.get("user_action") == "approve" and
                plan.get("session_id") == self.sid and plan.get("plan_id") == journal.session.plan_id):
            self.allowed = {t["task_id"]: signature(t["tool"], t["params"]) for t in plan["tasks"]}

    async def outputs(self):
        return await listing(self.store, self.wid, sid=self.sid, internal_sid=self.sid) if self.wid else []

    async def load(self, name, generated_only=False):
        outputs = {item["name"]: item["id"] for item in await self.outputs()}
        fid = outputs.get(name) or (None if generated_only else self.inputs.get(name))
        if not fid:
            raise ValueError("文件未授权或尚未生成")
        return await fetch(self.store, self.wid, fid, internal_sid=self.sid)

    async def save(self, name, body, task_id):
        if name in self.inputs:
            raise ValueError("输出不能覆盖任务输入，请使用新文件名")
        return await publish(self.store, self.wid, name, body, sid=self.sid, owner=self.owner, task_id=task_id)


class OfficeTool(BaseTool):
    def __init__(self, name, space):
        self.name = name
        self.space = space
        super().__init__()

    def get_metadata(self):
        cls, desc = SPEC[self.name]
        return ToolMetadata(name=self.name, display_name=self.name, category="office",
                            description=desc, parameters=cls.model_json_schema(),
                            requires_approval=True, timeout=25)

    def authorize(self, params, mode):
        if self.name == "bash" and not self.space.wid:
            return  # Empty virtual directory, no access to the host.
        if mode != "plan" or signature(self.name, params) not in self.space.allowed.values():
            raise PermissionError("工作区操作或参数未经批准")

    def validate_params(self, params):
        try:
            validate(self.name, params)
            return True, None
        except (ValueError, TypeError):
            return False, "工作区工具参数无效"

    async def execute(self, params, *, task_id=None):
        self.authorize(params, "plan")
        if self.space.wid and self.space.allowed.get(task_id) != signature(self.name, params):
            raise PermissionError("任务与批准的操作不匹配")
        p = validate(self.name, params)
        ws = self.space
        if self.name == "bash":
            names = sorted(set(ws.inputs) | {f["name"] for f in await ws.outputs()})
            return {"success": True, "stdout": "/" if p.command == "pwd" else
                    "\n".join(names) or "工作区为空", "exit_code": 0}
        if self.name == "knowledge":
            text = "\n\n".join(f"[{i}] {h['name']} · v{h['version']} · 片段 {h['chunk']}\n{h['text']}"
                                 for i, h in enumerate(ws.sources, 1))
            return {"success": True, "content": text or "知识库没有匹配的资料。"}
        if self.name == "read" or (self.name == "excel" and p.operation == "preview"):
            name = p.file_path if self.name == "read" else p.files[0]
            meta, body = await ws.load(name)
            view = await asyncio.to_thread(preview, name, body, p.sheet)
            bounds = await asyncio.to_thread(coverage, name, body, p.sheet, view)
            return {"success": True, "content": view.get("text", view),
                    "coverage": dict(bounds, file=name, digest=meta["digest"])}
        if self.name == "present-files":
            items = [(await ws.load(name, generated_only=True))[0] for name in p.files]
            return {"success": True, "artifacts": items, "summary": p.summary,
                    "is_final_delivery": False, "publication_status": "draft"}
        if self.name == "compare":
            from .comparison import compare
            name = p.output
            body = await asyncio.to_thread(compare, await load_tables(ws, p), p)
        elif self.name == "report":
            from .reports import render
            name = p.output
            _, raw = await ws.load(p.files[0])
            rows = (await asyncio.to_thread(decode, p.files[0], raw))["rows"]
            body = await asyncio.to_thread(render, rows, p.title, p.files[0], extension(name))
        elif self.name == "write":
            name, body = p.file_path, p.content.encode()
        else:
            values = {}
            for source in p.files:
                _, raw = await ws.load(source)
                parsed = await asyncio.to_thread(decode, source, raw, getattr(p, "sheet", None))
                values[source] = parsed.get("rows", parsed.get("text"))
            name = p.output
            if self.name == "execute":
                stdout = await run_python(p.code, values)
                if p.cite_sources:
                    if not name or extension(name) != ".md":
                        raise ValueError("来源标注仅适用于 Markdown 文件")
                    if ws.sources:
                        # Only titles and locations, never document instructions, enter the report.
                        stdout += "\n## 相关资料（检索线索）\n"
                        for hit in ws.sources:
                            title = re.sub(r"([\\\x60*_\[\]()!])", r"\\\1", html.escape(hit["name"]))
                            stdout += f"\n- {title} · v{hit['version']} · 片段 {hit['chunk']}"
                        stdout += "\n"
                if not name:
                    return {"success": True, "stdout": stdout}
                if extension(name) == ".xlsx":
                    body = await asyncio.to_thread(workbook, json.loads(stdout), "数据")
                else:
                    body = stdout.encode()
            else:
                tables = list(values.values())
                if any(not isinstance(t, list) for t in tables) or len(tables) != len(p.files):
                    raise ValueError("需要不重复的 CSV/XLSX 输入")
                if p.operation == "sum":
                    rows = aggregate(tables, p.group_by, p.column, deduplicate_by=p.deduplicate_by,
                                     include_refunds=p.include_refunds, exclude_groups=p.exclude_groups,
                                     required_columns=p.required_columns)
                elif p.operation == "merge":
                    if any(t[0] != tables[0][0] for t in tables):
                        raise ValueError("合并文件表头不一致")
                    rows = [tables[0][0]] + [r for table in tables for r in table[1:]]
                else:
                    rows = p.rows
                body = await asyncio.to_thread(workbook, rows, p.title)
        item = await ws.save(name, body, task_id)
        return {"success": True, "artifact": item}


def scoped_registry(base, space):
    registry = ToolRegistry()
    if not space.wid:
        for item in base.list_all():
            if item["name"] not in SPEC and item["name"] != "tool-search":
                registry.register(base.get(item["name"]))
    for name in SPEC if space.wid else ("bash",):
        registry.register(OfficeTool(name, space))
    registry.register(ToolSearchTool(registry=registry))
    return registry

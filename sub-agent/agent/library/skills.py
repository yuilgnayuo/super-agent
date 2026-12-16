"""Declarative office skills compiled to the same approved, checkpointed tools."""
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ..office.tools import OfficeStep
from ..office.formats import extension
from ..runtime.store import Conflict, Missing
from .catalog import Invalid, items, list_items
from .knowledge import normalize, search

Base = Literal["merge-tables", "sales-summary", "weekly-report", "knowledge-search", "preview"]
Label = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[^\x00-\x1f]+$")]
Keyword = Annotated[str, Field(min_length=2, max_length=48)]
BUILTINS = {
    "merge-tables": ("合并表格", ["合并", "拼接表格", "merge tables", "merge excel"], 2),
    "sales-summary": ("销售汇总", ["销售汇总", "汇总销售", "分组汇总", "按区域统计", "销售统计",
                                   "汇总", "sales summary"], 1),
    "weekly-report": ("销售周报", ["销售周报", "生成周报", "周报", "weekly report"], 1),
    "knowledge-search": ("知识库检索", ["知识库", "查制度", "查规则", "knowledge base"], 0),
    "preview": ("文件预览", ["预览", "preview"], 1),
}
DEFAULTS = {"group_by": "区域", "column": "销售额", "currency": "CNY",
            "precision": 2, "title": "销售周报", "include_refunds": True,
            "exclude_groups": [], "required_columns": []}
SUM = {"weekly-report", "sales-summary"}


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class Settings(Model):
    group_by: Label | None = None
    column: Label | None = None
    currency: Literal["CNY", "USD", "EUR", "HKD", "JPY", "GBP"] | None = None
    precision: int | None = Field(None, ge=0, le=6)
    title: Label | None = None
    output: Label | None = None
    include_refunds: bool | None = None
    deduplicate_by: Label | None = None
    exclude_groups: list[Label] | None = Field(None, max_length=50)
    required_columns: list[Label] | None = Field(None, max_length=20)

    @model_validator(mode="after")
    def file_type(self):
        if self.output and extension(self.output) != ".xlsx":
            raise ValueError("output 必须是 xlsx 文件名")
        return self

    def values(self):
        return self.model_dump(exclude_none=True)


class Preset(Model):
    name: Label
    base: Base
    keywords: list[Keyword] = Field(min_length=1, max_length=12)
    defaults: Settings = Field(default_factory=Settings)
    enabled: bool = True

    @model_validator(mode="after")
    def settings(self):
        check_settings(self.base, self.defaults.values())
        return self


class Memory(Model):
    name: Label
    category: Literal["preference", "rule"]
    applies_to: Base | None = None
    settings: Settings = Field(default_factory=Settings)
    note: str = Field("", max_length=500)
    enabled: bool = True

    @model_validator(mode="after")
    def useful(self):
        if not self.settings.values() and not self.note:
            raise ValueError("请提供设置或说明")
        if self.applies_to:
            check_settings(self.applies_to, self.settings.values())
        return self


class Selection(Model):
    user_input: str = Field(min_length=1, max_length=2000)
    input_ids: list[str] = Field(default_factory=list, max_length=8)
    skill_id: str | None = Field(None, min_length=1, max_length=64)
    skill_params: Settings = Field(default_factory=Settings)
    auto_match: bool = True
    use_memory: bool = True
    use_knowledge: bool = True
    knowledge_ids: list[str] = Field(default_factory=list, max_length=12)


def allowed(base):
    if base == "weekly-report":
        return set(Settings.model_fields)
    if base == "sales-summary":
        return set(Settings.model_fields) - {"currency", "precision", "title"}
    if base == "merge-tables":
        return {"output"}
    return set()


def check_settings(base, settings):
    invalid = set(settings) - allowed(base)
    if invalid:
        raise ValueError(f"技能 {base} 不支持参数 {sorted(invalid)}")


async def catalog(store, wid):
    result = [dict(id=key, base=key, name=name, keywords=words, min_inputs=count,
                   version=1, defaults={}, enabled=True, builtin=True)
              for key, (name, words, count) in BUILTINS.items()]
    for row in await list_items(store, wid, "skill"):
        result.append({**row, "builtin": False, "min_inputs": BUILTINS[row["base"]][2]})
    return result


def select(skills, request, inputs):
    if not request.skill_id and not request.auto_match:
        return None
    query = normalize(request.user_input)
    candidates = []
    for skill in skills:
        if not skill["enabled"]:
            continue
        base = skill["base"]
        if request.skill_id and skill["id"] != request.skill_id:
            continue
        hits = [word for word in skill["keywords"] if normalize(word) in query]
        if not hits and not request.skill_id:
            continue
        valid = len(inputs) >= skill["min_inputs"]
        if base in SUM | {"merge-tables"}:
            valid = valid and all(extension(n) in {".csv", ".xlsx"} for n in inputs)
        if base == "preview":
            valid = len(inputs) == 1
        if not valid:
            if request.skill_id:
                raise Invalid("该技能的输入数量或文件类型不符合要求")
            continue
        score = max((len(h) for h in hits), default=0)
        if base == "weekly-report":
            score += 2
        candidates.append(((score, not skill["builtin"]), skill, hits))
    if not candidates:
        if request.skill_id:
            raise Missing(request.skill_id)
        return None
    candidates.sort(key=lambda c: c[0], reverse=True)
    if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
        raise Conflict("候选技能同分，请指定 skill_id：" + ", ".join(
            s["id"] for score, s, _ in candidates if score == candidates[0][0]))
    _, chosen, hits = candidates[0]
    return {**chosen, "matched_by": "manual" if request.skill_id else "keyword", "hits": hits}


async def memories(conn, wid, scope):
    prefs = await items(conn, wid, "preference", scope)
    rules = await items(conn, wid, "rule")
    return prefs + rules


def combine(records, skill, overrides):
    base = skill["base"] if skill else None
    if overrides and not skill:
        raise Invalid("指定参数时需要可匹配的技能")
    fields = allowed(base)
    if skill:
        try:
            check_settings(base, overrides)
        except ValueError as exc:
            raise Invalid(str(exc)) from exc
    values = {k: v for k, v in DEFAULTS.items() if k in fields}
    used = []
    for category in ("preference", "rule"):
        layer = {}
        for row in records:
            if (not row["enabled"] or row["kind"] != category or
                    row.get("applies_to") not in (None, base)):
                continue
            settings = {k: v for k, v in row["settings"].items() if not base or k in fields}
            if not settings and not row["note"]:
                continue
            for key, value in settings.items():
                if key in layer and layer[key] != value:
                    raise Conflict(f"多条 {category} 对 {key} 设置不同，请修改或停用冲突记录")
                layer[key] = value
            used.append({**row, "settings": settings})
        if category == "preference":
            values.update(layer)
            if skill:
                values.update(skill["defaults"])
            values.update(overrides)
        else:
            for k, v in layer.items():
                if k in overrides and overrides[k] != v:
                    raise Conflict(f"本次参数 {k} 与已启用的业务规则冲突")
            values.update(layer)
    return values, used


def compile_actions(base, params, names):
    if base == "knowledge-search":
        return [{"tool": "knowledge", "params": {}}]
    if base == "preview":
        return [{"tool": "read", "params": {"file_path": names[0]}}]
    weekly = base == "weekly-report"
    merged = base == "merge-tables"
    output = params.get("output", "合并明细.xlsx" if merged else "销售汇总.xlsx")
    if output in names or (weekly and "销售周报.md" in names):
        raise Invalid("生成文件与输入重名，请修改输出名称或输入文件名")
    excel = {"operation": "merge" if merged else "sum", "files": names, "output": output}
    if not merged:
        excel.update({k: v for k, v in params.items() if k not in {"output", "title", "precision", "currency"}})
    actions = [{"tool": "excel", "params": excel}]
    outputs = [output]
    if weekly:
        # Treat all saved strings as literals. Documents and free-form notes never become code.
        code = (
            "from decimal import Decimal\n"
            f"rows = inputs[{output!r}][1:]\n"
            f"title, unit, digits = {params['title']!r}, {params['currency']!r}, {params['precision']}\n"
            "total = sum(Decimal(str(r[1])) for r in rows)\n"
            "print('#', title)\n"
            "print(f'\\n合计 {total:,.{digits}f} {unit}\\n')\n"
            "for label, amount in rows:\n"
            "    print(f'- {label}：{amount:,.{digits}f} {unit}')\n"
        )
        actions.append({"tool": "execute", "params": {
            "files": [output], "output": "销售周报.md", "code": code}})
        outputs.append("销售周报.md")
    actions.append({"tool": "present-files", "params": {"files": outputs, "summary": "已核验文件"}})
    return [OfficeStep.model_validate(step).model_dump() for step in actions]


async def resolve(store, wid, scope, request, inputs):
    skill = select(await catalog(store, wid), request, inputs)
    records = []
    if request.use_memory:
        async with store.transaction() as conn:
            records = await memories(conn, wid, scope)
    params, used = combine(records, skill, request.skill_params.values())
    if not request.use_knowledge and (request.knowledge_ids or (skill and skill["base"] == "knowledge-search")):
        raise Invalid("已关闭知识检索")
    sources = []
    if request.use_knowledge:
        sources = await search(store, wid, request.user_input, ids=request.knowledge_ids)
    actions = compile_actions(skill["base"], params, list(inputs)) if skill else []
    if skill and skill["base"] == "weekly-report" and sources:
        actions[1]["params"]["cite_sources"] = True
    return {"skill": skill, "settings": params, "memories": used, "sources": sources}, actions

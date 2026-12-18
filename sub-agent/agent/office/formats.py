"""Bounded, data-only text/CSV/XLSX formats. No formula evaluation."""
import csv
import io
import json
import math
import re
import zipfile
from datetime import date, time
from decimal import Decimal, InvalidOperation
from pathlib import PureWindowsPath

from defusedxml import ElementTree
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.cell import coordinate_to_tuple

MAX_BYTES = 4 << 20
MIME = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".txt": "text/plain", ".md": "text/markdown", ".json": "application/json",
        ".csv": "text/csv", ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


def extension(name):
    if not isinstance(name, str) or not re.fullmatch(r"[\w\-][\w. ()\-]{0,118}", name):
        raise ValueError("仅允许简单文件名，不允许目录、绝对路径或隐藏文件")
    path = PureWindowsPath(name)
    reserved = re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³]", name.split(".")[0].rstrip(), re.I)
    if ".." in name or reserved or path.suffix.lower() not in MIME:
        raise ValueError("文件名或文件类型不支持")
    return path.suffix.lower()


def checked_rows(source):
    if isinstance(source, (str, bytes, dict)) or not hasattr(source, "__iter__"):
        raise ValueError("需要二维表格")
    rows = []
    cells = 0
    for row in source:
        if not isinstance(row, (tuple, list)) or len(row) > 100 or len(rows) >= 10000:
            raise ValueError("表格最多 10000 行、100 列")
        cells += len(row)
        if cells > 100000:
            raise ValueError("表格最多 100000 个单元格")
        values = []
        for v in row:
            if isinstance(v, (date, time)):
                v = v.isoformat()
            if v is not None and type(v) not in (int, float, bool, str):
                raise ValueError("不支持的单元格类型")
            if type(v) is int and abs(v) > 999999999999999:
                raise ValueError("超过 15 位的整数请以文本保存")
            if isinstance(v, float) and not math.isfinite(v):
                raise ValueError("非有限数值")
            if isinstance(v, str) and (len(v) > 8192 or "\x00" in v):
                raise ValueError("单元格文本过长或包含空字符")
            values.append(v)
        rows.append(values)
    if not rows or not rows[0] or not any(v is not None and v != "" for v in rows[0]):
        raise ValueError("缺少表头")
    return rows


def xlsx_rows(data, sheet=None):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 200 or sum(x.file_size for x in entries) > 12 << 20:
            raise ValueError("Excel 解压规模超过限制")
        names = set()
        for entry in entries:
            name = entry.filename.lower()
            if name in names or ".." in name or "\\" in name or name.startswith("/"):
                raise ValueError("Excel 包含不安全或重复条目")
            names.add(name)
            if name.endswith(".bin") or name.startswith(("xl/externallinks/", "xl/embeddings/")):
                raise ValueError("不支持宏、外部数据或嵌入对象")
            if name.endswith((".xml", ".rels")):
                root = ElementTree.fromstring(archive.read(entry), forbid_dtd=True)
                for node in root.iter():
                    tag = node.tag.rsplit("}", 1)[-1]
                    if (tag == "f" or node.get("TargetMode", "").lower() == "external"
                            or "macroenabled" in node.get("ContentType", "").lower()):
                        raise ValueError("仅支持无公式、无宏、无外部链接的数据工作簿")
                    if tag == "row" and int(node.get("r", "0")) > 10000:
                        raise ValueError("行号超出限制")
                    if tag == "c" and node.get("r"):
                        r, c = coordinate_to_tuple(node.get("r"))
                        if r > 10000 or c > 100:
                            raise ValueError("单元格坐标超出限制")
    book = load_workbook(io.BytesIO(data), read_only=True, keep_links=False)
    try:
        ws = book[sheet] if sheet else book.worksheets[0]
        if (ws.max_column or 0) > 100 or (ws.max_row or 0) > 10000:
            raise ValueError("Excel 表格尺寸超过限制")
        rows = checked_rows(ws.iter_rows(values_only=True))
        return {"sheets": book.sheetnames, "sheet": ws.title, "rows": rows}
    finally:
        book.close()


def decode(name, data, sheet=None):
    kind = extension(name)
    if not data or len(data) > MAX_BYTES:
        raise ValueError("文件为空或超过 4 MiB")
    if kind in (".docx", ".pptx"):
        from .reports import extract
        try:
            return extract(data, kind)
        except Exception as exc:
            raise ValueError("简报格式无效") from exc
    if kind == ".xlsx":
        try:
            return xlsx_rows(data, sheet)
        except Exception as exc:
            raise ValueError("工作簿无效、工作表不存在或包含不支持的内容") from exc
    text = data.decode("utf-8-sig")
    if "\0" in text or not text.strip():
        raise ValueError("无效文本")
    if kind == ".csv":
        try:
            rows = checked_rows(csv.reader(io.StringIO(text, newline=""), strict=True))
        except csv.Error as exc:
            raise ValueError("CSV 格式错误") from exc
        if any(v.lstrip().startswith(("=", "+", "@", "-")) and not re.fullmatch(
                r"[+-]?\d+(\.\d+)?", v.strip()) for row in rows for v in row):
            raise ValueError("CSV 含可能触发公式的字段")
        return {"rows": rows}
    if kind == ".json":
        json.loads(text)
    return {"text": text}


def preview(name, data, sheet=None, start=0, limit=20):
    parsed = decode(name, data, sheet)
    if "text" in parsed:
        return {"text": parsed["text"][:16000], "truncated": len(parsed["text"]) > 16000}
    rows = parsed.pop("rows")
    return {**parsed, "total_rows": len(rows), "start": start,
            "rows": [[v[:512] if isinstance(v, str) else v for v in row]
                     for row in rows[start:start + limit]]}


def aggregate(tables, group, column, *, deduplicate_by=None, include_refunds=True,
              exclude_groups=(), required_columns=()):
    if not group or not column or group == column:
        raise ValueError("必须提供不同的分组列和数值列")
    totals = {}
    seen = {}
    for rows in tables:
        header = rows[0]
        if header.count(group) != 1 or header.count(column) != 1:
            raise ValueError("缺少分组列、数值列或列名重复")
        required = set(required_columns)
        if deduplicate_by:
            required.add(deduplicate_by)
        if any(header.count(key) != 1 for key in required):
            raise ValueError("业务规则要求的字段不存在或重复")
        required_indices = [header.index(k) for k in required]
        a, b = header.index(group), header.index(column)
        for number, row in enumerate(rows[1:], 2):
            if max(a, b) >= len(row) or row[a] is None or not str(row[a]).strip():
                raise ValueError(f"第 {number} 行字段不完整")
            try:
                value = Decimal(str(row[b]))
            except InvalidOperation as exc:
                raise ValueError(f"第 {number} 行数值无效") from exc
            if not value.is_finite() or value.copy_abs() > 10**12 or value.as_tuple().exponent < -6:
                raise ValueError("数值超出支持范围")
            key = str(row[a])
            if any(i >= len(row) or row[i] is None or not str(row[i]).strip() for i in required_indices):
                raise ValueError(f"第 {number} 行缺少业务必填字段")
            if deduplicate_by:
                identity = str(row[header.index(deduplicate_by)]).strip()
                if identity in seen:
                    if seen[identity] != (key, value):
                        raise ValueError(f"第 {number} 行重复标识的分组或金额冲突")
                    continue
                seen[identity] = (key, value)
            if key in exclude_groups or (value < 0 and not include_refunds):
                continue
            totals[key] = totals.get(key, Decimal(0)) + value
    if not totals:
        raise ValueError("没有可统计的数据")
    if any(Decimal(str(float(v))) != v for v in totals.values()):
        raise ValueError("汇总结果超出 Excel 可安全表示的精度")
    return [[group, column]] + [[k, float(v)] for k, v in sorted(totals.items())]


def workbook(rows, title):
    rows = checked_rows(rows)
    book = Workbook()
    ws = book.active
    ws.title = title
    widths = {}
    for i, row in enumerate(rows, 1):
        for j, value in enumerate(row, 1):
            cell = ws.cell(i, j, value)
            if isinstance(value, str):
                cell.data_type = "s"
            if i == 1:
                cell.fill = PatternFill("solid", fgColor="16465C")
                cell.font = Font(b=True, color="FFFFFF")
            widths[j] = min(46, max(widths.get(j, 12), len(str(value)) * 2 + 3))
    for j, width in widths.items():
        ws.column_dimensions[get_column_letter(j)].width = width
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = ws.dimensions
    buf = io.BytesIO()
    book.save(buf)
    data = buf.getvalue()
    actual = decode("output.xlsx", data)["rows"]
    expected = [[None if v == "" else v for v in r] + [None] * (len(widths)-len(r)) for r in rows]
    if actual != expected:
        raise ValueError("工作簿回读校验未通过，可能存在数值精度损失")
    return data

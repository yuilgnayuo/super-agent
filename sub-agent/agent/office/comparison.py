"""Join consolidated actuals to a unique target table and verify the delivered data."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.formatting.rule import DataBarRule
from openpyxl.styles import Font, PatternFill

from .audit import reconcile
from .formats import aggregate, decode, workbook

COLUMNS = ["分组", "实际", "目标", "差额", "达成率", "状态"]


def targets(rows, key, field):
    header = rows[0]
    if key == field or any(header.count(k) != 1 for k in (key, field)):
        raise ValueError("目标表字段缺失或重复")
    result = {}
    for row in rows[1:]:
        try:
            name = row[header.index(key)]
            value = Decimal(str(row[header.index(field)]))
        except (IndexError, InvalidOperation) as exc:
            raise ValueError("目标行不完整或非数值") from exc
        if (
            name is None
            or not str(name).strip()
            or str(name) in result
            or not value.is_finite()
            or value < 0
            or value > 10**12
            or value.as_tuple().exponent < -6
        ):
            raise ValueError("目标键缺失、重复或目标值无效")
        result[str(name)] = value
    return result


def metrics(label, actual, goal):
    diff = actual - goal if goal is not None else None
    ratio = (actual / goal).quantize(Decimal("0.000001"), ROUND_HALF_UP) if goal else None
    label_status = (
        "缺目标" if goal is None else "零目标" if not goal else "未达标" if diff < 0 else "达标"
    )
    return [label, actual, goal, diff, ratio, label_status]


def compare(tables, p):
    grouped = aggregate(tables[:-1], p.group_by, p.column)
    values = {str(k): Decimal(str(v)) for k, v in grouped[1:]}
    goals = targets(tables[-1], p.group_by, p.target)
    records = [
        metrics(k, values.get(k, Decimal(0)), goals.get(k)) for k in values.keys() | goals.keys()
    ]
    if not records:
        raise ValueError("缺少数据")
    records.sort(key=lambda r: (-r[1], r[0]))
    rows = [COLUMNS]
    for record in records:
        for value in record[1:5]:
            if value is not None and Decimal(str(float(value))) != value:
                raise ValueError("数值超过工作簿精度")
        rows.append([float(x) if isinstance(x, Decimal) else x for x in record])
    book = load_workbook(BytesIO(workbook(rows, "目标对照")))
    ws = book.active
    ws.sheet_view.showGridLines = False
    ws.row_dimensions[1].height = 28
    for i, record in enumerate(records, 2):
        for col in range(2, 6):
            ws.cell(i, col).number_format = "0.00%" if col == 5 else "#,##0.00;[Red](#,##0.00);0.00"
        ws.cell(i, 6).font = Font(color="07776C" if record[5] == "达标" else "B04726", bold=True)
        if i % 2 == 0:
            for col in range(1, 7):
                ws.cell(i, col).fill = PatternFill("solid", fgColor="EFF6F9")
    ws.conditional_formatting.add(
        f"B2:B{len(rows)}", DataBarRule(start_type="min", end_type="max", color="89D6CE")
    )
    card = book.create_sheet("经营概览")
    card.sheet_view.showGridLines = False
    card.column_dimensions["A"].width = 24
    card.column_dimensions["B"].width = 24
    for i, row in enumerate([["指标", "本期"], *summary(rows).items()], 1):
        card.append(list(row))
        card.row_dimensions[i].height = 30
        for cell in card[i]:
            cell.font = Font(bold=True, color="FFFFFF" if i == 1 else "16465C", size=13)
            cell.fill = PatternFill("solid", fgColor="16465C" if i == 1 else "EFF6F9")
    out = BytesIO()
    book.save(out)
    raw = out.getvalue()
    verify(tables, raw, p)
    return raw


def summary(rows):
    if rows[0] != COLUMNS or len(rows) < 2:
        raise ValueError("需要目标对照工作簿")
    seen = set()
    for row in rows[1:]:
        name = row[0]
        if (
            not isinstance(name, str)
            or not name.strip()
            or name in seen
            or len(row) != 6
            or type(row[1]) not in (float, int)
            or any(x is not None and type(x) not in (float, int) for x in row[2:5])
        ):
            raise ValueError("分组或指标格式错误")
        seen.add(name)
        actual, goal, diff, rate = [None if v is None else Decimal(str(v)) for v in row[1:5]]
        if goal is not None and goal < 0:
            raise ValueError("目标必须非负")
        if goal is None:
            valid = diff is None and rate is None and row[5] == "缺目标"
        else:
            expected_rate = (
                (actual / goal).quantize(Decimal("0.000001"), ROUND_HALF_UP) if goal else None
            )
            status = "零目标" if goal == 0 else "达标" if actual >= goal else "未达标"
            valid = diff == actual - goal and rate == expected_rate and row[5] == status
        if not valid:
            raise ValueError("对照表差额、达成率或状态不一致")
    actual = sum(Decimal(str(r[1])) for r in rows[1:])
    goal = sum(Decimal(str(r[2])) for r in rows[1:] if r[2] is not None)
    return {
        "实际合计": float(actual),
        "已知目标": float(goal),
        "未达标组数": sum(r[5] == "未达标" for r in rows[1:]),
        "缺失或零目标": sum(r[2] in (None, 0) for r in rows[1:]),
    }


def verify(tables, raw, p):
    rows = decode(p.output, raw)["rows"]
    goals = targets(tables[-1], p.group_by, p.target)
    keys = {str(r[t[0].index(p.group_by)]) for t in tables[:-1] for r in t[1:]}
    if {r[0] for r in rows[1:]} != keys | goals.keys() or len(rows) - 1 != len(keys | goals.keys()):
        raise ValueError("对照分组不一致")
    check = reconcile(
        tables[:-1],
        [[p.group_by, p.column]] + [r[:2] for r in rows[1:] if r[0] in keys],
        dict(group_by=p.group_by, column=p.column),
    )
    for row in rows[1:]:
        name = row[0]
        amount = Decimal(str(row[1]))
        expected = metrics(name, amount, goals.get(name))
        if (
            (name not in keys and amount != 0)
            or any(
                str(a) != str(b) and (a is None or b is None or Decimal(str(a)) != b)
                for a, b in zip(row[1:5], expected[1:5])
            )
            or row[5] != expected[5]
        ):
            raise ValueError("对照指标校验失败")
    overview = summary(rows)
    if dict(decode(p.output, raw, "经营概览")["rows"][1:]) != overview:
        raise ValueError("概览不匹配")
    goal_total = sum(goals.values(), Decimal(0))
    if goal_total != sum((Decimal(str(r[2])) for r in rows[1:] if r[2] is not None), Decimal(0)):
        raise ValueError("目标合计与来源不一致")
    evidence = dict(
        actual_sources=[
            dict(file=name, data_rows=len(t) - 1) for name, t in zip(p.files[:-1], tables[:-1])
        ],
        target_file=p.files[-1],
        sheets=p.sheets,
        target_rows=len(tables[-1]) - 1,
        targets_included=len(goals),
        source_target_total=str(goal_total),
        union_size=len(keys | goals.keys()),
        actual_only_count=len(keys - goals.keys()),
        actual_only=sorted(keys - goals.keys())[:20],
        target_only_count=len(goals.keys() - keys),
        target_only=sorted(goals.keys() - keys)[:20],
        output_matches_union=True,
        all_amounts_reconciled=True,
    )
    gaps = sorted((r for r in rows[1:] if r[5] == "未达标"), key=lambda r: r[3])
    if gaps:
        key = gaps[0][0]
        values = [
            Decimal(str(r[t[0].index(p.column)]))
            for t in tables[:-1]
            for r in t[1:]
            if str(r[t[0].index(p.group_by)]) == key
        ]
        evidence["largest_gap"] = dict(
            group=key,
            transactions=len(values),
            nonnegative=str(sum(v for v in values if v >= 0)),
            negative=str(sum(v for v in values if v < 0)),
            actual=gaps[0][1],
            target=gaps[0][2],
            shortfall=-gaps[0][3],
        )
    return dict(
        check, overview=overview, coverage=evidence, sample=rows[:21], total_groups=len(rows) - 1
    )

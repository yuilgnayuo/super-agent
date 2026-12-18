"""Independent reconciliation over source rows. Never calls the production reducer."""
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from .formats import decode


def coverage(name, body, sheet, view):
    data = decode(name, body, sheet)
    if "rows" not in data:
        return {"truncated": view["truncated"], "characters": len(data["text"])}
    rows = data["rows"]
    totals = {}
    for i, header in enumerate(rows[0]):
        try:
            values = [Decimal(str(row[i])) for row in rows[1:]]
            if values and all(x.is_finite() and abs(x) <= 10**12 and x.as_tuple().exponent >= -6
                              for x in values):
                totals[str(header)] = str(sum(values))
        except (InvalidOperation, IndexError):
            continue
    return dict(total_rows=len(rows), shown=len(view["rows"]), numeric_totals=totals,
                truncated=len(rows) != len(view["rows"]) or view["rows"] != rows,
                scope="全表原始列合计，含重复行，未应用业务过滤")


def reconcile(tables, actual, p):
    group, amount = p["group_by"], p["column"]
    seen, groups = {}, defaultdict(list)
    skipped = duplicates = count = 0
    for rows in tables:
        headers = rows[0]
        for row in rows[1:]:
            count += 1
            record = dict(zip(headers, row))
            label = str(record[group])
            value = Decimal(str(record[amount]))
            if p.get("deduplicate_by"):
                key = str(record[p["deduplicate_by"]]).strip()
                if key in seen:
                    if seen[key] != (label, value):
                        raise ValueError("审查发现冲突重复单")
                    duplicates += 1
                    continue
                seen[key] = (label, value)
            if label in p.get("exclude_groups", []) or (value < 0 and not p.get("include_refunds", True)):
                skipped += 1
                continue
            groups[label].append(value)
    expected = {k: sum(v) for k, v in groups.items()}
    if (actual[0] != [group, amount] or len(actual) != len(groups) + 1 or
            {str(k): Decimal(str(v)) for k, v in actual[1:]} != expected):
        raise ValueError("独立审查发现汇总与源表不一致")
    return dict(rows=count, duplicates=duplicates, excluded=skipped, included=count-skipped-duplicates,
                total=str(sum(expected.values())), column=amount, groups=len(groups))

"""Generate native Office reports exclusively from a validated comparison table."""

from io import BytesIO
from zipfile import ZipFile

from defusedxml import ElementTree
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor as SlideColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LEGEND_POSITION
from pptx.util import Inches
from pptx.util import Pt as SlidePt

from .comparison import summary

NAVY, TEAL, PAPER, RED = "15364D", "00796F", "ECF5F6", "AC4029"


def facts(rows):
    totals = summary(rows)
    if len(rows) > 101 or any(len(str(r[0])) > 24 for r in rows[1:]):
        raise ValueError("简报最多 100 组，组名限 24 字，请收窄范围")
    if any(r[0].lstrip().startswith(("=", "@", "+", "-")) for r in rows[1:]):
        raise ValueError("图表分组名含不安全的前缀")
    headline = "    ".join(
        f"{k}  {v:,.2f}" if isinstance(v, float) else f"{k}  {v}" for k, v in totals.items()
    )
    gaps = [r for r in rows[1:] if r[5] == "未达标"]
    note = (
        "有正目标的分组均无缺口。"
        if not gaps
        else "最大缺口为 %s，尚差 %s。"
        % (min(gaps, key=lambda r: r[3])[0], format(-min(r[3] for r in gaps), ",.2f"))
    )
    if gaps:
        note += " 建议核对该组负数明细及回款进度，业务原因须另行核实。"
    if totals["缺失或零目标"]:
        note += " 请核实缺失或为零的目标，相关达成率留空。"
    data = [rows[0]]
    for key, actual, goal, diff, rate, status in rows[1:]:
        data.append(
            [
                key,
                *["—" if n is None else f"{n:,.2f}" for n in (actual, goal, diff)],
                "—" if rate is None else f"{rate:.2%}",
                status,
            ]
        )
    return headline, note, data


def word(rows, title, source):
    headline, note, data = facts(rows)
    doc = Document()
    section = doc.sections[0]
    section.left_margin = section.right_margin = Cm(1.8)
    section.header.paragraphs[0].text = "经营分析     /     目标跟踪"
    section.footer.paragraphs[0].text = "数据来源   " + source
    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    style.font.size = Pt(10)
    style.font.color.rgb = RGBColor.from_string(NAVY)
    doc.add_heading(title, 0)
    doc.add_paragraph(headline).runs[0].bold = True
    doc.add_paragraph(note)
    doc.add_heading("分组表现", 1)
    table = doc.add_table(rows=0, cols=6)
    table.autofit = False
    for col, width in zip(table.columns, [3.9, 2.85, 2.85, 2.85, 2.55, 2.2]):
        col.width = Cm(width)
    for i, values in enumerate(data):
        row = table.add_row()
        prop = row._tr.get_or_add_trPr()
        prop.append(OxmlElement("w:cantSplit"))
        if not i:
            prop.append(OxmlElement("w:tblHeader"))
        for j, (cell, value) in enumerate(zip(row.cells, values)):
            fill = OxmlElement("w:shd")
            fill.set(qn("w:fill"), NAVY if not i else PAPER if i % 2 else "FFFFFF")
            cell._tc.get_or_add_tcPr().append(fill)
            para = cell.paragraphs[0]
            para.alignment = 2 if 1 <= j <= 4 else 0
            para.paragraph_format.space_before = Pt(5)
            run = para.add_run(str(value))
            run.font.size = Pt(9)
            run.font.color.rgb = RGBColor.from_string(
                "FFFFFF" if not i else RED if j == 5 and value != "达标" else NAVY
            )
    doc.add_paragraph("口径   差额 = 实际 − 目标。达成率 = 实际 ÷ 正目标。按实际金额降序排列。")
    return doc


def slides(rows, title, source):
    headline, note, data = facts(rows)
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(13.33), Inches(7.5)

    def label(slide, x, y, w, h, text, size, color=NAVY):
        box = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        box.text_frame.word_wrap = True
        para = box.text_frame.paragraphs[0]
        para.text = text
        para.font.name = "Microsoft YaHei"
        para.font.size = SlidePt(size)
        para.font.bold = size >= 22
        para.font.color.rgb = SlideColor.from_string(color)

    def page(heading):
        slide = deck.slides.add_slide(deck.slide_layouts[6])
        label(slide, 0.55, 0.18, 12.3, 0.65, heading, 26)
        label(
            slide, 0.55, 6.95, 12.2, 0.45, f"{len(deck.slides):02d}   /   数据来源   {source}", 10, TEAL
        )
        return slide

    slide = page(title)
    label(slide, 0.55, 1, 12.2, 0.9, headline, 17, TEAL)
    label(slide, 0.55, 1.85, 12.2, 0.95, note, 16)
    chart_data = CategoryChartData()
    sample = rows[1:7]
    chart_data.categories = [r[0] for r in sample]
    for index in (1, 2):
        chart_data.add_series(rows[0][index], [r[index] for r in sample])
    chart = slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED, Inches(0.65), Inches(2.85), Inches(12), Inches(3.9), chart_data
    ).chart
    chart.has_legend = True
    chart.legend.position = XL_LEGEND_POSITION.BOTTOM
    chart.legend.include_in_layout = False
    chart.has_title = True
    chart.chart_title.text_frame.text = "实际与目标对照 · 按实际取前六组"
    chart.category_axis.tick_labels.font.size = SlidePt(10)
    for series, color in zip(chart.series, [TEAL, NAVY]):
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = SlideColor.from_string(color)
    for start in range(1, len(data), 7):
        batch = [data[0], *data[start : start + 7]]
        slide = page(f"分组表现   /   {start}–{start + len(batch) - 2}")
        table = slide.shapes.add_table(
            len(batch), 6, Inches(0.6), Inches(1.12), Inches(12.1), Inches(0.65 * len(batch))
        ).table
        for col, width in zip(table.columns, [2.65, 2.1, 2.1, 2.1, 1.8, 1.35]):
            col.width = Inches(width)
        for i, row in enumerate(batch):
            for j, value in enumerate(row):
                cell = table.cell(i, j)
                cell.fill.solid()
                cell.fill.fore_color.rgb = SlideColor.from_string(
                    NAVY if not i else PAPER if i % 2 else "FFFFFF"
                )
                cell.text = str(value)
                font = cell.text_frame.paragraphs[0].font
                font.size = SlidePt(11 if len(str(value)) > 10 else 15)
                font.name = "Microsoft YaHei"
                font.color.rgb = SlideColor.from_string(
                    "FFFFFF" if not i else RED if j == 5 and value != "达标" else NAVY
                )
        label(
            slide,
            0.55,
            6.4,
            12,
            0.5,
            "差额 = 实际 − 目标     /     达成率按正目标计算     /     — 表示不适用",
            13,
            TEAL,
        )
    return deck


def render(rows, title, source, kind):
    output = BytesIO()
    (word if kind == ".docx" else slides)(rows, title, source).save(output)
    data = output.getvalue()
    if kind == ".docx":
        actual = [[c.text for c in r.cells] for r in Document(BytesIO(data)).tables[0].rows]
    else:
        actual = []
        for slide in Presentation(BytesIO(data)).slides:
            for shape in slide.shapes:
                if shape.has_table:
                    batch = [[c.text for c in r.cells] for r in shape.table.rows]
                    actual.extend(batch[1:] if actual else batch)
    if actual != facts(rows)[2]:
        raise ValueError("简报回读校验失败")
    return data


def extract(data, kind):
    with ZipFile(BytesIO(data)) as archive:
        paths = archive.namelist()
        if len(paths) > 250 or sum(x.file_size for x in archive.infolist()) > 12 << 20:
            raise ValueError("简报解压范围超限")
        parts = (
            ["word/document.xml"]
            if kind == ".docx"
            else sorted(
                (s for s in paths if s.startswith("ppt/slides/slide") and s.endswith(".xml")),
                key=lambda s: int(s[16:-4]),
            )
        )
        text = []
        for path in parts:
            root = ElementTree.fromstring(archive.read(path), forbid_dtd=True)
            text.extend(n.text for n in root.iter() if n.tag.endswith("}t") and n.text)
        if not text:
            raise ValueError("简报为空")
        return {"text": "\n".join(text)}

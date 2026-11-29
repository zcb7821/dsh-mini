"""把 docs/实验报告.md 转成实验报告 docx（封面 + 章节 + 1×1 表格截图框）。

用法::

    python scripts/md_to_docx.py docs/实验报告.md -o docs/实验报告-dsh-mini.docx

支持的 Markdown 子集：`---` front matter、#/##/### 标题、``` 代码块、
- 无序列表、1. 有序列表、**粗体**、`行内代码`、![说明](相对路径) 图片。
图片路径为空时生成「此处插入截图」占位框，方便后期直接粘贴。
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Iterable

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

BODY_FONT = "宋体"
HEAD_FONT = "黑体"
LATIN_FONT = "Times New Roman"
CODE_FONT = "Consolas"

IMAGE_RE = re.compile(r"^!\[(.*?)\]\((.*?)\)\s*$")
ORDERED_RE = re.compile(r"^\d+\.\s+(.*)$")
INLINE_RE = re.compile(r"(\*\*[^*]+\*\*|`[^`]+`)")


# --------------------------------------------------------------------- helpers
def set_run_font(run, *, name: str, size: float, bold: bool = False, latin: str | None = None) -> None:
    run.font.name = latin or LATIN_FONT
    run.font.size = Pt(size)
    run.bold = bold
    run._element.rPr.rFonts.set(qn("w:eastAsia"), name)


def style_paragraph(paragraph, *, indent: bool = True, spacing: float = 1.5) -> None:
    fmt = paragraph.paragraph_format
    fmt.line_spacing = spacing
    fmt.space_before = Pt(0)
    fmt.space_after = Pt(0)
    fmt.first_line_indent = Cm(0.74) if indent else Cm(0)


def shade_paragraph(paragraph, fill: str = "F5F5F5") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    p_pr.append(shd)


def add_box_border(paragraph, color: str = "D0D0D0") -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    for edge in ("top", "left", "bottom", "right"):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), "4")
        element.set(qn("w:space"), "4")
        element.set(qn("w:color"), color)
        borders.append(element)
    p_pr.append(borders)


def cell_bottom_border(cell, color: str = "000000") -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "8")
    bottom.set(qn("w:color"), color)
    borders.append(bottom)
    tc_pr.append(borders)


def table_borders(table, color: str = "A6A6A6", size: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        element = OxmlElement(f"w:{edge}")
        element.set(qn("w:val"), "single")
        element.set(qn("w:sz"), size)
        element.set(qn("w:space"), "0")
        element.set(qn("w:color"), color)
        borders.append(element)
    tbl_pr.append(borders)


def add_inline(paragraph, text: str, *, size: float = 12, bold: bool = False) -> None:
    """处理 **粗体** 与 `行内代码`。"""
    for chunk in INLINE_RE.split(text):
        if not chunk:
            continue
        if chunk.startswith("**") and chunk.endswith("**"):
            run = paragraph.add_run(chunk[2:-2])
            set_run_font(run, name=BODY_FONT, size=size, bold=True)
        elif chunk.startswith("`") and chunk.endswith("`"):
            run = paragraph.add_run(chunk[1:-1])
            set_run_font(run, name=CODE_FONT, size=size - 1.5, latin=CODE_FONT)
        else:
            run = paragraph.add_run(chunk)
            set_run_font(run, name=BODY_FONT, size=size, bold=bold)


# ---------------------------------------------------------------------- blocks
def add_heading(document: Document, text: str, level: int) -> None:
    paragraph = document.add_paragraph()
    if level <= 2:
        paragraph.style = document.styles[f"Heading {level}"]
    if level == 1:
        paragraph.paragraph_format.page_break_before = True
    size = 14 if level == 1 else 12
    paragraph.paragraph_format.space_before = Pt(12 if level == 1 else 6)
    paragraph.paragraph_format.space_after = Pt(6)
    paragraph.paragraph_format.line_spacing = 1.5
    paragraph.paragraph_format.first_line_indent = Cm(0)
    run = paragraph.add_run(text)
    set_run_font(run, name=HEAD_FONT, size=size, bold=True)


def add_body_paragraph(document: Document, text: str, *, indent: bool = True) -> None:
    paragraph = document.add_paragraph()
    style_paragraph(paragraph, indent=indent)
    add_inline(paragraph, text)


def add_list_item(document: Document, text: str, *, ordered: bool) -> None:
    paragraph = document.add_paragraph()
    style_paragraph(paragraph, indent=False)
    paragraph.paragraph_format.left_indent = Cm(0.74)
    add_inline(paragraph, ("" if ordered else "• ") + text)


def add_code_block(document: Document, lines: Iterable[str]) -> None:
    paragraph = document.add_paragraph()
    style_paragraph(paragraph, indent=False, spacing=1.0)
    paragraph.paragraph_format.left_indent = Cm(0.2)
    paragraph.paragraph_format.space_before = Pt(4)
    paragraph.paragraph_format.space_after = Pt(4)
    shade_paragraph(paragraph)
    add_box_border(paragraph)
    for index, line in enumerate(lines):
        if index:
            paragraph.add_run().add_break()
        run = paragraph.add_run(line if line.strip() else " ")
        set_run_font(run, name=CODE_FONT, size=9, latin=CODE_FONT)


def add_figure(document: Document, caption: str, image_path: Path | None) -> None:
    table = document.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table_borders(table)
    cell = table.cell(0, 0)

    picture_paragraph = cell.paragraphs[0]
    picture_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_paragraph(picture_paragraph, indent=False, spacing=1.0)
    if image_path is not None and image_path.is_file():
        picture_paragraph.add_run().add_picture(str(image_path), width=Cm(15.0))
    else:
        run = picture_paragraph.add_run("（此处插入截图）")
        set_run_font(run, name=BODY_FONT, size=10.5)

    caption_paragraph = cell.add_paragraph()
    caption_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    style_paragraph(caption_paragraph, indent=False, spacing=1.0)
    caption_paragraph.paragraph_format.space_before = Pt(4)
    run = caption_paragraph.add_run(caption)
    set_run_font(run, name=BODY_FONT, size=9)

    spacer = document.add_paragraph()
    style_paragraph(spacer, indent=False, spacing=1.0)


# ----------------------------------------------------------------------- cover
def add_cover(document: Document, meta: dict[str, str]) -> None:
    title = document.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.space_before = Pt(90)
    title.paragraph_format.space_after = Pt(60)
    run = title.add_run("实 验 报 告")
    set_run_font(run, name=HEAD_FONT, size=36, bold=True)

    rows = [
        ("课程名称", meta.get("课程名称", ""), None, None),
        ("实验项目", meta.get("实验项目", ""), None, None),
        ("实验地点", meta.get("实验地点", ""), None, None),
        ("实验学时", meta.get("实验学时", ""), "实验类型", meta.get("实验类型", "")),
        ("指导教师", meta.get("指导教师", ""), None, None),
        ("专　　业", meta.get("专业", ""), "班　　级", meta.get("班级", "")),
        ("学　　号", meta.get("学号", ""), "姓　　名", meta.get("姓名", "")),
    ]

    table = document.add_table(rows=len(rows), cols=4)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for row_index, (label1, value1, label2, value2) in enumerate(rows):
        table.rows[row_index].height = Cm(1.1)
        if label2 is None:
            merged = table.cell(row_index, 1).merge(table.cell(row_index, 3))
            cells = [(table.cell(row_index, 0), label1), (merged, value1)]
        else:
            cells = [
                (table.cell(row_index, 0), label1),
                (table.cell(row_index, 1), value1),
                (table.cell(row_index, 2), label2),
                (table.cell(row_index, 3), value2),
            ]
        for cell, text in cells:
            cell.width = Cm(3.6)
            paragraph = cell.paragraphs[0]
            paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
            style_paragraph(paragraph, indent=False, spacing=1.0)
            run = paragraph.add_run(text)
            set_run_font(run, name=BODY_FONT, size=12 if text else 10.5)
        for cell, _ in cells[1::2]:
            cell_bottom_border(cell)

    date = document.add_paragraph()
    date.alignment = WD_ALIGN_PARAGRAPH.CENTER
    date.paragraph_format.space_before = Pt(90)
    run = date.add_run(meta.get("日期", ""))
    set_run_font(run, name=BODY_FONT, size=14)


# ---------------------------------------------------------------------- parse
def split_front_matter(lines: list[str]) -> tuple[dict[str, str], int]:
    """解析 `---` 包起来的封面信息，返回 (meta, 正文起始行号)。"""
    meta: dict[str, str] = {}
    if not lines or lines[0].strip() != "---":
        return meta, 0
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            return meta, index + 1
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip()
    return meta, 0


def render(document: Document, lines: list[str], base_dir: Path) -> None:
    index, total = 0, len(lines)
    while index < total:
        stripped = lines[index].strip()
        if not stripped:
            index += 1
            continue

        if stripped.startswith("```"):                      # 代码块
            index += 1
            code: list[str] = []
            while index < total and not lines[index].strip().startswith("```"):
                code.append(lines[index].rstrip())
                index += 1
            add_code_block(document, code)
            index += 1
            continue

        image = IMAGE_RE.match(stripped)                     # 图片 / 截图占位
        if image:
            caption, target = image.group(1), image.group(2).strip()
            path = (base_dir / target) if target else None
            add_figure(document, caption, path)
            index += 1
            continue

        for prefix, level in (("### ", 3), ("## ", 2), ("# ", 1)):   # 标题
            if stripped.startswith(prefix):
                add_heading(document, stripped[len(prefix):], level)
                break
        else:
            ordered = ORDERED_RE.match(stripped)
            if stripped.startswith("- "):
                add_list_item(document, stripped[2:], ordered=False)
            elif ordered:
                add_list_item(document, ordered.group(1), ordered=True)
            else:
                add_body_paragraph(document, stripped)
        index += 1


# ------------------------------------------------------------------------ main
def setup_document() -> Document:
    from docx.shared import RGBColor

    document = Document()
    section = document.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(3.0)
    section.right_margin = Cm(2.6)

    normal = document.styles["Normal"]
    normal.font.name = LATIN_FONT
    normal.font.size = Pt(12)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), BODY_FONT)

    for level in (1, 2):
        style = document.styles[f"Heading {level}"]
        style.font.name = LATIN_FONT
        style.font.bold = True
        style.font.color.rgb = RGBColor(0, 0, 0)
        style.element.rPr.rFonts.set(qn("w:eastAsia"), HEAD_FONT)
    return document


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Markdown → 实验报告 docx")
    parser.add_argument("source", help="markdown 文件路径")
    parser.add_argument("-o", "--output", default=None, help="输出 docx 路径")
    args = parser.parse_args(argv)

    source = Path(args.source)
    if not source.is_file():
        print(f"找不到源文件：{source}")
        return 2
    output = Path(args.output) if args.output else source.with_suffix(".docx")

    lines = source.read_text(encoding="utf-8").splitlines()
    meta, start = split_front_matter(lines)

    document = setup_document()
    if meta:
        add_cover(document, meta)
    render(document, lines[start:], source.parent)
    document.save(output)

    print(f"已生成 {output}")
    print(f"段落 {len(document.paragraphs)} 个，表格 {len(document.tables)} 个")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())



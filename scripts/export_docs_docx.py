"""把 docs/ 下的 Markdown 文档合并导出为单个 Word(.docx)。

用法:
    python scripts/export_docs_docx.py                      # 默认合并 实施手册 + 总结报告
    python scripts/export_docs_docx.py 实施手册 总结报告 方案与计划 -o 文档解析模块_交付文档.docx

无 pandoc/LibreOffice 依赖，仅用 python-docx；支持标题/段落/列表/表格/代码块/引用/分隔线/行内**粗体**与`代码`。
需要 PDF 时：用 Word/WPS 打开生成的 .docx → 另存为 PDF（环境无可用的命令行转换器）。
"""
from __future__ import annotations

import argparse
import re
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor

DOCS = Path(__file__).resolve().parent.parent / "docs"
CJK_FONT = "微软雅黑"
MONO_FONT = "Consolas"


def _set_cjk(run, font: str = CJK_FONT) -> None:
    run.font.name = font
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), font)


_INLINE = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")


def _add_inline(paragraph, text: str) -> None:
    """处理行内 **粗体** 与 `代码`。"""
    for part in _INLINE.split(text):
        if not part:
            continue
        if part.startswith("**") and part.endswith("**"):
            r = paragraph.add_run(part[2:-2])
            r.bold = True
            _set_cjk(r)
        elif part.startswith("`") and part.endswith("`"):
            r = paragraph.add_run(part[1:-1])
            _set_cjk(r, MONO_FONT)
            r.font.size = Pt(10)
        else:
            r = paragraph.add_run(part)
            _set_cjk(r)


def _split_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_sep_row(line: str) -> bool:
    return bool(re.fullmatch(r"\s*\|?[\s:\-|]+\|?\s*", line)) and "-" in line


def _add_table(doc: Document, rows: list[list[str]]) -> None:
    if not rows:
        return
    ncols = max(len(r) for r in rows)
    table = doc.add_table(rows=len(rows), cols=ncols)
    table.style = "Light Grid Accent 1"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for ri, row in enumerate(rows):
        for ci in range(ncols):
            cell = table.cell(ri, ci)
            cell.text = ""
            p = cell.paragraphs[0]
            _add_inline(p, row[ci] if ci < len(row) else "")
            for r in p.runs:
                r.font.size = Pt(9)
                if ri == 0:
                    r.bold = True
    doc.add_paragraph()


def _add_code(doc: Document, lines: list[str]) -> None:
    p = doc.add_paragraph()
    p.paragraph_format.left_indent = Pt(12)
    p.paragraph_format.space_before = Pt(2)
    p.paragraph_format.space_after = Pt(2)
    r = p.add_run("\n".join(lines))
    _set_cjk(r, MONO_FONT)
    r.font.size = Pt(9.5)
    r.font.color.rgb = RGBColor(0x1F, 0x4E, 0x79)


def render_markdown(doc: Document, md: str) -> None:
    lines = md.splitlines()
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]

        if line.strip().startswith("```"):
            i += 1
            buf = []
            while i < n and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            _add_code(doc, buf)
            i += 1
            continue

        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            level = len(m.group(1))
            h = doc.add_heading(level=min(level, 4))
            _add_inline(h, m.group(2).strip())
            i += 1
            continue

        if line.strip() and line.lstrip().startswith("|") and i + 1 < n and _is_sep_row(lines[i + 1]):
            rows = [_split_row(line)]
            i += 2
            while i < n and lines[i].lstrip().startswith("|"):
                rows.append(_split_row(lines[i]))
                i += 1
            _add_table(doc, rows)
            continue

        if re.match(r"^\s*[-*]\s+", line):
            p = doc.add_paragraph(style="List Bullet")
            _add_inline(p, re.sub(r"^\s*[-*]\s+", "", line))
            i += 1
            continue
        m = re.match(r"^\s*\d+[\.)]\s+(.*)$", line)
        if m:
            p = doc.add_paragraph(style="List Number")
            _add_inline(p, m.group(1))
            i += 1
            continue

        if line.strip().startswith(">"):
            p = doc.add_paragraph()
            p.paragraph_format.left_indent = Pt(14)
            _add_inline(p, line.strip().lstrip(">").strip())
            for r in p.runs:
                r.italic = True
                r.font.color.rgb = RGBColor(0x55, 0x55, 0x55)
            i += 1
            continue

        if re.fullmatch(r"\s*[-*_]{3,}\s*", line):
            doc.add_paragraph().add_run("\u2014" * 30).font.color.rgb = RGBColor(0xBB, 0xBB, 0xBB)
            i += 1
            continue

        if line.strip():
            p = doc.add_paragraph()
            _add_inline(p, line)
        else:
            doc.add_paragraph()
        i += 1


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("names", nargs="*", default=["实施手册", "总结报告"],
                    help="docs/ 下的文档名(不含.md)，按顺序合并")
    ap.add_argument("-o", "--out", default="文档解析模块_交付文档.docx")
    args = ap.parse_args()

    names = args.names or ["实施手册", "总结报告"]
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = CJK_FONT
    normal.font.size = Pt(10.5)
    rpr = normal.element.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = rpr.makeelement(qn("w:rFonts"), {})
        rpr.append(rfonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(attr), CJK_FONT)

    # 封面
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    tr = title.add_run("文档解析模块")
    tr.bold = True
    tr.font.size = Pt(26)
    _set_cjk(tr)
    sub = doc.add_paragraph()
    sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sr = sub.add_run(" · ".join(names))
    sr.font.size = Pt(14)
    sr.font.color.rgb = RGBColor(0x66, 0x66, 0x66)
    _set_cjk(sr)
    note = doc.add_paragraph()
    note.alignment = WD_ALIGN_PARAGRAPH.CENTER
    nr = note.add_run("（方案与计划 + 实施手册 + 总结报告 · 与代码同步版）")
    nr.font.size = Pt(10)
    nr.font.color.rgb = RGBColor(0x99, 0x99, 0x99)
    _set_cjk(nr)
    doc.add_page_break()

    for idx, name in enumerate(names):
        src = DOCS / f"{name}.md"
        if not src.exists():
            print(f"[skip] 未找到 {src}")
            continue
        render_markdown(doc, src.read_text(encoding="utf-8"))
        if idx < len(names) - 1:
            doc.add_page_break()

    out = DOCS / args.out
    doc.save(str(out))
    print(f"[ok] 已导出 {out}")


if __name__ == "__main__":
    main()

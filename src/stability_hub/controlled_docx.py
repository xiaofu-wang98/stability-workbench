"""Shared Intellective BIO controlled Word (.docx) layout engine.

Produces authentic controlled document chrome matching the QC-运营 templates:
- 3x4 header table with Intellective BIO logo, bilingual/zh/en title, Document Type /
  Document Number / Version Number / dynamic Page (PAGE / NUMPAGES) fields.
- Top-bordered two-line confidential footer:
  公司机密-仅供内部使用 / Company Confidential-Internal Use Only.
- Corporate light-gray (#D9D9D9) table headers, crisp #808080 borders, cell padding,
  repeating table headers, and cantSplit data rows.
- Dedicated Portrait Page 1 Approval Page + Distribution table, Portrait/Landscape
  section switching for wide data tables, auto-extracted Abbreviation table, and
  Change History table with Document Review row.
"""
from __future__ import annotations

from pathlib import Path
import re
from typing import Iterable, Sequence

from docx.enum.section import WD_ORIENT, WD_SECTION_START
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
LOGO_PATH = ASSETS_DIR / "intellective_bio_logo.png"

HEADER_FILL_HEX = "D9D9D9"
BORDER_HEX = "808080"
TEXT_DARK = RGBColor(0x11, 0x18, 0x27)
TEXT_MUTED = RGBColor(0x37, 0x41, 0x51)

# Standard QC/BioPharma abbreviations auto-selected when referenced in report text
ABBREVIATION_CATALOG: tuple[tuple[str, str, str], ...] = (
    ("SEC", "分子排阻色谱", "Size Exclusion Chromatography"),
    ("HPLC", "高效液相色谱", "High Performance Liquid Chromatography"),
    ("UPLC", "超高效液相色谱", "Ultra Performance Liquid Chromatography"),
    ("RP-HPLC", "反相高效液相色谱", "Reversed-Phase High Performance Liquid Chromatography"),
    ("RP-UPLC", "反相超高效液相色谱", "Reversed-Phase Ultra Performance Liquid Chromatography"),
    ("CE-SDS", "毛细管十二烷基硫酸钠凝胶电泳", "Capillary Electrophoresis Sodium Dodecyl Sulfate"),
    ("icIEF", "成像毛细管等电聚焦电泳", "Imaged Capillary Isoelectric Focusing"),
    ("CZE", "毛细管区带电泳", "Capillary Zone Electrophoresis"),
    ("CEX", "阳离子交换色谱", "Cation Exchange Chromatography"),
    ("UV", "紫外可见分光光度法", "Ultraviolet-Visible Spectrophotometry"),
    ("ELISA", "酶联免疫吸附测定", "Enzyme-Linked Immunosorbent Assay"),
    ("qPCR", "实时荧光定量聚合酶链式反应", "Quantitative Polymerase Chain Reaction"),
    ("DAR", "药物抗体偶联比", "Drug-to-Antibody Ratio"),
    ("HMW", "高分子量组分", "High Molecular Weight Species"),
    ("LMW", "低分子量组分", "Low Molecular Weight Species"),
    ("HCP", "宿主细胞蛋白", "Host Cell Protein"),
    ("DS", "原液", "Drug Substance"),
    ("DP", "成品/制剂", "Drug Product"),
    ("QC", "质量控制", "Quality Control"),
    ("QA", "质量保证", "Quality Assurance"),
    ("OOS", "超标结果", "Out of Specification"),
    ("N/A", "不适用 / 不要求考察", "Not Applicable"),
)


def set_cell_shading(cell, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:shd")):
        tc_pr.remove(existing)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def set_cell_margins(cell, *, top: int = 55, bottom: int = 55, left: int = 90, right: int = 90) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    for existing in tc_pr.findall(qn("w:tcMar")):
        tc_pr.remove(existing)
    mar = OxmlElement("w:tcMar")
    for side, val in (("top", top), ("bottom", bottom), ("left", left), ("right", right)):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), str(val))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    tc_pr.append(mar)


def set_table_borders(table, *, color: str = BORDER_HEX, sz: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    for existing in tbl_pr.findall(qn("w:tblBorders")):
        tbl_pr.remove(existing)
    borders = OxmlElement("w:tblBorders")
    for edge in ("top", "left", "bottom", "right", "insideH", "insideV"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), sz)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)
        borders.append(el)
    tbl_pr.append(borders)


def set_table_fixed_width(table, col_widths_in: Sequence[float]) -> None:
    total_dxa = int(round(sum(col_widths_in) * 1440))
    tbl_pr = table._tbl.tblPr
    for tag in ("w:tblW", "w:tblLayout"):
        for existing in tbl_pr.findall(qn(tag)):
            tbl_pr.remove(existing)
    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(total_dxa))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tbl_pr.append(layout)

    # Update tblGrid so Word / LibreOffice respect exact widths
    for existing in table._tbl.findall(qn("w:tblGrid")):
        table._tbl.remove(existing)
    grid = OxmlElement("w:tblGrid")
    for w in col_widths_in:
        gc = OxmlElement("w:gridCol")
        gc.set(qn("w:w"), str(int(round(w * 1440))))
        grid.append(gc)
    tbl_pr.addnext(grid)

    for row in table.rows:
        seen_tcs = set()
        for ci, cell in enumerate(row.cells):
            if id(cell._tc) in seen_tcs:
                continue
            seen_tcs.add(id(cell._tc))
            span_el = cell._tc.find(".//" + qn("w:gridSpan"))
            span = int(span_el.get(qn("w:val"))) if span_el is not None and span_el.get(qn("w:val")) else 1
            w_sum = sum(col_widths_in[ci : min(ci + span, len(col_widths_in))])
            tc_pr = cell._tc.get_or_add_tcPr()
            for ex in tc_pr.findall(qn("w:tcW")):
                tc_pr.remove(ex)
            tc_w = OxmlElement("w:tcW")
            tc_w.set(qn("w:w"), str(int(round(w_sum * 1440))))
            tc_w.set(qn("w:type"), "dxa")
            tc_pr.append(tc_w)


def _apply_run_font(run, *, size_pt: float = 9.5, bold: bool = False, color: RGBColor = TEXT_DARK, font_zh: str = "宋体", font_en: str = "Arial") -> None:
    run.font.name = font_en
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.font.color.rgb = color
    r_pr = run._r.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.insert(0, r_fonts)
    r_fonts.set(qn("w:ascii"), font_en)
    r_fonts.set(qn("w:hAnsi"), font_en)
    r_fonts.set(qn("w:eastAsia"), font_zh)
    r_fonts.set(qn("w:cs"), font_en)


def _add_field(paragraph, field_name: str, *, size_pt: float = 9.0) -> None:
    run = paragraph.add_run()
    _apply_run_font(run, size_pt=size_pt)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_name} "
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run._r.append(fld_begin)
    run._r.append(instr)
    run._r.append(fld_sep)
    run._r.append(fld_end)


def set_cell_text(
    cell,
    text: str,
    *,
    size_pt: float = 9.0,
    bold: bool = False,
    align: WD_ALIGN_PARAGRAPH = WD_ALIGN_PARAGRAPH.LEFT,
    fill: str | None = None,
    color: RGBColor = TEXT_DARK,
    pad_v: int = 55,
    pad_h: int = 90,
) -> None:
    cell.text = ""
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    set_cell_margins(cell, top=pad_v, bottom=pad_v, left=pad_h, right=pad_h)
    if fill:
        set_cell_shading(cell, fill)
    lines = str(text or "").split("\n")
    for idx, line in enumerate(lines):
        p = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
        p.alignment = align
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.line_spacing = 1.12
        run = p.add_run(line)
        _apply_run_font(run, size_pt=size_pt, bold=bold, color=color)


def configure_document_styles(doc) -> None:
    """Apply clean corporate Intellective BIO typography (SimSun + Arial, dark ink, no default bright blue)."""
    normal = doc.styles["Normal"]
    normal.font.name = "Arial"
    normal.font.size = Pt(10)
    normal.font.color.rgb = TEXT_DARK
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(5)
    normal.paragraph_format.line_spacing = 1.2
    r_fonts = normal.element.get_or_add_rPr().get_or_add_rFonts()
    r_fonts.set(qn("w:ascii"), "Arial")
    r_fonts.set(qn("w:hAnsi"), "Arial")
    r_fonts.set(qn("w:eastAsia"), "宋体")

    for style_name, size_pt, before_pt, after_pt in (
        ("Title", 14, 4, 8),
        ("Heading 1", 11.5, 10, 5),
        ("Heading 2", 10.5, 8, 4),
        ("Heading 3", 10, 6, 3),
    ):
        if style_name not in doc.styles:
            continue
        st = doc.styles[style_name]
        st.font.name = "Arial"
        st.font.size = Pt(size_pt)
        st.font.bold = True
        st.font.color.rgb = TEXT_DARK
        st.paragraph_format.space_before = Pt(before_pt)
        st.paragraph_format.space_after = Pt(after_pt)
        st.paragraph_format.keep_with_next = True
        rf = st.element.get_or_add_rPr().get_or_add_rFonts()
        rf.set(qn("w:ascii"), "Arial")
        rf.set(qn("w:hAnsi"), "Arial")
        rf.set(qn("w:eastAsia"), "黑体")

    # Strip ugly blue bottom rules from default Word Title/Heading styles
    for border in doc.styles.element.xpath(".//w:pBdr"):
        border.getparent().remove(border)


def configure_section_geometry(section, *, landscape: bool = False) -> None:
    if landscape:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width, section.page_height = Inches(11.69), Inches(8.27)
        section.top_margin = Inches(1.55)
        section.bottom_margin = Inches(0.85)
        section.left_margin = Inches(0.75)
        section.right_margin = Inches(0.75)
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width, section.page_height = Inches(8.27), Inches(11.69)
        section.top_margin = Inches(1.65)
        section.bottom_margin = Inches(0.9)
        section.left_margin = Inches(0.95)
        section.right_margin = Inches(0.95)
    section.header_distance = Inches(0.45)
    section.footer_distance = Inches(0.42)


def apply_controlled_header_footer(
    section,
    *,
    title: str,
    doc_type: str = "TD",
    doc_number: str = "N/A",
    version: str = "1.0",
    language: str = "bilingual",
) -> None:
    """Attach the standard 3x4 Intellective BIO controlled header table and confidential footer."""
    is_landscape = section.orientation == WD_ORIENT.LANDSCAPE
    col_widths = (1.65, 4.45, 2.40, 1.69) if is_landscape else (1.42, 2.28, 1.72, 0.95)

    # Header
    header = section.header
    header.is_linked_to_previous = False
    for p in list(header.paragraphs):
        if p._p.getparent() is not None and len(header.paragraphs) > 1:
            p._p.getparent().remove(p._p)
    for t in list(header.tables):
        t._tbl.getparent().remove(t._tbl)
    if header.paragraphs:
        header.paragraphs[0].text = ""
        header.paragraphs[0].paragraph_format.space_before = Pt(0)
        header.paragraphs[0].paragraph_format.space_after = Pt(0)
        header.paragraphs[0].paragraph_format.line_spacing = Pt(1)

    htbl = header.add_table(rows=3, cols=4, width=Inches(sum(col_widths)))
    htbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(htbl, color=BORDER_HEX, sz="4")

    # Row 0: [Logo] | [Merged Title across cols 1..3]
    logo_cell = htbl.cell(0, 0)
    logo_cell.text = ""
    logo_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    set_cell_margins(logo_cell, top=40, bottom=40, left=60, right=60)
    lp = logo_cell.paragraphs[0]
    lp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    lp.paragraph_format.space_before = Pt(0)
    lp.paragraph_format.space_after = Pt(0)
    if LOGO_PATH.is_file():
        lp.add_run().add_picture(str(LOGO_PATH), width=Inches(1.18))
    else:
        r_fb = lp.add_run("Intellective BIO")
        _apply_run_font(r_fb, size_pt=10.5, bold=True, color=RGBColor(0x0E, 0x62, 0x99))

    title_cell = htbl.cell(0, 1).merge(htbl.cell(0, 3))
    set_cell_text(
        title_cell,
        title,
        size_pt=10.5 if "\n" not in title else 9.5,
        bold=False,
        align=WD_ALIGN_PARAGRAPH.CENTER,
        pad_v=50,
        pad_h=80,
    )

    # Row 1: Controlled metadata labels
    if language == "en":
        r1_labels = ("Document Type", "Document Number", "Version Number", "Page")
    elif language == "zh":
        r1_labels = ("文件类型", "文件编号", "版本号", "页码")
    else:
        r1_labels = (
            "文件类型\nDocument Type",
            "文件编号\nDocument Number",
            "版本号\nVersion Number",
            "页码\nPage",
        )
    for ci, lbl in enumerate(r1_labels):
        set_cell_text(
            htbl.cell(1, ci),
            lbl,
            size_pt=8.5,
            bold=False,
            align=WD_ALIGN_PARAGRAPH.CENTER,
            pad_v=35,
            pad_h=50,
        )

    # Row 2: Controlled metadata values + dynamic PAGE / NUMPAGES
    set_cell_text(htbl.cell(2, 0), doc_type or "TD", size_pt=9.0, align=WD_ALIGN_PARAGRAPH.CENTER, pad_v=35, pad_h=50)
    set_cell_text(htbl.cell(2, 1), doc_number or "N/A", size_pt=9.0, align=WD_ALIGN_PARAGRAPH.CENTER, pad_v=35, pad_h=50)
    set_cell_text(htbl.cell(2, 2), version or "1.0", size_pt=9.0, align=WD_ALIGN_PARAGRAPH.CENTER, pad_v=35, pad_h=50)

    page_cell = htbl.cell(2, 3)
    page_cell.text = ""
    page_cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    set_cell_margins(page_cell, top=35, bottom=35, left=40, right=40)
    pp = page_cell.paragraphs[0]
    pp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pp.paragraph_format.space_before = Pt(0)
    pp.paragraph_format.space_after = Pt(0)
    _add_field(pp, "PAGE", size_pt=9.0)
    sep_r = pp.add_run(" / ")
    _apply_run_font(sep_r, size_pt=9.0)
    _add_field(pp, "NUMPAGES", size_pt=9.0)

    # Set exact row heights & column widths matching IP163C / IP281 controlled header
    for row, h_in in zip(htbl.rows, (0.62, 0.38, 0.28), strict=True):
        row.height = Inches(h_in)
    set_table_fixed_width(htbl, col_widths)

    # Remove initial empty spacer paragraph above header table if Word added one
    hdr_children = list(header._element)
    if len(hdr_children) >= 2 and hdr_children[0].tag == qn("w:p") and not "".join(hdr_children[0].itertext()).strip():
        header._element.remove(hdr_children[0])

    # Footer: crisp top rule + centered confidential bilingual notice
    footer = section.footer
    footer.is_linked_to_previous = False
    for p in list(footer.paragraphs)[1:]:
        p._p.getparent().remove(p._p)
    fp = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
    fp.text = ""
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp.paragraph_format.space_before = Pt(2)
    fp.paragraph_format.space_after = Pt(0)
    fp.paragraph_format.line_spacing = 1.15
    p_pr = fp._p.get_or_add_pPr()
    for ex in p_pr.findall(qn("w:pBdr")):
        p_pr.remove(ex)
    p_bdr = OxmlElement("w:pBdr")
    top_el = OxmlElement("w:top")
    top_el.set(qn("w:val"), "single")
    top_el.set(qn("w:sz"), "4")
    top_el.set(qn("w:space"), "3")
    top_el.set(qn("w:color"), BORDER_HEX)
    p_bdr.append(top_el)
    p_pr.append(p_bdr)

    if language == "en":
        r_en = fp.add_run("Company Confidential-Internal Use Only")
        _apply_run_font(r_en, size_pt=8.0, color=TEXT_MUTED)
    elif language == "zh":
        r_zh = fp.add_run("公司机密-仅供内部使用")
        _apply_run_font(r_zh, size_pt=8.0, color=TEXT_MUTED)
    else:
        r_zh = fp.add_run("公司机密-仅供内部使用\n")
        _apply_run_font(r_zh, size_pt=8.0, color=TEXT_MUTED)
        r_en = fp.add_run("Company Confidential-Internal Use Only")
        _apply_run_font(r_en, size_pt=8.0, color=TEXT_MUTED)


def add_section_break(
    doc,
    *,
    landscape: bool,
    title: str,
    doc_type: str = "TD",
    doc_number: str = "N/A",
    version: str = "1.0",
    language: str = "bilingual",
):
    new_sec = doc.add_section(WD_SECTION_START.NEW_PAGE)
    configure_section_geometry(new_sec, landscape=landscape)
    apply_controlled_header_footer(
        new_sec,
        title=title,
        doc_type=doc_type,
        doc_number=doc_number,
        version=version,
        language=language,
    )
    return new_sec


def style_controlled_table(
    table,
    *,
    header_rows: int = 1,
    col_widths_in: Sequence[float] | None = None,
    center_cols: Iterable[int] = (),
    header_fill: str = HEADER_FILL_HEX,
    font_size: float = 8.5,
    bold_header: bool = False,
) -> None:
    """Format an existing python-docx table with Intellective BIO gray headers, borders, padding & widths."""
    center_set = set(center_cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(table, color=BORDER_HEX, sz="4")
    for r_idx, row in enumerate(table.rows):
        is_hdr = r_idx < header_rows
        tr_pr = row._tr.get_or_add_trPr()
        if is_hdr:
            if tr_pr.find(qn("w:tblHeader")) is None:
                tr_pr.append(OxmlElement("w:tblHeader"))
        else:
            if tr_pr.find(qn("w:cantSplit")) is None:
                tr_pr.append(OxmlElement("w:cantSplit"))
        seen = set()
        for c_idx, cell in enumerate(row.cells):
            if id(cell._tc) in seen:
                continue
            seen.add(id(cell._tc))
            txt = cell.text
            align = WD_ALIGN_PARAGRAPH.CENTER if (is_hdr or c_idx in center_set) else WD_ALIGN_PARAGRAPH.LEFT
            set_cell_text(
                cell,
                txt,
                size_pt=font_size,
                bold=(bold_header and is_hdr),
                align=align,
                fill=header_fill if is_hdr else None,
                pad_v=50 if is_hdr else 45,
                pad_h=75,
            )
    if col_widths_in:
        set_table_fixed_width(table, col_widths_in)


def add_approval_page(
    doc,
    *,
    language: str = "bilingual",
    distribution: str = "QC",
    issue_dept: str = "QA",
    expected: list | None = None,
    flat_expected: list[str] | None = None,
) -> None:
    """Build Page 1 Approval Page + Distribution table matching IP163C / IP281 controlled reports."""
    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Pt(6)
    p_title.paragraph_format.space_after = Pt(10)
    if language == "en":
        r = p_title.add_run("APPROVAL PAGE")
        _apply_run_font(r, size_pt=13.5, bold=True)
    elif language == "zh":
        r = p_title.add_run("审批页")
        _apply_run_font(r, size_pt=13.5, bold=True)
    else:
        r1 = p_title.add_run("审批页\n")
        _apply_run_font(r1, size_pt=13.5, bold=True)
        r2 = p_title.add_run("APPROVAL PAGE")
        _apply_run_font(r2, size_pt=12.5, bold=True)

    if language == "en":
        headers = ("", "Name", "Department/Title", "Signature/Date")
        roles = [
            ("Author", "", "QC Analyst", ""),
            ("Reviewer", "", "QC Manager", ""),
            ("Reviewer", "", "QA Specialist", ""),
            ("Reviewer", "", "Client", ""),
            ("Approver", "", "Client", ""),
            ("Approver", "", "Head of Quality", ""),
        ]
    elif language == "zh":
        headers = ("", "姓名", "部门/职务", "签名/日期")
        roles = [
            ("起草人", "", "QC 运营研究员", ""),
            ("审核人", "", "QC 运营经理", ""),
            ("审核人", "", "QA 运营技术员", ""),
            ("审核人", "", "客户", ""),
            ("批准人", "", "客户", ""),
            ("批准人", "", "质量负责人", ""),
        ]
    else:
        headers = ("", "姓名\nName", "部门/职务\nDepartment/Title", "签名/日期\nSignature/Date")
        roles = [
            ("起草人\nAuthor", "", "QC 运营研究员 / QC Analyst", ""),
            ("审核人\nReviewer", "", "QC 运营经理 / QC Manager", ""),
            ("审核人\nReviewer", "", "QA 运营技术员 / QA Specialist", ""),
            ("审核人\nReviewer", "", "客户 / Client", ""),
            ("批准人\nApprover", "", "客户 / Client", ""),
            ("批准人\nApprover", "", "质量负责人 / Head of Quality", ""),
        ]

    tbl = doc.add_table(rows=1 + len(roles), cols=4)
    for ci, h in enumerate(headers):
        tbl.rows[0].cells[ci].text = h
    for ri, row_vals in enumerate(roles, 1):
        for ci, val in enumerate(row_vals):
            tbl.rows[ri].cells[ci].text = val
    style_controlled_table(
        tbl,
        header_rows=1,
        col_widths_in=(1.25, 1.35, 2.05, 1.72),
        center_cols=(0, 1, 2, 3),
        font_size=9.0,
    )
    # Slightly taller sign-off rows for handwritten/electronic signature
    tbl.rows[0].height = Inches(0.42)
    for r in tbl.rows[1:]:
        r.height = Inches(0.55)
        set_cell_shading(r.cells[0], "F3F4F6")

    if expected is not None:
        expected.append([tuple(c.text for c in r.cells) for r in tbl.rows])
    if flat_expected is not None:
        for r in tbl.rows[1:]:
            for c in r.cells:
                flat_expected.append(c.text)

    # Distribution block
    p_dist = doc.add_paragraph()
    p_dist.paragraph_format.space_before = Pt(16)
    p_dist.paragraph_format.space_after = Pt(6)
    dist_lbl = (
        "Distribution:" if language == "en"
        else ("文件分发：" if language == "zh" else "文件分发 Distribution:")
    )
    r_dl = p_dist.add_run(dist_lbl)
    _apply_run_font(r_dl, size_pt=10.0, bold=True)

    dtbl = doc.add_table(rows=3, cols=2)
    dist_texts = (
        (
            "Distribution Departments:" if language == "en"
            else ("分发部门：" if language == "zh" else "分发部门 Distribution Departments:")
        ),
        distribution or "QC",
        (
            f"Issue Department: {issue_dept}" if language == "en"
            else (f"颁发部门：{issue_dept}" if language == "zh" else f"颁发部门 Issue Department: {issue_dept}")
        ),
    )
    for ri, txt in enumerate(dist_texts):
        dtbl.rows[ri].cells[0].merge(dtbl.rows[ri].cells[1]).text = txt
    style_controlled_table(dtbl, header_rows=1, col_widths_in=(3.18, 3.19), font_size=9.5)
    dtbl.rows[0].height = Inches(0.34)
    dtbl.rows[1].height = Inches(0.55)
    dtbl.rows[2].height = Inches(0.36)
    set_cell_text(dtbl.rows[0].cells[0], dist_texts[0], size_pt=9.5, align=WD_ALIGN_PARAGRAPH.LEFT, fill="F3F4F6")

    if expected is not None:
        expected.append([tuple(c.text for c in r.cells) for r in dtbl.rows])
    if flat_expected is not None:
        for r in dtbl.rows[1:]:
            for c in r.cells:
                flat_expected.append(c.text)

    doc.add_page_break()


def add_change_history_table(
    doc,
    *,
    version: str,
    description: str,
    language: str = "bilingual",
    expected: list | None = None,
    flat_expected: list[str] | None = None,
) -> None:
    """Build Page 7 Change History table with Document Review row."""
    if language == "en":
        hdrs = ("Revision", "Brief Description of Change")
        rev_lbl = "Document Review"
        desc = description.strip() or "New document."
    elif language == "zh":
        hdrs = ("版本号", "变更的概述")
        rev_lbl = "文件复审"
        desc = description.strip() or "新起草。"
    else:
        hdrs = ("版本号\nRevision", "变更的概述\nBrief Description of Change")
        rev_lbl = "文件复审\nDocument Review"
        desc = description.strip() or "新起草。 / New document."

    tbl = doc.add_table(rows=3, cols=2)
    tbl.rows[0].cells[0].text, tbl.rows[0].cells[1].text = hdrs
    tbl.rows[1].cells[0].text, tbl.rows[1].cells[1].text = version or "1.0", desc
    tbl.rows[2].cells[0].text, tbl.rows[2].cells[1].text = rev_lbl, ""
    style_controlled_table(
        tbl,
        header_rows=1,
        col_widths_in=(1.45, 4.92),
        center_cols=(0,),
        font_size=9.0,
    )
    tbl.rows[0].height = Inches(0.42)
    tbl.rows[1].height = Inches(0.48)
    tbl.rows[2].height = Inches(0.48)
    if expected is not None:
        expected.append([tuple(c.text for c in r.cells) for r in tbl.rows])
    if flat_expected is not None:
        for r in tbl.rows[1:]:
            for c in r.cells:
                flat_expected.append(c.text)


def extract_abbreviations(corpus: str, *, language: str = "bilingual") -> list[tuple[str, str]]:
    """Return matching (Abbreviation, Full Name) pairs present in the report text."""
    text = corpus or ""
    rows: list[tuple[str, str]] = []
    for abbr, zh, en in ABBREVIATION_CATALOG:
        # Match token boundary cleanly (also allow SEC-HPLC to trigger both SEC and HPLC)
        pat = r"(?<![A-Za-z])" + re.escape(abbr) + r"(?![A-Za-z])"
        if re.search(pat, text, re.I):
            full = en if language == "en" else (zh if language == "zh" else f"{zh} {en}")
            rows.append((abbr, full))
    if not rows:
        # Always include minimal core QC/QA/N/A rows so Section 2 is never empty
        for abbr, zh, en in (("QC", "质量控制", "Quality Control"), ("QA", "质量保证", "Quality Assurance"), ("N/A", "不适用 / 不要求考察", "Not Applicable")):
            full = en if language == "en" else (zh if language == "zh" else f"{zh} {en}")
            rows.append((abbr, full))
    return rows


_ORIENTATION_PATTERNS: tuple[tuple[str, str, str], ...] = (
    (r"倒置|\binverted\b", "倒置", "Inverted"),
    (r"正置|直立|立置|\bupright\b", "正置", "Upright"),
    (r"侧置|平置|水平|\bhorizontal\b|\bside\b", "侧置", "Horizontal"),
)


def detect_orientation_from_entries(entries, snapshot: dict | None = None, *, language: str = "bilingual") -> str:
    """Detect sample placement orientation (e.g. 正置/倒置) from worksheet evidence or raw Excel sheet names."""
    import json

    evidence_map = (snapshot or {}).get("worksheet_evidence", {}) if snapshot else {}
    found_codes: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _scan_text(txt: str):
        if not txt:
            return
        for pat, zh, en in _ORIENTATION_PATTERNS:
            if zh not in seen and re.search(pat, txt, re.I):
                seen.add(zh)
                found_codes.append((zh, en))

    for item in entries:
        entry = item[0] if isinstance(item, tuple) else item
        slot_id = (entry.get("display") or {}).get("slot_id")
        if slot_id and slot_id in evidence_map:
            _scan_text(str(evidence_map[slot_id].get("orientation") or ""))
        ver = entry.get("adopted") or entry.get("display") or {}
        src_raw = ver.get("source_json")
        if src_raw:
            try:
                srcs = json.loads(src_raw) if isinstance(src_raw, str) else src_raw
                for src in srcs:
                    raw = src.get("raw_json") or {}
                    _scan_text(str((raw.get("location") or {}).get("section") or ""))
                    fields = raw.get("fields") or {}
                    _scan_text(str(fields.get("study_title") or ""))
                    _scan_text(str(fields.get("condition") or ""))
            except Exception:
                pass

    if not found_codes:
        return ""
    # Order Upright before Inverted before Horizontal
    order = {"正置": 0, "倒置": 1, "侧置": 2}
    found_codes.sort(key=lambda pair: order.get(pair[0], 9))
    if language == "en":
        return " / ".join(en for _, en in found_codes)
    if language == "zh":
        return " / ".join(zh for zh, _ in found_codes)
    return " / ".join(f"{zh}/{en}" for zh, en in found_codes)


def orientation_sort_key(orient_text: str) -> int:
    txt = orient_text or ""
    if "正置" in txt or "Upright" in txt:
        return 0
    if "倒置" in txt or "Inverted" in txt:
        return 1
    if "侧置" in txt or "Horizontal" in txt:
        return 2
    return 9

"""Controlled 12-chapter Stability Study Protocol (.docx) generator aligned to Intellective BIO IP501 (single-batch) & FX01 (multi-batch) templates."""
from __future__ import annotations

import hashlib
from io import BytesIO
import re
from typing import Any, Literal

from pydantic import Field

from .display_formatting import translate_qc_text
from .models import Model, digest
from .permissions import Capability, require
from .platform_catalog import resolve_category_metadata
from .workflow_common import WorkflowError, encoded, project_row, uid


DEFAULT_PROTOCOL_PURPOSE_ZH = (
    "考察本品在规定贮存条件（长期试验和加速试验）下的稳定性。加速试验是通过提高温湿度探讨药物的稳定性，"
    "为设计、包装、运输、贮存提供依据。长期试验是在设定的贮存条件范围内进行，其目的是为制定效期提供依据。"
)
DEFAULT_PROTOCOL_PURPOSE_EN = (
    "To study the stability of the product under specified storage conditions (long-term and accelerated studies). "
    "Accelerated study is to study the stability of drugs by increasing the temperature and humidity, and provide "
    "basis for design, packaging, transportation and storage. Long-term study is conducted within a set range of "
    "storage conditions and is intended to provide a basis for establishing the shelf life."
)
DEFAULT_PROTOCOL_RESP_ZH = (
    "• QC样品管理员：负责起草稳定性研究考察方案、取样分样登记及撰写总结报告。\n"
    "• QC分析员：负责每个稳定性考察时间点样品的检验工作及检验记录撰写。\n"
    "• QC文控：负责每个考察时间点检验数据汇总及检验记录审核归档。\n"
    "• QC运营经理：负责审核方案、监督取样分样及审核检验记录与总结报告。\n"
    "• QA：负责审核稳定性研究考察方案、检验记录及总结报告。\n"
    "• 客户 / 质量负责人：负责稳定性研究考察方案和报告的审核与批准。"
)
DEFAULT_PROTOCOL_RESP_EN = (
    "• QC Sample Administrator: Drafting stability protocol, sampling/distribution/documentation, and preparing summary reports.\n"
    "• QC Analyst: Sample testing and recording test results at each timepoint.\n"
    "• QC Documentation Controller: Summarizing testing data and archiving testing records.\n"
    "• QC Operation Manager: Reviewing protocol, supervising sampling, and reviewing records and reports.\n"
    "• QA: Reviewing protocol, testing records, and summary reports.\n"
    "• Client / Quality Head: Reviewing and approving stability study protocol and reports."
)

# Exact 7-row Responsibilities table matching IP501 controlled template (SME #5)
TEMPLATE_RESPONSIBILITY_ROWS: tuple[tuple[str, str, str, str], ...] = (
    (
        "QC样品管理员",
        "QC Sample Administrator",
        "1.负责起草稳定性研究考察方案；\n2.负责每个稳定性考察时间点的取样、分样、登记；\n3.考察完成后，撰写总结报告并保存。",
        "1. Responsible for drafting the stability study protocol.\n2. Responsible for sampling, distribution and documentation at each stability study timepoint.\n3. After the stability study is completed, prepare and save the summary reports.",
    ),
    (
        "QC分析员",
        "QC Analyst",
        "1.负责每个稳定性考察时间点样品的检验工作；\n2.负责撰写每个稳定性考察时间点的检验记录。",
        "1. Responsible for the sample testing at each stability study timepoint.\n2. Responsible for recording test results for each stability study timepoint.",
    ),
    (
        "QC文控",
        "QC Documentation Controller",
        "1.对每个稳定性考察时间点的检验数据进行汇总；\n2.审核归档每个时间点的检验记录。",
        "1. Summarize testing data at each stability study timepoint.\n2. Review and archive testing records at each stability study timepoint.",
    ),
    (
        "QC运营经理",
        "QC Operation Manager",
        "1.负责审核稳定性研究考察方案；\n2.负责监督每个稳定性考察时间点的取样、分样、登记情况；\n3.负责审核每个时间点的检验记录及总结报告。",
        "1. Responsible for reviewing stability study protocol.\n2. Responsible for supervising sampling, samples distribution and documentation at each stability study timepoint.\n3. Responsible for reviewing testing records and summary report at each stability study timepoint.",
    ),
    (
        "QA",
        "QA",
        "1.负责审核稳定性研究考察方案；\n2.负责审核总结报告；\n3.负责稳定性考察样品检验记录的审核。",
        "1. Responsible for reviewing stability study protocol.\n2. Responsible for reviewing summary report.\n3. Responsible for reviewing testing records.",
    ),
    (
        "客户",
        "Client",
        "负责稳定性研究考察方案和报告的审核和批准。",
        "Responsible for reviewing and approving stability study protocol and reports.",
    ),
    (
        "质量负责人",
        "Quality Head",
        "负责稳定性研究考察方案和报告的批准。",
        "Responsible for approving stability study protocol and reports.",
    ),
)

_STUDY_ORDER = {"long_term": 0, "accelerated": 1, "stress": 2}


class ProtocolSampleEntry(Model):
    product_name: str = ""
    batch: str = ""
    packaging_spec: str = ""
    purpose: str = ""


class ProtocolReferenceStandard(Model):
    name: str = ""
    lot_no: str = ""
    strength: str = ""
    packaging: str = ""
    storage_condition: str = ""


class ProtocolStudyItem(Model):
    category: str = ""
    item: str
    method: str = ""
    criterion: str = ""
    sample_volume_ml: str = ""
    full_test_vials: str = ""
    required_points: list[str] = Field(default_factory=list)


class ProtocolStudySpec(Model):
    section: str = ""
    study: Literal["long_term", "accelerated", "stress"] = "long_term"
    condition: str = ""
    orientation: str = ""
    points: list[str] = Field(default_factory=list)
    items: list[ProtocolStudyItem] = Field(default_factory=list)
    point_testing_qty: dict[str, str] = Field(default_factory=dict)
    point_backup_qty: dict[str, str] = Field(default_factory=dict)
    backup_mode: Literal["pooled", "per_point"] = "pooled"
    testing_qty: str = ""
    backup_qty: str = ""
    total_qty: str = ""
    criteria_mode: Literal["specification", "report_result"] = "specification"
    criteria_text: str = ""
    zero_month_from_release: bool = True


class ProtocolDeliveryRequest(Model):
    template: Literal["ip501", "fx01"] | None = None
    protocol_number: str = ""
    document_version: str = "1.0"
    product_name: str = ""
    batch: str = ""
    sample_type: str = "DS"
    presentation: str = ""
    packaging: str = ""
    purpose: str = "临床批 / Clinical batch"
    process_scale: str = ""
    batch_phase: str = ""
    manufacture_date: str = ""
    start_date: str = ""
    location: str = "常熟工厂"
    site_name: str = "智享生物（苏州）股份有限公司常熟工厂QC实验室"
    site_name_en: str = "QC laboratory of Changshu Site of Intellective Biologics (Suzhou) Co., Ltd."
    specification_name: str = ""
    specification_number: str = ""
    temp_storage_condition: str = ""
    samples: list[ProtocolSampleEntry] = Field(default_factory=list)
    reference_standards: list[ProtocolReferenceStandard] = Field(default_factory=list)
    reference_remark: str = ""
    language: Literal["zh", "en", "bilingual"] = "bilingual"
    purpose_text: str = ""
    responsibility_text: str = ""
    worksheet_ids: list[str] = Field(default_factory=list)
    studies: list[ProtocolStudySpec] = Field(default_factory=list)


def _sample_type_labels(sample_type: str) -> tuple[str, str]:
    st = (sample_type or "DS").strip().upper()
    if st == "DS":
        return "原液", "DS"
    if st == "DP":
        return "制剂", "DP"
    if st == "PLACEBO":
        return "安慰剂", "Placebo"
    return sample_type or "原液", sample_type or "DS"


def _fmt_bi(zh: str, en: str, lang: str, sep: str = "\n") -> str:
    if lang == "en":
        return en
    if lang == "zh":
        return zh
    return f"{zh}{sep}{en}" if en else zh


def _ordinal_month_en(pt: str) -> str:
    m = re.fullmatch(r"(\d+)\s*([MD])", (pt or "").strip(), re.I)
    if not m:
        return pt
    n, unit = int(m.group(1)), m.group(2).upper()
    if unit == "D":
        return f"{n} day" if n == 1 else f"{n} days"
    if n == 0:
        return "0 month"
    suffix = "th" if 11 <= (n % 100) <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix} month"


def _zh_timepoint(pt: str) -> str:
    m = re.fullmatch(r"(\d+)\s*([MD])", (pt or "").strip(), re.I)
    if not m:
        return pt
    n, unit = int(m.group(1)), m.group(2).upper()
    return f"{n}天" if unit == "D" else f"{n}月"


def _parse_int(val: Any) -> int | None:
    s = str(val or "").strip()
    if not s:
        return None
    m = re.search(r"\d+", s)
    return int(m.group(0)) if m else None


def _extract_spec_name_and_number(filename: str) -> tuple[str, str]:
    """Parse e.g. 'STP(C)-QC-IP294-2-001-9.0  IP294原液质量标准（中国）.docx' -> ('IP294原液质量标准（中国）', 'STP(C)-QC-IP294-2-001')."""
    stem = re.sub(r"\.(?:docx|pdf|xlsx)$", "", (filename or "").strip(), flags=re.I)
    if not stem:
        return "", ""
    m = re.search(r"((?:STP|SOP|STB)\([A-Z]\)-[A-Z0-9-]+?)(?:-\d+\.\d+)?(?:\s+|$)", stem)
    spec_no = m.group(1) if m else ""
    name = re.sub(r"^(?:STP|SOP|STB)\([A-Z]\)-[A-Z0-9.-]+\s*", "", stem).strip()
    return name or stem, spec_no


def _extract_temp_condition(studies: list[ProtocolStudySpec], override: str = "") -> str:
    if (override or "").strip():
        return override.strip()
    # Prefer long-term condition temperature (matching IP501 -80℃±10℃ & FX01 -40℃±5℃)
    ordered = sorted(studies, key=lambda s: _STUDY_ORDER.get(s.study, 9))
    for st in ordered:
        cond = (st.condition or "").strip()
        if cond:
            # Take primary temperature segment (before humidity if joined by '·' or ',')
            temp_part = re.split(r"\s*[·,，]\s*", cond)[0].strip()
            if temp_part:
                return temp_part
    return "-80℃±10℃"


def _study_duration_text(st: ProtocolStudySpec) -> str:
    pts = [p.strip() for p in (st.points or []) if p.strip()]
    if not pts:
        return st.condition or "—"
    last = pts[-1]
    cond = (st.condition or "").strip()
    return f"{cond}, {last}" if cond else last


def _spec_citation(req: ProtocolDeliveryRequest, project: str, lang: str) -> str:
    sample_zh, sample_en = _sample_type_labels(req.sample_type)
    spec_name = req.specification_name.strip() or f"{project}{sample_zh}质量标准"
    spec_no = req.specification_number.strip()
    no_part = f"（{spec_no}）" if spec_no else ""
    no_part_en = f" ({spec_no})" if spec_no else ""
    zh = f"参见《{spec_name}》{no_part}"
    en = f"Refer to <Specification of {project} {sample_en}>{no_part_en}"
    return _fmt_bi(zh, en, lang, sep="\n")


def _build_effective_samples(req: ProtocolDeliveryRequest, product_name: str) -> list[ProtocolSampleEntry]:
    if req.samples:
        return [
            ProtocolSampleEntry(
                product_name=(s.product_name or "").strip() or product_name,
                batch=(s.batch or "").strip() or "TBD",
                packaging_spec=(s.packaging_spec or "").strip() or " / ".join(filter(None, (req.packaging.strip(), req.presentation.strip()))) or "—",
                purpose=(s.purpose or "").strip() or req.purpose.strip() or "临床批 / Clinical batch",
            )
            for s in req.samples
        ]
    # Support comma/newline-separated batch list even via legacy req.batch
    raw_batches = [b.strip() for b in re.split(r"[\s,，;；]+", req.batch or "") if b.strip()] or ["待定 / TBD"]
    pkg_spec = "，".join(filter(None, (req.packaging.strip(), req.presentation.strip()))) or "—"
    purp = req.purpose.strip() or "临床批 / Clinical batch"
    return [
        ProtocolSampleEntry(product_name=product_name, batch=b, packaging_spec=pkg_spec, purpose=purp)
        for b in raw_batches
    ]


def _compute_point_quantities(st: ProtocolStudySpec) -> tuple[dict[str, str], dict[str, str], str]:
    """Compute per-timepoint testing qty, backup qty, and total vials from study matrix & overrides."""
    pts = st.points or ["0M", "3M", "6M", "12M"]
    t_qty: dict[str, str] = {}
    b_qty: dict[str, str] = {}
    has_zero_release = st.zero_month_from_release and any(p.upper() in {"0M", "0D", "0"} for p in pts)

    # Compute default per-point testing vials from items' full_test_vials where √ is checked
    for pt in pts:
        if has_zero_release and pt.upper() in {"0M", "0D", "0"}:
            t_qty[pt] = st.point_testing_qty.get(pt, "0") or "0"
            continue
        if pt in st.point_testing_qty and str(st.point_testing_qty[pt]).strip() != "":
            t_qty[pt] = str(st.point_testing_qty[pt]).strip()
            continue
        # Sum full_test_vials of items required at this point (deduplicating shared-vial items if blank)
        vial_sum = 0
        any_vial = False
        for it in st.items:
            if pt in set(it.required_points):
                v = _parse_int(it.full_test_vials)
                if v is not None:
                    vial_sum += v
                    any_vial = True
        t_qty[pt] = str(vial_sum) if any_vial else ""

    for pt in pts:
        if pt in st.point_backup_qty and str(st.point_backup_qty[pt]).strip() != "":
            b_qty[pt] = str(st.point_backup_qty[pt]).strip()
        elif has_zero_release and pt.upper() in {"0M", "0D", "0"}:
            b_qty[pt] = "0"

    # Calculate total vials
    test_sum = sum(_parse_int(v) or 0 for v in t_qty.values())
    if st.backup_mode == "per_point" or any(_parse_int(v) for k, v in b_qty.items() if k.upper() not in {"0M", "0D", "0"}):
        backup_sum = sum(_parse_int(v) or 0 for v in b_qty.values())
    else:
        backup_sum = _parse_int(st.backup_qty) or 0
    computed_total = test_sum + backup_sum
    total_str = (st.total_qty or "").strip() or (str(computed_total) if computed_total > 0 else "")
    return t_qty, b_qty, total_str


def render_protocol_docx(
    project: str,
    req: ProtocolDeliveryRequest,
    studies: list[ProtocolStudySpec] | None = None,
) -> bytes:
    """Render 12-chapter controlled Stability Study Protocol (.docx) aligned to IP501 & FX01 templates."""
    if studies is None:
        studies = list(req.studies)
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Pt
    from .controlled_docx import (
        add_approval_page,
        add_change_history_table,
        add_section_break,
        apply_controlled_header_footer,
        configure_document_styles,
        configure_section_geometry,
        style_controlled_table,
    )

    lang = req.language
    sample_zh, sample_en = _sample_type_labels(req.sample_type)
    product_name = req.product_name.strip() or f"{project}{sample_zh}"
    protocol_no = req.protocol_number.strip() or f"STB(C)-QC-{project}-P-001"
    version_no = req.document_version.strip() or "1.0"
    ordered_studies = sorted(studies, key=lambda s: (_STUDY_ORDER.get(s.study, 9), s.condition))
    eff_samples = _build_effective_samples(req, product_name)
    fx_layout = (req.template or ("fx01" if len(eff_samples) > 1 else "ip501")) == "fx01"

    if lang == "en":
        header_title = f"Stability Study Protocol of {project} {sample_en}"
    elif lang == "zh":
        header_title = f"{project}{sample_zh}稳定性考察方案"
    else:
        header_title = f"{project}{sample_zh}稳定性考察方案\nStability Study Protocol of {project} {sample_en}"

    doc = Document()
    configure_document_styles(doc)
    sec0 = doc.sections[0]
    configure_section_geometry(sec0, landscape=False)
    apply_controlled_header_footer(
        sec0,
        title=header_title,
        doc_type="TD",
        doc_number=protocol_no,
        version=version_no,
        language=lang,
    )

    def _add_note(text: str):
        p = doc.add_paragraph(text)
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(6)
        for r in p.runs:
            r.font.size = Pt(8.5)

    def _add_caption(text: str):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(4)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.keep_with_next = True
        r = p.add_run(text)
        r.bold = True
        r.font.size = Pt(9.0)

    # Page 1: Controlled Approval Page + Distribution
    add_approval_page(doc, language=lang, distribution="QC", issue_dept="QA")

    def _heading(number, zh, en):
        return doc.add_heading(f"{number} {_fmt_bi(zh, en, lang, sep='')}", 1)

    _heading(1, "目的", "Purpose")
    if fx_layout:
        p1_zh = (f"考察{project}{sample_zh}的稳定性，包括长期试验及加速试验，长期试验是在设定的贮存条件范围内进行，"
                 "其目的是为制定药品的有效期提供依据，加速试验是通过提高温度，探讨药物的稳定性，为设计、包装、运输、贮存提供依据。")
        p1_en = (f"To investigate the stability of {project} {sample_en} including long-term and accelerated tests. "
                 "The long-term test is conducted within the set storage condition range, with the purpose of providing a basis for determining the expiry date of the drug. "
                 "The accelerated test is conducted by increasing the temperature to explore the stability of the drug, providing a basis for design, packaging, transportation, and storage.")
    else:
        p1_zh = (f"考察{project}项目{sample_zh}的稳定性，包括{project}项目{sample_zh}长期试验和加速试验。"
                 "加速试验是通过提高温湿度探讨药物的稳定性，为设计、包装、运输、贮存提供依据。"
                 "长期试验是在设定的贮存条件范围内进行，其目的是为制定效期提供依据。")
        p1_en = (f"To study the stability of {project} {sample_en}, including {project} {sample_en} long-term stability experiment. "
                 "Accelerated study is to study the stability of drugs by increasing the temperature and humidity, and provide basis for design, packaging, transportation and storage. "
                 f"Long-term study is conducted within a set range of storage conditions and is intended to provide a basis for establishing the shelf life of a proposed (or approved) {sample_en}.")
    doc.add_paragraph(_fmt_bi(p1_zh, p1_en, lang))

    _heading(2, "范围", "Scope")
    if fx_layout:
        p2_zh = f"本方案适用于智享生物（苏州）股份有限公司常熟工厂QC实验室对{project}{sample_zh}的稳定性考察。"
        p2_en = f"This protocol is applicable for the stability study of IP {project} {sample_en} in Changshu QC laboratory of Intellective Biologics (Suzhou) Co., Ltd."
    else:
        p2_zh = f"本方案适用于智享生物（苏州）股份有限公司常熟工厂QC实验室对{project}项目{sample_zh}的稳定性试验的研究。"
        p2_en = f"This protocol is applicable for the stability study of {project} {sample_en} in QC laboratory of Changshu Site of Intellective Biologics (Suzhou) Co., Ltd."
    doc.add_paragraph(_fmt_bi(p2_zh, p2_en, lang))

    _heading(3, "样品", "Samples")
    s_zh = sample_zh if fx_layout else f"{project}项目{sample_zh}"
    s_en = sample_en if fx_layout else f"the {project} {sample_en}"
    doc.add_paragraph(_fmt_bi(f"本方案考察的{s_zh}稳定性样品见下表：",
                              f"The information of {s_en} investigated in this protocol {'is' if fx_layout else 'are'} shown in the following table:", lang))
    s_hdrs = (
        _fmt_bi("批号", "Batch No.", lang),
        _fmt_bi("包装及规格", "Package and Strength" if fx_layout else "Package and Specifications", lang),
        _fmt_bi("用途", "Purpose", lang),
    )
    if not fx_layout:
        s_hdrs = ("", *s_hdrs)
    samples = [(s.batch, s.packaging_spec, s.purpose) if fx_layout else
               (s.product_name, s.batch, s.packaging_spec, s.purpose) for s in eff_samples]
    sample_tbl = doc.add_table(rows=1 + len(samples), cols=len(s_hdrs))
    for row, values in zip(sample_tbl.rows, [s_hdrs, *samples], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    style_controlled_table(sample_tbl, header_rows=1,
                           col_widths_in=(1.60, 3.20, 1.57) if fx_layout else (1.55, 1.50, 1.97, 1.35),
                           center_cols=range(len(s_hdrs)), font_size=8.5)

    def _study_contents(number):
        _heading(number, "研究内容", "Study Contents")
        zh_study = {"long_term": "长期稳定性试验", "accelerated": "加速稳定性试验", "stress": "强力破坏稳定性试验"}
        en_study = {"long_term": "the long-term stability study", "accelerated": "the accelerated stability study", "stress": "the stress stability study"}
        kinds = list(dict.fromkeys(st.study for st in ordered_studies))
        zh_list = "和".join(zh_study[kind] for kind in kinds)
        en_list = " and ".join(en_study[kind] for kind in kinds)
        suffix = "两个部分" if len(kinds) == 2 else ""
        doc.add_paragraph(_fmt_bi(f"包括{s_zh}的{zh_list}{suffix}，考察条件见下表：",
                                  f"Include {en_list} of {sample_en if fx_layout else f'{project} {sample_en}'}. The storage conditions are shown in the table below{'.' if fx_layout else ':'}",
                                  lang))
        cond_tbl = doc.add_table(rows=1 + len(ordered_studies), cols=2)
        cond_tbl.rows[0].cells[0].text = _fmt_bi("试验类别", "The category of study", lang, sep="" if fx_layout else "\n")
        cond_tbl.rows[0].cells[1].text = (_fmt_bi("考察条件", "Inspection conditions", lang, sep="") if fx_layout
                                          else _fmt_bi("考察条件及时间", "Study Conditions and Duration", lang))
        zh_labels = {"long_term": "长期试验" if fx_layout else "长期稳定性",
                     "accelerated": "加速试验" if fx_layout else "加速稳定性", "stress": "强力破坏"}
        for ri, st in enumerate(ordered_studies, 1):
            label_en = "Accelerate stability study" if fx_layout and st.study == "accelerated" else en_study[st.study].removeprefix("the ").capitalize()
            cond_tbl.rows[ri].cells[0].text = _fmt_bi(zh_labels[st.study], label_en, lang, sep="" if fx_layout else " ")
            dur = _study_duration_text(st)
            cond_tbl.rows[ri].cells[1].text = f"{dur}（{st.orientation}）" if st.orientation else dur
        style_controlled_table(cond_tbl, header_rows=1, col_widths_in=(2.35, 4.02), center_cols=(0, 1), font_size=8.8)

    def _reference_standards(number):
        _heading(number, "参考品", "Reference Standard")
        doc.add_paragraph(_fmt_bi("本方案考察使用的参考品信息见下表：",
                                  "The reference standard information used in this protocol is shown in the table below:"
                                  if fx_layout else "The reference standards information in this protocol are listed in the table below:", lang))
        refs = req.reference_standards or [ProtocolReferenceStandard()]
        headers = (
            _fmt_bi("批号", "Batch No." if fx_layout else "Lot. No", lang), _fmt_bi("规格", "Strength", lang),
            _fmt_bi("包装", "Package", lang), _fmt_bi("储存条件", "Storage Condition", lang),
        )
        if fx_layout:
            headers = (_fmt_bi("品名", "Sample Name", lang), *headers)
        ref_tbl = doc.add_table(rows=1 + len(refs), cols=len(headers))
        for cell, label in zip(ref_tbl.rows[0].cells, headers, strict=True):
            cell.text = label
        for row, ref in zip(ref_tbl.rows[1:], refs, strict=True):
            values = (ref.lot_no, ref.strength, ref.packaging, ref.storage_condition)
            if fx_layout:
                values = (ref.name, *values)
            for cell, value in zip(row.cells, values, strict=True):
                cell.text = value
        widths = (1.30, 1.40, 1.15, 1.37, 1.15) if fx_layout else (1.75, 1.40, 1.82, 1.40)
        style_controlled_table(ref_tbl, header_rows=1, col_widths_in=widths, center_cols=range(len(headers)), font_size=8.5)
        if not fx_layout:
            for ref in refs:
                if ref.name.strip():
                    _add_note(f"{ref.lot_no} {ref.name}".strip())
        remark = req.reference_remark.strip()
        if not remark and not fx_layout:
            remark = _fmt_bi("备注：参考品标定浓度详见标定报告。",
                              "Remark: The calibration concentration of the reference standard will be indicated in the calibration report.", lang)
        if remark:
            _add_note(remark)

    if fx_layout:
        _reference_standards(4)
        _study_contents(5)
    else:
        _study_contents(4)
        _reference_standards(5)

    # =====================================================================
    # Chapter 6: 职责 Responsibilities (SME #5 — exact 7-row IP501 table)
    # =====================================================================
    _heading(6, "职责", "Responsibilities")
    if req.responsibility_text.strip():
        doc.add_paragraph(req.responsibility_text.strip())
    resp_tbl = doc.add_table(rows=1 + len(TEMPLATE_RESPONSIBILITY_ROWS), cols=2)
    resp_tbl.rows[0].cells[0].text = _fmt_bi("部门/职位", "Department/Position", lang)
    resp_tbl.rows[0].cells[1].text = _fmt_bi("职责", "Responsibilities", lang)
    for ri, (role_zh, role_en, duty_zh, duty_en) in enumerate(TEMPLATE_RESPONSIBILITY_ROWS, 1):
        resp_tbl.rows[ri].cells[0].text = _fmt_bi(role_zh, role_en, lang)
        resp_tbl.rows[ri].cells[1].text = _fmt_bi(duty_zh, duty_en, lang)
    style_controlled_table(resp_tbl, header_rows=1, col_widths_in=(1.55, 4.82), center_cols=(0,), font_size=8.5)

    # =====================================================================
    # Chapter 7: 检测项目和取样规定 Test items and Sampling Regulations (SME #7)
    # =====================================================================
    h7 = _heading(7, "取样规定", "Sampling Regulations")
    h7.paragraph_format.page_break_before = True

    # Deduplicate all items across studies in QC 6-category order
    unique_items: list[ProtocolStudyItem] = []
    seen_item_keys: set[tuple[str, str]] = set()
    for st in ordered_studies:
        for it in st.items:
            k = (it.item.strip(), it.method.strip())
            if k not in seen_item_keys:
                seen_item_keys.add(k)
                unique_items.append(it)
    unique_items.sort(
        key=lambda it: (
            resolve_category_metadata(raw_category=it.category, item_text=it.item, method_text=it.method)["category_order"],
            resolve_category_metadata(raw_category=it.category, item_text=it.item, method_text=it.method)["display_order"],
            it.item,
        )
    )

    spec_cite = _spec_citation(req, project, lang)
    item_hdr = _fmt_bi("检测项目", "Test items", lang)
    if fx_layout:
        reg_hdrs = (item_hdr, _fmt_bi("检测方法编号", "No. of analytical Methods", lang),
                    _fmt_bi("全检量（ml）", "Amount of sampling(ml)", lang))
        widths = (2.85, 2.14, 1.38)
        spec_col = 1
    else:
        reg_hdrs = (item_hdr, "", _fmt_bi("检验方法编号", "Test Method Number", lang),
                    _fmt_bi("检验分装量（ml）", "Testing Sample volume (mL)", lang),
                    _fmt_bi("全检量（瓶）", "Total Sampling Quantity for Test (Vials)", lang))
        widths = (0.80, 1.45, 2.02, 1.05, 1.05)
        spec_col = 2
    reg_tbl = doc.add_table(rows=1 + max(1, len(unique_items)), cols=len(reg_hdrs))
    for cell, header in zip(reg_tbl.rows[0].cells, reg_hdrs, strict=True):
        cell.text = header
    if not fx_layout:
        reg_tbl.cell(0, 0).merge(reg_tbl.cell(0, 1)).text = item_hdr
    for row, item in zip(reg_tbl.rows[1:], unique_items, strict=bool(unique_items)):
        item_disp = f"{item.item}（{item.method}）" if item.method and item.method.lower() not in item.item.lower() else item.item
        if lang == "en":
            item_disp = translate_qc_text(item_disp, "en")
        qty = item.sample_volume_ml.strip()
        values = ((item_disp, "", qty) if fx_layout else
                  (item.category, item_disp, "", qty, item.full_test_vials.strip()))
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    spec_cell = reg_tbl.cell(1, spec_col)
    if len(unique_items) > 1:
        spec_cell = spec_cell.merge(reg_tbl.cell(len(unique_items), spec_col))
    spec_cell.text = spec_cite
    style_controlled_table(reg_tbl, header_rows=1, col_widths_in=widths,
                           center_cols=range(spec_col, len(reg_hdrs)), font_size=8.3)

    # =====================================================================
    # Chapter 8: 详细内容 Details (Matrices + Remarks + Sampling Quantity Table + Criteria + Sample Mgmt + Windows)
    # =====================================================================
    need_landscape = any(len(s.points or []) >= 6 for s in ordered_studies)
    if need_landscape:
        add_section_break(
            doc,
            landscape=True,
            title=header_title,
            doc_type="TD",
            doc_number=protocol_no,
            version=version_no,
            language=lang,
        )
    usable_w = 10.19 if need_landscape else 6.37

    _heading(8, "详细内容", "Details")

    table_seq = 0
    mgmt_sub_num = len(ordered_studies) + 1
    mgmt_ref_str = f"8.{mgmt_sub_num}"

    for s_idx, st in enumerate(ordered_studies, 1):
        st_title_zh = {"long_term": "长期稳定性试验", "accelerated": "加速稳定性试验", "stress": "强力破坏试验"}.get(st.study, st.study)
        st_title_en = {"long_term": "Long-term Stability Test", "accelerated": "Accelerated Stability Test", "stress": "Stress Stability Test"}.get(st.study, st.study)
        h_st = doc.add_heading(f"8.{s_idx} {_fmt_bi(st_title_zh, st_title_en, lang, sep=' ')}", 2)
        if s_idx > 1:
            h_st.paragraph_format.page_break_before = True

        pts = st.points or (["0M", "3M", "6M", "9M", "12M", "18M", "24M", "36M"] if st.study == "long_term" else ["0M", "1M", "3M", "6M"])
        cond_full = f"{st.condition}{'（' + st.orientation + '）' if st.orientation else ''}" or "—"
        doc.add_paragraph(_fmt_bi(f"考察条件：{cond_full}。", f"Study condition: {cond_full}.", lang, sep=" "))

        zh_pts_txt = "、".join(
            f"{_zh_timepoint(p)}（放样时间）" if p.upper() in {"0M", "0D", "0"} else _zh_timepoint(p)
            for p in pts
        )
        en_pts_txt = ", ".join(
            f"{_ordinal_month_en(p)} (sample placement time)" if p.upper() in {"0M", "0D", "0"} else _ordinal_month_en(p)
            for p in pts
        )
        doc.add_paragraph(_fmt_bi(f"考察周期：考察第{zh_pts_txt}。", f"Study timepoints: the {en_pts_txt}.", lang, sep=" "))

        table_seq += 1
        matrix_table_num = table_seq
        doc.add_paragraph(_fmt_bi(f"考察项目及取样量统计：参见表{matrix_table_num}。", f"Study items and sampling quantity: Refers to Table {matrix_table_num}.", lang, sep=" "))

        # Matrix Table Caption (表1 / 表3)
        _add_caption(
            _fmt_bi(
                f"表{matrix_table_num}：{st_title_zh}考察项目及取样量统计表",
                f"Table {matrix_table_num}: Statistic of study items and sampling quantity for {st_title_en}",
                lang,
            )
        )

        # Build matrix table: 1 header row + len(items) rows + 3 summary rows (取样量 / 备用量 / 总量)
        t_qty, b_qty, total_str = _compute_point_quantities(st)
        has_zero_release = st.zero_month_from_release and len(pts) > 0 and pts[0].upper() in {"0M", "0D", "0"}
        n_items = len(st.items)
        n_cols = 1 + len(pts)
        mt = doc.add_table(rows=1 + n_items + 3, cols=n_cols)
        mt.rows[0].cells[0].text = _fmt_bi("考察项目", "Study Items", lang)
        for pi, pt in enumerate(pts):
            mt.rows[0].cells[1 + pi].text = _fmt_bi(_zh_timepoint(pt), _ordinal_month_en(pt), lang)

        # Sort items by QC category
        sorted_st_items = sorted(
            st.items,
            key=lambda it: (
                resolve_category_metadata(raw_category=it.category, item_text=it.item, method_text=it.method)["category_order"],
                resolve_category_metadata(raw_category=it.category, item_text=it.item, method_text=it.method)["display_order"],
                it.item,
            ),
        )
        for ri, it in enumerate(sorted_st_items, 1):
            lbl = f"{it.item}（{it.method}）" if it.method and it.method.lower() not in it.item.lower() else it.item
            mt.rows[ri].cells[0].text = translate_qc_text(lbl, "en") if lang == "en" else lbl
            req_set = set(it.required_points)
            for pi, pt in enumerate(pts):
                if has_zero_release and pi == 0:
                    mt.rows[ri].cells[1].text = ""
                else:
                    mt.rows[ri].cells[1 + pi].text = "√" if pt in req_set else "N/A"
        if has_zero_release and n_items > 0:
            zero_lbl = _fmt_bi("引用放行检测数据", "Refer to Release testing Data", lang)
            if n_items > 1:
                mt.cell(1, 1).merge(mt.cell(n_items, 1)).text = zero_lbl
            else:
                mt.cell(1, 1).text = zero_lbl

        # Bottom 3 summary rows matching IP501 & FX01
        r_test = 1 + n_items
        r_back = 2 + n_items
        r_tot = 3 + n_items
        mt.rows[r_test].cells[0].text = _fmt_bi("取样量（瓶）", "Sampling Quantity (Vials)", lang)
        for pi, pt in enumerate(pts):
            mt.rows[r_test].cells[1 + pi].text = t_qty.get(pt, "") or ("0" if (has_zero_release and pi == 0) else "")

        mt.rows[r_back].cells[0].text = _fmt_bi("备用量（瓶）", "Backup Quantity (Vials)", lang)
        is_per_point_backup = st.backup_mode == "per_point" or any(_parse_int(v) for k, v in b_qty.items() if k.upper() not in {"0M", "0D", "0"})
        if is_per_point_backup:
            for pi, pt in enumerate(pts):
                mt.rows[r_back].cells[1 + pi].text = b_qty.get(pt, "") or ("0" if (has_zero_release and pi == 0) else "")
        else:
            back_val = (st.backup_qty or "").strip() or "—"
            if len(pts) > 1:
                mt.cell(r_back, 1).merge(mt.cell(r_back, n_cols - 1)).text = back_val
            else:
                mt.cell(r_back, 1).text = back_val

        mt.rows[r_tot].cells[0].text = _fmt_bi("总量（瓶）", "Total Quantity (Vials)", lang)
        if len(pts) > 1:
            mt.cell(r_tot, 1).merge(mt.cell(r_tot, n_cols - 1)).text = total_str or "—"
        else:
            mt.cell(r_tot, 1).text = total_str or "—"

        item_col_w = 2.65 if need_landscape else 2.25
        tp_col_w = round((usable_w - item_col_w) / max(1, len(pts)), 2)
        style_controlled_table(
            mt,
            header_rows=1,
            col_widths_in=(item_col_w, *([tp_col_w] * len(pts))),
            center_cols=tuple(range(1, n_cols)),
            font_size=8.0,
        )

        # SME #8: Verbatim boilerplate remark directly below stability study matrix
        remark_zh = (
            "备注：√表示在该时间点需要做相应方法的检测，N/A表示在该时间点不需要做相应方法的检测。"
            "样品完成放行检测时间和稳定性研究开启时间（样品放入稳定性研究箱时间）不超过1个月，0月数据引用放行检测数据；"
            "若超过1个月，0月数据不能引用放行数据。"
        )
        remark_en = (
            "Note: √ indicates that the corresponding items need to be tested at this time point. "
            "N/A indicates that the corresponding items do not need to be tested at this time point. "
            "The interval between completion of sample release testing and initiation of stability study "
            "(the time the sample is placed in the stability chamber) shall not exceed one month; "
            "0-month data may refer to release testing data."
        )
        _add_note(_fmt_bi(remark_zh, remark_en, lang, sep="\n"))

        # SME #9: 取样 Sampling + auto-generated 取样量统计表 (表2 / 表4) derived from matrix
        doc.add_heading(f"8.{s_idx}.1 {_fmt_bi('取样', 'Sampling', lang, sep=' ')}", 3)
        table_seq += 1
        samp_table_num = table_seq
        tot_disp = total_str or "待定"
        samp_intro_zh = (
            f"考察开始时，将{tot_disp}瓶样品放入稳定性考察箱中，取样时按计划取出。样品的分发参见{mgmt_ref_str}，"
            f"备用样品一直留在稳定性考察箱中直至稳定性考察结束。每个时间节点取出的检测量及备用量参见表{samp_table_num}："
        )
        samp_intro_en = (
            f"At the beginning of the study, {tot_disp} vials of samples are placed into the stability study chamber "
            f"and removed on a scheduled basis during sampling. See {mgmt_ref_str} for sample dispensing and distribution. "
            f"Backup samples remain in the stability chamber until the end of the stability study. "
            f"The testing quantity and backup quantity sampled at each timepoint are shown in Table {samp_table_num}:"
        )
        doc.add_paragraph(_fmt_bi(samp_intro_zh, samp_intro_en, lang))

        _add_caption(
            _fmt_bi(
                f"表{samp_table_num}：{st_title_zh}考察取样量统计表",
                f"Table {samp_table_num}: Statistic of Sampling Quantity for {st_title_en}",
                lang,
            )
        )
        non_zero_pts = [p for p in pts if not (has_zero_release and p.upper() in {"0M", "0D", "0"})] or pts
        stbl = doc.add_table(rows=1 + len(non_zero_pts), cols=4)
        stbl.rows[0].cells[0].text = _fmt_bi("时间节点", "Timepoints", lang)
        stbl.rows[0].cells[1].text = _fmt_bi("各考察时间点检测样品总量（瓶）", "The total quantity of sample at each timepoint (Vials)", lang)
        stbl.rows[0].cells[2].text = _fmt_bi("备用量（瓶）", "Backup Quantity (Vials)", lang)
        stbl.rows[0].cells[3].text = _fmt_bi("合计总量（瓶）", "Total Quantity (Vials)", lang)

        for ri, pt in enumerate(non_zero_pts, 1):
            is_last = ri == len(non_zero_pts)
            tq = t_qty.get(pt, "") or "—"
            tq_int = _parse_int(tq)
            stbl.rows[ri].cells[0].text = _fmt_bi(_zh_timepoint(pt), _ordinal_month_en(pt), lang)
            stbl.rows[ri].cells[1].text = tq
            if is_per_point_backup:
                bq = b_qty.get(pt, "") or "0"
                bq_int = _parse_int(bq)
                stbl.rows[ri].cells[2].text = bq
                if tq_int is not None and bq_int is not None:
                    stbl.rows[ri].cells[3].text = str(tq_int + bq_int)
                else:
                    stbl.rows[ri].cells[3].text = tq
            else:
                stbl.rows[ri].cells[2].text = (st.backup_qty or "").strip() or "—" if ri == 1 else ""
                if is_last:
                    stbl.rows[ri].cells[3].text = _fmt_bi(f"{tq}+实际备用剩余量", f"{tq}+ actual remaining backup quantity", lang)
                else:
                    stbl.rows[ri].cells[3].text = tq
        if not is_per_point_backup and len(non_zero_pts) > 1:
            stbl.cell(1, 2).merge(stbl.cell(len(non_zero_pts), 2)).text = (st.backup_qty or "").strip() or "—"

        sw = (1.95, 3.20, 2.00, 3.04) if need_landscape else (1.25, 2.00, 1.25, 1.87)
        style_controlled_table(stbl, header_rows=1, col_widths_in=sw, center_cols=(0, 1, 2, 3), font_size=8.3)
        _add_note(
            _fmt_bi(
                "备注：稳定性考察结束后备用量连同检测量一同取出。",
                "Note: The backup quantity is taken out together with the test quantity when stability study finishes.",
                lang,
                sep=" ",
            )
        )

        # SME #10: 判定标准 Criteria right inside sampling section, citing input specification filename
        doc.add_heading(f"8.{s_idx}.2 {_fmt_bi('判定标准', 'Criteria', lang, sep=' ')}", 3)
        if st.criteria_text.strip():
            crit_line = st.criteria_text.strip()
        elif st.criteria_mode == "report_result":
            crit_line = _fmt_bi("判定标准：报告数据。", "Criteria: Report result.", lang, sep=" ")
        else:
            crit_line = _fmt_bi(
                f"判定标准：{_spec_citation(req, project, 'zh')}。",
                f"Criteria: {_spec_citation(req, project, 'en')}.",
                lang,
                sep="\n",
            )
        doc.add_paragraph(crit_line)

    # Switch back cleanly to Portrait for Sample Management, Windows, Chapters 9-12
    if need_landscape:
        add_section_break(
            doc,
            landscape=False,
            title=header_title,
            doc_type="TD",
            doc_number=protocol_no,
            version=version_no,
            language=lang,
        )

    # =====================================================================
    # Section 8.{N+1}: 样品管理 Sample Management (SME #11 — only temp storage condition adapts!)
    # =====================================================================
    temp_cond = _extract_temp_condition(ordered_studies, req.temp_storage_condition)
    doc.add_heading(f"{mgmt_ref_str} {_fmt_bi('样品管理', 'Sample Management', lang, sep=' ')}", 2)
    mgmt_zh = (
        f"稳定性样品的管理（包括稳定性样品的接收、取样与分发等）参见《稳定性考察管理规程》（SOP(G)-QC-0-008）中的相关规定。"
        f"样品如需分样后再分发，按照《样品接收、分发及存放管理规程》（SOP(G)-QC-0-001）进行操作并填写记录，"
        f"样品管理员在超净台内进行，将样品分装于EP管中，分装结束后立即分发给相关检测人员。"
        f"样品如不能立即分发，需将样品暂存在冰箱（{temp_cond}）中保存。"
        f"QC检测人员接收样品后可立即开展检测工作，如不能立即开展检测工作，需将样品暂存在冰箱（{temp_cond}）中保存。"
    )
    mgmt_en = (
        f"For the management of stability samples (including the receipt, sampling and distribution of stability samples, etc.), "
        f"refer to the relevant requirement in the <Stability Study Management> (SOP(G)-QC-0-008). "
        f"If the samples need to be dispensed and distributed, follow the <Sample Reception, Distribution and Storage Management> "
        f"(SOP(G)-QC-0-001) to operate and fill in the records. The sample dispensing is carried out by the sample administrator "
        f"in the clean bench, and the samples are aliquoted into Eppendorf tubes. After dispensing, the samples should be "
        f"distributed to relevant QC analysts immediately. If not distributed immediately, the samples should be temporarily "
        f"stored in the freezer ({temp_cond}). QC analysts should carry out testing immediately once receiving the samples. "
        f"If it is not possible to carry out the test immediately (on the day of receiving the samples), it is necessary to store "
        f"the samples temporarily in a refrigerator/freezer ({temp_cond})."
    )
    doc.add_paragraph(_fmt_bi(mgmt_zh, mgmt_en, lang))

    # =====================================================================
    # Section 8.{N+1}.1: 取样窗口 Sampling Window (SME #12 — exact IP501 table)
    # =====================================================================
    doc.add_heading(f"{mgmt_ref_str}.1 {_fmt_bi('取样窗口', 'Sampling Window', lang, sep=' ')}", 3)
    doc.add_paragraph(
        _fmt_bi(
            "QC样品管理员应按照计划在各个不同时间点完成取样。长期稳定性和加速稳定性样品取样时间规定具体如下：",
            "QC Sample Administrators should complete sampling at various time points in accordance with the plan. The sampling time windows for Long-term and Accelerated Stability Samples are specified as follows:",
            lang,
        )
    )
    win_tbl = doc.add_table(rows=3, cols=2)
    win_tbl.rows[0].cells[0].text = _fmt_bi("试验类别", "The category of study", lang)
    win_tbl.rows[0].cells[1].text = _fmt_bi("取样窗口", "Sampling Windows", lang)
    win_tbl.rows[1].cells[0].text = _fmt_bi("长期试验", "Long-term stability study", lang)
    win_tbl.rows[1].cells[1].text = _fmt_bi(
        "小于12个月的±7天，大于等于12个月的±14天，最后一个时间节点和效期点不得提前取样。",
        "±7 days for less than 12 months, ±14 days for longer than or equal to 12 months, sampling is not allowed in advance at the last time point and expiry date point.",
        lang,
    )
    win_tbl.rows[2].cells[0].text = _fmt_bi("加速试验", "Accelerated stability study", lang)
    win_tbl.rows[2].cells[1].text = _fmt_bi(
        "不得提前取样，最晚取样时间为晚于计划取样时间4天。",
        "Samples should not be taken in advance, and the latest sampling time is 4 days after the scheduled sampling time.",
        lang,
    )
    style_controlled_table(win_tbl, header_rows=1, col_widths_in=(1.75, 4.62), center_cols=(0,), font_size=8.5)

    # =====================================================================
    # Section 8.{N+1}.2: 检测窗口 Testing Windows (SME #12)
    # =====================================================================
    doc.add_heading(f"{mgmt_ref_str}.2 {_fmt_bi('检测窗口', 'Testing Windows', lang, sep=' ')}", 3)
    doc.add_paragraph(
        _fmt_bi(
            "稳定性检测窗口：对于小于或等于1个月的试验点样品，自取出之日后2周之内完成测试；对于其他更长试验点的样品，自取出之日后4周之内完成测试。",
            "Stability testing windows depend on the time point. Test within 2 weeks from taking out for intervals of 1 month or less; within 4 weeks for intervals of greater than 1 month.",
            lang,
        )
    )

    # =====================================================================
    # Chapter 9: 数据汇总与分析 Data Summary and Analysis (SME #12)
    # =====================================================================
    _heading(9, "数据汇总与分析", "Data Summary And Analysis")
    doc.add_paragraph(
        _fmt_bi(
            f"每个考察点的检测数据应及时汇报和汇总。考察结束后，对{project}项目{sample_zh}稳定性考察方案的稳定性数据进行趋势分析，对{project}项目{sample_zh}的稳定性进行综合评价。",
            f"The test data of each study time point shall be reported and summarized in a timely manner. After study is completed, trend analysis on stability data of the {project} {sample_en} will be carried out. A comprehensive evaluation of {project} {sample_en} stability will be carried out.",
            lang,
        )
    )
    doc.add_paragraph(
        _fmt_bi(
            "检测过程中如出现偏差、异常数据等，参照《稳定性考察管理规程》（SOP(G)-QC-0-008）的规定执行。",
            "If there is any deviation or abnormal data in the testing process, refer to the <Stability Study Management> (SOP(G)-QC-0-008) for implementation.",
            lang,
        )
    )

    # =====================================================================
    # Chapter 10: 稳定性考察报告 Stability Report (SME #12)
    # =====================================================================
    _heading(10, "稳定性考察报告", "Stability Report")
    doc.add_paragraph(
        _fmt_bi(
            "每个试验点稳定性考察结束后，QC负责将稳定性考察资料进行收集并归档保存。一般情况下，稳定性所有试验点考察结束后，QC出具稳定性考察报告。",
            "After the stability study of each time point, QC is responsible for collecting and archiving the stability study data. Under normal circumstances, after the study of all stability time points is completed, QC will prepare a stability report.",
            lang,
        )
    )

    # =====================================================================
    # Chapter 11: 参考文件 Reference (SME #12 — verbatim [1]-[9] with dynamic spec filename)
    # =====================================================================
    _heading(11, "参考文件", "Reference")
    spec_name_ref = req.specification_name.strip() or f"{project}{sample_zh}质量标准"
    spec_no_ref = req.specification_number.strip()
    spec_ref_zh = f"《{spec_name_ref}》" + (f"（{spec_no_ref}）" if spec_no_ref else "")
    spec_ref_en = f"<Specification of {project} {sample_en}>" + (f" ({spec_no_ref})" if spec_no_ref else "")
    refs = [
        ("中国药典四部通则9402生物制品稳定性试验指导原则（现行版）。", "Chinese Pharmacopoeia (Current Edition) Volume IV General Principles 9402 Guidelines for Stability Testing of Biological Products."),
        ("ICH Q1A(R2): Stability Testing of New Drug Substances and Products", "ICH Q1A(R2): Stability Testing of New Drug Substances and Products"),
        ("ICH Q1C: Stability Testing Requirements for New Dosage Forms", "ICH Q1C: Stability Testing Requirements for New Dosage Forms"),
        ("ICH Q1E: Evaluation of Stability Data", "ICH Q1E: Evaluation of Stability Data"),
        ("ICH Q5C: Quality of Biotechnological Products", "ICH Q5C: Quality of Biotechnological Products"),
        ("质量控制实验室与物料系统：药品GMP指南/国家药品监督管理局食品药品审核查验中心编写.——北京：中国医药科技出版社，2023.4", "Quality Control Laboratory and Material Management System: Guidelines for GMP of Drugs / Center for Food and Drug Inspection, NMPA. — Beijing: China Medical Science Press, April 2023."),
        ("《稳定性考察管理规程》（SOP(G)-QC-0-008）", "<Stability Study Management> (SOP(G)-QC-0-008)"),
        (spec_ref_zh, spec_ref_en),
        ("《样品接收、分发及存放管理规程》（SOP(G)-QC-0-001）", "<Sample Reception, Distribution and Storage Management> (SOP(G)-QC-0-001)"),
    ]
    for idx_r, (rz, re_txt) in enumerate(refs, 1):
        line = f"[{idx_r}] {rz}" if rz == re_txt else f"[{idx_r}] {_fmt_bi(rz, re_txt, lang, sep=' ')}"
        p_ref = doc.add_paragraph(line)
        p_ref.paragraph_format.space_after = Pt(2)
        for r in p_ref.runs:
            r.font.size = Pt(9.0)

    # =====================================================================
    # Chapter 12: 变更历史 Revision history
    # =====================================================================
    h12 = _heading(12, "变更历史", "Revision history")
    h12.paragraph_format.page_break_before = True
    add_change_history_table(doc, version=version_no, description="", language=lang)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def export_protocol_delivery(conn, store, project: str, worksheets, command: ProtocolDeliveryRequest, actor) -> dict[str, Any]:
    """Generate and archive a controlled 12-chapter Stability Study Protocol Word draft."""
    require(actor, Capability.EXPORT)
    proj = project_row(conn, project)
    studies = list(command.studies)
    inferred_batches: list[str] = []
    inferred_sample_type: str = command.sample_type
    inferred_packaging: str = command.packaging
    inferred_presentation: str = command.presentation
    inferred_spec_ids: list[str] = []
    source_plans = {}
    sample_rows = {}

    # Derive studies, batches, and linked specifications from selected project worksheets
    if command.worksheet_ids:
        from .stability_matrix_report import _sample_in_protocol, read_report_protocol

        derived_studies: list[ProtocolStudySpec] = []
        for sid in command.worksheet_ids:
            view = worksheets.get(sid, actor, _conn=conn)
            ident = view.get("identity") or {}
            if ident.get("batch") and ident["batch"] not in inferred_batches:
                inferred_batches.append(ident["batch"])
            if ident.get("sample_type"):
                inferred_sample_type = ident["sample_type"]
            if not inferred_presentation and ident.get("presentation") and not str(ident["presentation"]).startswith("原文未注明"):
                inferred_presentation = ident["presentation"]
            draft_id = view.get("protocol_draft_id")
            if draft_id:
                if draft_id not in source_plans:
                    draft = conn.execute("SELECT * FROM protocol_drafts WHERE id=?", (draft_id,)).fetchone()
                    if draft:
                        source_plans[draft_id] = read_report_protocol(draft)
                plan = source_plans.get(draft_id)
                batch = ident.get("batch", "")
                entries = _sample_in_protocol(plan, batch, linked=True) if plan and batch else []
                if len(entries) == 1:
                    row = entries[0]
                    product = row.get("product_name") or plan["report"].get("product_name", "")
                    packaging = row.get("packaging_spec") or "，".join(
                        filter(None, (row.get("packaging"), row.get("strength")))
                    )
                    candidate = ProtocolSampleEntry(product_name=product, batch=batch,
                                                    packaging_spec=packaging, purpose=row.get("purpose", ""))
                    if batch in sample_rows and sample_rows[batch] != candidate:
                        raise WorkflowError("protocol_sample_conflict", f"{batch} 的来源方案样品信息不一致，请核对所选研究表。")
                    sample_rows[batch] = candidate
            pts = [p["label"] for p in view.get("points", [])]
            req_map = {p["label"]: set(p.get("required_row_ids") or ()) for p in view.get("points", [])}
            items = []
            for r in view.get("rows", []):
                for st_link in r.get("standards", []):
                    if st_link.get("specification_id") and st_link["specification_id"] not in inferred_spec_ids:
                        inferred_spec_ids.append(st_link["specification_id"])
                items.append(
                    ProtocolStudyItem(
                        category=r.get("category_name_zh", ""),
                        item=r["label"],
                        method=r.get("method", ""),
                        criterion=r.get("criteria_text") or "；".join(r.get("source_criteria") or ()),
                        required_points=[pt for pt in pts if r["id"] in req_map.get(pt, set())],
                    )
                )
            derived_studies.append(
                ProtocolStudySpec(
                    section=view.get("name", ""),
                    study=ident.get("study") if ident.get("study") in {"long_term", "accelerated", "stress"} else "long_term",
                    condition=ident.get("condition", ""),
                    orientation=ident.get("orientation", ""),
                    points=pts,
                    items=items,
                )
            )
        if not studies:
            studies = derived_studies

    if not studies:
        raise WorkflowError("empty_protocol_studies", "请至少选择一张研究表或提供一份考察矩阵以生成稳定性方案。")

    # Auto-resolve specification filename & number if not explicitly provided
    spec_name = command.specification_name.strip()
    spec_number = command.specification_number.strip()
    if not spec_name and inferred_spec_ids:
        row_sp = conn.execute("SELECT filename FROM specifications WHERE id=?", (inferred_spec_ids[0],)).fetchone()
        if row_sp:
            spec_name, auto_no = _extract_spec_name_and_number(row_sp["filename"])
            if not spec_number:
                spec_number = auto_no
    if not spec_name:
        # Fallback to current project specification if registered
        cur_sp = conn.execute(
            """SELECT s.filename FROM current_specifications c
               JOIN specifications s ON s.id = c.specification_id
               WHERE c.project=? ORDER BY CASE WHEN c.material_scope=? THEN 0 ELSE 1 END LIMIT 1""",
            (project, inferred_sample_type),
        ).fetchone()
        if cur_sp:
            spec_name, auto_no = _extract_spec_name_and_number(cur_sp["filename"])
            if not spec_number:
                spec_number = auto_no

    eff_samples = list(command.samples)
    if inferred_batches:
        supplied = {sample.batch: sample for sample in eff_samples}
        packing = "，".join(filter(None, (inferred_packaging.strip(), inferred_presentation.strip())))
        eff_samples = []
        for batch in dict.fromkeys([*inferred_batches, *supplied]):
            plan_sample = sample_rows.get(batch) or ProtocolSampleEntry()
            manual = supplied.get(batch) or ProtocolSampleEntry(
                product_name=command.product_name, packaging_spec=packing, purpose=command.purpose,
            )
            eff_samples.append(ProtocolSampleEntry(
                product_name=plan_sample.product_name or manual.product_name,
                batch=batch, packaging_spec=plan_sample.packaging_spec or manual.packaging_spec,
                purpose=plan_sample.purpose or manual.purpose,
            ))
    layouts = {p["report"].get("sample_layout") for p in source_plans.values()} - {None}
    refs = dict.fromkeys(
        (r.get("product_name", ""), r.get("batch", ""), r.get("strength", ""),
         r.get("packaging", ""), r.get("storage_condition", ""))
        for p in source_plans.values() for r in p["report"]["reference_standards"]
    )
    report_refs = [
        ProtocolReferenceStandard(name=name, lot_no=lot, strength=strength, packaging=packaging, storage_condition=condition)
        for name, lot, strength, packaging, condition in refs
    ]
    remarks = dict.fromkeys(p["report"]["reference_remark"] for p in source_plans.values() if p["report"]["reference_remark"])
    numbers = {p["number"] for p in source_plans.values() if p["number"]}
    req_eff = command.model_copy(
        update={
            "template": next(iter(layouts)) if len(layouts) == 1 else command.template,
            "sample_type": inferred_sample_type,
            "protocol_number": command.protocol_number or (next(iter(numbers)) if len(numbers) == 1 else ""),
            "specification_name": spec_name,
            "specification_number": spec_number,
            "samples": eff_samples,
            "presentation": inferred_presentation,
            "reference_standards": report_refs or command.reference_standards,
            "reference_remark": "\n".join(remarks) or command.reference_remark,
        }
    )

    raw_bytes = render_protocol_docx(project, req_eff, studies)
    from .delivery_center import build_download_filename

    batches = [s.batch for s in eff_samples if s.batch and "待定" not in s.batch] or ([command.batch] if command.batch.strip() else [])
    filename = build_download_filename(project, "protocol", batches=batches, scope_tag=command.language, ext="docx")
    snapshot = {
        "delivery_kind": "protocol",
        "project": project,
        "batches": batches,
        "language": command.language,
        "template": req_eff.template or ("fx01" if len(eff_samples) > 1 else "ip501"),
        "protocol_sources": [p["id"] for p in source_plans.values()],
        "protocol_number": req_eff.protocol_number or f"STB(C)-QC-{project}-P-001",
        "specification_name": spec_name,
        "specification_number": spec_number,
        "study_count": len(studies),
        "download_filename": filename,
        "reuse_params": {
            "kind": "protocol",
            "project": project,
            "batch": batches[0] if batches else "",
            "language": command.language,
            "worksheet_ids": command.worksheet_ids,
        },
        "summary_text": f"受控稳定性研究方案 Word（{'多批次' if len(batches) > 1 else '单批次'} · {len(studies)} 组考察条件 · {command.language}）",
    }
    snapshot["snapshot_id"] = digest(snapshot)
    export_id = uid("protocol")
    folder = store.home / "workflow-exports" / export_id
    folder.mkdir(parents=True, exist_ok=True)
    out_path = folder / filename
    out_path.write_bytes(raw_bytes)
    sha = hashlib.sha256(raw_bytes).hexdigest()

    conn.execute(
        "INSERT INTO workflow_exports(id,project,revision,path,sha256,snapshot_json,created_by) VALUES (?,?,?,?,?,?,?)",
        (export_id, project, proj["revision"], str(out_path), sha, encoded(snapshot), actor.id),
    )
    return {
        "export_id": export_id,
        "project": project,
        "base_revision": proj["revision"],
        "state": "verified",
        "filename": filename,
        "sha256": sha,
        "study_count": len(studies),
        "download_url": f"/api/v1/exports/{export_id}/file",
    }

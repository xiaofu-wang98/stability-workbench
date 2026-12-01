"""Unified delivery catalog, dual-mode CoA delivery exporter (formal + 0M draft), and structured history."""
from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.shared import Inches, Pt, RGBColor
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from pydantic import Field

from .business_worksheets import (
    STUDY_ZH_LABELS,
    clean_placeholder,
    format_worksheet_display_name,
    infer_orientation_from_text,
)
from .coa import _standard, batch_profile_memory, render_coa, render_coa_excel
from .coa_workbench import normalize_manufacture_date
from .models import Model, StabilityRecord, Text, digest
from .permissions import Capability, require
from .platform_catalog import match_platform_assay, resolve_category_metadata
from .result_queries import selected_rows
from .workflow_common import WorkflowError, encoded, project_row, uid
from .workflow_contracts import ResultFilter

CATEGORY_META: dict[str, tuple[int, str]] = {
    "identification": (1, "1.鉴别"),
    "purity_impurity": (2, "2.纯度和杂质"),
    "potency": (3, "3.效价"),
    "content": (4, "4.含量"),
    "safety": (5, "5.安全性"),
    "physicochemical_other": (6, "6.理化与其它"),
}

DELIVERY_KIND_LABELS: dict[str, str] = {
    "coa": "放行检验报告 / CoA",
    "controlled": "稳定性受控汇总表",
    "confirmation": "阶段性确认表",
    "xlsx": "原始数据明细表",
    "stability": "稳定性考察报告",
    "quick": "跨批对比报告",
    "protocol": "稳定性研究方案 Word",
    "summary": "稳定性矩阵汇总（兼容）",
    "docx": "检测结果简表（兼容）",
}


class CoaDeliveryRequest(Model):
    batch: Text
    source_mode: Literal["formal_coa", "stability_0m_draft"] = "formal_coa"
    format: Literal["xlsx", "docx"] = "xlsx"
    language: Literal["zh", "en", "bilingual"] = "bilingual"
    sample_id: str | None = None
    specification_id: str | None = None
    formal_source_id: str | None = None
    confirm_draft_disclaimer: bool = False
    basis: str = Field(default="", max_length=500)


def sanitize_filename_part(value: str, *, max_len: int = 40) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (value or "").strip())
    cleaned = re.sub(r"\s+", "", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("_.")
    return cleaned[:max_len]


def build_download_filename(
    project: str,
    kind: str,
    *,
    batches: list[str] | tuple[str, ...] = (),
    scope_tag: str = "",
    ext: str = "xlsx",
    is_draft: bool = False,
    date_str: str | None = None,
) -> str:
    stamp = date_str or datetime.now().strftime("%Y%m%d")
    proj = sanitize_filename_part(project, max_len=24) or "Project"
    uniq_batches = list(dict.fromkeys(b.strip() for b in batches if b and b.strip()))
    if len(uniq_batches) == 1:
        batch_tag = sanitize_filename_part(uniq_batches[0], max_len=30)
    elif len(uniq_batches) > 1:
        batch_tag = f"{len(uniq_batches)}批"
    else:
        batch_tag = "全项目"

    scope = sanitize_filename_part(scope_tag, max_len=28)

    if kind == "coa":
        draft_tag = "草稿0M" if is_draft else "正式"
        parts = ["COA", batch_tag, draft_tag, "" if is_draft else sanitize_filename_part(scope_tag), stamp]
        return "_".join(p for p in parts if p) + f".{ext}"

    kind_suffix = {
        "controlled": "受控汇总表",
        "confirmation": "阶段性确认表",
        "protocol": "稳定性研究方案",
        "xlsx": "原始数据明细",
        "summary": "稳定性矩阵汇总",
        "stability": "稳定性考察报告",
        "quick": "跨批对比报告",
        "docx": "检测结果简表",
    }.get(kind, "交付文件")

    parts = [proj, scope, batch_tag, kind_suffix, stamp]
    return "_".join(p for p in parts if p) + f".{ext}"


def _classify_item_category(item_text: str, method_text: str) -> tuple[int, str]:
    hit = match_platform_assay(item_text=item_text, method_text=method_text)
    if hit and hit.get("category_code") in CATEGORY_META:
        return CATEGORY_META[hit["category_code"]]
    combined = f"{item_text} {method_text}".casefold()
    if any(k in combined for k in ("肽图", "等电点", "icief", "鉴别", "peptide")):
        return CATEGORY_META["identification"]
    if any(k in combined for k in ("sec", "cex", "ce-sds", "纯度", "杂质", "单体", "聚合", "酸性", "碱性", "hcp", "dna")):
        return CATEGORY_META["purity_impurity"]
    if any(k in combined for k in ("活性", "效价", "potency", "elisa", "报告基因", "结合")):
        return CATEGORY_META["potency"]
    if any(k in combined for k in ("蛋白浓度", "浓度", "含量", "uv", "content")):
        return CATEGORY_META["content"]
    if any(k in combined for k in ("无菌", "内毒素", "微粒", "可见异物", "异常毒性", "ccit", "安全性")):
        return CATEGORY_META["safety"]
    return CATEGORY_META["physicochemical_other"]


def _simple_evaluation(value_text: str, criterion_text: str) -> str:
    val = (value_text or "").strip()
    if not val or val.upper() in {"N/A", "NA", "NT", "-"}:
        return "不适用 / N/A"
    if any(k in val for k in ("符合规定", "无菌生长", "与参考品一致", "无异常反应", "conform", "pass")):
        return "符合规定"
    if not (criterion_text or "").strip() or "报告结果" in criterion_text:
        return "报告结果"
    return "待核对"


def _render_structured_coa_excel(
    *,
    project: str,
    batch: str,
    sample_type: str,
    material_stage: str,
    process_scale: str,
    batch_phase: str,
    presentation: str,
    release_date: str,
    rows: list[dict[str, Any]],
    is_draft: bool,
    source_note: str,
    manufacture_date: str = "",
) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "CoA草稿(0M)" if is_draft else "CoA放行检验报告"

    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    header_fill = PatternFill("solid", fgColor="1E3A5F")
    draft_fill = PatternFill("solid", fgColor="FEF3C7")
    meta_fill = PatternFill("solid", fgColor="F1F5F9")
    cat_fill = PatternFill("solid", fgColor="F8FAFC")

    title_font = Font(name="Microsoft YaHei", size=13, bold=True, color="0F172A")
    draft_font = Font(name="Microsoft YaHei", size=10, bold=True, color="92400E")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    bold_font = Font(name="Microsoft YaHei", size=10, bold=True, color="0F172A")
    body_font = Font(name="Microsoft YaHei", size=10, color="1E293B")

    title_text = (
        f"{project} 放行检验报告（草稿 · 数据源自稳定性 0M，非正式放行） / Draft CoA from Stability 0M"
        if is_draft
        else f"{project} 放行检验报告 / Certificate of Analysis (CoA)"
    )
    ws.merge_cells("A1:G1")
    ws["A1"] = title_text
    ws["A1"].font = title_font
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 28

    ws.merge_cells("A2:G2")
    ws["A2"] = (
        f"【重要声明】{source_note}。本文件仅用于内部数据核对与草稿预览，不得作为正式放行 CoA 签发。"
        if is_draft
        else f"数据来源：{source_note}"
    )
    ws["A2"].font = draft_font if is_draft else Font(name="Microsoft YaHei", size=9, italic=True, color="475569")
    if is_draft:
        ws["A2"].fill = draft_fill
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    ws.row_dimensions[2].height = 22 if is_draft else 34

    stage_summary = " · ".join(p for p in (material_stage or sample_type, process_scale, batch_phase) if p)
    meta_rows = [
        ("项目编号 / Project", project, "产品批号 / Batch No.", batch),
        ("材料与批次阶段 / Stage", stage_summary or "—", "规格 / Specification", presentation or "—"),
        ("参考检测/放入日期 / Date" if is_draft else "生产日期 / Manufacturing Date",
         (release_date if is_draft else manufacture_date) or "—",
         "报告状态 / Status", "草稿（源自稳定性0M）" if is_draft else "正式放行"),
    ]
    for r_idx, (l1, v1, l2, v2) in enumerate(meta_rows, 3):
        ws.merge_cells(start_row=r_idx, start_column=2, end_row=r_idx, end_column=3)
        ws.merge_cells(start_row=r_idx, start_column=5, end_row=r_idx, end_column=7)
        for col_i, val in ((1, l1), (2, v1), (4, l2), (5, v2)):
            c = ws.cell(r_idx, col_i, val)
            c.font = bold_font if col_i in (1, 4) else body_font
            c.fill = meta_fill if col_i in (1, 4) else PatternFill(fill_type=None)
            c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        for col_i in range(1, 8):
            ws.cell(r_idx, col_i).border = border
        ws.row_dimensions[r_idx].height = 22

    headers = [
        "大类\nCategory",
        "检验项目\nTest Item",
        "分析方法\nMethod",
        "质量标准\nAcceptance Criteria",
        "检测结果（0M草稿）\nResult" if is_draft else "放行检测结果\nRelease Result",
        "单位\nUnit",
        "初判 / Evaluation",
    ]
    for c_idx, h in enumerate(headers, 1):
        cell = ws.cell(7, c_idx, h)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[7].height = 28

    for offset, item in enumerate(rows, 8):
        vals = [
            item["category_label"],
            item["item"],
            item["method"] or "—",
            item["criterion"] or "—",
            item["result"],
            item["unit"],
            item["evaluation"],
        ]
        for c_idx, v in enumerate(vals, 1):
            c = ws.cell(offset, c_idx, v)
            c.font = body_font
            c.border = border
            if c_idx == 1:
                c.fill = cat_fill
            c.alignment = Alignment(
                horizontal="center" if c_idx in (1, 5, 6, 7) else "left",
                vertical="center",
                wrap_text=True,
            )
        ws.row_dimensions[offset].height = 24

    widths = [15, 26, 20, 32, 22, 12, 15]
    for idx, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(idx)].width = w
    ws.freeze_panes = "A8"

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _render_structured_coa_docx(
    *,
    project: str,
    batch: str,
    sample_type: str,
    material_stage: str,
    process_scale: str,
    batch_phase: str,
    presentation: str,
    release_date: str,
    rows: list[dict[str, Any]],
    is_draft: bool,
    source_note: str,
    language: str = "bilingual",
    product_name: str = "",
    manufacture_date: str = "",
    expiry_date: str = "",
    storage_condition: str = "",
    protocol_basis: str = "",
    source_filename: str = "",
) -> bytes:
    from .display_formatting import bilingual_label

    lang = language if language in {"zh", "en", "bilingual"} else "bilingual"
    from .controlled_docx import (
        apply_controlled_header_footer,
        configure_document_styles,
        configure_section_geometry,
        set_cell_shading,
        style_controlled_table,
    )

    prod_disp = product_name.strip() or project
    doc = Document()
    configure_document_styles(doc)
    sec = doc.sections[0]
    configure_section_geometry(sec, landscape=False)
    hdr_title = (
        f"{prod_disp} {bilingual_label('放行检验报告', lang, sep=' / ')}（草稿 · 0M）"
        if is_draft
        else (
            f"{prod_disp} Certificate of Analysis" if lang == "en"
            else (f"{prod_disp} 放行检验报告" if lang == "zh" else f"{prod_disp} 放行检验报告\nCertificate of Analysis")
        )
    )
    apply_controlled_header_footer(
        sec,
        title=hdr_title,
        doc_type="R",
        doc_number=f"CoA-{batch}",
        version="00",
        language=lang,
    )

    if is_draft:
        note_p = doc.add_paragraph()
        note_run = note_p.add_run(
            f"【重要声明 · 非正式放行】{source_note}。本文件为基于稳定性 0M 数据的草稿预生成版，仅供内部核对，不得作为正式放行 CoA 签发。"
        )
        note_run.font.size = Pt(9.0)
        note_run.bold = True
        note_run.font.color.rgb = RGBColor(0x92, 0x40, 0x0E)

    stage_summary = " · ".join(p for p in (material_stage or sample_type, process_scale, batch_phase) if p)
    meta_tbl = doc.add_table(rows=5, cols=4)
    meta_data = [
        (bilingual_label("品名", lang, sep="/"), prod_disp, bilingual_label("批号", lang, sep="/"), batch),
        (bilingual_label("规格", lang, sep="/"), presentation or "—", bilingual_label("类别", lang, sep="/"), stage_summary or "—"),
        (bilingual_label("生产日期", lang, sep="/"), manufacture_date or release_date or "—", bilingual_label("有效期至", lang, sep="/"), expiry_date or "—"),
        (bilingual_label("贮存条件", lang, sep="/"), storage_condition or "—", bilingual_label("检验依据", lang, sep="/"), protocol_basis or "—"),
        (bilingual_label("项目编号", lang, sep="/"), project, "状态 / Status" if lang == "bilingual" else ("Status" if lang == "en" else "报告状态"), "草稿（源自稳定性0M）" if is_draft else ("Formal Release" if lang == "en" else "正式放行")),
    ]
    for r_i, row_vals in enumerate(meta_data):
        for c_i, val in enumerate(row_vals):
            meta_tbl.rows[r_i].cells[c_i].text = val
    style_controlled_table(meta_tbl, header_rows=0, col_widths_in=(1.22, 1.96, 1.22, 1.97), center_cols=(0, 2), font_size=8.5)
    for r in meta_tbl.rows:
        set_cell_shading(r.cells[0], "F3F4F6")
        set_cell_shading(r.cells[2], "F3F4F6")

    if source_filename:
        label = {"zh": "放行来源", "en": "Release source", "bilingual": "放行来源 / Release source"}[lang]
        doc.add_paragraph(f"{label} · {source_filename}")
    else:
        doc.add_paragraph("")

    headers = [
        bilingual_label("大类", lang, sep="\n"),
        bilingual_label("检验项目", lang, sep="\n"),
        bilingual_label("分析方法", lang, sep="\n"),
        bilingual_label("质量标准", lang, sep="\n"),
        ("检测结果（0M草稿）" if is_draft else bilingual_label("检测结果", lang, sep="\n")),
        "单位 / Unit" if lang == "bilingual" else ("Unit" if lang == "en" else "单位"),
        bilingual_label("结果判定", lang, sep="\n"),
    ]
    tbl = doc.add_table(rows=len(rows) + 1, cols=len(headers))
    for c_i, h in enumerate(headers):
        tbl.rows[0].cells[c_i].text = h
    for r_i, item in enumerate(rows, 1):
        vals = [
            item["category_label"],
            item["item"],
            item["method"] or "—",
            item["criterion"] or "—",
            item["result"],
            item["unit"],
            item["evaluation"],
        ]
        for c_i, v in enumerate(vals):
            tbl.rows[r_i].cells[c_i].text = str(v)
    style_controlled_table(tbl, header_rows=1, col_widths_in=(0.78, 1.25, 0.90, 1.42, 0.95, 0.48, 0.59), center_cols=(0, 4, 5, 6), font_size=8.0)

    # Signature footer matching Intellective BIO CoA template
    doc.add_paragraph("")
    sig_tbl = doc.add_table(rows=2, cols=4)
    for c_i, lbl in enumerate((bilingual_label("起草人/日期", lang, sep="/"), "", bilingual_label("QC批准人/日期", lang, sep="/"), "")):
        sig_tbl.rows[0].cells[c_i].text = lbl
    sig_tbl.rows[1].cells[0].text = bilingual_label("QA批准人/日期", lang, sep="/")
    sig_tbl.rows[1].cells[1].merge(sig_tbl.rows[1].cells[3])
    style_controlled_table(sig_tbl, header_rows=0, col_widths_in=(1.40, 1.78, 1.40, 1.79), center_cols=(0, 2), font_size=8.5)
    set_cell_shading(sig_tbl.rows[0].cells[0], "F3F4F6")
    set_cell_shading(sig_tbl.rows[0].cells[2], "F3F4F6")
    set_cell_shading(sig_tbl.rows[1].cells[0], "F3F4F6")

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _saved_coas(conn, project: str, batch: str | None = None) -> dict[str, dict[str, Any]]:
    rows = conn.execute(
        """SELECT cv.*, s.batch, s.sample_type, s.presentation, s.purpose, sp.filename, sp.preview_json
           FROM coa_versions cv
           JOIN sample_entities s ON s.id=cv.sample_id AND s.deleted_at IS NULL
           JOIN specifications sp ON sp.id=cv.specification_id
           WHERE s.project=? AND (? IS NULL OR s.batch=?)
             AND cv.version=(SELECT MAX(v.version) FROM coa_versions v
                             WHERE v.sample_id=cv.sample_id AND v.specification_id=cv.specification_id)""",
        (project, batch, batch),
    )
    saved = {}
    for row in rows:
        values = json.loads(row["values_json"])
        preview = json.loads(row["preview_json"])
        sample_id, specification_id = row["sample_id"], row["specification_id"]
        source_id = "saved_" + digest([sample_id, specification_id])
        standard = row["filename"]
        sample_label = " · ".join(p for p in (
            row["sample_type"], clean_placeholder(row["presentation"]),
            "参考品" if row["purpose"] == "reference" else "",
        ) if p)
        saved[source_id] = {
            "batch": row["batch"],
            "option": {
                "id": source_id, "sample_id": sample_id, "specification_id": specification_id,
                "spec_filename": standard, "standard": standard, "version": row["version"],
                "word_supported": not bool(preview.get("scan_id")),
                "item_count": sum(bool(str(value or "").strip()) for value in values.values()),
                "label": f"{standard} · 工作台 v{row['version']} · {sample_label} · {sample_id[-8:]}",
            },
            "values": values,
        }
    return saved


@dataclass
class _ReleaseCoa:
    records: list[StabilityRecord] = field(default_factory=list)
    document_hashes: tuple[str, ...] = ()
    filenames: set[str] = field(default_factory=set)
    manufacture_dates: set[str] = field(default_factory=set)
    result_version_ids: list[str] = field(default_factory=list)

    def option(self, source_id: str) -> dict[str, Any]:
        key = self.records[0].key
        source_filename = " / ".join(sorted(self.filenames))
        standard = clean_placeholder(key.study_id)
        label = " · ".join(p for p in (
            standard or "未登记标准", source_filename, key.sample_type,
            clean_placeholder(key.presentation), "参考品" if key.purpose == "reference" else "",
            key.sample_id[-8:] if key.sample_id else "",
        ) if p)
        return {
            "id": source_id, "sample_id": key.sample_id, "specification_id": None,
            "standard": standard, "source_filename": source_filename, "label": label,
            "item_count": len(self.records),
        }


def _add_release_coa_record(scopes, record: StabilityRecord, adopted, saved_pairs) -> None:
    key = record.key
    sources = json.loads(adopted["source_json"])
    # Results published from the workbench are already represented by their saved sample/standard.
    if any(s.get("kind") == "coa_workbench" and
           (key.sample_id, s.get("specification_id")) in saved_pairs for s in sources):
        return
    document_hashes = tuple(sorted({s["document_hash"] for s in sources if s.get("document_hash")}))
    source_id = "release_" + digest([
        key.project, key.batch, key.sample_id, key.sample_type, key.presentation, key.purpose,
        key.study_id, document_hashes,
    ])
    scope = scopes.setdefault(source_id, _ReleaseCoa(document_hashes=document_hashes))
    scope.records.append(record)
    scope.result_version_ids.append(adopted["id"])
    for source in sources:
        if source.get("filename"):
            scope.filenames.add(source["filename"])
        fields = (source.get("raw_json") or {}).get("fields") or {}
        raw_date = (source.get("corrections") or {}).get("manufacture_date") or fields.get("manufacture_date")
        if raw_date:
            scope.manufacture_dates.add(normalize_manufacture_date(raw_date))


def _formal_coa_options(saved_options, release_scopes) -> list[dict[str, Any]]:
    options = list(saved_options)
    options.extend(scope.option(source_id) for source_id, scope in release_scopes.items())
    labels = Counter(option["label"] for option in options)
    options = [
        {**option, "label": f"{option['label']} · {option['id'].split('_', 1)[1][:10]}"}
        if labels[option["label"]] > 1 else option
        for option in options
    ]
    return sorted(options, key=lambda option: (option["label"].casefold(), option["id"]))


def build_delivery_catalog(conn, project: str, worksheets, actor) -> dict[str, Any]:
    """Build unified delivery catalog: real batches, formal CoA / 0M readiness, clean worksheets, and filter options."""
    require(actor, Capability.VIEW)
    proj = project_row(conn, project)
    canonical_project = proj["project"]
    memory = batch_profile_memory(conn, canonical_project)

    # 1. Load samples & formal coa_versions
    sample_rows = conn.execute(
        """SELECT * FROM sample_entities
           WHERE project=? AND deleted_at IS NULL
           ORDER BY batch COLLATE NOCASE, created_at DESC""",
        (canonical_project,),
    ).fetchall()
    samples_by_id = {r["id"]: dict(r) for r in sample_rows}

    spec_rows = conn.execute("SELECT id, filename, preview_json FROM specifications ORDER BY created_at DESC").fetchall()
    project_specs: list[dict[str, Any]] = []
    for sr in spec_rows:
        prev = json.loads(sr["preview_json"]) if sr["preview_json"] else {}
        entry = {
            "id": sr["id"],
            "filename": sr["filename"],
            "project": prev.get("project") or "",
            "material_scope": prev.get("material_scope") or "",
            "word_supported": not bool(prev.get("scan_id")),
        }
        if not entry["project"] or entry["project"] == canonical_project:
            project_specs.append(entry)

    saved_coas = _saved_coas(conn, canonical_project)
    formal_coas_by_batch: dict[str, list[dict[str, Any]]] = {}
    saved_pairs = set()
    for entry in saved_coas.values():
        option = entry["option"]
        formal_coas_by_batch.setdefault(entry["batch"], []).append(option)
        saved_pairs.add((option["sample_id"], option["specification_id"]))

    # 2. Load active worksheets with clean display names & orientation
    ws_rows = conn.execute(
        """SELECT w.id, w.name, w.identity_json, w.layout_json, w.start_date, w.plan_version, w.revision, w.sample_id,
                  p.plan_json
           FROM business_worksheets w
           LEFT JOIN business_worksheet_plans p ON p.sheet_id = w.id AND p.version = w.plan_version
           WHERE w.project = ? AND w.deleted_at IS NULL
           ORDER BY w.name, w.id""",
        (canonical_project,),
    ).fetchall()

    # Infer original Excel sheet section per worksheet so legacy sheets without explicit orientation still distinguish 正置/倒置
    ws_source_sections: dict[str, str] = {}
    for srow in conn.execute(
        """SELECT slot.sheet_id, json_extract(cand.raw_json, '$.location.section') AS section
           FROM business_worksheet_slots slot
           JOIN workflow_versions ver ON ver.slot_id = slot.slot_id AND ver.project = ?
           JOIN workflow_candidates cand ON cand.id = ver.candidate_id
           WHERE json_extract(cand.raw_json, '$.location.section') IS NOT NULL
           GROUP BY slot.sheet_id""",
        (canonical_project,),
    ).fetchall():
        if srow["sheet_id"] and srow["section"]:
            ws_source_sections[srow["sheet_id"]] = srow["section"]

    worksheets_out: list[dict[str, Any]] = []
    batches_map: dict[str, dict[str, Any]] = {}
    release_scopes_by_batch: dict[str, dict[str, _ReleaseCoa]] = {}

    def _ensure_batch(batch_no: str) -> dict[str, Any]:
        bmem = memory.get(batch_no, {})
        return batches_map.setdefault(batch_no, {
            "batch": batch_no,
            "sample_type": "",
            "material_stage": bmem.get("material_stage", ""),
            "process_scale": bmem.get("process_scale", ""),
            "batch_phase": bmem.get("batch_phase", ""),
            "presentation": "",
            "sample_ids": [],
            "formal_coas": list(formal_coas_by_batch.get(batch_no, [])),
            "release_result_count": 0,
            "zero_m_result_count": 0,
            "zero_m_keys": set(),
            "zero_m_dates": set(),
            "studies": set(),
            "conditions": set(),
            "orientations": set(),
            "worksheet_ids": [],
            "result_count": 0,
        })

    for s in sample_rows:
        b = _ensure_batch(s["batch"])
        if s["id"] not in b["sample_ids"]:
            b["sample_ids"].append(s["id"])
        if not b["sample_type"] and s["sample_type"]:
            b["sample_type"] = s["sample_type"]
        if not b["material_stage"] and s["material_stage"]:
            b["material_stage"] = s["material_stage"]
        if not b["process_scale"] and s["process_scale"]:
            b["process_scale"] = s["process_scale"]
        if not b["batch_phase"] and s["batch_phase"]:
            b["batch_phase"] = s["batch_phase"]
        pres = clean_placeholder(s["presentation"])
        if not b["presentation"] and pres:
            b["presentation"] = pres

    for wr in ws_rows:
        ident = json.loads(wr["identity_json"]) if wr["identity_json"] else {}
        layout = json.loads(wr["layout_json"]) if wr["layout_json"] else {}
        plan = json.loads(wr["plan_json"]) if wr["plan_json"] else {}
        sample = samples_by_id.get(wr["sample_id"]) if wr["sample_id"] else None
        batch_no = ident.get("batch", "")
        header_meta = layout.get("header_metadata") or {}
        spec_text = clean_placeholder(plan.get("specification_text") or header_meta.get("specification_text") or ident.get("presentation"))
        proto_no = clean_placeholder(plan.get("protocol_number") or header_meta.get("protocol_number") or ident.get("study_id"))
        orient = (
            ident.get("orientation")
            or layout.get("display_orientation")
            or infer_orientation_from_text(ident.get("condition", ""), wr["name"] or "", ws_source_sections.get(wr["id"], ""))
        )
        raw_name = wr["name"] or ""
        friendly_name = (
            format_worksheet_display_name(
                batch_no,
                sample_type=ident.get("sample_type", ""),
                study=ident.get("study", ""),
                condition=ident.get("condition", ""),
                orientation=orient,
                study_id=proto_no,
                presentation=spec_text,
            )
            if ("原文未注明@" in raw_name or not raw_name)
            else raw_name
        )
        point_labels = [
            f"{pt.get('amount', '')}{pt.get('unit', '')}"
            for pt in (plan.get("points") or [])
        ]
        row_count = len(plan.get("rows") or [])
        bmem = memory.get(batch_no, {})
        mat_stage = (sample.get("material_stage") if sample else "") or bmem.get("material_stage", "")
        scale = (sample.get("process_scale") if sample else "") or bmem.get("process_scale", "")
        phase = (sample.get("batch_phase") if sample else "") or bmem.get("batch_phase", "")

        study_zh = STUDY_ZH_LABELS.get(ident.get("study", ""), ident.get("study", ""))
        filter_parts = [
            batch_no,
            ident.get("sample_type", ""),
            study_zh,
            ident.get("condition", ""),
            orient,
            spec_text,
        ]
        ws_entry = {
            "id": wr["id"],
            "name": friendly_name,
            "display_filter_label": " · ".join(dict.fromkeys(p for p in filter_parts if p)),
            "batch": batch_no,
            "sample_type": ident.get("sample_type", ""),
            "study": ident.get("study", ""),
            "study_label": study_zh,
            "condition": ident.get("condition", ""),
            "orientation": orient,
            "start_date": wr["start_date"] or "",
            "specification_text": spec_text,
            "protocol_number": proto_no,
            "storage_location": plan.get("storage_location") or header_meta.get("storage_location") or "",
            "material_stage": mat_stage,
            "process_scale": scale,
            "batch_phase": phase,
            "point_labels": point_labels,
            "row_count": row_count,
            "plan_version": wr["plan_version"],
            "revision": wr["revision"],
        }
        worksheets_out.append(ws_entry)

        if batch_no:
            b = _ensure_batch(batch_no)
            b["worksheet_ids"].append(wr["id"])
            if not b["sample_type"] and ws_entry["sample_type"]:
                b["sample_type"] = ws_entry["sample_type"]
            if not b["presentation"] and spec_text:
                b["presentation"] = spec_text
            if ws_entry["study"]:
                b["studies"].add(ws_entry["study"])
            if ws_entry["condition"]:
                b["conditions"].add(ws_entry["condition"])
            if orient:
                b["orientations"].add(orient)
            if wr["start_date"]:
                b["zero_m_dates"].add(wr["start_date"])

    # 3. Scan adopted results to get real result counts, release counts, and 0M item counts per batch
    for _, adopted in selected_rows(conn, canonical_project, ResultFilter()):
        if not adopted:
            continue
        rec = StabilityRecord.model_validate_json(adopted["record_json"])
        b = _ensure_batch(rec.key.batch)
        b["result_count"] += 1
        if not b["sample_type"] and rec.key.sample_type:
            b["sample_type"] = rec.key.sample_type
        pres = clean_placeholder(rec.key.presentation)
        if not b["presentation"] and pres:
            b["presentation"] = pres
        if rec.key.study:
            b["studies"].add(rec.key.study)
        if rec.key.condition and rec.key.condition != "release":
            b["conditions"].add(rec.key.condition)
        orient = infer_orientation_from_text(rec.key.condition)
        if orient:
            b["orientations"].add(orient)
        if rec.key.study == "release":
            b["release_result_count"] += 1
            scopes = release_scopes_by_batch.setdefault(rec.key.batch, {})
            _add_release_coa_record(scopes, rec, adopted, saved_pairs)
        elif rec.key.month == 0:
            b["zero_m_keys"].add((rec.key.item, rec.key.method))

    batches_out = []
    all_sample_types, all_studies, all_orientations, all_conditions = set(), set(), set(), set()
    for batch_no in sorted(batches_map.keys()):
        b = batches_map[batch_no]
        zero_m_cnt = len(b.pop("zero_m_keys"))
        b["zero_m_result_count"] = zero_m_cnt
        b["zero_m_dates"] = sorted(b["zero_m_dates"])
        b["studies"] = sorted(b["studies"])
        b["conditions"] = sorted(b["conditions"])
        b["orientations"] = sorted(b["orientations"])
        b["formal_coa_sources"] = _formal_coa_options(
            b["formal_coas"], release_scopes_by_batch.get(batch_no, {}),
        )
        b["has_formal_coa"] = bool(b["formal_coa_sources"])
        b["can_0m_draft"] = zero_m_cnt > 0
        b["worksheet_count"] = len(b["worksheet_ids"])
        batches_out.append(b)
        if b["sample_type"]:
            all_sample_types.add(b["sample_type"])
        all_studies.update(b["studies"])
        all_orientations.update(b["orientations"])
        all_conditions.update(b["conditions"])

    return {
        "project": canonical_project,
        "project_name": proj["name"] if "name" in proj.keys() else "",
        "base_revision": proj["revision"],
        "batches": batches_out,
        "worksheets": worksheets_out,
        "specifications": project_specs,
        "filter_options": {
            "sample_types": sorted(all_sample_types),
            "studies": sorted(all_studies),
            "orientations": sorted(all_orientations),
            "conditions": sorted(all_conditions),
        },
    }


def _select_formal_coa(command: CoaDeliveryRequest, saved, release_scopes) -> dict[str, Any]:
    options = _formal_coa_options((entry["option"] for entry in saved.values()), release_scopes)
    matches = [
        option for option in options
        if (not command.formal_source_id or option["id"] == command.formal_source_id)
        and (not command.sample_id or option["sample_id"] == command.sample_id)
        and (not command.specification_id or option["specification_id"] == command.specification_id)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise WorkflowError("formal_coa_ambiguous", "该批号有多份正式放行依据。请在交付中明确选择一份后再导出。", 409)
    if command.formal_source_id or command.sample_id or command.specification_id:
        raise WorkflowError("formal_coa_scope_missing", "所选放行来源、样品或标准与当前批号不匹配，或来源已变更。请刷新后重新选择。", 409)
    raise WorkflowError(
        "formal_coa_missing",
        f"批号 {command.batch.strip()} 暂无已录入的正式放行 CoA 或放行结果。请先在「标准与 CoA 中心」录入正式放行，或生成稳定性 0M 草稿。",
        409,
    )


def export_coa_delivery(conn, store, project: str, command: CoaDeliveryRequest, actor) -> dict[str, Any]:
    """Generate and archive a formal or 0M-draft CoA (Excel or Word) into workflow_exports."""
    require(actor, Capability.EXPORT)
    proj = project_row(conn, project)
    canonical_project = proj["project"]
    batch = command.batch.strip()
    is_draft = command.source_mode == "stability_0m_draft"
    ext = command.format

    if is_draft and not command.confirm_draft_disclaimer:
        raise WorkflowError(
            "coa_draft_disclaimer_required",
            "基于稳定性 0M 生成 CoA 草稿必须先勾选确认「草稿仅限内部核对，非正式放行」声明。",
            400,
        )

    memory = batch_profile_memory(conn, canonical_project)
    bmem = memory.get(batch, {})
    formal_source = None
    source_evidence = {}
    used_sample_id = None
    used_spec_id = None

    if not is_draft:
        saved = _saved_coas(conn, canonical_project, batch)
        saved_pairs = {(entry["option"]["sample_id"], entry["option"]["specification_id"]) for entry in saved.values()}
        release_scopes: dict[str, _ReleaseCoa] = {}
        for _, adopted in selected_rows(conn, canonical_project, ResultFilter(batch=batch, study="release")):
            if adopted:
                record = StabilityRecord.model_validate_json(adopted["record_json"])
                _add_release_coa_record(release_scopes, record, adopted, saved_pairs)
        formal_source = _select_formal_coa(command, saved, release_scopes)
        source_id = formal_source["id"]
        used_sample_id, used_spec_id = formal_source["sample_id"], formal_source["specification_id"]
        sample_row = conn.execute(
            "SELECT * FROM sample_entities WHERE id=? AND project=? AND batch=? AND deleted_at IS NULL",
            (used_sample_id, canonical_project, batch),
        ).fetchone() if used_sample_id else None
        sample = dict(sample_row) if sample_row else {}
        item_count = formal_source["item_count"]

        if source_id in saved:
            spec, preview = _standard(conn, used_spec_id, sample)
            values = saved[source_id]["values"]
            version = formal_source["version"]
            source_evidence = {"coa_version": version}
            is_xlsx_spec = str(spec["filename"] or "").lower().endswith(".xlsx")
            if ext == "xlsx":
                content_bytes = render_coa_excel(spec, preview, sample, version, values)
            elif preview.get("scan_id") or is_xlsx_spec or command.language in {"zh", "en"}:
                from .display_formatting import format_numeric_by_criterion, translate_qc_text
                structured_rows = []
                for sr in preview.get("rows", []):
                    rk = f"{sr['table']}:{sr['row']}"
                    raw_val = str(values.get(rk, "") or "").strip()
                    if not raw_val:
                        continue
                    crit_txt = str(sr.get("criterion") or "").strip()
                    disp_val = format_numeric_by_criterion(raw_val, crit_txt)
                    item_txt = str(sr.get("item") or "").strip()
                    meth_txt = str(sr.get("method") or "").strip()
                    cat = resolve_category_metadata(item_text=item_txt, method_text=meth_txt)
                    cat_lbl = cat["category_name_en"] if command.language == "en" else (
                        f"{cat['category_name_zh']} / {cat['category_name_en']}" if command.language == "bilingual" else cat["category_name_zh"]
                    )
                    structured_rows.append({
                        "category_order": cat["display_order"],
                        "category_label": cat_lbl,
                        "item": translate_qc_text(item_txt, command.language),
                        "method": translate_qc_text(meth_txt, command.language),
                        "criterion": translate_qc_text(crit_txt, command.language),
                        "result": translate_qc_text(disp_val, command.language),
                        "unit": "",
                        "evaluation": "Pass" if command.language == "en" else ("符合 / Pass" if command.language == "bilingual" else "符合"),
                    })
                structured_rows.sort(key=lambda r: (r["category_order"], r["item"]))
                content_bytes = _render_structured_coa_docx(
                    project=canonical_project,
                    batch=batch,
                    sample_type=sample.get("sample_type") or "",
                    material_stage=sample.get("material_stage") or bmem.get("material_stage", ""),
                    process_scale=sample.get("process_scale") or bmem.get("process_scale", ""),
                    batch_phase=sample.get("batch_phase") or bmem.get("batch_phase", ""),
                    presentation=clean_placeholder(sample.get("presentation") or ""),
                    release_date="",
                    rows=structured_rows,
                    is_draft=False,
                    source_note=f"正式放行 CoA（版本 v{version} · 标准 {spec['filename']}）",
                    language=command.language,
                    product_name=sample.get("product_name") or "",
                    manufacture_date=sample.get("manufacture_date") or "",
                    expiry_date=sample.get("expiry_date") or "",
                    storage_condition=sample.get("storage_condition") or "",
                    protocol_basis=spec["filename"],
                )
            else:
                content_bytes = render_coa(spec, preview, sample, version, values)
        else:
            scope = release_scopes[source_id]
            first = scope.records[0].key
            standard = formal_source["standard"]
            filename = formal_source["source_filename"]
            source_evidence = {
                "source_filename": filename,
                "document_hashes": scope.document_hashes,
                "result_version_ids": sorted(scope.result_version_ids),
            }
            rows_data = _records_to_coa_rows(scope.records, language=command.language, merge_results=False)
            source_note = " · ".join(p for p in (f"检验依据 {standard or '—'}", filename, f"正式放行（{item_count} 项）") if p)
            manufacture_date = sample.get("manufacture_date") or ""
            if scope.manufacture_dates:
                manufacture_date = next(iter(scope.manufacture_dates)) if len(scope.manufacture_dates) == 1 else ""
            render_fn = _render_structured_coa_excel if ext == "xlsx" else _render_structured_coa_docx
            extra_kwargs = (
                {
                    "language": command.language,
                    "product_name": sample.get("product_name") or "",
                    "expiry_date": sample.get("expiry_date") or "",
                    "storage_condition": sample.get("storage_condition") or "",
                    "protocol_basis": standard,
                    "source_filename": filename,
                }
                if ext == "docx"
                else {}
            )
            content_bytes = render_fn(
                project=canonical_project,
                batch=batch,
                sample_type=first.sample_type,
                material_stage=sample.get("material_stage") or "",
                process_scale=sample.get("process_scale") or "",
                batch_phase=sample.get("batch_phase") or "",
                presentation=clean_placeholder(first.presentation) or clean_placeholder(sample.get("presentation") or ""),
                release_date="",
                rows=rows_data,
                is_draft=False,
                source_note=source_note,
                manufacture_date=manufacture_date,
                **extra_kwargs,
            )
    else:
        sample_row = None
        if command.sample_id:
            sample_row = conn.execute(
                "SELECT * FROM sample_entities WHERE id=? AND project=? AND deleted_at IS NULL",
                (command.sample_id, canonical_project),
            ).fetchone()
        if sample_row is None:
            sample_row = conn.execute(
                "SELECT * FROM sample_entities WHERE project=? AND batch=? AND deleted_at IS NULL ORDER BY created_at DESC LIMIT 1",
                (canonical_project, batch),
            ).fetchone()
        used_sample_id = sample_row["id"] if sample_row else None

        # 0M Draft CoA from adopted month=0 stability records
        zero_m_records: list[StabilityRecord] = []
        for _, adopted in selected_rows(conn, canonical_project, ResultFilter(batch=batch)):
            if not adopted:
                continue
            rec = StabilityRecord.model_validate_json(adopted["record_json"])
            if rec.key.study in {"long_term", "accelerated", "stress"} and rec.key.month == 0:
                zero_m_records.append(rec)
        if not zero_m_records:
            raise WorkflowError("coa_0m_missing", f"批号 {batch} 在库内没有可用的稳定性 0M 数据，无法生成 0M 草稿 CoA。", 409)

        rows_data = _records_to_coa_rows(zero_m_records, language=command.language)
        item_count = len(rows_data)
        ws_start = conn.execute(
            """SELECT start_date FROM business_worksheets
               WHERE project=? AND json_extract(identity_json,'$.batch')=? AND deleted_at IS NULL
               ORDER BY start_date ASC LIMIT 1""",
            (canonical_project, batch),
        ).fetchone()
        start_date = ws_start["start_date"] if ws_start and ws_start["start_date"] else ""
        conds = sorted({r.key.condition for r in zero_m_records if r.key.condition})
        source_note = f"数据源自本库已确认稳定性 0M 结果（涵盖条件：{'、'.join(conds[:3])}，共 {item_count} 项）"
        pres = clean_placeholder((sample_row["presentation"] if sample_row else "") or zero_m_records[0].key.presentation)
        render_fn = _render_structured_coa_excel if ext == "xlsx" else _render_structured_coa_docx
        extra_kwargs = (
            {
                "language": command.language,
                "product_name": (sample_row["product_name"] if sample_row and "product_name" in sample_row.keys() else "") or "",
                "manufacture_date": (sample_row["manufacture_date"] if sample_row and "manufacture_date" in sample_row.keys() else "") or "",
                "expiry_date": (sample_row["expiry_date"] if sample_row and "expiry_date" in sample_row.keys() else "") or "",
                "storage_condition": (sample_row["storage_condition"] if sample_row and "storage_condition" in sample_row.keys() else "") or "",
            }
            if ext == "docx"
            else {}
        )
        content_bytes = render_fn(
            project=canonical_project,
            batch=batch,
            sample_type=(sample_row["sample_type"] if sample_row else "") or zero_m_records[0].key.sample_type,
            material_stage=(sample_row["material_stage"] if sample_row else "") or bmem.get("material_stage", ""),
            process_scale=(sample_row["process_scale"] if sample_row else "") or bmem.get("process_scale", ""),
            batch_phase=(sample_row["batch_phase"] if sample_row else "") or bmem.get("batch_phase", ""),
            presentation=pres,
            release_date=start_date,
            rows=rows_data,
            is_draft=True,
            source_note=source_note,
            **extra_kwargs,
        )

    export_id = uid("coa")
    scope_tag = ""
    if formal_source:
        standard_tag = sanitize_filename_part(formal_source["standard"], max_len=29)
        scope_tag = "-".join(filter(None, (standard_tag, formal_source["id"].split("_", 1)[1][:10])))
    download_filename = build_download_filename(
        canonical_project,
        "coa",
        batches=[batch],
        scope_tag=scope_tag,
        ext=ext,
        is_draft=is_draft,
    )
    folder = store.home / "workflow-exports" / export_id
    folder.mkdir(parents=True, exist_ok=True)
    disk_name = f"coa-delivery.{ext}"
    file_path = folder / disk_name
    file_path.write_bytes(content_bytes)
    sha = hashlib.sha256(content_bytes).hexdigest()

    scope_label = f"正式放行 · {formal_source['label']}" if formal_source else "草稿 · 源自稳定性0M"
    snapshot = {
        "project": canonical_project,
        "revision": proj["revision"],
        "format": f"coa_{ext}",
        "delivery_kind": "coa",
        "source_mode": command.source_mode,
        "is_draft": is_draft,
        "batches": [batch],
        "sample_id": used_sample_id,
        "specification_id": used_spec_id,
        "formal_source": {**formal_source, **source_evidence} if formal_source else None,
        "language": command.language,
        "item_count": item_count,
        "scope_summary": f"{scope_label} · {ext.upper()} · {item_count} 项",
        "download_filename": download_filename,
        "basis": command.basis.strip(),
        "reuse_params": {
            "kind": "coa",
            "project": canonical_project,
            "batch": batch,
            "coa_source_mode": command.source_mode,
            "coa_format": ext,
            "specification_id": used_spec_id,
            "sample_id": used_sample_id,
            "formal_source_id": formal_source["id"] if formal_source else None,
            "language": command.language,
        },
    }
    snapshot["snapshot_id"] = digest(snapshot)
    (folder / "snapshot.json").write_text(encoded(snapshot), encoding="utf-8")

    conn.execute(
        """INSERT INTO workflow_exports(id,project,revision,path,sha256,snapshot_json,created_by)
           VALUES (?,?,?,?,?,?,?)""",
        (export_id, canonical_project, proj["revision"], str(file_path), sha, encoded(snapshot), actor.id),
    )

    return {
        "export_id": export_id,
        "project": canonical_project,
        "revision": proj["revision"],
        "download_url": f"/api/v1/exports/{export_id}/file",
        "download_filename": download_filename,
        "format": ext,
        "source_mode": command.source_mode,
        "formal_source_id": formal_source["id"] if formal_source else None,
        "is_draft": is_draft,
        "item_count": item_count,
    }


def _records_to_coa_rows(
    records: list[StabilityRecord], *, language: str = "bilingual", merge_results: bool = True,
) -> list[dict[str, Any]]:
    """Format results by category, with item/method consolidation for stability 0M drafts."""
    from .display_formatting import format_numeric_by_criterion, translate_qc_text

    lang = language if language in {"zh", "en", "bilingual"} else "bilingual"
    grouped: dict[tuple[str, str] | str, dict[str, Any]] = {}
    for rec in records:
        key = (rec.key.item, rec.key.method) if merge_results else rec.key.slot_id
        criterion = "；".join(dict.fromkeys(s.criterion_text.strip() for s in rec.standards if s.criterion_text.strip()))
        val = (rec.result.raw_text or "").strip()
        unit = (rec.result.unit or "").strip()
        if key not in grouped:
            cat_order, cat_label = _classify_item_category(rec.key.item, rec.key.method)
            grouped[key] = {
                "category_order": cat_order,
                "category_label": cat_label,
                "item": rec.key.item,
                "method": "" if rec.key.method in {"未注明", "not_reported"} else rec.key.method,
                "criterion": criterion,
                "values": [val] if val else [],
                "unit": unit,
                "status": rec.result.status,
            }
        else:
            entry = grouped[key]
            if val and val not in entry["values"]:
                entry["values"].append(val)
            if not entry["criterion"] and criterion:
                entry["criterion"] = criterion
            if not entry["unit"] and unit:
                entry["unit"] = unit

    out = []
    for entry in grouped.values():
        real_vals = [v for v in entry["values"] if v.upper() not in {"N/A", "NA", "-"}]
        raw_chosen = " / ".join(real_vals) if real_vals else (entry["values"][0] if entry["values"] else "—")
        if entry["status"] in {"numeric", "limit"} or entry["unit"] == "%":
            chosen = format_numeric_by_criterion(
                raw_chosen,
                entry["criterion"],
                entry["unit"],
                append_percent=(entry["status"] == "numeric" and entry["unit"] == "%"),
            )
        else:
            chosen = translate_qc_text(raw_chosen, lang)
        ev = _simple_evaluation(raw_chosen, entry["criterion"])
        out.append({
            "category_order": entry["category_order"],
            "category_label": translate_qc_text(entry["category_label"], lang),
            "item": translate_qc_text(entry["item"], lang),
            "method": entry["method"],
            "criterion": translate_qc_text(entry["criterion"], lang),
            "result": chosen,
            "unit": entry["unit"],
            "evaluation": translate_qc_text(ev, lang),
        })
    out.sort(key=lambda r: (r["category_order"], r["item"]))
    return out


def enrich_delivery_history_row(row: Any) -> dict[str, Any]:
    """Parse workflow_exports row & snapshot_json into a structured, human-readable delivery history item."""
    snap = json.loads(row["snapshot_json"]) if row["snapshot_json"] else {}
    disk_filename = Path(row["path"]).name if row["path"] else ""
    project = row["project"]
    fmt = snap.get("format", "")
    explicit_kind = snap.get("delivery_kind", "")

    if explicit_kind:
        kind = explicit_kind
    elif fmt == "controlled_workbook" or disk_filename == "controlled-workbook.xlsx":
        kind = "controlled"
    elif "worksheet" in snap or str(row["id"]).startswith("confirmation_"):
        kind = "confirmation"
    elif fmt == "stability_summary":
        kind = "summary"
    elif disk_filename == "report.zip":
        if snap.get("stability_document"):
            kind = "stability"
        elif snap.get("comparison_studies"):
            kind = "quick"
        else:
            kind = "docx"
    elif fmt.startswith("coa_"):
        kind = "coa"
    else:
        kind = "xlsx"

    is_draft = bool(snap.get("is_draft"))

    # Extract batches from new OR legacy snapshots
    batches: list[str] = list(snap.get("batches") or [])
    if not batches:
        if kind == "controlled":
            for g in snap.get("groups") or []:
                for blk in g.get("blocks") or []:
                    if blk.get("batch"):
                        batches.append(blk["batch"])
        elif kind == "confirmation":
            ws = snap.get("worksheet") or {}
            b = (ws.get("identity") or {}).get("batch")
            if b:
                batches.append(b)
        else:
            flt_batch = (snap.get("filters") or {}).get("batch")
            if flt_batch:
                batches.append(flt_batch)
            else:
                for entry in (snap.get("entries") or [])[:50]:
                    disp = entry.get("adopted") or entry.get("display") or {}
                    rec_raw = disp.get("record_json")
                    if rec_raw:
                        try:
                            b = json.loads(rec_raw).get("key", {}).get("batch")
                            if b:
                                batches.append(b)
                        except Exception:
                            pass
    batches = list(dict.fromkeys(b for b in batches if b))

    # Build human-readable scope summary
    scope_summary = snap.get("scope_summary") or ""
    if not scope_summary:
        if kind == "controlled":
            conds = list(dict.fromkeys(g.get("condition", "") for g in (snap.get("groups") or []) if g.get("condition")))
            sheet_cnt = len(snap.get("worksheet_ids") or [])
            scope_summary = " · ".join(
                p for p in (
                    f"{sheet_cnt} 张研究表" if sheet_cnt else "",
                    " / ".join(conds[:2]) + ("…" if len(conds) > 2 else "") if conds else "",
                    "附批间对比页" if snap.get("include_comparability_sheet") else "",
                )
                if p
            )
        elif kind == "confirmation":
            ws = snap.get("worksheet") or {}
            ident = ws.get("identity") or {}
            pts = [pt.get("label", "") for pt in (ws.get("points") or []) if pt.get("label")]
            pt_span = f"{pts[0]}~{pts[-1]}" if len(pts) > 1 else (pts[0] if pts else "")
            scope_summary = " · ".join(
                p for p in (
                    STUDY_ZH_LABELS.get(ident.get("study", ""), ident.get("study", "")),
                    ident.get("condition", ""),
                    pt_span,
                )
                if p
            )
        elif kind in ("stability", "quick", "xlsx", "summary", "docx"):
            flt = snap.get("filters") or {}
            cnt = len(snap.get("entries") or [])
            st_label = STUDY_ZH_LABELS.get(flt.get("study", ""), flt.get("study", ""))
            scope_summary = " · ".join(p for p in (st_label, flt.get("condition", ""), f"{cnt} 条结果" if cnt else "") if p)

    if kind == "coa" and not is_draft and not snap.get("formal_source") and not snap.get("specification_id"):
        scope_summary = " · ".join(filter(None, ("早期导出，放行来源待核对", scope_summary)))

    download_filename = snap.get("download_filename") or build_download_filename(
        project,
        kind,
        batches=batches,
        ext=Path(disk_filename).suffix.lstrip(".") or "xlsx",
        is_draft=is_draft,
        date_str=(row["created_at"] or "")[:10].replace("-", "") or None,
    )

    reuse_params = snap.get("reuse_params")
    if not reuse_params:
        if kind == "controlled" and snap.get("worksheet_ids"):
            reuse_params = {
                "kind": "controlled",
                "project": project,
                "sheet_ids": snap.get("worksheet_ids"),
                "include_comparability_sheet": bool(snap.get("include_comparability_sheet")),
            }
        elif kind == "confirmation" and (snap.get("worksheet") or {}).get("id"):
            ws = snap["worksheet"]
            reuse_params = {
                "kind": "confirmation",
                "project": project,
                "batch": (ws.get("identity") or {}).get("batch", ""),
                "sheet_id": ws.get("id"),
            }
        elif kind in ("xlsx", "stability", "summary", "docx"):
            flt = snap.get("filters") or {}
            reuse_params = {
                "kind": kind,
                "project": project,
                "batch": flt.get("batch", ""),
                **({"batch_numbers": batches} if kind == "stability" and batches else {}),
                "study": flt.get("study") or None,
                "condition": flt.get("condition", ""),
                "study_id": flt.get("study_id", ""),
            }

    attachment = snap.get("attachment") or {}
    stab_doc = snap.get("stability_document") or {}

    return {
        "id": row["id"],
        "project": project,
        "revision": row["revision"],
        "created_at": row["created_at"],
        "filename": disk_filename,
        "download_filename": download_filename,
        "delivery_kind": kind,
        "kind_label": DELIVERY_KIND_LABELS.get(kind, kind),
        "is_draft": is_draft,
        "batches": batches,
        "scope_summary": scope_summary or "—",
        "attachment_filename": attachment.get("filename"),
        "report_version": stab_doc.get("version"),
        "report_changes": stab_doc.get("change_history"),
        "reuse_params": reuse_params,
    }

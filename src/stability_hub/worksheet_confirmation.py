"""Build a controlled confirmation workbook from a frozen business worksheet plan and adopted results."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .models import StabilityRecord, digest
from .permissions import Capability, require
from .reporting import _put_text, reported_text, source_result_notes
from .stability_summary import (
    controlled_conditions,
    format_location_checkboxes,
    format_study_type_checkboxes,
    split_row_display,
    visible,
)
from .workflow_common import WorkflowError, encoded, project_row, uid

TEMPLATE_VERSION = "worksheet-confirmation-9"

_NAVY_FILL = PatternFill("solid", fgColor="1E3A5F")
_SUBHEADER_FILL = PatternFill("solid", fgColor="E2ECF5")
_META_LABEL_FILL = PatternFill("solid", fgColor="EEF4FA")
_CAT_FILL = PatternFill("solid", fgColor="F8FAFC")
_SECTION_FILL = PatternFill("solid", fgColor="DCE7F3")
_APPENDIX_FILL = PatternFill("solid", fgColor="F1F5F9")

_THIN = Side(style="thin", color="CBD5E1")
_CAT_DIVIDER = Side(style="medium", color="94A3B8")
_GRID_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_CAT_TOP_BORDER = Border(left=_THIN, right=_THIN, top=_CAT_DIVIDER, bottom=_THIN)

_TITLE_FONT = Font(name="Microsoft YaHei", size=13, bold=True, color="FFFFFF")
_HEADER_FONT = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
_SUBHEADER_FONT = Font(name="Microsoft YaHei", size=9, bold=True, color="1E3A5F")
_META_LABEL_FONT = Font(name="Microsoft YaHei", size=9, bold=True, color="0F172A")
_META_VAL_FONT = Font(name="Microsoft YaHei", size=9.5, color="0F172A")
_CAT_FIRST_FONT = Font(name="Microsoft YaHei", size=9.5, bold=True, color="1E3A5F")
_CAT_REPEAT_FONT = Font(name="Microsoft YaHei", size=9, color="64748B")
_BODY_FONT = Font(name="Microsoft YaHei", size=9.5, color="1E293B")
_SECTION_FONT = Font(name="Microsoft YaHei", size=10, bold=True, color="1E3A5F")
_HINT_FONT = Font(name="Microsoft YaHei", size=8.5, color="475569")

_REMARK_PROMPT = (
    "稳定性取样及检测过程中是否出现异常，是否对此次稳定性考察产生影响。"
    "\nWhether there are any abnormalities in the stability sampling and testing process, "
    "and whether they will impact the stability study."
)
_SUMMARY_PROMPT = (
    "稳定性总结：（对所有检项完成的结果进行总结及评估，对检测结果进行趋势分析，是否有超标风险。）"
    "\nStability summary: (summarize and evaluate the results of all test items, "
    "conduct trend analysis on the test results to determine if there is a risk of OOS.)"
)
_APPENDIX_HEADERS = {
    "结果来源备注",
    "0M 放行引用",
    "异常事件明细",
    "质量标准溯源",
}


def _compact_note_text(raw: str) -> str:
    """Collapse verbose Excel author/comment wrappers into a concise single-line summary for Remark."""
    lines = [ln.strip() for ln in str(raw or "").splitlines() if ln.strip() and ln.strip() not in {"作者:", "作者：", "批注:", "批注："}]
    cleaned: list[str] = []
    for ln in lines:
        ln = ln.replace("批注:", "").replace("批注：", "").strip()
        if ln and ln not in cleaned:
            cleaned.append(ln)
    return "；".join(cleaned)


def _dedupe_remark_notes(notes) -> list[str]:
    """Group repeated cell/header comments across multiple timepoints into one clean line per item+note."""
    grouped: dict[tuple[str, str], list[str]] = {}
    order: list[tuple[str, str]] = []
    for item_lbl, _, pt_lbl, origin, note in notes:
        # Split multi-paragraph comments (e.g. cell comment + header comment A42) so shared header comments dedupe cleanly
        chunks = [c.strip() for c in str(note or "").split("\n\n") if c.strip()] or [str(note or "").strip()]
        for chunk in chunks:
            summary = _compact_note_text(chunk)
            if not summary:
                continue
            # If the note is a short report ref (like AR-C-123), include origin context
            body = f"{origin}：{summary}" if "报告编号" in str(origin) else summary
            key = (item_lbl, body)
            if key not in grouped:
                grouped[key] = []
                order.append(key)
            if pt_lbl not in grouped[key]:
                grouped[key].append(pt_lbl)
    lines: list[str] = []
    for item_lbl, body in order:
        pts = "/".join(grouped[(item_lbl, body)])
        lines.append(f"[{pts} {item_lbl}] {body}")
    return lines


def _timepoint_header_token(point: dict) -> str:
    label = str(point.get("label") or "").strip()
    unit = str(point.get("unit") or "").upper()
    amount = point.get("amount")
    if unit == "M" and amount is not None:
        return str(amount)
    if label.upper().endswith("M") and label[:-1].isdigit():
        return label[:-1]
    return label


def workbook_rows(
    snapshot,
    *,
    language: str = "bilingual",
    stability_summary: str = "",
    document_version: str = "",
):
    from .display_formatting import bilingual_label, format_numeric_by_criterion, translate_qc_text

    lang = language if language in {"zh", "en", "bilingual"} else "bilingual"
    sheet = snapshot["worksheet"]
    identity = sheet["identity"]
    points = sheet["points"]
    entries = {(cell["row_id"], cell["point_id"]): cell for cell in sheet["cells"]}
    notes = []

    project = sheet["project"]
    product_name = sheet.get("product_name") or snapshot.get("project_name") or project
    summary_no = sheet.get("summary_number") or f"STB(C)-{project}"
    version_no = str(document_version or sheet.get("document_version") or "00")
    spec_text = visible(sheet.get("specification_text") or identity.get("presentation", ""))
    protocol_no = visible(sheet.get("protocol_number") or identity.get("study_id", ""))
    basis_text = sheet.get("basis") or sheet.get("name", "")
    all_day_points = bool(points) and all(str(p.get("unit") or "").upper() == "D" for p in points)
    tp_group_lbl = bilingual_label("考察时间（天）" if all_day_points else "考察时间（月）", lang, sep=" / ")

    # Rows 1-6: Controlled title & bilingual metadata (keeps Row 7-8 as 2-row date-free matrix header, E9 as first data cell)
    yield (f"{project} {bilingual_label('稳定性试验数据确认表', lang, sep=' / ')}",)
    yield (
        bilingual_label("汇总表编号", lang),
        summary_no,
        bilingual_label("版本号", lang),
        version_no,
        "计划版本\nPlan Version" if lang == "bilingual" else ("Plan Version" if lang == "en" else "计划版本"),
        str(sheet["plan_version"]),
        "数据快照\nData Snapshot" if lang == "bilingual" else ("Data Snapshot" if lang == "en" else "数据快照"),
        snapshot["snapshot_id"],
    )
    yield (
        bilingual_label("项目编号", lang),
        project,
        bilingual_label("产品名称", lang),
        product_name,
        bilingual_label("产品批号", lang),
        identity.get("batch", ""),
        bilingual_label("规格", lang),
        spec_text,
    )
    yield (
        bilingual_label("开始日期", lang),
        sheet.get("start_date", ""),
        bilingual_label("稳定性开展地点", lang),
        format_location_checkboxes(sheet.get("location", "")),
        bilingual_label("稳定性试验方案编号", lang),
        protocol_no,
        bilingual_label("稳定性类型", lang),
        format_study_type_checkboxes(identity.get("study", "")),
    )
    yield (
        bilingual_label("考察条件", lang),
        controlled_conditions(identity.get("condition", ""), identity.get("orientation", "")),
    )
    yield (
        "编制依据 / 阶段说明\nBasis / Stage" if lang == "bilingual" else ("Basis / Stage" if lang == "en" else "编制依据 / 阶段说明"),
        basis_text,
        bilingual_label("温控设备编号", lang),
        sheet.get("equipment", ""),
        bilingual_label("存放位置", lang),
        sheet.get("storage_location", ""),
        bilingual_label("类别", lang),
        identity.get("sample_type", ""),
    )

    # Row 7-8: Date-free 2-row matrix header matching SME template (first timepoint col = E, first data row = Row 9 -> E9)
    yield (
        bilingual_label("大类", lang),
        bilingual_label("检验项目（方法）", lang),
        "子检项/单位\nSub-item & Unit" if lang == "bilingual" else ("Sub-item & Unit" if lang == "en" else "子检项/单位"),
        bilingual_label("可接受标准", lang),
        tp_group_lbl,
        *("" for _ in points[1:]),
    )
    yield ("", "", "", "", *(_timepoint_header_token(point) for point in points))

    rows_sorted = (
        sorted(
            sheet["rows"],
            key=lambda r: (r.get("category_order", 99), r.get("display_order", 999)),
        )
        if any(r.get("category_code") or r.get("category_name_zh") for r in sheet["rows"])
        else sheet["rows"]
    )
    default_basis = identity.get("reporting_basis", "")
    for row in rows_sorted:
        cat_col, item_col, sub_unit_col, crit_col = split_row_display(row, default_basis=default_basis)
        values = []
        for point in points:
            cell = entries.get((row["id"], point["id"]))
            if cell and cell.get("adopted"):
                version = cell["adopted"]["result_version_id"]
                result = snapshot["results"][version]["result"]
                raw_val = reported_text(result)
                unit_val = str(result.get("unit") or row.get("unit") or "")
                if result["status"] in {"numeric", "limit"} or unit_val == "%":
                    value = format_numeric_by_criterion(
                        raw_val,
                        crit_col,
                        unit_val,
                        append_percent=(result["status"] == "numeric" and unit_val == "%"),
                    )
                else:
                    value = translate_qc_text(raw_val.strip(), "en") if lang == "en" else raw_val.strip()
                notes.extend(
                    (row["label"], row["method"], point["label"], origin, note)
                    for origin, note in snapshot.get("result_notes", {}).get(version, ())
                )
            elif cell and (reference := cell.get("release_reference")):
                raw_ref = format_numeric_by_criterion(cell["raw"], crit_col, str(row.get("unit") or ""))
                value = raw_ref + "（引用放行）" if reference["current"] else "放行引用待复核"
            elif point["label"] == "0M" and row["id"] in sheet.get("invalidated_release_rows", ()):
                value = "放行结果已作废，待重新关联"
            elif point["label"] == "0M" and row["id"] in sheet.get("pending_release_references", {}):
                value = "方案要求引用放行结果，待关联"
            elif cell:
                value = "待采用"
            elif any(
                change["row_id"] == row["id"] and point["id"] in change["point_ids"]
                for change in sheet.get("stopped_checks", [])
            ):
                value = "已停检"
            elif row["id"] not in point.get("required_row_ids", ()):
                value = "N/A" if lang == "en" else "不要求"
            else:
                value = ""
            values.append(value)
        yield (
            translate_qc_text(cat_col, "en") if lang == "en" else cat_col,
            translate_qc_text(item_col, "en") if lang == "en" else item_col,
            translate_qc_text(sub_unit_col, "en") if lang == "en" else sub_unit_col,
            translate_qc_text(crit_col, "en") if lang == "en" else crit_col,
            *values,
        )

    # Controlled footer: Remark -> Stability Summary -> 3-level Sign-off -> Change History
    remark_lines: list[str] = []
    for entry in sheet.get("events", []):
        scope = " · ".join(filter(None, (entry.get("item_label"), entry.get("point_label")))) or "整表"
        line = " · ".join(filter(None, (f"[{entry.get('category', '事件')}]", scope, entry.get("reference"), entry.get("description"))))
        if line:
            remark_lines.append(line)
    point_labels = {p["id"]: p["label"] for p in points}
    for point_id, src_notes in sheet.get("source_events", {}).items():
        if point_id in point_labels:
            for src_note in src_notes:
                line = f"[{point_labels[point_id]} 来源记录] {src_note}"
                if line not in remark_lines:
                    remark_lines.append(line)
    for line in _dedupe_remark_notes(notes):
        if line not in remark_lines:
            remark_lines.append(line)
    if remark_lines:
        remark_text = "\n".join(remark_lines) + "\n" + _REMARK_PROMPT
    else:
        remark_text = _REMARK_PROMPT

    summary_text = (
        f"{bilingual_label('稳定性总结', lang, sep=' / ')}：\n{stability_summary.strip()}"
        if stability_summary.strip()
        else _SUMMARY_PROMPT
    )
    yield (bilingual_label("备注", lang), remark_text)
    yield (summary_text,)
    yield (bilingual_label("起草人/日期", lang), "", "", "", bilingual_label("QC审核人/日期", lang), "", "", "")
    yield (bilingual_label("QC批准人/日期", lang), "")
    yield (bilingual_label("变更历史", lang, sep=" / "),)
    yield (bilingual_label("版本号", lang), "", bilingual_label("变更内容", lang))
    yield (
        version_no,
        "",
        f"新起草：{product_name} 稳定性试验数据确认表 / New document: {product_name} Stability Study Data Verification Form.",
    )

    # GMP traceability appendix (all 0 formulas, verified by verify_confirmation)
    if notes:
        yield ("结果来源备注", "方法", "时间点", "来源", "原文")
        yield from notes
    if sheet.get("release_references"):
        yield ("0M 放行引用", "放行完成日期", "核对依据", "放行结果版本")
        for row in rows_sorted:
            if reference := sheet["release_references"].get(row["id"]):
                yield (row["label"], reference["release_completed"], reference["basis"], reference["result_version_id"])
    if sheet.get("events"):
        yield ("异常事件明细", "检项／时间点", "事件编号", "说明", "扫描附件 SHA256")
        for entry in sheet["events"]:
            scope = " · ".join(filter(None, (entry["item_label"], entry["point_label"]))) or "整表"
            yield (entry["category"], scope, entry["reference"], entry["description"], entry["scan_id"] or "")
    if any(row.get("standards") for row in sheet["rows"]):
        yield ("质量标准溯源", "方法", "标准原文", "来源")
        for row in rows_sorted:
            for standard in row.get("standards", []):
                location = (
                    f"表 {standard['table']} 行 {standard['row']} 列 {standard['column']}"
                    if standard["table"]
                    else f"人工录入条款 {standard['row']}"
                )
                if standard.get("page"):
                    location = f"PDF 第 {standard['page']} 页 · {location}"
                yield (
                    row["label"],
                    standard["method"],
                    standard["criterion"],
                    f"{standard['filename']} · {location} · {standard['specification_id']}",
                )
    if protocol := snapshot.get("protocol_source"):
        location = f"原方案表 {protocol['table']}" if protocol["table"] else "对照原方案人工编制"
        yield ("方案原件", protocol["filename"], "SHA256", protocol["sha256"], location)
    if attachment := snapshot.get("attachment"):
        yield ("扫描附件", attachment["filename"], "SHA256", attachment["id"])
    yield (
        "填写与溯源说明",
        "空白为尚无采用结果的应检格；本表基于系统冻结快照导出（0公式格），适用标准和专业评价由业务人员核对签批。",
    )


def _estimate_lines(text: str, chars_per_line: int) -> int:
    if not text:
        return 1
    cap = max(8, chars_per_line)
    total = 0
    for line in str(text).split("\n"):
        # Approximate wide CJK chars as 1.7 ASCII width units
        eff_len = sum(1.7 if ord(ch) > 127 else 1.0 for ch in line)
        total += max(1, int((eff_len + cap - 1) // cap))
    return total


def _build_confirmation_workbook(rows) -> Workbook:
    rows = tuple(rows)
    width = max(8, max(len(r) for r in rows))
    book = Workbook()
    sheet = book.active
    sheet.title = "稳定性确认表"

    # Locate the first footer row ("备注" / "Remark") to separate matrix data rows from footer/appendix
    footer_start = next(
        (idx for idx, r in enumerate(rows, 1) if r and (r[0].startswith("备注") or r[0] == "Remark")),
        len(rows) + 1,
    )

    # Set column widths first so row height estimates can use actual widths
    col_widths: dict[int, int] = {1: 16, 2: 28, 3: 20, 4: 30}
    for col in range(5, width + 1):
        col_widths[col] = 15 if width <= 10 else 13
    for col, w in col_widths.items():
        sheet.column_dimensions[get_column_letter(col)].width = w

    def _span_width(c1: int, c2: int) -> int:
        return sum(col_widths.get(c, 14) for c in range(c1, c2 + 1))

    prev_cat = None
    in_change_history_entry = False

    for index, values in enumerate(rows, 1):
        padded = values + ("",) * (width - len(values))
        first_cell = padded[0]

        # Determine merges for this row (only non-empty top-left cell gets text; siblings stay None)
        merges: list[tuple[int, int]] = []
        if index == 1:
            merges = [(1, width)]
        elif index in {2, 3, 4, 6}:
            if width > 8:
                merges = [(8, width)]
        elif index == 5:
            merges = [(2, width)]
        elif index == 7:
            if width > 5:
                merges = [(5, width)]
        elif index == 8:
            merges = [(1, 4)]
        elif index >= footer_start:
            if first_cell.startswith("备注") or first_cell in {"Remark", "填写与溯源说明"}:
                merges = [(2, width)]
            elif first_cell.startswith(("稳定性总结", "Stability Summary", "变更历史", "Change History")):
                merges = [(1, width)]
            elif first_cell.startswith(("起草人/日期", "Author / Date")):
                merges = [(1, 2), (3, 4), (5, 6), (7, width)]
            elif first_cell.startswith(("QC批准人/日期", "QC Approver / Date")):
                merges = [(1, 2), (3, width)]
            elif first_cell.startswith(("版本号", "Version")):
                merges = [(1, 2), (3, width)]
                in_change_history_entry = True
            elif in_change_history_entry:
                merges = [(1, 2), (3, width)]
                in_change_history_entry = False

        skip_write: set[int] = set()
        for c1, c2 in merges:
            for c in range(c1 + 1, c2 + 1):
                skip_write.add(c)

        is_data_row = 9 <= index < footer_start
        cat_changed = False
        if is_data_row:
            cat_val = first_cell
            cat_changed = bool(cat_val) and prev_cat is not None and cat_val != prev_cat
            is_first_of_cat = bool(cat_val) and cat_val != prev_cat
            prev_cat = cat_val
        else:
            is_first_of_cat = False

        for col in range(1, width + 1):
            cell = sheet.cell(index, col)
            if col not in skip_write and padded[col - 1] != "":
                _put_text(cell, padded[col - 1])
            cell.border = _CAT_TOP_BORDER if cat_changed else _GRID_BORDER
            cell.alignment = Alignment(vertical="center", horizontal="left", wrap_text=True)

            if index == 1:
                cell.fill = _NAVY_FILL
                cell.font = _TITLE_FONT
                cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            elif index in {2, 3, 4, 6}:
                is_label = col in {1, 3, 5, 7}
                cell.fill = _META_LABEL_FILL if is_label else PatternFill(fill_type=None)
                cell.font = _META_LABEL_FONT if is_label else _META_VAL_FONT
                if is_label:
                    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            elif index == 5:
                is_label = col == 1
                cell.fill = _META_LABEL_FILL if is_label else PatternFill(fill_type=None)
                cell.font = _META_LABEL_FONT if is_label else _META_VAL_FONT
                if is_label:
                    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            elif index == 7:
                cell.fill = _NAVY_FILL
                cell.font = _HEADER_FONT
                cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            elif index == 8:
                cell.fill = _SUBHEADER_FILL
                cell.font = _SUBHEADER_FONT
                cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
            elif is_data_row:
                if col == 1:
                    cell.fill = _CAT_FILL
                    cell.font = _CAT_FIRST_FONT if is_first_of_cat else _CAT_REPEAT_FONT
                    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
                elif col >= 5:
                    cell.font = _BODY_FONT
                    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
                else:
                    cell.font = _BODY_FONT
            else:
                # Footer & traceability appendix styling
                if first_cell == "变更历史 / Change History":
                    cell.fill = _SECTION_FILL
                    cell.font = _SECTION_FONT
                    cell.alignment = Alignment(vertical="center", horizontal="left", wrap_text=True)
                elif first_cell in _APPENDIX_HEADERS:
                    cell.fill = _APPENDIX_FILL
                    cell.font = _META_LABEL_FONT
                    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
                elif first_cell == "版本号\nVersion":
                    cell.fill = _META_LABEL_FILL
                    cell.font = _META_LABEL_FONT
                    cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
                elif first_cell in {
                    "备注\nRemark",
                    "起草人/日期\nAuthor/Date",
                    "QC批准人/日期\nQC Approver/Date",
                    "填写与溯源说明",
                    "方案原件",
                    "扫描附件",
                }:
                    is_lbl = (
                        col == 1
                        or (first_cell == "起草人/日期\nAuthor/Date" and col in {1, 2, 5, 6})
                        or (first_cell == "QC批准人/日期\nQC Approver/Date" and col in {1, 2})
                        or (first_cell in {"方案原件", "扫描附件"} and col in {1, 3})
                    )
                    cell.fill = _META_LABEL_FILL if is_lbl else PatternFill(fill_type=None)
                    cell.font = _META_LABEL_FONT if is_lbl else (_HINT_FONT if first_cell == "填写与溯源说明" else _BODY_FONT)
                    if is_lbl:
                        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)
                elif first_cell.startswith("稳定性总结"):
                    cell.font = _BODY_FONT
                    cell.alignment = Alignment(vertical="top", horizontal="left", wrap_text=True)
                else:
                    cell.font = _BODY_FONT
                    if col == 1 and index == footer_start + 6:
                        cell.alignment = Alignment(vertical="center", horizontal="center", wrap_text=True)

        for c1, c2 in merges:
            if c2 > c1:
                sheet.merge_cells(start_row=index, start_column=c1, end_row=index, end_column=c2)

        # Compute clean row height accounting for merged spans
        if index == 1:
            height = 30
        elif index == 5:
            lines = _estimate_lines(padded[1], _span_width(2, width) - 4)
            height = min(140, max(60, lines * 18))
        elif index == 7:
            height = 30
        elif index == 8:
            height = 22
        elif first_cell.startswith("稳定性总结"):
            height = 58
        elif first_cell in {"起草人/日期\nAuthor/Date", "QC批准人/日期\nQC Approver/Date"}:
            height = 32
        elif first_cell == "变更历史 / Change History":
            height = 24
        else:
            merge_map = {c1: c2 for c1, c2 in merges}
            max_lines = 1
            for col in range(1, width + 1):
                if col in skip_write or not padded[col - 1]:
                    continue
                span_w = _span_width(col, merge_map.get(col, col)) - 2
                max_lines = max(max_lines, _estimate_lines(padded[col - 1], span_w))
            min_h = 26 if index in {2, 3, 4, 6} else 22
            height = min(180, max(min_h, max_lines * 16 + 4))
        sheet.row_dimensions[index].height = height

    sheet.freeze_panes = "E9"
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.print_title_rows = "7:8"
    sheet.print_options.horizontalCentered = True
    return book


def write_confirmation(path, rows):
    book = _build_confirmation_workbook(rows)
    try:
        book.save(path)
    finally:
        book.close()


def render_confirmation_bytes(snapshot) -> bytes:
    """Render a confirmation snapshot to xlsx bytes and run independent verification."""
    rows = tuple(workbook_rows(snapshot))
    buf = BytesIO()
    book = _build_confirmation_workbook(rows)
    try:
        book.save(buf)
    finally:
        book.close()
    raw = buf.getvalue()
    verify_confirmation(BytesIO(raw), rows)
    return raw


def verify_confirmation(path, rows):
    book = load_workbook(path, data_only=False, read_only=True)
    try:
        actual = list(book["稳定性确认表"].iter_rows())
        width = max(8, max(map(len, rows)))
        if len(actual) != len(rows):
            raise WorkflowError("worksheet_export_verification", "确认表行数反读不一致。", 409)
        for cells, expected in zip(actual, rows, strict=True):
            values = tuple(cell.value if cell.value is not None else "" for cell in cells)
            if values != expected + ("",) * (width - len(expected)) or any(cell.data_type == "f" for cell in cells):
                raise WorkflowError("worksheet_export_verification", "确认表内容反读不一致。", 409)
    finally:
        book.close()


def _set_docx_cell_shading(cell, fill_hex: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    tc_pr = cell._tc.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill_hex)
    tc_pr.append(shd)


def _add_page_number_fields(paragraph) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    def _field(instr: str):
        r = paragraph.add_run()
        fc1 = OxmlElement("w:fldChar")
        fc1.set(qn("w:fldCharType"), "begin")
        it = OxmlElement("w:instrText")
        it.set(qn("xml:space"), "preserve")
        it.text = instr
        fc2 = OxmlElement("w:fldChar")
        fc2.set(qn("w:fldCharType"), "separate")
        fc3 = OxmlElement("w:fldChar")
        fc3.set(qn("w:fldCharType"), "end")
        r._r.extend([fc1, it, fc2, fc3])

    _field(" PAGE ")
    paragraph.add_run(" / ")
    _field(" NUMPAGES ")


def render_confirmation_docx(
    snapshot: dict,
    *,
    language: str = "bilingual",
    stability_summary: str = "",
    document_version: str = "",
) -> bytes:
    """Render controlled Word (.docx) Stability Study Data Verification Form matching SME template."""
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Inches, Pt, RGBColor
    from .display_formatting import bilingual_label, format_numeric_by_criterion, translate_qc_text

    lang = language if language in {"zh", "en", "bilingual"} else "bilingual"
    sheet = snapshot["worksheet"]
    identity = sheet["identity"]
    points = sheet["points"]
    entries = {(cell["row_id"], cell["point_id"]): cell for cell in sheet["cells"]}

    project = sheet["project"]
    product_name = sheet.get("product_name") or snapshot.get("project_name") or project
    summary_no = sheet.get("summary_number") or f"STB(C)-{project}"
    version_no = str(document_version or sheet.get("document_version") or "00")
    spec_text = visible(sheet.get("specification_text") or identity.get("presentation", ""))
    protocol_no = visible(sheet.get("protocol_number") or identity.get("study_id", ""))
    all_day = bool(points) and all(str(p.get("unit") or "").upper() == "D" for p in points)
    tp_group_lbl = bilingual_label("考察时间（天）" if all_day else "考察时间（月）", lang, sep=" / ")

    from .controlled_docx import (
        HEADER_FILL_HEX,
        apply_controlled_header_footer,
        configure_document_styles,
        configure_section_geometry,
        set_table_borders,
    )

    doc = Document()
    configure_document_styles(doc)
    sec = doc.sections[0]
    is_land = len(points) >= 5
    configure_section_geometry(sec, landscape=is_land)
    doc_title = (
        f"{product_name} {bilingual_label('稳定性试验数据确认表', lang, sep=' / ')}"
        if lang != "bilingual"
        else f"{product_name} 稳定性试验数据确认表\n{product_name} Stability Study Data Verification Form"
    )
    apply_controlled_header_footer(
        sec,
        title=doc_title,
        doc_type="R",
        doc_number=summary_no,
        version=version_no,
        language=lang,
    )

    def _style_cell(cell, text: str, *, bold=False, center=False, fill: str | None = None, size: float = 8.0, color=(0x11, 0x18, 0x27)):
        cell.text = ""
        p = cell.paragraphs[0]
        p.paragraph_format.space_before = Pt(2)
        p.paragraph_format.space_after = Pt(2)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER if center else WD_ALIGN_PARAGRAPH.LEFT
        run = p.add_run(str(text))
        run.bold = bold
        run.font.size = Pt(size)
        run.font.name = "Arial"
        run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
        run.font.color.rgb = RGBColor(*color)
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        if fill:
            _set_docx_cell_shading(cell, fill)

    # Table 1: Metadata (Rows 0-2) + 2-Row Date-Free Header (Rows 3-4) + Data Rows + Footer
    n_tp = max(1, len(points))
    total_cols = 2 + n_tp  # Col 0: Test Item (Method), Col 1: Acceptance Criteria, Col 2..: Timepoints
    # Use a unified grid of max(8, total_cols) columns so metadata has 4 label/value pairs cleanly
    grid_cols = max(8, total_cols)
    tbl = doc.add_table(rows=0, cols=grid_cols)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(tbl)

    def _add_meta_pair_row(pairs: list[tuple[str, str]]):
        row = tbl.add_row()
        # Distribute 4 pairs across grid_cols
        span_each = grid_cols // 4
        rem = grid_cols - span_each * 4
        c = 0
        for idx, (lbl, val) in enumerate(pairs):
            w = span_each + (1 if idx == 3 else 0) * rem
            lbl_w = max(1, w // 2)
            val_w = max(1, w - lbl_w)
            lc = row.cells[c].merge(row.cells[c + lbl_w - 1])
            vc = row.cells[c + lbl_w].merge(row.cells[c + lbl_w + val_w - 1])
            _style_cell(lc, lbl, bold=True, center=True, fill="F3F4F6", size=8)
            _style_cell(vc, val, size=8)
            c += lbl_w + val_w

    _add_meta_pair_row([
        (bilingual_label("项目编号", lang), project),
        (bilingual_label("产品名称", lang), product_name),
        (bilingual_label("产品批号", lang), identity.get("batch", "")),
        (bilingual_label("规格", lang), spec_text),
    ])
    _add_meta_pair_row([
        (bilingual_label("开始日期", lang), sheet.get("start_date", "")),
        (bilingual_label("稳定性开展地点", lang), format_location_checkboxes(sheet.get("location", ""))),
        (bilingual_label("稳定性试验方案编号", lang), protocol_no),
        (bilingual_label("稳定性类型", lang), format_study_type_checkboxes(identity.get("study", ""))),
    ])
    cond_row = tbl.add_row()
    _style_cell(cond_row.cells[0], bilingual_label("考察条件", lang), bold=True, center=True, fill="F3F4F6", size=8)
    _style_cell(
        cond_row.cells[1].merge(cond_row.cells[grid_cols - 1]),
        controlled_conditions(identity.get("condition", ""), identity.get("orientation", "")),
        size=8,
    )

    # Calculate column spans for matrix section: Item (2 cols), Criteria (2 cols if room else 1), Timepoints (remaining)
    item_span = 2 if grid_cols >= 2 + 2 + n_tp else 1
    crit_span = 2 if grid_cols >= item_span + 2 + n_tp else 1
    tp_start = item_span + crit_span
    tp_avail = grid_cols - tp_start
    # Distribute tp_avail across n_tp timepoint columns
    tp_spans: list[tuple[int, int]] = []
    base_sp = max(1, tp_avail // n_tp)
    extra = tp_avail - base_sp * n_tp
    cur = tp_start
    for i in range(n_tp):
        sp = base_sp + (1 if i < extra else 0)
        end_c = min(grid_cols - 1, cur + sp - 1)
        tp_spans.append((cur, end_c))
        cur = end_c + 1

    # Rows 3-4: 2-row repeating header (NO planned dates!) styled in corporate Intellective BIO gray #D9D9D9
    hdr_r1 = tbl.add_row()
    hdr_r2 = tbl.add_row()
    for tr_obj in (hdr_r1._tr, hdr_r2._tr):
        tr_obj.get_or_add_trPr().append(OxmlElement("w:tblHeader"))

    item_hdr = hdr_r1.cells[0].merge(hdr_r2.cells[item_span - 1])
    crit_hdr = hdr_r1.cells[item_span].merge(hdr_r2.cells[item_span + crit_span - 1])
    tp_top = hdr_r1.cells[tp_start].merge(hdr_r1.cells[grid_cols - 1])
    _style_cell(item_hdr, bilingual_label("检验项目（方法）", lang), bold=True, center=True, fill=HEADER_FILL_HEX, size=8.5)
    _style_cell(crit_hdr, bilingual_label("可接受标准", lang), bold=True, center=True, fill=HEADER_FILL_HEX, size=8.5)
    _style_cell(tp_top, tp_group_lbl, bold=True, center=True, fill=HEADER_FILL_HEX, size=8.5)

    for idx, pt in enumerate(points):
        c1, c2 = tp_spans[idx]
        tc = hdr_r2.cells[c1].merge(hdr_r2.cells[c2])
        _style_cell(tc, _timepoint_header_token(pt), bold=True, center=True, fill=HEADER_FILL_HEX, size=8.5)

    rows_sorted = (
        sorted(sheet["rows"], key=lambda r: (r.get("category_order", 99), r.get("display_order", 999)))
        if any(r.get("category_code") or r.get("category_name_zh") for r in sheet["rows"])
        else sheet["rows"]
    )
    default_basis = identity.get("reporting_basis", "")
    notes: list[tuple[str, str, str, str, str]] = []
    prev_item_key = None
    prev_item_cell = None

    for r_data in rows_sorted:
        _, item_col, sub_unit_col, crit_col = split_row_display(r_data, default_basis=default_basis)
        item_display = translate_qc_text(item_col, lang)
        crit_display = translate_qc_text(
            f"{sub_unit_col}：{crit_col}" if (sub_unit_col and sub_unit_col not in crit_col and not sub_unit_col.startswith("%")) else crit_col,
            lang,
        )
        d_row = tbl.add_row()
        d_row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))

        ic = d_row.cells[0].merge(d_row.cells[item_span - 1])
        if prev_item_key == item_display and prev_item_cell is not None:
            prev_item_cell = prev_item_cell.merge(ic)
        else:
            _style_cell(ic, item_display, bold=True, center=True, size=8)
            prev_item_key = item_display
            prev_item_cell = ic

        cc = d_row.cells[item_span].merge(d_row.cells[item_span + crit_span - 1])
        _style_cell(cc, crit_display, size=8)

        for idx, pt in enumerate(points):
            cell = entries.get((r_data["id"], pt["id"]))
            if cell and cell.get("adopted"):
                version = cell["adopted"]["result_version_id"]
                result = snapshot["results"][version]["result"]
                raw_val = reported_text(result)
                unit_val = str(result.get("unit") or r_data.get("unit") or "")
                if result["status"] in {"numeric", "limit"} or unit_val == "%":
                    val_txt = format_numeric_by_criterion(
                        raw_val,
                        crit_col,
                        unit_val,
                        append_percent=(result["status"] == "numeric" and unit_val == "%"),
                    )
                else:
                    val_txt = translate_qc_text(raw_val.strip(), lang)
                notes.extend(
                    (r_data["label"], r_data["method"], pt["label"], origin, note)
                    for origin, note in snapshot.get("result_notes", {}).get(version, ())
                )
            elif cell and (ref := cell.get("release_reference")):
                val_txt = format_numeric_by_criterion(cell["raw"], crit_col, str(r_data.get("unit") or ""))
            elif r_data["id"] not in pt.get("required_row_ids", ()):
                val_txt = "N/A"
            else:
                val_txt = ""
            c1, c2 = tp_spans[idx]
            vc = d_row.cells[c1].merge(d_row.cells[c2])
            _style_cell(vc, val_txt, center=True, size=8)

    # Footer rows inside Table 1 (Remark, Stability Summary, Signatures)
    remark_lines = _dedupe_remark_notes(notes)
    remark_body = ("\n".join(remark_lines) + "\n" if remark_lines else "") + (
        "“N/A”表示在该时间点不需要做相应方法的检测。\n“N/A” indicates that testing is not required at this timepoint."
        if lang == "bilingual"
        else ("“N/A” indicates that testing is not required at this timepoint." if lang == "en" else "“N/A”表示在该时间点不需要做相应方法的检测。")
    )
    rem_row = tbl.add_row()
    _style_cell(rem_row.cells[0], bilingual_label("备注", lang), bold=True, center=True, fill="EEF3F8", size=8)
    _style_cell(rem_row.cells[1].merge(rem_row.cells[grid_cols - 1]), remark_body, size=8)

    sum_row = tbl.add_row()
    sum_text = stability_summary.strip() or (
        f"已完成 {identity.get('batch', '')} 截至 {points[-1]['label'] if points else '当前'} 的稳定性检测，详见上述各检项结果（请结合质量标准与方案审核补充结论）。"
    )
    _style_cell(
        sum_row.cells[0].merge(sum_row.cells[grid_cols - 1]),
        f"{bilingual_label('稳定性总结', lang, sep=' / ')}：\n{sum_text}",
        size=8,
    )

    sig1 = tbl.add_row()
    half = grid_cols // 2
    _style_cell(sig1.cells[0].merge(sig1.cells[1]), bilingual_label("起草人/日期", lang), bold=True, center=True, fill="EEF3F8", size=8)
    _style_cell(sig1.cells[2].merge(sig1.cells[half - 1]), "", size=8)
    _style_cell(sig1.cells[half].merge(sig1.cells[half + 1]), bilingual_label("QC审核人/日期", lang), bold=True, center=True, fill="EEF3F8", size=8)
    _style_cell(sig1.cells[half + 2].merge(sig1.cells[grid_cols - 1]), "", size=8)

    sig2 = tbl.add_row()
    _style_cell(sig2.cells[0].merge(sig2.cells[1]), bilingual_label("QC批准人/日期", lang), bold=True, center=True, fill="EEF3F8", size=8)
    _style_cell(sig2.cells[2].merge(sig2.cells[grid_cols - 1]), "", size=8)

    # Table 2: Change History
    ch_p = doc.add_paragraph()
    ch_p.paragraph_format.space_before = Pt(10)
    ch_p.paragraph_format.space_after = Pt(4)
    ch_run = ch_p.add_run(bilingual_label("变更历史", lang, sep="\n"))
    ch_run.bold = True
    ch_run.font.size = Pt(9.5)

    ch_tbl = doc.add_table(rows=2, cols=2)
    ch_tbl.style = "Table Grid"
    _style_cell(ch_tbl.cell(0, 0), bilingual_label("版本号", lang, sep=" "), bold=True, center=True, fill="EEF3F8", size=8.5)
    _style_cell(ch_tbl.cell(0, 1), bilingual_label("变更内容", lang, sep=" "), bold=True, center=True, fill="EEF3F8", size=8.5)
    _style_cell(ch_tbl.cell(1, 0), version_no, center=True, size=8.5)
    _style_cell(
        ch_tbl.cell(1, 1),
        f"新起草：{product_name} 稳定性试验数据确认表。\nNew document: {product_name} Stability Study Data Verification Form."
        if lang == "bilingual"
        else (f"New document: {product_name} Stability Study Data Verification Form." if lang == "en" else f"新起草：{product_name} 稳定性试验数据确认表。"),
        size=8.5,
    )

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def create_confirmation(
    worksheets,
    sheet_id,
    revision,
    selection_id,
    actor,
    *,
    point_ids=None,
    attachment=None,
    file_format: str = "xlsx",
    language: str = "bilingual",
    stability_summary: str = "",
    document_version: str = "",
):
    require(actor, Capability.EXPORT)
    fmt = "docx" if str(file_format or "").lower() == "docx" else "xlsx"
    lang = language if language in {"zh", "en", "bilingual"} else "bilingual"
    store = worksheets.store
    with store.read() as conn:
        view = worksheets.get(sheet_id, actor, _conn=conn)
        if view["revision"] != revision or view["selection_id"] != selection_id:
            raise WorkflowError("worksheet_revision_changed", "工作表或采用结果已更新，请重新打开后导出。", 409)
        if point_ids is not None:
            requested = set(point_ids)
            points = [point for point in view["points"] if point["id"] in requested]
            if not points or len(points) != len(requested):
                raise WorkflowError("worksheet_export_scope", "请选择当前研究表中的计划时间点。")
            view["points"] = points
            view["cells"] = [cell for cell in view["cells"] if cell["point_id"] in requested]
            view["events"] = [
                event
                for event in view.get("events", [])
                if not event.get("point_id") or event["point_id"] in requested
            ]
            if not any(point["unit"] == "M" and point["amount"] == 0 for point in points):
                view["release_references"] = {}
        project = view["project"]
        proj = project_row(conn, project)
        project_revision = proj["revision"]
        project_name = json.loads(proj["config_json"]).get("name", "")
        selected = {cell["adopted"]["result_version_id"] for cell in view["cells"] if cell["adopted"]}
        selected.update(
            reference["result_version_id"]
            for row_id, reference in view.get("release_references", {}).items()
            if not reference.get("coa") and row_id not in view.get("invalidated_release_rows", ())
        )
        results = {}
        notes = {}
        for version_id in sorted(selected):
            row = worksheets.result_versions._version(conn, version_id)
            record = StabilityRecord.model_validate_json(row["record_json"])
            results[version_id] = record.model_dump(mode="json")
            if source_notes := source_result_notes(row, record):
                notes[version_id] = source_notes
        sheet = {key: value for key, value in view.items() if key not in {"occupied_by", "editable"}}
        snapshot = {
            "worksheet": sheet,
            "project_name": project_name,
            "results": results,
            "project_revision": project_revision,
            "template_version": TEMPLATE_VERSION,
            "language": lang,
            "file_format": fmt,
        }
        if stability_summary.strip():
            snapshot["stability_summary"] = stability_summary.strip()
        if document_version.strip():
            snapshot["document_version"] = document_version.strip()
        if notes:
            snapshot["result_notes"] = notes
        if draft_id := sheet.get("protocol_draft_id"):
            protocol = conn.execute("SELECT filename, source FROM protocol_drafts WHERE id=?", (draft_id,)).fetchone()
            if protocol is None or hashlib.sha256(protocol["source"]).hexdigest() != draft_id:
                raise WorkflowError("source_integrity", "方案原件校验失败。", 409)
            snapshot["protocol_source"] = {
                "filename": protocol["filename"],
                "sha256": draft_id,
                "table": sheet.get("protocol_table"),
            }
        if attachment:
            snapshot["attachment"] = attachment
        from .delivery_center import build_download_filename
        ident = sheet.get("identity") or {}
        batch_no = ident.get("batch", "")
        pt_labels = [pt.get("label", "") for pt in (sheet.get("points") or []) if pt.get("label")]
        pt_tag = f"{pt_labels[0]}-{pt_labels[-1]}" if len(pt_labels) > 1 else (pt_labels[0] if pt_labels else "")
        snapshot["delivery_kind"] = "confirmation"
        snapshot["batches"] = [batch_no] if batch_no else []
        snapshot["download_filename"] = build_download_filename(
            project, "confirmation", batches=snapshot["batches"], scope_tag=pt_tag, ext=fmt
        )
        snapshot["reuse_params"] = {
            "kind": "confirmation",
            "project": project,
            "batch": batch_no,
            "sheet_id": sheet.get("id"),
            "format": fmt,
            "language": lang,
        }
        snapshot["snapshot_id"] = digest(snapshot)

    export_id = uid("confirmation")
    target = store.home / "workflow-exports" / export_id
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        draft = Path(temp) / f"confirmation.{fmt}"
        if fmt == "docx":
            raw_docx = render_confirmation_docx(
                snapshot,
                language=lang,
                stability_summary=stability_summary,
                document_version=document_version,
            )
            draft.write_bytes(raw_docx)
            sha = hashlib.sha256(raw_docx).hexdigest()
        else:
            rows = tuple(
                workbook_rows(
                    snapshot,
                    language=lang,
                    stability_summary=stability_summary,
                    document_version=document_version,
                )
            )
            write_confirmation(draft, rows)
            verify_confirmation(draft, rows)
            sha = hashlib.sha256(draft.read_bytes()).hexdigest()
        path = target / draft.name
        target.mkdir()
        try:
            draft.replace(path)
            with store.connect() as conn:
                conn.execute(
                    """INSERT INTO workflow_exports(id,project,revision,path,sha256,snapshot_json,created_by)
                       VALUES (?,?,?,?,?,?,?)""",
                    (export_id, project, project_revision, str(path), sha, encoded(snapshot), actor.id),
                )
        except BaseException:
            path.unlink(missing_ok=True)
            target.rmdir()
            raise
    return {
        "export_id": export_id,
        "snapshot_id": snapshot["snapshot_id"],
        "download_url": f"/api/v1/exports/{export_id}/file",
        "download_filename": snapshot["download_filename"],
        "format": fmt,
        "language": lang,
    }

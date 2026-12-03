"""Versioned sample release values keyed to the archived specification rows."""

import hashlib
import json
from io import BytesIO
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from zipfile import BadZipFile

from docx import Document
from docx.shared import Inches
from fastapi import APIRouter, File, Query, UploadFile
from fastapi.responses import Response
from lxml.etree import XMLSyntaxError
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from pydantic import BaseModel, Field, StringConstraints

from .permissions import Capability, require
from .protocol_preview import _cell_text
from .workflow_common import WorkflowError, bump, check_revision, encoded, event, project_row, remember, replay, uid

Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=250)]
Result = Annotated[str, StringConstraints(max_length=4000)]
DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class SampleInput(BaseModel):
    batch: Annotated[Label, Field(min_length=1)]
    material_stage: Annotated[Label, Field(min_length=1)]
    sample_type: Literal['DS', 'DP', 'placebo']
    presentation: Label = ''
    packaging: Label = ''
    purpose: Annotated[Label, Field(min_length=1)]
    process_scale: Label = ''
    batch_phase: Label = ''
    product_name: Label = ''
    manufacture_date: Label = ''
    expiry_date: Label = ''
    storage_condition: Label = ''


class SampleEntry(BaseModel):
    id: str
    project: str
    batch: str
    material_stage: str
    sample_type: str
    presentation: str
    packaging: str
    purpose: str
    process_scale: str = ''
    batch_phase: str = ''
    product_name: str = ''
    manufacture_date: str = ''
    expiry_date: str = ''
    storage_condition: str = ''
    source: str
    created_at: str
    deleted_at: str | None


class CoaSave(BaseModel):
    revision: int = Field(ge=0)
    version: int = Field(ge=0)
    idempotency_key: Annotated[Label, Field(min_length=1)]
    values: dict[str, Result] = Field(max_length=500)
    upload_id: Label = ''
    docx_source_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


def ensure_sample(conn, project, command, actor):
    core_fields = (
        command.batch,
        command.material_stage,
        command.sample_type,
        command.presentation,
        command.packaging,
        command.purpose,
    )
    matches = conn.execute("""SELECT * FROM sample_entities WHERE project=? AND batch=? AND material_stage=?
                              AND sample_type=? AND presentation=? AND packaging=? AND purpose=? AND deleted_at IS NULL""",
                           (project, *core_fields)).fetchall()
    if len(matches) > 1:
        raise WorkflowError('sample_ambiguous', '存在多个相同属性的样品，请选择已有样品。', 409)
    if matches:
        existing = dict(matches[0])
        updates = {}
        for col in ('process_scale', 'batch_phase', 'product_name', 'manufacture_date', 'expiry_date', 'storage_condition'):
            val = getattr(command, col, '')
            if val and not (existing.get(col) or '').strip():
                updates[col] = val
        if updates:
            sets = ', '.join(f'{k}=?' for k in updates)
            conn.execute(f'UPDATE sample_entities SET {sets} WHERE id=?', (*updates.values(), existing['id']))
            bump(conn, project)
            event(conn, project, existing['id'], 'sample_metadata_update', actor, '补全样品规模、阶段与放行元数据', updates)
            existing.update(updates)
        return existing
    sample_id = uid('sample')
    conn.execute(
        """INSERT INTO sample_entities(id,project,batch,material_stage,sample_type,presentation,packaging,purpose,
           process_scale,batch_phase,product_name,manufacture_date,expiry_date,storage_condition,source)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'manual')""",
        (
            sample_id, project, *core_fields,
            command.process_scale, command.batch_phase,
            command.product_name, command.manufacture_date,
            command.expiry_date, command.storage_condition,
        ),
    )
    bump(conn, project)
    event(conn, project, sample_id, 'sample_create', actor, '登记样品', command.model_dump())
    return dict(conn.execute('SELECT * FROM sample_entities WHERE id=?', (sample_id,)).fetchone())


def batch_profile_memory(conn, project: str) -> dict[str, dict[str, str]]:
    """Remember latest non-empty material_stage, process_scale, and batch_phase per batch in a project."""
    rows = conn.execute(
        """SELECT batch, material_stage, process_scale, batch_phase
           FROM sample_entities
           WHERE project=? AND deleted_at IS NULL
           ORDER BY created_at DESC, rowid DESC""",
        (project,),
    ).fetchall()
    memory: dict[str, dict[str, str]] = {}
    for row in rows:
        b = (row['batch'] or '').strip()
        if not b:
            continue
        entry = memory.setdefault(b, {'material_stage': '', 'process_scale': '', 'batch_phase': ''})
        for col in ('material_stage', 'process_scale', 'batch_phase'):
            val = (row[col] or '').strip() if col in row.keys() else ''
            if val and not entry[col]:
                entry[col] = val
    return memory


def update_sample_metadata(
    conn,
    project: str,
    sample_id: str,
    actor,
    *,
    material_stage: str | None = None,
    process_scale: str | None = None,
    batch_phase: str | None = None,
    product_name: str | None = None,
    manufacture_date: str | None = None,
    expiry_date: str | None = None,
    storage_condition: str | None = None,
    presentation: str | None = None,
    packaging: str | None = None,
    reason: str = '补全样品规模、阶段与放行元数据',
) -> dict:
    row = conn.execute(
        'SELECT * FROM sample_entities WHERE project=? AND id=? AND deleted_at IS NULL',
        (project, sample_id),
    ).fetchone()
    if row is None:
        raise WorkflowError('sample_missing', '找不到对应样品记录。', 404)
    before = dict(row)
    updates = {}
    for key, val in (
        ('material_stage', material_stage),
        ('process_scale', process_scale),
        ('batch_phase', batch_phase),
        ('product_name', product_name),
        ('manufacture_date', manufacture_date),
        ('expiry_date', expiry_date),
        ('storage_condition', storage_condition),
        ('presentation', presentation),
        ('packaging', packaging),
    ):
        if val is not None:
            cleaned = val.strip()
            if key == 'material_stage' and not cleaned:
                continue
            if cleaned != (before.get(key) or ''):
                updates[key] = cleaned
    if updates:
        sets = ', '.join(f'{k}=?' for k in updates)
        conn.execute(f'UPDATE sample_entities SET {sets} WHERE id=?', (*updates.values(), sample_id))
        bump(conn, project)
        event(
            conn,
            project,
            sample_id,
            'sample_metadata_update',
            actor,
            reason,
            {'before': {k: before.get(k, '') for k in updates}, 'after': updates},
        )
        before.update(updates)
    return before


def _key(row):
    return f"{row['table']}:{row['row']}"


def _document(data):
    try:
        return Document(BytesIO(data))
    except (BadZipFile, KeyError, ValueError, XMLSyntaxError) as exc:
        raise WorkflowError('coa_document', '无法读取 COA Word 文件。') from exc


def _standard(conn, specification_id, sample):
    spec = conn.execute('SELECT * FROM specifications WHERE id=?', (specification_id,)).fetchone()
    if spec is None:
        raise WorkflowError('not_found', '质量标准不存在。', 404)
    preview = json.loads(spec['preview_json'])
    scope = preview.get('material_scope')
    if (scope in {'DS', 'DP', 'placebo'} and scope != sample['sample_type']
            or scope == 'reference' and sample['material_stage'] != '参考品'):
        raise WorkflowError('coa_scope', '质量标准的适用对象与所选样品不一致。')
    if preview.get('project') and preview['project'] != sample['project']:
        raise WorkflowError('coa_scope', '质量标准与所选样品的项目不一致。')
    return spec, preview


def _tables(spec, preview):
    if preview.get('scan_id'):
        raise WorkflowError('coa_layout', '此标准来自扫描件，COA 原版式往返需要 Word 标准。')
    if hashlib.sha256(spec['source']).hexdigest() != spec['id']:
        raise WorkflowError('source_integrity', '质量标准原件校验失败。', 409)
    doc = _document(spec['source'])
    indices = sorted({row['table'] for row in preview['rows']})
    return doc, [doc.tables[index - 1] for index in indices], indices


COA_EXCEL_HEADER_ROW = 6
COA_EXCEL_DATA_START_ROW = 7
COA_EXCEL_RESULT_COL = 7
COA_EXCEL_COLS = 9


def _row_get(row, key: str, default: str = "") -> str:
    if isinstance(row, dict):
        val = row.get(key, default)
    else:
        val = row[key] if key in row.keys() else default
    return "" if val is None else str(val)


def render_coa(spec, preview, sample, version, values):
    doc, tables, indices = _tables(spec, preview)
    doc.core_properties.identifier = f"stability-coa:{sample['id']}:{spec['id']}:{version}"
    retained = {table._tbl for table in tables}
    for element in list(doc.element.body):
        if element not in retained and element.tag != doc.element.body.sectPr.tag:
            doc.element.body.remove(element)
    for index, table in zip(indices, tables, strict=True):
        allowed_rows = {row['row'] for row in preview['rows'] if row['table'] == index}
        table.add_column(Inches(1.2))
        for number, row in enumerate(table.rows, 1):
            if number == 1:
                row.cells[-1].text = sample['batch']
            elif number in allowed_rows:
                row.cells[-1].text = values.get(f'{index}:{number}', '')

    # Insert controlled CoA title & bilingual metadata paragraphs before tables[0] (preserves table count for round-trip read_coa)
    if tables:
        first_tbl = tables[0]._tbl
        proj = _row_get(sample, 'project')
        title_p = doc.add_paragraph(f"{proj} 放行检验报告 / Certificate of Analysis (CoA)".strip())
        if title_p.runs:
            title_p.runs[0].bold = True
        meta_p = doc.add_paragraph(
            f"批号 / Batch No.：{sample['batch']}    类别 / Category：{_row_get(sample, 'sample_type')}    "
            f"规格 / Strength：{_row_get(sample, 'presentation')}    材料阶段 / Stage：{_row_get(sample, 'material_stage')}"
        )
        basis_p = doc.add_paragraph(
            f"检验依据 / Specification：{_row_get(spec, 'filename')}    版本号 / Version：{version:02d}"
        )
        for p in (title_p, meta_p, basis_p):
            first_tbl.addprevious(p._p)
        doc.add_paragraph("起草人/日期 (Author/Date)：____________________    QC审核人/日期 (QC Reviewer/Date)：____________________")
        doc.add_paragraph("QC批准人/日期 (QC Approver/Date)：____________________    QA批准人/日期 (QA Approver/Date)：____________________")
        doc.add_paragraph(f"变更历史 / Change History：版本 {version:02d} — 基于受控质量标准生成放行检验报告。")

    output = BytesIO()
    doc.save(output)
    return output.getvalue()


def render_coa_excel(spec, preview, sample, version, values):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "质量标准与放行(COA)"

    # 元数据隐藏表
    meta_ws = wb.create_sheet(title="_stability_coa")
    meta_ws.sheet_state = "hidden"
    meta_ws.append(["sample_id", "specification_id", "version", "batch", "header_row", "result_col"])
    meta_ws.append([sample["id"], spec["id"], version, sample["batch"], COA_EXCEL_HEADER_ROW, COA_EXCEL_RESULT_COL])

    # 样式配置（对齐 TPL-03 与 QC-运营 检验报告）
    title_font = Font(name="Microsoft YaHei", size=13, bold=True, color="FFFFFF")
    header_font = Font(name="Microsoft YaHei", size=10, bold=True, color="FFFFFF")
    label_font = Font(name="Microsoft YaHei", size=9.5, bold=True, color="0F172A")
    body_font = Font(name="Microsoft YaHei", size=9.5, color="1E293B")
    navy_fill = PatternFill(start_color="1E3A5F", end_color="1E3A5F", fill_type="solid")
    meta_fill = PatternFill(start_color="EEF4FA", end_color="EEF4FA", fill_type="solid")
    cat_fill = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
    align_center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    align_left = Alignment(horizontal="left", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="CBD5E1")
    thin_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    proj = _row_get(sample, "project")
    stype = _row_get(sample, "sample_type")
    stage = _row_get(sample, "material_stage")
    pres = _row_get(sample, "presentation")
    spec_file = _row_get(spec, "filename")
    report_no = f"CoA-{proj}-{sample['batch']}-{version:02d}" if proj else f"CoA-{sample['batch']}-{version:02d}"

    # Row 1: Controlled CoA title banner (no logo)
    ws.merge_cells("A1:I1")
    ws["A1"] = f"{proj} 放行检验报告 / Certificate of Analysis (CoA)".strip()
    for c in range(1, COA_EXCEL_COLS + 1):
        cell = ws.cell(1, c)
        cell.font = title_font
        cell.fill = navy_fill
        cell.alignment = align_center
        cell.border = thin_border
    ws.row_dimensions[1].height = 28

    # Rows 2-4: Controlled CoA metadata aligned to QC-运营 & TPL-03
    meta_rows = [
        ("品名 / Product Name", f"{proj} {stype}".strip(), "批号 / Lot/Batch No.", sample["batch"], "类别 / Category", stype, "材料阶段 / Stage", stage),
        ("规格 / Strength", pres, "生产日期 / Mfg Date", "", "有效期至 / Expiry Date", "", "贮存条件 / Storage", ""),
        ("检验依据 / Specification", spec_file, "", "", "", "", "报告编号 / Report No.", f"{report_no} (v{version:02d})"),
    ]
    for r_i, mrow in enumerate(meta_rows, 2):
        for c_i, val in enumerate(mrow, 1):
            cell = ws.cell(r_i, c_i, val)
            is_lbl = (r_i < 4 and c_i in {1, 3, 5, 7}) or (r_i == 4 and c_i in {1, 7})
            cell.font = label_font if is_lbl else body_font
            if is_lbl:
                cell.fill = meta_fill
            cell.alignment = align_center if is_lbl else align_left
            cell.border = thin_border
        ws.cell(r_i, 9).border = thin_border
        ws.merge_cells(start_row=r_i, start_column=8, end_row=r_i, end_column=9)
        if r_i == 4:
            ws.merge_cells(start_row=4, start_column=2, end_row=4, end_column=6)
        ws.row_dimensions[r_i].height = 22
    ws.row_dimensions[5].height = 8

    # Row 6: Table Header
    headers = [
        "序号\nNo.",
        "大类\nCategory",
        "检验项目\nTest Item",
        "分析方法\nMethod",
        "方法编号\nSOP No.",
        "质量标准\nAcceptance Criteria",
        f"{sample['batch']} (放行结果)",
        "结果判定\nEvaluation",
        "备注\nRemark",
    ]
    for col_idx, h in enumerate(headers, 1):
        cell = ws.cell(row=COA_EXCEL_HEADER_ROW, column=col_idx, value=h)
        cell.font = header_font
        cell.fill = navy_fill
        cell.alignment = align_center
        cell.border = thin_border
    ws.row_dimensions[COA_EXCEL_HEADER_ROW].height = 28

    for seq, r in enumerate(preview["rows"], 1):
        key = f"{r['table']}:{r['row']}"
        val = values.get(key, "")
        cat = r.get("category_name_zh") or r.get("category", "")
        item = r.get("item", "")
        method = r.get("method", "")
        sop = r.get("sop", "")
        crit = r.get("criterion", "")
        current_row = COA_EXCEL_DATA_START_ROW + seq - 1
        row_data = [seq, cat, item, method, sop, crit, val, "", ""]
        for col_idx, cell_val in enumerate(row_data, 1):
            c = ws.cell(row=current_row, column=col_idx, value=cell_val)
            c.font = body_font
            if col_idx == 2:
                c.fill = cat_fill
            c.border = thin_border
            c.alignment = align_center if col_idx in (1, 2, 5, 7, 8) else align_left
        ws.row_dimensions[current_row].height = 24

    # Footer: Sign-off + Change History (aligned to QC-运营)
    foot = COA_EXCEL_DATA_START_ROW + len(preview["rows"]) + 1
    ws.merge_cells(start_row=foot, start_column=1, end_row=foot, end_column=2)
    ws.merge_cells(start_row=foot, start_column=3, end_row=foot, end_column=4)
    ws.merge_cells(start_row=foot, start_column=5, end_row=foot, end_column=6)
    ws.merge_cells(start_row=foot, start_column=7, end_row=foot, end_column=9)
    ws.cell(foot, 1, "起草人/日期\nAuthor/Date")
    ws.cell(foot, 5, "QC审核人/日期\nQC Reviewer/Date")
    for c in range(1, COA_EXCEL_COLS + 1):
        cell = ws.cell(foot, c)
        cell.border = thin_border
        is_lbl = c in {1, 2, 5, 6}
        cell.font = label_font if is_lbl else body_font
        if is_lbl:
            cell.fill = meta_fill
        cell.alignment = align_center if is_lbl else align_left
    ws.row_dimensions[foot].height = 30

    ws.merge_cells(start_row=foot + 1, start_column=1, end_row=foot + 1, end_column=2)
    ws.merge_cells(start_row=foot + 1, start_column=3, end_row=foot + 1, end_column=4)
    ws.merge_cells(start_row=foot + 1, start_column=5, end_row=foot + 1, end_column=6)
    ws.merge_cells(start_row=foot + 1, start_column=7, end_row=foot + 1, end_column=9)
    ws.cell(foot + 1, 1, "QC批准人/日期\nQC Approver/Date")
    ws.cell(foot + 1, 5, "QA批准人/日期\nQA Approver/Date")
    for c in range(1, COA_EXCEL_COLS + 1):
        cell = ws.cell(foot + 1, c)
        cell.border = thin_border
        is_lbl = c in {1, 2, 5, 6}
        cell.font = label_font if is_lbl else body_font
        if is_lbl:
            cell.fill = meta_fill
        cell.alignment = align_center if is_lbl else align_left
    ws.row_dimensions[foot + 1].height = 30

    ws.merge_cells(start_row=foot + 2, start_column=1, end_row=foot + 2, end_column=2)
    ws.merge_cells(start_row=foot + 2, start_column=3, end_row=foot + 2, end_column=9)
    ws.cell(foot + 2, 1, "版本号 / Version")
    ws.cell(foot + 2, 3, "变更内容 / Change")
    for c in range(1, COA_EXCEL_COLS + 1):
        cell = ws.cell(foot + 2, c)
        cell.border = thin_border
        cell.font = label_font
        cell.fill = meta_fill
        cell.alignment = align_center
    ws.row_dimensions[foot + 2].height = 22

    ws.merge_cells(start_row=foot + 3, start_column=1, end_row=foot + 3, end_column=2)
    ws.merge_cells(start_row=foot + 3, start_column=3, end_row=foot + 3, end_column=9)
    ws.cell(foot + 3, 1, f"{version:02d}")
    ws.cell(foot + 3, 3, f"放行检验报告（依据：{spec_file}）")
    for c in range(1, COA_EXCEL_COLS + 1):
        cell = ws.cell(foot + 3, c)
        cell.border = thin_border
        cell.font = body_font
        cell.alignment = align_center if c <= 2 else align_left
    ws.row_dimensions[foot + 3].height = 22

    col_widths = [8, 16, 26, 22, 18, 36, 22, 16, 18]
    for i, w in enumerate(col_widths, 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = w
    ws.freeze_panes = f"A{COA_EXCEL_DATA_START_ROW}"
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0

    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def read_coa_excel(spec, preview, sample, version, data):
    try:
        wb = openpyxl.load_workbook(BytesIO(data), data_only=False)
    except Exception as exc:
        raise WorkflowError("coa_document", "无法读取 COA Excel 文件。") from exc
    try:
        if "_stability_coa" not in wb.sheetnames or "质量标准与放行(COA)" not in wb.sheetnames:
            raise WorkflowError("coa_structure", "请使用本系统下载的 COA Excel 模板，保留样品标识及标准列。")
        meta = wb["_stability_coa"]
        sample_id, spec_id, source_version, batch = [meta.cell(2, col).value for col in range(1, 5)]
        if sample_id != sample["id"] or spec_id != spec["id"] or batch != sample["batch"]:
            raise WorkflowError("coa_scope", "COA 对应其他样品或标准。", 409)
        if type(source_version) is not int or not 0 <= source_version <= version:
            raise WorkflowError("coa_stale", "COA 版本无效，请重新下载当前版本。", 409)
        ws = wb["质量标准与放行(COA)"]
        expected = openpyxl.load_workbook(BytesIO(render_coa_excel(spec, preview, sample, version, {})))
        try:
            template = expected["质量标准与放行(COA)"]
            if ws.max_row != template.max_row or ws.max_column != COA_EXCEL_COLS:
                raise WorkflowError("coa_structure", "COA 行列结构已变化，请仅填写放行结果、判定及备注列。")
            # Verify fixed header row (Row 6 cols 1..7) and all specification rows (cols 1..6)
            for col in range(1, COA_EXCEL_RESULT_COL + 1):
                if (ws.cell(COA_EXCEL_HEADER_ROW, col).value or "") != (template.cell(COA_EXCEL_HEADER_ROW, col).value or ""):
                    raise WorkflowError("coa_structure", f"COA 表头第 {col} 列已变化，请使用原模板。")
            data_end = COA_EXCEL_DATA_START_ROW + len(preview["rows"]) - 1
            for row in range(COA_EXCEL_DATA_START_ROW, data_end + 1):
                for col in range(1, COA_EXCEL_RESULT_COL):
                    if (ws.cell(row, col).value or "") != (template.cell(row, col).value or ""):
                        raise WorkflowError("coa_structure", f"COA 第 {row} 行标准内容或顺序已变化，请使用原模板。")
        finally:
            expected.close()
        values = {}
        for index, criterion in enumerate(preview["rows"], COA_EXCEL_DATA_START_ROW):
            cell = ws.cell(index, COA_EXCEL_RESULT_COL)
            if cell.data_type in {"f", "e"}:
                raise WorkflowError("coa_structure", f"第 {index} 行请填写明确结果，不能使用公式或错误值。")
            value = str(cell.value).strip() if cell.value is not None else ""
            if value:
                values[_key(criterion)] = value
        return values, source_version
    finally:
        wb.close()


def read_coa(spec, preview, sample, version, data):
    _, expected_tables, indices = _tables(spec, preview)
    document = _document(data)
    identifier = document.core_properties.identifier
    source_version = None
    if identifier.startswith('stability-coa:'):
        prefix = f"stability-coa:{sample['id']}:{spec['id']}:"
        suffix = identifier.removeprefix(prefix)
        if not suffix.isascii() or not suffix.isdecimal() or len(suffix) > 12:
            raise WorkflowError('coa_scope', 'COA 对应其他样品或标准。', 409)
        source_version = int(suffix)
        if source_version > version:
            raise WorkflowError('coa_stale', 'COA 的版本超前，请重新下载当前版本。', 409)
    received = document.tables
    if len(received) != len(expected_tables):
        raise WorkflowError('coa_structure', 'COA 表格数量与所选标准不同，请使用该标准下载的 COA。')
    allowed = {_key(row) for row in preview['rows']}
    values = {}
    for index, expected, actual in zip(indices, expected_tables, received, strict=True):
        if len(expected.rows) != len(actual.rows) or len(actual.columns) != len(expected.columns) + 1:
            raise WorkflowError('coa_structure', f'标准表 {index} 的行列结构发生变化。')
        for number, (left, right) in enumerate(zip(expected.rows, actual.rows, strict=True), 1):
            cells = right.cells
            if (not cells or left.grid_cols_before != right.grid_cols_before
                    or left.grid_cols_after != right.grid_cols_after
                    or [_cell_text(cell) for cell in left.cells] != [_cell_text(cell) for cell in cells[:-1]]):
                raise WorkflowError('coa_structure', f'标准表 {index} 第 {number} 行内容发生变化。')
            if number == 1 and _cell_text(cells[-1]) != sample['batch']:
                raise WorkflowError('coa_batch', 'COA 最右列的批号与所选样品不一致。')
            value = '\n'.join(paragraph.text for paragraph in cells[-1].paragraphs).strip()
            key = f'{index}:{number}'
            if number > 1 and value:
                if key not in allowed or len(value) > 4000:
                    raise WorkflowError('coa_result', f'请核对标准表 {index} 第 {number} 行的放行结果。')
                values[key] = value
    return values, source_version


def _check_upload_version(values, source_version, existing, version):
    if source_version != version and any(existing.get(key) != value for key, value in values.items()):
        if source_version is not None:
            raise WorkflowError('coa_stale', 'COA 导出后已有新的放行结果，请下载当前版本并核对修改。', 409)


def router_for(store, actor_dependency, project_dependency):
    router = APIRouter(prefix='/api/v1')

    def sample_for(conn, sample_id):
        sample = conn.execute('SELECT * FROM sample_entities WHERE id=? AND deleted_at IS NULL', (sample_id,)).fetchone()
        if sample is None:
            raise WorkflowError('not_found', '样品不存在。', 404)
        return sample

    def current(conn, sample_id, specification_id):
        row = conn.execute('''SELECT version,values_json FROM coa_versions
                              WHERE sample_id=? AND specification_id=? ORDER BY version DESC LIMIT 1''',
                           (sample_id, specification_id)).fetchone()
        return (row['version'], json.loads(row['values_json'])) if row else (0, {})

    @router.get('/projects/{project}/samples', response_model=list[SampleEntry])
    def samples(
        project: project_dependency, operator: actor_dependency,
        batch: Annotated[str | None, Query(description='Exact batch filter; omit to browse the project.')] = None,
        offset: Annotated[int, Query(ge=0, le=2**63 - 1)] = 0,
        limit: Annotated[int | None, Query(ge=1, le=500, description='Defaults to 100 when browsing the project.')] = None,
    ):
        require(operator, Capability.VIEW)
        with store.read() as conn:
            project_row(conn, project)
            query = 'SELECT * FROM sample_entities WHERE project=? AND deleted_at IS NULL'
            if batch is None:
                query += ' ORDER BY batch COLLATE NOCASE, batch, created_at, id'
                params = (project, limit or 100, offset)
            else:
                query += ' AND batch=? ORDER BY created_at,id'
                params = (project, batch.strip(), limit or -1, offset)
            return [dict(row) for row in conn.execute(query + ' LIMIT ? OFFSET ?', params)]

    @router.post('/projects/{project}/samples', status_code=201)
    def add_sample(project: project_dependency, command: SampleInput, operator: actor_dependency):
        require(operator, Capability.CONFIRM_FACT)
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            project_row(conn, project)
            return ensure_sample(conn, project, command, operator)

    route = '/samples/{sample_id}/coa/{specification_id}'

    @router.get(route)
    def get_coa(sample_id: str, specification_id: str, operator: actor_dependency):
        require(operator, Capability.VIEW)
        with store.read() as conn:
            sample = sample_for(conn, sample_id)
            spec, preview = _standard(conn, specification_id, sample)
            version, values = current(conn, sample_id, specification_id)
            return {'version': version, 'values': values, 'revision': project_row(conn, sample['project'])['revision'],
                    'word_supported': not preview.get('scan_id')}

    @router.get(route + '/file')
    def download(sample_id: str, specification_id: str, operator: actor_dependency, format: Literal['docx', 'xlsx'] = 'docx'):
        require(operator, Capability.EXPORT)
        with store.read() as conn:
            sample = sample_for(conn, sample_id)
            spec, preview = _standard(conn, specification_id, sample)
            version, values = current(conn, sample_id, specification_id)
        if format == 'xlsx':
            content_bytes = render_coa_excel(spec, preview, sample, version, values)
            media = XLSX
            ext = 'xlsx'
        else:
            content_bytes = render_coa(spec, preview, sample, version, values)
            media = DOCX
            ext = 'docx'
        return Response(content_bytes, media_type=media,
                        headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(f"COA-{sample['batch']}.{ext}", safe='')})

    @router.get('/coa-sources/{source_id}/file')
    def coa_original(source_id: str, operator: actor_dependency):
        require(operator, Capability.VIEW)
        with store.read() as conn:
            source = conn.execute('SELECT filename,source FROM coa_sources WHERE id=?', (source_id,)).fetchone()
        if source is None:
            raise WorkflowError('not_found', '找不到 COA 原件。', 404)
        if hashlib.sha256(source['source']).hexdigest() != source_id:
            raise WorkflowError('source_integrity', 'COA 原件校验失败。', 409)
        media = XLSX if source['filename'].lower().endswith('.xlsx') else DOCX
        return Response(source['source'], media_type=media,
                        headers={'Content-Disposition': "attachment; filename*=UTF-8''" + quote(source['filename'], safe='')})

    @router.post(route + '/preview')
    def preview_upload(sample_id: str, specification_id: str, operator: actor_dependency,
                       file: Annotated[UploadFile, File()]):
        require(operator, Capability.PREVIEW)
        filename = Path(file.filename or '').name
        ext = Path(filename).suffix.lower()
        data = file.file.read(20 * 1024 * 1024 + 1)
        if len(data) > 20 * 1024 * 1024 or ext not in ('.docx', '.xlsx'):
            raise WorkflowError('coa_document', '请选择不超过 20 MB 的 Word 或 Excel COA。')
        with store.read() as conn:
            sample = sample_for(conn, sample_id)
            spec, preview = _standard(conn, specification_id, sample)
            version, existing = current(conn, sample_id, specification_id)
            if ext == '.xlsx':
                values, source_version = read_coa_excel(spec, preview, sample, version, data)
            else:
                values, source_version = read_coa(spec, preview, sample, version, data)
            _check_upload_version(values, source_version, existing, version)
            revision = project_row(conn, sample['project'])['revision']
        upload_id = hashlib.sha256(data).hexdigest()
        with store.connect() as conn:
            conn.execute('INSERT OR IGNORE INTO coa_sources VALUES (?,?,?)', (upload_id, filename, data))
        return {'upload_id': upload_id, 'version': version, 'revision': revision, 'existing': existing, 'values': values}

    @router.post(route)
    def save_coa(sample_id: str, specification_id: str, command: CoaSave, operator: actor_dependency):
        require(operator, Capability.CONFIRM_FACT)
        payload = {'coa': [sample_id, specification_id],
                   **command.model_dump(exclude={'idempotency_key'}, exclude_none=True)}
        with store.connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            sample = sample_for(conn, sample_id)
            project = sample['project']
            prior = replay(conn, project, operator, command.idempotency_key, payload)
            if prior is not None:
                return prior
            check_revision(conn, project, command.revision)
            spec, preview = _standard(conn, specification_id, sample)
            version, existing = current(conn, sample_id, specification_id)
            if version != command.version:
                raise WorkflowError('coa_stale', '放行结果已更新，请重新打开 COA 核对。', 409)
            submitted = {key: value.strip() for key, value in command.values.items() if value.strip()}
            if submitted.keys() - {_key(row) for row in preview['rows']}:
                raise WorkflowError('coa_result', '放行结果包含未列入此标准的条款。')
            if command.upload_id:
                source = conn.execute('SELECT filename,source FROM coa_sources WHERE id=?', (command.upload_id,)).fetchone()
                if source is None or hashlib.sha256(source['source']).hexdigest() != command.upload_id:
                    raise WorkflowError('coa_source', '找不到可校验的 COA 上传原件。')
                if source['filename'].lower().endswith('.xlsx'):
                    original, source_version = read_coa_excel(spec, preview, sample, version, source['source'])
                else:
                    original, source_version = read_coa(spec, preview, sample, version, source['source'])
                if submitted != original:
                    raise WorkflowError('coa_source', '待保存结果与上传的 COA 原件不一致。')
                _check_upload_version(submitted, source_version, existing, version)
            manufacture = {}
            if command.docx_source_id:
                from .coa_workbench import docx_manufacture_evidence, parse_imported_docx

                source = conn.execute('SELECT filename,source FROM coa_sources WHERE id=?', (command.docx_source_id,)).fetchone()
                if (source is None or not source['filename'].lower().endswith('.docx')
                        or hashlib.sha256(source['source']).hexdigest() != command.docx_source_id):
                    raise WorkflowError('coa_source', '找不到可校验的 Word COA 上传原件。')
                manufacture = docx_manufacture_evidence(parse_imported_docx(source['source'], source['filename']), sample)
                if manufacture.get("warning"):
                    raise WorkflowError('coa_manufacture_date', manufacture['warning'], 409)
            changes = {key: value for key, value in submitted.items() if existing.get(key) != value}
            if changes.keys() & existing.keys():
                require(operator, Capability.CORRECT_RESULT)
            revision = command.revision
            if changes:
                version += 1
                existing.update(changes)
                conn.execute('''INSERT INTO coa_versions(sample_id,specification_id,version,values_json,changed_json,source_id,actor_id)
                                VALUES (?,?,?,?,?,?,?)''',
                             (sample_id, specification_id, version, encoded(existing), encoded(changes),
                              command.upload_id or None, operator.id))

                # 同步写入 sample_release_results 表
                for key, val in changes.items():
                    tbl_str, row_str = key.split(':')
                    tbl_num, row_num = int(tbl_str), int(row_str)
                    comp = conn.execute("""
                        SELECT item_id FROM specification_assay_components
                        WHERE project=? AND specification_id=? AND table_number=? AND row_number=?
                    """, (project, specification_id, tbl_num, row_num)).fetchone()
                    if comp:
                        item_id = comp['item_id']
                        comp_info = conn.execute("""
                            SELECT unit, reporting_basis FROM assay_components
                            WHERE project=? AND item_id=?
                        """, (project, item_id)).fetchone()
                        u = comp_info['unit'] if comp_info else ''
                        rb = comp_info['reporting_basis'] if comp_info else ''
                        conn.execute("""
                            INSERT OR REPLACE INTO sample_release_results
                            (sample_id, project, item_id, specification_id, coa_version, raw_value, unit, reporting_basis, source_id, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                        """, (sample_id, project, item_id, specification_id, version, val, u, rb, command.upload_id or None))

                revision = bump(conn, project)
                event(conn, project, sample_id, 'coa_save', operator, '登记放行结果',
                      {'specification_id': specification_id, 'version': version, 'rows': list(changes)})
            if manufacture.get("value"):
                known = conn.execute(
                    """SELECT 1 FROM workflow_events WHERE project=? AND subject_id=?
                       AND action='coa_manufacture_confirmed' AND json_extract(detail_json,'$.source_id')=?""",
                    (project, sample_id, command.docx_source_id),
                ).fetchone()
                if not known or not sample['manufacture_date']:
                    conn.execute('UPDATE sample_entities SET manufacture_date=? WHERE id=?',
                                 (manufacture['value'], sample_id))
                    if not changes:
                        revision = bump(conn, project)
                    event(conn, project, sample_id, 'coa_manufacture_confirmed', operator, '核对 Word COA 生产日期',
                          {'source_id': command.docx_source_id, 'specification_id': specification_id, **manufacture})
            response = {'version': version, 'revision': revision, 'values': existing, 'changed': len(changes),
                        **({'manufacture_date': manufacture['value']} if manufacture.get('value') else {})}
            remember(conn, project, operator, command.idempotency_key, payload, response)
            return response

    return router

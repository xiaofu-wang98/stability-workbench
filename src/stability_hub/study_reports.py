"""Verified factual Word/Excel/PNG packages from immutable selected results."""
import hashlib
from collections import defaultdict
from pathlib import Path
from typing import Literal
from zipfile import ZipFile, ZIP_DEFLATED

from pydantic import Field

from .models import Model, StabilityRecord, digest
from .permissions import Capability, require
from .workflow_contracts import AxisOptions, ExportRequest, ResultFilter
from .workflow_common import WorkflowError, check_revision, encoded, uid
from .result_snapshot import create_snapshot
from .result_queries import cells_from_rows, selected_rows
from .reporting import reported_text, source_result_notes
from .workflow_excel import write_workbook
from .workflow_excel_verify import verify_workbook
from .comparability import compare, StudyQuery, QuickCompare, comparison_snapshot, SCOPE_FIELDS, sample_id
from .trend_export import analysis_scope, chart_data, write_png
from .stability_matrix_report import TEMPLATE, freeze_worksheet_evidence, validate_stability_scope, write_stability_matrix


def compare_result_snapshots(baseline, current):
    def adopted_text(entry):
        return StabilityRecord.model_validate_json(entry['record_json']).result.raw_text if entry else None

    before = {entry['display']['slot_id']: entry for entry in baseline['entries']}
    after = {entry['display']['slot_id']: entry for entry in current['entries']}
    counts = dict.fromkeys(('added', 'removed', 'changed'), 0)
    differences = []
    for slot in sorted(before.keys() | after.keys()):
        old, new = before.get(slot), after.get(slot)
        old_adopted = old['adopted'] if old else None
        new_adopted = new['adopted'] if new else None
        if old and new and (old_adopted or {}).get('id') == (new_adopted or {}).get('id'):
            continue
        change = 'added' if old is None else 'removed' if new is None else 'changed'
        counts[change] += 1
        record = StabilityRecord.model_validate_json((new or old)['display']['record_json'])
        key = record.key
        labels = (current if new else baseline).get('item_labels', {})

        differences.append({
            'slot_id': slot, 'change': change, 'batch': key.batch, 'condition': key.condition,
            'study_id': key.study_id, 'point': key.time_label, 'item': labels.get(key.item, key.item),
            'method': key.method, 'method_version': key.method_version,
            'before': adopted_text(old_adopted), 'after': adopted_text(new_adopted),
        })
    differences.sort(key=lambda row: (row['batch'], row['condition'], row['item'], row['method']))
    return {**counts, 'differences': differences}


class ReportEquipment(Model):
    study: str = Field(default="", max_length=200)
    batch: str = Field(default="", max_length=200)
    name: str = Field(default="", max_length=300)
    site: str = Field(default="", max_length=300)
    number: str = Field(default="", max_length=300)
    temperature: str = Field(default="", max_length=300)


class ReportAbnormalEvent(Model):
    number: str = Field(default="", max_length=200)
    name: str = Field(min_length=1, max_length=4000)
    root_cause: str = Field(default="", max_length=4000)
    conclusion: str = Field(default="", max_length=4000)
    closed: Literal["", "是", "否", "Yes", "No"] = ""


class StabilityDocument(Model):
    batch_numbers: tuple[str, ...] = Field(default=(), max_length=100)
    equipment_rows: tuple[ReportEquipment, ...] = Field(default=(), max_length=200)
    abnormal_events: tuple[ReportAbnormalEvent, ...] = Field(default=(), max_length=200)
    packaging_confirmed: bool = False
    document_number: str = Field(default="", max_length=120)
    distribution: str = Field(default="QC", max_length=200)
    purpose: str = Field(default="", max_length=4000)
    responsibilities: str = Field(default="", max_length=4000)
    product_name: str = Field(default="", max_length=300)
    packaging: str = Field(default="", max_length=300)
    start_date: str = Field(default="", max_length=100)
    manufacture_date: str = Field(default="", max_length=100)
    equipment: str = Field(default="", max_length=4000)
    events: str = Field(default="", max_length=4000)
    evaluation: str = Field(default="", max_length=4000)
    version: str = Field(default="1.0", min_length=1, max_length=50)
    change_history: str = Field(default="", max_length=4000)
    language: Literal["zh", "en", "bilingual"] = "bilingual"


class ReportRequest(AxisOptions):
    project: str = Field(min_length=1)
    base_revision: int = Field(ge=0)
    kind: Literal['stability','comparability','quick'] = 'stability'
    quick: QuickCompare | None = None
    study_id: str | None = None
    mode: Literal['release','stability','all'] = 'all'
    filters: ResultFilter = Field(default_factory=ResultFilter)
    slot_ids: tuple[str,...] = ()
    include_charts: bool = True
    language: Literal['zh', 'en', 'bilingual'] = 'bilingual'
    require_multi_batch: bool = False
    stability_document: StabilityDocument | None = None


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def human(value):
    if isinstance(value,str) and value.startswith('原文未注明@'):
        return '原文未注明（独立来源）'
    return {'unknown':'用途未注明','reference':'参考品','routine':'常规样品','not_reported':'版本未注明',
            'long_term':'长期稳定性','accelerated':'加速稳定性','stress':'应力试验','release':'放行'}.get(value,value)


def word_result_text(result, *, criterion_text: str = "", language: str = "bilingual"):
    from .display_formatting import format_numeric_by_criterion, translate_qc_text

    text = reported_text(result.model_dump(mode="json"))
    if result.status in {"numeric", "limit"} or result.unit == "%":
        return format_numeric_by_criterion(
            text,
            criterion_text,
            result.unit or "",
            append_percent=(result.status == "numeric" and result.unit == "%"),
        )
    return translate_qc_text(text, language)


def write_document(path,snapshot,charts):
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt
    from .controlled_docx import (
        add_approval_page,
        add_change_history_table,
        add_section_break,
        apply_controlled_header_footer,
        configure_document_styles,
        configure_section_geometry,
        detect_orientation_from_entries,
        extract_abbreviations,
        orientation_sort_key,
        set_cell_shading,
        style_controlled_table,
    )
    from .display_formatting import bilingual_label
    from .platform_catalog import resolve_category_metadata
    from .stability_summary import visible

    STUDY_ORDER = {'long_term': 0, 'accelerated': 1, 'stress': 2, 'release': 3}
    STUDY_ZH = {'long_term': '长期稳定性', 'accelerated': '加速稳定性', 'stress': '强力破坏', 'release': '放行检测'}
    STUDY_EN = {'long_term': 'Long-term Stability', 'accelerated': 'Accelerated Stability', 'stress': 'Stress Study', 'release': 'Release Testing'}
    PURPOSE_CLEAN = {'unknown': '常规/未注明', 'reference': '参考品', 'routine': '常规样品'}

    lang = snapshot.get('language', 'bilingual')
    quick = any(s.get('kind')=='quick' for s in snapshot.get('comparison_studies',[]))
    is_comp = bool(snapshot.get('comparison_studies'))
    project = snapshot['project']
    doc_num = f"STB(C)-QC-{project}-{'C' if is_comp else 'R'}"
    doc_ver = f"v{snapshot['revision']}"

    if lang == 'en':
        header_title = f"{project} {'Multi-Batch Stability Comparison Report' if quick else 'Comparability Study Report' if is_comp else 'Stability Testing Summary Report'}"
    elif lang == 'zh':
        header_title = project + (' 多批次稳定性对比报告' if quick else ' 可比性研究结果报告' if is_comp else ' 稳定性检测结果报告')
    else:
        header_title = (
            project + (' 多批次稳定性对比报告\nMulti-Batch Stability Comparability Report' if quick
                       else ' 可比性研究结果报告\nComparability Study Report' if is_comp
                       else ' 稳定性检测结果报告\nStability Testing Summary Report')
        )

    doc = Document()
    configure_document_styles(doc)
    sec = doc.sections[0]
    configure_section_geometry(sec, landscape=False)
    apply_controlled_header_footer(
        sec,
        title=header_title,
        doc_type='TD',
        doc_number=doc_num,
        version=doc_ver,
        language=lang,
    )

    expected: list[str] = []
    add_approval_page(doc, language=lang, distribution='QC', issue_dept='QA', flat_expected=expected)

    doc.add_heading('1 Purpose and Scope' if lang == 'en' else ('1 目的与范围' if lang == 'zh' else '1 目的与范围 Purpose and Scope'), 1)
    doc.add_paragraph(
        f"本报告汇总项目 {project}（数据版本 v{snapshot['revision']}）所选已提交检测事实，按考察条件与批次展示稳定性结果汇总表及多批次趋势对比图；趋势图仅使用已确认精确数值，缺失及限值结果不补零。"
        if lang != 'en'
        else f"This report summarizes selected confirmed testing results for project {project} (data revision v{snapshot['revision']}) with stability summary tables and multi-batch trend charts. Trend plots use confirmed numeric values only."
    )
    names = {'batch':'批号','sample_type':'材料','presentation':'规格','purpose':'用途','study':'考察类型',
             'study_id':'原研究编号','condition':'条件','month':'月','day':'天','item':'检项','method':'方法',
             'method_version':'方法版本','reporting_basis':'报告体系'}
    filters = '；'.join(f'{names[k]}：{human(v)}' for k,v in snapshot['filters'].items() if v is not None) or '所选已提交结果'
    doc.add_paragraph(f"范围：{filters}；共涵盖 {len(snapshot['entries'])} 个结果槽位。完整来源审计与原始快照见同包 results.xlsx 与 snapshot.json。")

    records = [StabilityRecord.model_validate_json((e['adopted'] or e['display'])['record_json']) for e in snapshot['entries']]
    corpus_parts = [project]
    for r in records:
        corpus_parts.extend([snapshot['item_labels'].get(r.key.item, r.key.item), r.key.method, r.key.sample_type, r.key.condition])

    for study in snapshot.get('comparison_studies', []):
        if study['id'] == 'unsaved':
            continue
        doc.add_heading(study['title'], 2)
        doc.add_paragraph('分组依据：' + study['reason'])
        aligned_txt = '、'.join(names[k] for k in study['aligned_fields']) or '无'
        align_reason_txt = study.get('alignment_reason', '')
        doc.add_paragraph(f"研究内显式对齐：{aligned_txt}" + (f"（{align_reason_txt}）" if align_reason_txt else "。"))
        role_names = {'before':'变更前','after':'变更后','selected':'按批次对比','pending':'待分组','exclude':'不参与'}
        shown = set()
        member_rows = []
        for record in records:
            sid = sample_id(record)
            if sid in shown:
                continue
            shown.add(sid)
            role = next(m['role'] for m in study['members'] if m['sample_id']==sid)
            member_rows.append((
                role_names[role],
                record.key.batch,
                record.key.sample_type,
                visible(record.key.presentation) or '—',
                PURPOSE_CLEAN.get(record.key.purpose, record.key.purpose),
            ))
        if member_rows:
            mt = doc.add_table(rows=1, cols=5)
            for c, h in zip(mt.rows[0].cells, ('分组角色', '批号', '材料', '规格', '用途'), strict=True):
                c.text = h
            for vals in member_rows:
                r_row = mt.add_row()
                for c, v in zip(r_row.cells, vals, strict=True):
                    c.text = v
                    expected.append(v)
            style_controlled_table(mt, header_rows=1, col_widths_in=(1.05, 1.55, 0.70, 1.77, 1.30), center_cols=(0, 2), font_size=8.5)
        pending = study.get('pending_sample_count',sum(m['role']=='pending' for m in study['members']))
        excluded = sum(m['role']=='exclude' for m in study['members'])
        if pending or excluded:
            doc.add_paragraph(f'本研究待分组 {pending} 个样品，不参与 {excluded} 个样品；以上样品不计入所选比较结果。')

    doc.add_heading('2 Abbreviation' if lang == 'en' else ('2 缩略词' if lang == 'zh' else '2 缩略词 Abbreviation'), 1)
    abbr_rows = extract_abbreviations(' '.join(corpus_parts), language=lang)
    at = doc.add_table(rows=1, cols=2)
    at.rows[0].cells[0].text = 'Abbreviation' if lang == 'en' else ('缩写' if lang == 'zh' else '缩写 Abbreviation')
    at.rows[0].cells[1].text = 'Full Name' if lang == 'en' else ('全称' if lang == 'zh' else '全称 Full Name')
    for a, b in abbr_rows:
        rr = at.add_row()
        rr.cells[0].text, rr.cells[1].text = a, b
        expected.extend([a, b])
    style_controlled_table(at, header_rows=1, col_widths_in=(1.55, 4.82), center_cols=(0,), font_size=8.8)

    # Switch to LANDSCAPE for IP294-style horizontal stability summary matrices!
    add_section_break(
        doc,
        landscape=True,
        title=header_title,
        doc_type='TD',
        doc_number=doc_num,
        version=doc_ver,
        language=lang,
    )
    doc.add_heading(
        '3 Summary of Stability Study Results'
        if lang == 'en'
        else ('3 稳定性考察结果汇总' if lang == 'zh' else '3 稳定性考察结果汇总 Summary of Stability Study Results'),
        1,
    )

    pairs = [(e['display'],e['adopted']) for e in snapshot['entries']]
    cells = cells_from_rows(pairs)
    groups = defaultdict(list)
    result_notes = {}
    for cell,entry in zip(cells,snapshot['entries'],strict=True):
        rec = StabilityRecord.model_validate_json(entry['display']['record_json'])
        k = rec.key
        adopted_entry = entry['adopted']
        adopted_record = StabilityRecord.model_validate_json(adopted_entry['record_json']) if adopted_entry else None
        t_unit = 'D' if k.day is not None else ('M' if k.month is not None else 'release')
        groups[(k.sample_type,k.batch,k.presentation,k.purpose,k.study,k.study_id,k.condition,k.reporting_basis,t_unit)].append((cell,entry,rec,adopted_record))
        for version in (entry['display'], entry['adopted']):
            if not version:
                continue
            is_adopted = adopted_entry and version['id'] == adopted_entry['id']
            record = adopted_record if is_adopted else rec
            for origin, note in source_result_notes(version, record):
                result_notes[(version['id'], origin, note)] = (k.batch, k.condition, k.time_label,
                    snapshot['item_labels'].get(k.item, k.item), k.method,
                    ('正式采用 · ' if is_adopted else '最新记录 · ') + origin, note)

    group_orients = {
        gid: detect_orientation_from_entries([it[1] for it in rows], snapshot, language=lang)
        for gid, rows in groups.items()
    }
    ordered_groups = sorted(
        groups.items(),
        key=lambda kv: (
            STUDY_ORDER.get(kv[0][4], 9),
            kv[0][6],
            orientation_sort_key(group_orients[kv[0]]),
            kv[0][1],
            kv[0][5],
        ),
    )

    table_seq = 0
    for grp_idx, (identity, rows) in enumerate(ordered_groups):
        sample_type, batch_no, pres, _purp, st_code, st_id, cond_txt, _basis, t_unit = identity
        orient_txt = group_orients[identity]
        cond_disp = ' · '.join(filter(None, (cond_txt, orient_txt)))
        st_zh = STUDY_ZH.get(st_code, st_code)
        st_en = STUDY_EN.get(st_code, st_code)
        st_lbl = st_en if lang == 'en' else (st_zh if lang == 'zh' else f'{st_zh} / {st_en}')

        heading_parts = [batch_no, sample_type, visible(pres), st_lbl, cond_disp]
        h_grp = doc.add_heading(' · '.join(p for p in heading_parts if p), 2)
        if grp_idx > 0:
            h_grp.paragraph_format.page_break_before = True

        # Pivot rows into IP294-style horizontal matrix: (item, method, method_version, unit) -> {point: cell_text}
        matrix = defaultdict(dict)
        row_stds = defaultdict(list)
        row_meta = {}
        for cell, _entry, rec, adopted_rec in rows:
            k = rec.key
            rkey = (k.item, k.method, k.method_version, rec.result.unit)
            if rkey not in row_meta:
                lbl = snapshot['item_labels'].get(k.item, k.item)
                cat = resolve_category_metadata(item_text=lbl, method_text=k.method)
                row_meta[rkey] = (cat['category_order'], cat['display_order'], lbl)
            pt = k.day if t_unit == 'D' else (k.month if t_unit == 'M' else 0)
            stds_list = [s.criterion_text for s in (adopted_rec or rec).standards if s.criterion_text]
            for st_c in stds_list:
                if st_c not in row_stds[rkey]:
                    row_stds[rkey].append(st_c)
            stds_joined = '\n'.join(stds_list)
            disp_txt = word_result_text(rec.result, criterion_text=stds_joined, language=lang)
            if adopted_rec and cell.adopted:
                ad_txt = word_result_text(adopted_rec.result, criterion_text=stds_joined, language=lang)
                if cell.display.pending_confirmation and disp_txt != ad_txt:
                    val_txt = f"{ad_txt}\n（最新待确认：{disp_txt}）"
                else:
                    val_txt = ad_txt
            else:
                val_txt = f"{disp_txt}（待确认）" if cell.display.pending_confirmation else disp_txt
            if pt in matrix[rkey] and matrix[rkey][pt] != val_txt:
                matrix[rkey][pt] = f"{matrix[rkey][pt]}\n{val_txt}"
            else:
                matrix[rkey][pt] = val_txt

        points = sorted({pt for vals in matrix.values() for pt in vals})
        ordered_rows = sorted(
            matrix.items(),
            key=lambda kv: (row_meta[kv[0]][0], row_meta[kv[0]][1], row_meta[kv[0]][2], kv[0][1]),
        )

        # Render IP294 4-row merged-header landscape matrix (up to 8 timepoints per table chunk)
        for start in range(0, len(points), 8):
            cols_pts = points[start : start + 8]
            n_tp = len(cols_pts)
            n_cols = 2 + n_tp
            table_seq += 1

            tcap = doc.add_paragraph()
            tcap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            tcap.paragraph_format.space_before = Pt(3)
            tcap.paragraph_format.space_after = Pt(3)
            tcap.paragraph_format.keep_with_next = True
            cap_text = (
                f"Table {table_seq}: Summary Table of {st_en} Results of {batch_no} ({cond_disp})"
                if lang == 'en'
                else (
                    f"表 {table_seq}：{batch_no} {st_zh}结果汇总表（{cond_disp}）"
                    if lang == 'zh'
                    else f"表 {table_seq}：{batch_no} {st_zh}结果汇总表（{cond_disp}）\nTable {table_seq}: Summary Table of {st_en} Results of {batch_no} ({cond_disp})"
                )
            )
            rcap = tcap.add_run(cap_text)
            rcap.bold = True
            rcap.font.size = Pt(9.0)

            tbl = doc.add_table(rows=4 + len(ordered_rows), cols=n_cols)
            # Row 0: Full-width study experimental data title banner (IP294 Page 7/8/10)
            banner0 = (
                f"{st_en} Experimental Data of {project} {sample_type}"
                if lang == 'en'
                else (
                    f"{project} {sample_type} {st_zh}研究实验数据"
                    if lang == 'zh'
                    else f"{project} {sample_type} {st_zh}研究实验数据\n{st_en} Experimental Data of {project} {sample_type}"
                )
            )
            tbl.cell(0, 0).merge(tbl.cell(0, n_cols - 1)).text = banner0

            # Row 1: Full-width batch + condition banner
            banner1 = f"{batch_no}（{cond_disp}）" if cond_disp else batch_no
            tbl.cell(1, 0).merge(tbl.cell(1, n_cols - 1)).text = banner1

            # Rows 2-3: IP294 2-row column headers
            col0_hdr = 'Test Items and Method' if lang == 'en' else ('检测项目及方法' if lang == 'zh' else '检测项目及方法\nTest Items and Method')
            col1_hdr = 'Specification' if lang == 'en' else ('质量标准' if lang == 'zh' else '质量标准\nSpecification')
            tp_unit_hdr = (
                ('Study Point (Day)' if lang == 'en' else ('考察节点（天）' if lang == 'zh' else '考察节点（天）\nStudy Point (Day)'))
                if t_unit == 'D'
                else ('Release Testing' if lang == 'en' else ('放行检测' if lang == 'zh' else '放行检测\nRelease Testing'))
                if t_unit == 'release'
                else ('Study Point (Month)' if lang == 'en' else ('考察节点（月）' if lang == 'zh' else '考察节点（月）\nStudy Point (Month)'))
            )
            tbl.cell(2, 0).merge(tbl.cell(3, 0)).text = col0_hdr
            tbl.cell(2, 1).merge(tbl.cell(3, 1)).text = col1_hdr
            if n_tp > 1:
                tbl.cell(2, 2).merge(tbl.cell(2, n_cols - 1)).text = tp_unit_hdr
            else:
                tbl.cell(2, 2).text = tp_unit_hdr
            for idx_pt, pt in enumerate(cols_pts):
                tbl.cell(3, 2 + idx_pt).text = '0M / 放行' if t_unit == 'release' else str(pt)

            # Data rows
            for r_i, (rkey, vals_by_pt) in enumerate(ordered_rows):
                row_obj = tbl.rows[4 + r_i]
                _, method, method_ver, _unit = rkey
                raw_lbl = row_meta[rkey][2]
                item_txt = raw_lbl
                if method and method != 'not_reported' and method.lower() not in raw_lbl.lower():
                    item_txt = f"{raw_lbl}（{method}）"
                if method_ver and method_ver != 'not_reported':
                    item_txt += f"\n{method_ver}"
                std_txt = '\n'.join(row_stds[rkey]) or '—'
                row_obj.cells[0].text = item_txt
                row_obj.cells[1].text = std_txt
                for idx_pt, pt in enumerate(cols_pts):
                    row_obj.cells[2 + idx_pt].text = vals_by_pt.get(pt, '')

            # Landscape total width = 10.19 in -> 2.15 + 2.04 + 6.00
            tp_w = [round(6.00 / max(1, n_tp), 2)] * n_tp
            style_controlled_table(
                tbl,
                header_rows=4,
                col_widths_in=(2.15, 2.04, *tp_w),
                center_cols=tuple(range(2, n_cols)),
                font_size=8.2,
                bold_header=False,
            )
            # Subtle lighter fill for Row 1 batch sub-banner to match IP294 hierarchy
            set_cell_shading(tbl.cell(1, 0), 'EFEFEF')
            # Record exact post-merge cells for rows[1:] round-trip verification
            for r_chk in tbl.rows[1:]:
                for c_chk in r_chk.cells:
                    expected.append(c_chk.text)

    # Switch back to PORTRAIT for Multi-Batch Overlay Trend Charts, Source Notes, Conclusion & Change History
    add_section_break(
        doc,
        landscape=False,
        title=header_title,
        doc_type='TD',
        doc_number=doc_num,
        version=doc_ver,
        language=lang,
    )

    if charts:
        doc.add_heading(f"4 {bilingual_label('趋势图分析', lang, sep=' ')}", 1)

        def _comp_chart_sort_key(item_tuple):
            lbl, _, data = item_tuple
            sc = data['scope']
            cat = resolve_category_metadata(item_text=lbl, method_text=sc[6])
            return (
                STUDY_ORDER.get(sc[2], 9),
                sc[4],
                cat['category_order'],
                cat['display_order'],
                lbl,
                sc[6],
                ','.join(data.get('batches', ())),
            )

        for idx_c, (label, image, data) in enumerate(sorted(charts, key=_comp_chart_sort_key), 1):
            p_img = doc.add_paragraph()
            p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_img.paragraph_format.space_before = Pt(4)
            p_img.paragraph_format.space_after = Pt(2)
            p_img.paragraph_format.keep_with_next = True
            p_img.add_run().add_picture(str(image), width=Inches(6.05))

            sc = data['scope']
            st_zh_c = STUDY_ZH.get(sc[2], sc[2])
            st_en_c = STUDY_EN.get(sc[2], sc[2])
            cond_c = sc[4]
            method_s = str(sc[6] or '').strip()
            show_m = bool(method_s and method_s != 'not_reported' and method_s.lower() not in label.lower())
            item_zh = f"{label}（{method_s}）" if show_m else label
            item_en = f"{label} ({method_s})" if show_m else label
            is_multi = len(data.get('batches', ())) >= 2
            batch_tag = f"（{' / '.join(data['batches'])}）" if not is_multi and data.get('batches') else ''
            cap_zh = f"图 {idx_c} {project} {st_zh_c}（{cond_c}）{item_zh} {'多批次趋势对比图' if is_multi else '趋势分析图'}{batch_tag}"
            cap_en = f"Figure {idx_c}. {project} {st_en_c} ({cond_c}) {item_en} {'Multi-Batch Trend Comparison' if is_multi else 'Trend Chart'}"
            cap_full = cap_en if lang == 'en' else (cap_zh if lang == 'zh' else f"{cap_zh}\n{cap_en}")

            p_cap = doc.add_paragraph()
            p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_cap.paragraph_format.space_before = Pt(0)
            p_cap.paragraph_format.space_after = Pt(8)
            rc = p_cap.add_run(cap_full)
            rc.font.size = Pt(8.5)

    if result_notes:
        h_notes = doc.add_heading('结果来源备注 / Source Notes', 2)
        h_notes.paragraph_format.page_break_before = True
        note_table = doc.add_table(rows=1, cols=7)
        for cell, label in zip(note_table.rows[0].cells, ('批号','条件','时间','检项','方法','来源','原文'), strict=True):
            cell.text = label
        for values in result_notes.values():
            rr = note_table.add_row()
            for cell, value in zip(rr.cells, values, strict=True):
                cell.text = value
                expected.append(cell.text)
        style_controlled_table(note_table, header_rows=1, col_widths_in=(0.95, 0.90, 0.50, 1.00, 0.85, 0.85, 1.32), center_cols=(2,), font_size=7.8)

    h5 = doc.add_heading(f"5 {bilingual_label('稳定性总结与结论', lang, sep=' ')}", 1)
    h5.paragraph_format.page_break_before = True
    doc.add_paragraph('请结合适用的质量标准、研究方案及审核结论进行最终判定。来源标准仅按原文列示，未经适用性确认不作为本报告接受限度。')

    doc.add_heading(f"6 {bilingual_label('变更历史', lang, sep=' ')}", 1)
    add_change_history_table(doc, version=doc_ver, description='', language=lang, flat_expected=expected)

    doc.save(path)
    restored = Document(path)
    actual = [c.text for t in restored.tables for row in t.rows[1:] for c in row.cells]
    if actual != expected:
        raise WorkflowError('report_verification','Word表格反读与所选结果不一致。',409)
    return {'word_cells_checked':len(expected)}


def _stability_selection(conn, command, selected):
    batch_numbers = command.stability_document.batch_numbers
    batches = set(batch_numbers)
    if len(batches) != len(batch_numbers) or any(not name.strip() for name in batches):
        raise WorkflowError("report_batch_scope", "请为稳定性报告选择不重复的批次。")
    if command.filters.batch and batches and batches != {command.filters.batch}:
        raise WorkflowError("report_batch_scope", "批次列表与报告筛选条件不一致。")
    results = []
    seen = set()
    for display, adopted in selected_rows(conn, command.project, command.filters):
        key = StabilityRecord.model_validate_json((adopted or display)["record_json"]).key
        if key.study == "release" or (batches and key.batch not in batches):
            continue
        results.append((display, adopted))
        seen.add(key.batch)
    if missing := batches - seen:
        raise WorkflowError("report_batch_scope", f"以下批次在当前条件下没有稳定性结果：{'、'.join(sorted(missing))}。")
    if not results:
        raise WorkflowError("empty_report", "所选范围没有已提交的稳定性结果。")
    if selected:
        requested = set(selected)
        if len(requested) != len(selected) or not requested <= {row["slot_id"] for row, _ in results}:
            raise WorkflowError("report_stability_scope", "所选结果超出当前稳定性报告范围。", 409)
        results = [(row, adopted) for row, adopted in results if row["slot_id"] in requested]
        if batches and {StabilityRecord.model_validate_json(row["record_json"]).key.batch for row, _ in results} != batches:
            raise WorkflowError("report_batch_scope", "所选结果未覆盖全部报告批次。")
    return results


def _freeze_stability_report(flow, conn, command, snapshot, actor):
    validate_stability_scope(snapshot)
    snapshot["worksheet_evidence"], snapshot["report_sources"] = freeze_worksheet_evidence(
        flow, conn, snapshot, actor,
        include_release=not command.slot_ids and command.filters.day is None and command.filters.month in (None, 0),
        include_planned=not command.slot_ids and command.filters.day is None and command.filters.month is None,
    )


def preview_stability_report(flow, command, actor):
    require(actor, Capability.VIEW)
    if command.kind != "stability" or command.stability_document is None:
        raise WorkflowError("report_stability_scope", "请选择稳定性考察报告。")
    with flow.store.read() as conn:
        check_revision(conn, command.project, command.base_revision)
        pairs = _stability_selection(conn, command, command.slot_ids)
        snapshot = {"project": command.project, "entries": [{"display": a, "adopted": b} for a, b in pairs]}
        _freeze_stability_report(flow, conn, command, snapshot, actor)
    sources = snapshot["report_sources"]
    return {"base_revision": command.base_revision, "result_count": len(pairs),
            "samples": sources["samples"], "warnings": sources["warnings"]}


def create_report(flow,command,actor):
    require(actor,Capability.EXPORT)
    selected = command.slot_ids
    configs = []
    with flow.store.read() as conn:
        check_revision(conn,command.project,command.base_revision)
        if command.kind=='quick':
            if command.quick is None:
                raise WorkflowError('quick_required','请提供明确的快速对比范围。')
            if command.quick.base_revision!=command.base_revision:
                raise WorkflowError('stale_revision','快速对比与导出数据版本不同，请刷新。',409)
            from .quick_comparison import quick_compare
            view = quick_compare(conn,command.project,command.quick.model_copy(update={'include_cells':True,'group_id':None}))
            ids = [c['slot_id'] for c in view['cells']]
            if selected and (len(set(selected))!=len(selected) or not set(selected)<=set(ids)):
                raise WorkflowError('report_scope','所选结果不属于当前快速对比范围。',409)
            selected = selected or tuple(ids)
            if not selected:
                raise WorkflowError('empty_report','当前快速对比范围没有已提交结果。')
            configs = [view['study']]
        elif command.kind=='comparability':
            if not command.study_id:
                raise WorkflowError('study_required','请先选择已保存的可比研究。')
            modes = ('release','stability') if command.mode=='all' else (command.mode,)
            ids = []
            for mode in modes:
                view = compare(conn,command.project,command.study_id,StudyQuery(base_revision=command.base_revision,mode=mode))
                ids.extend(c['slot_id'] for c in view['cells'])
            configs = [{**view['study'],'pending_sample_count':len(view['pending_samples'])}]
            if selected and (len(set(selected))!=len(selected) or not set(selected)<=set(ids)):
                raise WorkflowError('report_scope','所选槽位不属于该研究与报告模式。',409)
            selected = selected or tuple(ids)
            if not selected:
                raise WorkflowError('empty_report','当前研究范围没有参与对比的已提交结果。')
        elif command.mode != 'all':
            raise WorkflowError('report_mode','检测台账报告请使用筛选条件确定范围。')
        report_slots = selected
        if command.stability_document is not None and command.kind == 'stability':
            report_slots = tuple(row['slot_id'] for row, _ in _stability_selection(conn, command, selected))
        request = ExportRequest(project=command.project,base_revision=command.base_revision,
                                slot_ids=report_slots,filters=command.quick.filters if command.kind=='quick' else command.filters)
        snapshot = create_snapshot(flow,conn,request)
        if command.stability_document is not None and command.kind == 'stability':
            _freeze_stability_report(flow, conn, command, snapshot, actor)
    if not snapshot['entries']:
        raise WorkflowError('empty_report','所选范围没有已提交结果。')
    if command.require_multi_batch:
        distinct_batches = {
            StabilityRecord.model_validate_json((e['adopted'] or e['display'])['record_json']).key.batch
            for e in snapshot['entries']
        }
        if len(distinct_batches) < 2:
            raise WorkflowError('min_two_batches', '多批次对比报告至少需要选择 2 个不同批号的样品。', 400)
    lang = command.stability_document.language if command.stability_document is not None else command.language
    snapshot['language'] = lang
    if command.stability_document is not None:
        if command.kind != 'stability':
            raise WorkflowError('report_stability_scope', '稳定性考察模板仅用于稳定性报告。')
        snapshot['stability_document'] = command.stability_document.model_dump(mode='json')
        snapshot['template_version'] = TEMPLATE
        snapshot['batches'] = list(snapshot['report_sources']['samples'])
    snapshot['comparison_studies'] = configs
    snapshot['axis'] = command.model_dump(include={'axis_mode','axis_min','axis_max'})
    snapshot['snapshot_id'] = digest({k:v for k,v in snapshot.items() if k!='snapshot_id'})
    export_id = uid('report')
    folder = flow.store.home / 'workflow-exports' / export_id
    folder.mkdir(parents=True)
    write_workbook(folder/'results.xlsx',snapshot)
    with flow.store.read() as conn:
        errors = verify_workbook(folder/'results.xlsx',snapshot,conn=conn)
    if errors:
        raise WorkflowError('report_verification','Excel反读失败：'+'; '.join(errors),409)
    charts = []
    if command.include_charts:
        groups = defaultdict(list)
        aligned = list(configs[0]['aligned_fields']) if configs else []
        # In quick multi-batch comparison, auto-align synthetic '原文未注明@...' per-sheet placeholders
        # across distinct batches so two batches of the same assay plot together on ONE overlay chart!
        if command.kind == 'quick' and configs:
            parsed_recs = [
                StabilityRecord.model_validate_json((e['adopted'] or e['display'])['record_json'])
                for e in snapshot['entries']
            ]
            if len({r.key.batch for r in parsed_recs}) >= 2:
                auto_added = []
                for fld in ('presentation', 'study_id'):
                    if fld in aligned:
                        continue
                    vals = {getattr(r.key, fld) for r in parsed_recs}
                    if len(vals) > 1 and all(isinstance(v, str) and v.startswith('原文未注明@') for v in vals):
                        aligned.append(fld)
                        auto_added.append(fld)
                if auto_added:
                    configs[0] = {
                        **configs[0],
                        'aligned_fields': aligned,
                        'alignment_reason': configs[0].get('alignment_reason') or '跨批次自动对齐未注明来源占位符（同条件合并趋势对比）',
                    }
                    snapshot['comparison_studies'] = configs
        for entry in snapshot['entries']:
            rec = StabilityRecord.model_validate_json((entry['adopted'] or entry['display'])['record_json'])
            scope = tuple('研究内显式对齐' if k in aligned else v for k,v in zip(SCOPE_FIELDS,analysis_scope(rec),strict=True))
            orientation = snapshot.get('worksheet_evidence', {}).get(entry['display']['slot_id'], {}).get('orientation', '')
            groups[digest([scope, orientation])].append((entry['display'],entry['adopted']))
        for gid,pairs in groups.items():
            sub = comparison_snapshot(command.project,command.base_revision,configs[0],pairs,snapshot['item_labels'],command) if configs else {
                **snapshot,'entries':[{'display':a,'adopted':b} for a,b in pairs]}
            data = chart_data(sub,aligned_fields=aligned)
            if data['points']:
                image = folder/f'{gid[:16]}.png'
                data = write_png(image,sub,aligned_fields=aligned,language=lang)
                charts.append((data['item_label'],image,data))
    writer = write_stability_matrix if command.stability_document is not None else write_document
    verification = writer(folder/'report.docx',snapshot,charts)
    (folder/'snapshot.json').write_text(encoded(snapshot),encoding='utf-8')
    files = {p.name:_sha(p) for p in folder.iterdir() if p.is_file()}
    (folder/'verification.json').write_text(encoded({'passed':True,**verification,'files':files}),encoding='utf-8')
    path = folder/'report.zip'
    with ZipFile(path,'w',ZIP_DEFLATED) as package:
        for p in folder.iterdir():
            if p != path and p.is_file():
                package.write(p,p.name)
    with flow.store.connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        check_revision(conn,command.project,command.base_revision)
        conn.execute('INSERT INTO workflow_exports(id,project,revision,path,sha256,snapshot_json,created_by) VALUES (?,?,?,?,?,?,?)',
                     (export_id,command.project,command.base_revision,str(path),_sha(path),encoded(snapshot),actor.id))
    return {'export_id':export_id,'project':command.project,'base_revision':command.base_revision,'state':'verified',
            'filename':'report.zip','download_url':f'/api/v1/reports/{export_id}/file',
            'word_download_url':f'/api/v1/reports/{export_id}/word','result_count':len(snapshot['entries']),
            'chart_count':len(charts),'snapshot_id':snapshot['snapshot_id']}

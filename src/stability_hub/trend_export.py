"""Conservative single-item PNG from a frozen result snapshot; no guessed points."""
import hashlib
import json
from pathlib import Path
from typing import Any

from .models import StabilityRecord, digest
from .workflow_common import WorkflowError,encoded


def freeze_plot_limits(conn, snapshot):
    records = {entry["display"]["slot_id"]: StabilityRecord.model_validate_json(
        (entry["adopted"] or entry["display"])["record_json"]) for entry in snapshot["entries"]}
    if not records:
        return {}
    limits = {}
    plans = {}
    for entry in conn.execute(
        """SELECT s.slot_id, w.id AS sheet_id, p.plan_json FROM business_worksheet_slots s
           JOIN business_worksheets w ON w.id=s.sheet_id
           JOIN business_worksheet_plans p ON p.sheet_id=w.id AND p.version=w.plan_version
           WHERE w.project=?""", (snapshot["project"],),
    ):
        record = records.get(entry["slot_id"])
        if record is None:
            continue
        if entry["sheet_id"] not in plans:
            plans[entry["sheet_id"]] = json.loads(entry["plan_json"])["rows"]
        row = next((row for row in plans[entry["sheet_id"]] if row["item_id"] == record.key.item
                    and row["method"] == record.key.method and row["method_version"] == record.key.method_version
                    and row["unit"] == record.result.unit), None)
        if row is None:
            continue
        criteria = [item for item in row.get("standards", []) if item.get("plot_limits")]
        if len(criteria) == 1:
            criterion = criteria[0]
            limits[entry["slot_id"]] = {**criterion["plot_limits"], "specification_id": criterion["specification_id"],
                                        "table": criterion["table"], "row": criterion["row"]}
    return limits


def analysis_scope(rec):
    return (rec.key.sample_type,rec.key.presentation,rec.key.study,rec.key.study_id,rec.key.condition,
            rec.key.item,rec.key.method,rec.key.method_version,rec.result.unit,
            'D' if rec.key.day is not None else 'M' if rec.key.month is not None else 'release',
            rec.key.purpose,rec.key.reporting_basis)


def _is_placeholder_scope_value(value: str | None) -> bool:
    text = (value or "").strip()
    return not text or text.startswith("原文未注明") or text in {"未注明", "not_reported"}


def chart_data(snapshot,view='adopted',axis=None,aligned_fields=()):
    records = [(entry[view] or entry['display'],
                StabilityRecord.model_validate_json((entry[view] or entry['display'])['record_json']),
                entry[view] is not None) for entry in snapshot['entries']]
    eff_aligned = set(aligned_fields)
    # Auto-align presentation / study_id when all records only carry synthetic '原文未注明@...' placeholders
    for field_name, idx in (('presentation', 1), ('study_id', 3)):
        if field_name not in eff_aligned:
            vals = {analysis_scope(rec)[idx] for _, rec, _ in records}
            if len(vals) > 1 and all(_is_placeholder_scope_value(v) for v in vals):
                eff_aligned.add(field_name)
    scopes = {tuple('研究内显式对齐' if field in eff_aligned else value for field,value in
                    zip(('sample_type','presentation','study','study_id','condition','item','method','method_version','unit','time_unit','purpose','reporting_basis'),analysis_scope(rec),strict=True)) for _,rec,_ in records}
    if len(scopes) != 1:
        raise WorkflowError('chart_scope','PNG须选择同一样品规格、条件、研究、检测项、方法/版本、单位和时间单位。')
    scope = next(iter(scopes))
    points,omitted = [],[]
    labels = dict(snapshot.get('series_labels', {}))
    sample_ids = {}
    for _, record, _ in records:
        sample_ids.setdefault(record.key.batch, set()).add(record.key.sample_id)
    for row, record, _ in records:
        key = record.key
        if len(sample_ids[key.batch]) > 1:
            labels.setdefault(row['slot_id'], f"{key.batch} · {key.sample_id or '历史样品'}")
    batches = sorted({labels.get(row['slot_id'],rec.key.batch) for row,rec,_ in records})
    for row,rec,has_value in records:
        point = {'version_id':row['id'] if has_value else None, 'slot_id':row['slot_id'],
                 'source_ids':[s['source_id'] for s in json.loads(row['source_json'])],
                 'batch':labels.get(row['slot_id'],rec.key.batch),'source_batch':rec.key.batch,'time':rec.key.time_label,'raw':rec.result.raw_text,
                 'unit':rec.result.unit,'state':row['state'],'comparator':rec.result.comparator,
                 'x':rec.key.day if rec.key.day is not None else rec.key.month if rec.key.month is not None else batches.index(labels.get(row['slot_id'],rec.key.batch))}
        if has_value and rec.result.status == 'numeric' and rec.result.comparator == 'eq' and row['state'] in {'confirmed','legacy'}:
            points.append({**point,'value':str(rec.result.value)})
        else:
            omitted.append({**point,'reason':'no adopted result' if not has_value else
                            'pending' if row['state']=='pending' else 'not an exact numeric result'})
    points.sort(key=lambda p:(p['batch'],p['x']))
    times = sorted({p['x'] for p in points+omitted})
    exact = {(p['batch'],p['x']):p for p in points}
    if len({(p['batch'],p['x']) for p in points+omitted}) != len(points+omitted):
        raise WorkflowError('chart_collision','同一曲线时间点存在多条身份结果，请分组核对；不能覆盖其中一条。',409)
    existing = {(p['batch'],p['x']):p for p in points+omitted}
    series = [{'batch':batch,'values':[{
        **existing.get((batch,x),{'x':x,'batch':batch,'reason':'missing received time point','slot_id':None}),
        'value':exact.get((batch,x),{}).get('value')} for x in times]} for batch in batches]
    selection_id = digest([snapshot['project'],snapshot['revision'],view,
                           sorted((e['display']['slot_id'],e['display']['id'],
                                   e['adopted']['id'] if e['adopted'] else None) for e in snapshot['entries'])])
    from .plot_axes import axis_range
    label = snapshot.get('item_labels',{}).get(scope[5],scope[5])
    options = axis or snapshot.get('axis', {})
    candidates = [snapshot.get("plot_limits", {}).get(p["slot_id"]) for p in points]
    limits = candidates[0] if candidates and candidates[0] and all(value == candidates[0] for value in candidates) else None
    bounds = [limits[k] for k in ("lower", "upper") if limits[k] is not None] if limits else []
    scale = axis_range([p['value'] for p in points] + bounds, label, scope[8],
                       options.get('axis_mode','overview'), options.get('axis_min'), options.get('axis_max'))
    return {'axis':scale,'aligned_fields':list(aligned_fields),'snapshot_id':snapshot['snapshot_id'],'project':snapshot['project'],'revision':snapshot['revision'],
            'selection_id':selection_id,'series':series,'times':times,
            'item_label':label,
            'unresolved_worksheet_count':len(snapshot.get('pending_source_regions',[])),
            'filters':snapshot['filters'],'view':view,'scope':scope,'points':points,'omitted':omitted,'batches':batches,
            'standard_limits':limits}


_OMITTED_REASON_ZH = {
    'no adopted result': '无正式采用结果',
    'pending': '待复核确认',
    'not an exact numeric result': '非精确数值结果',
    'missing received time point': '缺失该时间点',
}


_CHART_PALETTE = (
    "#1d4ed8",  # deep royal blue
    "#dc2626",  # crimson
    "#059669",  # emerald
    "#d97706",  # amber
    "#7c3aed",  # violet
    "#0891b2",  # cyan
    "#be185d",  # magenta
    "#4f46e5",  # indigo
)
_CHART_MARKERS = ("o", "s", "^", "D", "v", "P", "*", "X")


def write_png(path, snapshot, view='adopted', aligned_fields=(), *, language: str = 'bilingual'):
    import re
    import matplotlib
    matplotlib.use('Agg')
    from matplotlib import pyplot as plt
    from matplotlib.font_manager import FontProperties
    from .display_formatting import bilingual_label, translate_qc_text

    lang = language if language in {"zh", "en", "bilingual"} else "bilingual"
    data = chart_data(snapshot, view, aligned_fields=aligned_fields)
    if not data['points']:
        raise WorkflowError(
            'chart_no_numeric_points',
            '当前所选范围没有可绘制的精确数值结果（均为定性描述、N/A 或限度符号），无法生成数值趋势图；请改选定量数值检项。',
            422,
        )
    font_path = Path('C:/Windows/Fonts/msyh.ttc')
    font = FontProperties(fname=str(font_path), size=9.5) if font_path.exists() else FontProperties(size=9.5)
    title_font = FontProperties(fname=str(font_path), size=11, weight='bold') if font_path.exists() else FontProperties(size=11, weight='bold')
    sub_font = FontProperties(fname=str(font_path), size=8.8) if font_path.exists() else FontProperties(size=8.8)
    legend_font = FontProperties(fname=str(font_path), size=8.5) if font_path.exists() else FontProperties(size=8.5)
    note_font = FontProperties(fname=str(font_path), size=7.8) if font_path.exists() else FontProperties(size=7.8)

    sample, presentation, study, study_id, condition, item, method, version, unit, time_unit, purpose, reporting_basis = data['scope']
    fig, ax = plt.subplots(figsize=(11.2, 6.2), facecolor='white')
    fig.patch.set_edgecolor('#CBD5E1')
    fig.patch.set_linewidth(1.2)
    ax.set_facecolor('white')
    try:
        grouped = {series['batch']: series['values'] for series in data['series']}
        legend_labels: list[str] = []

        # Collect points per X coordinate so multi-batch annotations never collide vertically
        points_by_x: dict[Any, list[tuple[float, str, str]]] = {}
        for idx, (batch, points) in enumerate(grouped.items()):
            color = _CHART_PALETTE[idx % len(_CHART_PALETTE)]
            marker = _CHART_MARKERS[idx % len(_CHART_MARKERS)]
            ax.plot(
                [p['x'] for p in points],
                [float(p['value']) if p['value'] is not None else float('nan') for p in points],
                color=color,
                marker=marker,
                markerfacecolor=color,
                markeredgecolor='white',
                markeredgewidth=0.9,
                linewidth=2.2,
                markersize=6.8,
                linestyle='--' if '· 变更前 ·' in batch else '-',
                label=batch,
                zorder=4,
            )
            legend_labels.append(batch)
            for point in points:
                if point['value'] is not None:
                    points_by_x.setdefault(point['x'], []).append((float(point['value']), str(point['value']), color))

        # Smart anti-overlap annotations in detail mode (or <= 60 plotted points)
        if (data['axis']['mode'] == 'detail' or len(grouped) > 1) and len(data['points']) <= 60:
            y_lo_ann = float(data['axis']['min'])
            y_span = max(1e-9, float(data['axis']['max']) - y_lo_ann)
            for x_val, items_at_x in points_by_x.items():
                items_sorted = sorted(items_at_x, key=lambda t: t[0])
                n_here = len(items_sorted)
                placed_y: list[float] = []
                for idx_y, (yv, txt, col) in enumerate(items_sorted):
                    near_bottom = yv <= y_lo_ann + y_span * 0.045
                    if n_here == 2 and abs(items_sorted[1][0] - items_sorted[0][0]) < y_span * 0.065:
                        if near_bottom:
                            dy = 7 + idx_y * 11
                        else:
                            dy = -13 if idx_y == 0 else 8
                    else:
                        dy = 8
                        if placed_y and abs(yv - placed_y[-1]) < y_span * 0.055:
                            dy = (8 + 11 * idx_y) if near_bottom else (-13 if idx_y % 2 == 1 else 9 + 11 * (idx_y // 2))
                    placed_y.append(yv)
                    ax.annotate(
                        txt,
                        (x_val, yv),
                        xytext=(0, dy),
                        textcoords='offset points',
                        ha='center',
                        fontsize=7.6,
                        color=col,
                        fontproperties=note_font,
                        bbox={'boxstyle': 'round,pad=0.12', 'facecolor': 'white', 'edgecolor': 'none', 'alpha': 0.82},
                        zorder=5,
                    )

        method_label = method + ('/' + version if version != 'not_reported' else '')
        if data["standard_limits"]:
            lo_val = data["standard_limits"].get("lower")
            hi_val = data["standard_limits"].get("upper")
            if lo_val is not None and hi_val is not None:
                ax.axhspan(lo_val, hi_val, color='#10b981', alpha=0.06, zorder=1)
            for bound, zh_lbl, en_lbl in (("lower", "标准下限", "Lower Limit"), ("upper", "标准上限", "Upper Limit")):
                value = data["standard_limits"].get(bound)
                if value is not None:
                    lbl_txt = f"{zh_lbl}/{en_lbl}" if lang == "bilingual" else (en_lbl if lang == "en" else zh_lbl)
                    lim_label = f"{lbl_txt} ({value:g})"
                    ax.axhline(value, color="#dc2626", linestyle="--", linewidth=1.45, alpha=0.88, label=lim_label, zorder=3)
                    legend_labels.append(lim_label)

        study_zh = {'long_term': '长期', 'accelerated': '加速', 'stress': '影响因素', 'release': '放行'}.get(study, study)
        study_disp = bilingual_label(study_zh, lang, sep='/')
        item_disp = translate_qc_text(data['item_label'] or '', lang, sep=' / ').replace('\n', ' / ')
        status_disp = (
            'Adopted Value' if lang == 'en' else ('正式采用值 / Adopted' if lang == 'bilingual' else '正式采用值')
        ) if view == 'adopted' else (
            'Displayed Value' if lang == 'en' else ('展示值 / Displayed' if lang == 'bilingual' else '展示值')
        )
        # Avoid redundant method suffix when method is already part of item display label
        if method_label and method_label.lower() not in item_disp.lower() and method_label.lower() != 'not_reported':
            title = f"{data['project']} · {item_disp} ({method_label})"
        else:
            title = f"{data['project']} · {item_disp}"
        if len(title) > 78:
            title = title[:75] + '…'

        from .controlled_docx import detect_orientation_from_entries
        orient_disp = detect_orientation_from_entries(snapshot.get('entries', ()), snapshot, language=lang)

        def _clean_dim(value):
            s = str(value or '').strip()
            if not s or s.startswith('原文未注明') or s in {'未注明', 'not_reported', '研究内显式对齐'}:
                return ''
            return s

        sub_parts = [p for p in (sample, _clean_dim(presentation), study_disp, condition, orient_disp, f"{status_disp} (v{data['revision']})") if p]
        subtitle = " | ".join(sub_parts)
        if len(subtitle) > 125:
            subtitle = subtitle[:122] + '…'

        # Position Title and Subtitle explicitly in figure coordinates so they NEVER collide
        fig.text(0.5, 0.962, title, fontproperties=title_font, color='#0f172a', ha='center', va='top')
        fig.text(0.5, 0.902, subtitle, fontproperties=sub_font, color='#475569', ha='center', va='top')

        if unit:
            y_label = f"{item_disp[:24]} ({unit})" if len(item_disp) <= 24 else unit
        elif re.search(r'(?<![A-Za-z])pH(?![A-Za-z])', data['item_label'] or '', re.I):
            y_label = 'pH'
        else:
            y_label = 'Value' if lang == 'en' else ('数值 / Value' if lang == 'bilingual' else '数值')
        ax.set_ylabel(y_label, fontproperties=font, color='#1e293b')
        y_lo, y_hi = float(data['axis']['min']), float(data['axis']['max'])
        if y_lo == y_hi:
            pad_y = max(abs(y_lo) * 0.1, 0.5)
            y_lo, y_hi = y_lo - pad_y, y_hi + pad_y
        ax.set_ylim(y_lo, y_hi)

        if time_unit == 'D':
            x_label = bilingual_label('考察时间（天）', lang, sep=' / ')
        elif time_unit == 'M':
            x_label = bilingual_label('考察时间（月）', lang, sep=' / ')
        else:
            x_label = bilingual_label('批号', lang, sep=' / ')
        ax.set_xlabel(x_label, fontproperties=font, labelpad=6, color='#1e293b')

        if time_unit == 'release':
            ax.set_xticks(range(len(data['batches'])))
            ax.set_xticklabels(data['batches'], fontproperties=note_font, rotation=15 if len(data['batches']) > 4 else 0)
        else:
            times = sorted({p['x'] for p in data['points'] + data['omitted']})
            ax.set_xticks(times)
            if time_unit == 'M':
                ax.set_xticklabels([f"{int(t)}M" if lang == 'en' else f"{int(t)}月" if lang == 'zh' else f"{int(t)}M" for t in times], fontproperties=font)
            elif time_unit == 'D':
                ax.set_xticklabels([f"{int(t)}D" for t in times], fontproperties=font)
            if len(times) == 1:
                ax.set_xlim(times[0] - 0.5, times[0] + 0.5)

        # Clean publication-grade axes styling matching Intellective BIO PDF charts
        ax.spines['top'].set_visible(False)
        ax.spines['right'].set_visible(False)
        ax.spines['left'].set_color('#64748b')
        ax.spines['bottom'].set_color('#64748b')
        ax.tick_params(colors='#334155', labelsize=9.0)
        ax.grid(axis='y', alpha=0.4, linestyle='-', linewidth=0.6, color='#e2e8f0', zorder=0)
        ax.grid(axis='x', visible=False)

        if legend_labels:
            if len(legend_labels) <= 5:
                right_margin = 0.95
                top_margin = 0.775
                ax.legend(
                    prop=legend_font,
                    loc='lower center',
                    bbox_to_anchor=(0.5, 1.015),
                    ncol=min(4, len(legend_labels)),
                    frameon=False,
                    handlelength=2.4,
                    columnspacing=1.6,
                )
            else:
                max_lbl_len = max(len(lbl) for lbl in legend_labels)
                right_margin = 0.72 if max_lbl_len > 22 else 0.78
                top_margin = 0.825
                ax.legend(
                    prop=legend_font,
                    loc='upper left',
                    bbox_to_anchor=(1.02, 1.0),
                    borderaxespad=0.0,
                    frameon=True,
                    facecolor='white',
                    framealpha=0.95,
                    edgecolor='#e2e8f0',
                )
        else:
            right_margin = 0.95
            top_margin = 0.825

        if data['omitted']:
            notes = ['未绘入数值曲线（不按 0 处理）/ Omitted non-numeric points:'] if lang != 'en' else ['Omitted non-numeric points:']
            for p in data['omitted'][:6]:
                reason_zh = _OMITTED_REASON_ZH.get(p['reason'], p['reason'])
                raw_text = str(p['raw']).replace('\n', ' ')
                line = f"  · {p['batch']} {p['time']}: {raw_text} ({reason_zh})"
                if len(line) > 105:
                    line = line[:102] + '…'
                notes.append(line)
            if len(data['omitted']) > 6:
                notes.append(f"  ……共 {len(data['omitted'])} 条 / {len(data['omitted'])} total (see manifest JSON)")
            caption = '\n'.join(notes)
        else:
            caption = (
                'Note: Plotted using confirmed numeric results only; missing timepoints remain disconnected.'
                if lang == 'en'
                else '说明：仅绘制已确认精确数值结果；缺失时间点保持断线留白，不按 0 处理。 / Confirmed numeric values only; missing points stay disconnected.'
                if lang == 'bilingual'
                else '说明：仅绘制已确认的精确数值结果；缺失时间点保持断线留白，不按 0 处理。'
            )
        if data['unresolved_worksheet_count']:
            caption += f"\n另有 {data['unresolved_worksheet_count']} 张未完成解析的源工作表（未计入正式事实）。"

        caption_lines = len(caption.splitlines())
        bottom_margin = min(0.42, max(0.17, 0.115 + 0.028 * caption_lines))
        fig.subplots_adjust(left=0.09, right=right_margin, top=top_margin, bottom=bottom_margin)
        fig.text(0.03, 0.018, caption, fontproperties=note_font, va='bottom', ha='left', color='#475569')
        fig.savefig(path, dpi=200, facecolor='white', edgecolor=fig.patch.get_edgecolor(), metadata={'Description': encoded(data)})
    finally:
        plt.close(fig)
    from PIL import Image
    with Image.open(path) as img:
        img.verify()
    with Image.open(path) as img:
        if json.loads(img.info['Description']) != json.loads(encoded(data)):
            raise WorkflowError('image_verification_failed', 'PNG范围/快照元数据反读不一致。', 409)
    manifest = {**data, 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest()}
    Path(path).with_suffix('.json').write_text(encoded(manifest), encoding='utf-8')
    return manifest

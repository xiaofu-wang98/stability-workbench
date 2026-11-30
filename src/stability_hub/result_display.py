"""Read-only presentation of existing result decisions; no source reparse or repair."""
import json
from collections import defaultdict

from .models import StabilityRecord, digest
from .result_queries import selected_rows, cells_from_rows
from .trend_export import analysis_scope, chart_data, freeze_plot_limits
from .workflow_common import project_row, check_revision, WorkflowError


def _is_unreported_placeholder(value: str | None) -> bool:
    text = (value or "").strip()
    return not text or text.startswith("原文未注明") or text in {"未注明", "not_reported"}


def _extract_orientation(row: dict, record: StabilityRecord) -> str:
    """Detect upright/inverted/horizontal orientation from condition or Excel source section name."""
    texts = [record.key.condition or ""]
    try:
        for src in json.loads(row.get("source_json") or "[]"):
            raw = src.get("raw_json") or {}
            loc = raw.get("location") or {}
            fields = raw.get("fields") or {}
            if loc.get("section"):
                texts.append(str(loc["section"]))
            if fields.get("study_title"):
                texts.append(str(fields["study_title"]))
    except Exception:
        pass
    combined = " ".join(texts)
    low = combined.casefold()
    has_up = "正置" in combined or "upright" in low
    has_inv = "倒置" in combined or "inverted" in low
    has_hor = "平放" in combined or "horizontal" in low
    hits = [lbl for flag, lbl in ((has_up, "正置"), (has_inv, "倒置"), (has_hor, "平放")) if flag]
    return hits[0] if len(hits) == 1 else ""


def _display_scope(row: dict, record: StabilityRecord) -> tuple:
    scope = list(analysis_scope(record))
    # Merge synthetic per-sheet '原文未注明@upload_...' placeholders so multi-batch trends plot together
    if _is_unreported_placeholder(scope[1]):  # presentation
        scope[1] = ""
    if _is_unreported_placeholder(scope[3]):  # study_id
        scope[3] = ""
    # Always preserve storage orientation (正置/倒置/平放) so upright & inverted never collide
    orientation = _extract_orientation(row, record)
    return (*scope, orientation)


def grouped_results(conn, project, filters):
    pairs = selected_rows(conn, project, filters)
    groups = defaultdict(list)
    for display, adopted in pairs:
        row = adopted or display
        record = StabilityRecord.model_validate_json(row['record_json'])
        groups[digest(_display_scope(row, record))].append((display, adopted))
    return pairs, groups


def display_results(conn, project, filters):
    revision = project_row(conn, project)['revision']
    pairs, groups = grouped_results(conn, project, filters)
    config = json.loads(project_row(conn, project)['config_json'])
    labels = {i['id']: i['label'] for i in config.get('items', [])}
    analyses = []
    for gid, members in groups.items():
        first_row = members[0][1] or members[0][0]
        sample = StabilityRecord.model_validate_json(first_row['record_json'])
        orientation = _extract_orientation(first_row, sample)
        records = [StabilityRecord.model_validate_json((b or a)['record_json']) for a,b in members]
        numeric = sum(record.result.status == 'numeric' for record in records)
        exact = sum(b is not None and b['state'] in {'confirmed','legacy'} and record.result.status == 'numeric'
                    and record.result.comparator == 'eq' for record,(_a,b) in zip(records,members,strict=True))
        key_dump = sample.key.model_dump(mode='json')
        if orientation and orientation not in (key_dump.get('condition') or ''):
            key_dump['condition'] = f"{key_dump['condition']} · {orientation}" if key_dump.get('condition') else orientation
        key_dump['orientation'] = orientation
        numeric_batches = sorted({
            record.key.batch
            for record, (_a, b) in zip(records, members, strict=True)
            if b is not None and b['state'] in {'confirmed', 'legacy'}
            and record.result.status == 'numeric' and record.result.comparator == 'eq'
        })
        analyses.append({'id':gid, 'label':labels.get(sample.key.item,sample.key.item),
                         'key':key_dump, 'unit':sample.result.unit,
                         'time_unit':analysis_scope(sample)[9], 'numeric_count':numeric, 'exact_numeric_count':exact,
                         'slot_ids':[a['slot_id'] for a,b in members],
                         'batches':sorted({StabilityRecord.model_validate_json(a['record_json']).key.batch for a,b in members}),
                         'numeric_batches':numeric_batches})
    cells = [c.model_dump(mode='json') for c in cells_from_rows(pairs)]
    for cell,(a,_b) in zip(cells,pairs,strict=True):
        record = StabilityRecord.model_validate_json(a['record_json'])
        cell.update(unit=record.result.unit, standards=[s.model_dump(mode='json') for s in record.standards])
    return {'project':project, 'base_revision':revision, 'total':len(pairs),
            'cells':cells,
            'analysis_groups':analyses, 'item_labels':labels}


def trend_results(conn, project, filters, *, group_id, revision, batches=(), axis=None):
    check_revision(conn, project, revision)
    _, groups = grouped_results(conn, project, filters)
    members = groups.get(group_id)
    if members is None:
        raise WorkflowError('chart_group_changed', '所选检测身份已不在当前范围，请重新选择。', 409)
    available = {StabilityRecord.model_validate_json(a['record_json']).key.batch for a,b in members}
    if not batches or len(set(batches)) != len(batches) or not set(batches) <= available:
        raise WorkflowError('chart_batch_scope', '请明确选择该检测身份下的有效批次。', 422)
    members = [(a,b) for a,b in members if StabilityRecord.model_validate_json(a['record_json']).key.batch in batches]
    snapshot = {'project':project,'revision':revision,'filters':filters.model_dump(),
                'entries':[{'display':dict(a),'adopted':dict(b) if b else None} for a,b in members]}
    if limits := freeze_plot_limits(conn, snapshot):
        snapshot['plot_limits'] = limits
    snapshot['snapshot_id'] = digest(snapshot)
    return chart_data(snapshot, axis=axis)

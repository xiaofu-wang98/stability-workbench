"""Project the existing authoritative blockers onto physical, actionable source tasks."""

import json
import re
from collections import defaultdict

from .models import Location, digest
from .review_issues import issue_groups
from .v5_contracts import ReviewTask

FIELD_LABELS = {
    "sample_type": "样品类型",
    "purpose": "用途",
    "test_item": "检测项",
    "batch": "批号",
    "presentation": "规格",
    "study": "研究类型",
    "study_id": "研究编号",
    "condition": "条件",
    "time_point": "时间点",
    "method": "方法",
    "unit": "单位",
    "result": "结果",
    "criterion": "标准",
    "subresult": "子结果",
}


def project_tasks(preview, flights, sheets):
    """No qualification is calculated here: cover every preflight reference instead."""
    tasks = {}
    by_candidate = defaultdict(list)
    candidates = {c.id: c for c in preview.candidates}
    for group in issue_groups(preview):
        locations = tuple(
            Location(format="xlsx", section=s, row=r, column=c) for s, r, c in group["evidence"]
        )
        proposal = group.get("proposal", {})
        if group['code'] == 'source_comment' and any(
            i.source_kind == 'system_hint' and i.detail == group['detail']
            for m in group['members'] for i in candidates[m['candidate_id']].issues
        ):
            proposal = {**proposal, 'source_kind': 'system_hint'}
        members = tuple(group["members"])
        exception = None
        if proposal and proposal.get("eligible"):
            if proposal.get("role") == "result" and any(
                any(i.code == "source_comment" for i in candidates[m["candidate_id"]].issues) for m in members
            ):
                exception = "该结果同时有未核对批注，请先明确批注与新值的关系"
        elif proposal and 'guidance' not in proposal:
            exception = proposal.get("reason")
        batch_key = digest(
            [
                group["code"],
                group["fields"],
                proposal.get("kind"),
                proposal.get("role"),
                proposal.get("operation"),
            ]
        )
        task = ReviewTask(
            id=group["id"],
            code=group["code"],
            section=locations[0].section,
            fields=group["fields"],
            evidence=locations,
            members=members,
            detail=group["detail"],
            actions=group["actions"],
            proposal=proposal,
            exception=exception,
            batch_key=batch_key,
            base_revision=preview.base_revision,
        )
        tasks[task.id] = task
        for member in members:
            by_candidate[member["candidate_id"]].append(task.id)
    collisions = defaultdict(list)
    for c in preview.candidates:
        if c.lifecycle == "draft" and c.issue_code == "ambiguous_file_slot":
            collisions[c.record.key.slot_id if c.record else c.id].append(c)
    for slot, scope in collisions.items():
        tid = digest([preview.preview_id, "collision", slot])
        task = ReviewTask(
            id=tid,
            code="collision",
            section=scope[0].location.section,
            fields=("test_item", "method", "time_point", "batch", "presentation"),
            evidence=tuple(c.location for c in scope),
            members=tuple({"candidate_id": c.id, "candidate_revision": c.candidate_revision} for c in scope),
            detail="这些来源解释成同一检测身份和时间点。请对照原表，修正身份或明确哪条来源不采用；不自动取最后值。",
            actions=("edit", "structure", "decision"),
            base_revision=preview.base_revision,
        )
        tasks[tid] = task
        for c in scope:
            by_candidate[c.id].append(tid)
    for c in preview.candidates:
        explained = {i.code for i in c.issues}
        if (
            c.lifecycle != "draft"
            or c.status != "needs_review"
            or c.issue_code in explained
            or c.issue_code == "ambiguous_file_slot"
        ):
            continue
        if c.issue_code in {"deleted_source", "source_revision"} and "source_revision" in explained:
            continue
        if c.issue_code == "unsupported_structure" and "structure" in explained:
            continue
        fields = tuple(k for k, label in FIELD_LABELS.items() if label in c.detail) or (
            "test_item",
            "sample_type",
            "batch",
            "time_point",
        )
        origins = []
        for field in fields:
            origin = c.evidence.get(field)
            if origin is None and field in {'sample_type', 'purpose', 'study'}:
                origin = c.evidence.get('study_title') or c.evidence.get('batch')
            origins.append(origin or c.location)
        # The batch header is also a scope anchor: a shared page title does not
        # license changing another batch block with an independently missing field.
        if c.evidence.get('batch'):
            origins.append(c.evidence['batch'])
        evidence = tuple(dict.fromkeys(origins))
        effective = tuple(c.corrections.get(k, c.interpreted_fields.get(k, "")) for k in fields)
        tid = digest(
            [
                preview.preview_id,
                "interpretation",
                fields,
                [e.model_dump() for e in evidence],
                effective,
                c.issue_code,
                c.detail,
            ]
        )
        member = {"candidate_id": c.id, "candidate_revision": c.candidate_revision}
        old = tasks.get(tid)
        tasks[tid] = ReviewTask(
            id=tid,
            code="identity",
            section=c.location.section,
            fields=fields,
            evidence=evidence,
            members=(*old.members, member) if old else (member,),
            detail=c.detail,
            actions=("edit", "structure"),
            batch_key=digest(["identity", fields]),
            diagnostics=(
                *(old.diagnostics if old else ()),
                {
                    "candidate_id": c.id,
                    "code": c.issue_code,
                    "detail": c.detail,
                    "basis": "same physical field origins and effective interpretation; never text-only",
                },
            ),
            base_revision=preview.base_revision,
        )
        by_candidate[c.id].append(tid)
    from .review_suggestions import compose, compose_layout

    tasks = compose_layout(tasks, candidates, sheets, preview.preview_id)
    tasks = compose(tasks, candidates, preview.preview_id, preview.base_revision)
    by_candidate = defaultdict(list)
    for task in tasks.values():
        for member in task.members:
            if member.get("candidate_id") and task.id not in by_candidate[member["candidate_id"]]:
                by_candidate[member["candidate_id"]].append(task.id)
    regions = {r["id"]: (s, r) for s in sheets for r in s["regions"]}
    blocker_tasks = {}
    for flight in flights:
        for blocker in (*flight.unresolved, *("approval:" + cid for cid in flight.review_required)):
            kind, _, subject = blocker.partition(":")
            if kind == "candidate" and by_candidate[subject]:
                ids = by_candidate[subject]
            else:
                c = candidates.get(subject)
                if kind in {"region", "unprojected_region"}:
                    sheet, region = regions[subject]
                    tid = digest([preview.preview_id, kind, subject])
                    location = []
                    from openpyxl.utils.cell import coordinate_from_string, column_index_from_string
                    from openpyxl.utils.exceptions import CellCoordinatesException

                    for coordinate in region["coordinates"]:
                        try:
                            col, row = coordinate_from_string(coordinate)
                            location.append(
                                Location(
                                    format="xlsx",
                                    section=sheet["section"],
                                    row=row,
                                    column=column_index_from_string(col),
                                )
                            )
                        except (ValueError, CellCoordinatesException):
                            pass
                    region_proposal = (
                        {
                            "eligible": True,
                            "operation": "classify",
                            "role": "auxiliary",
                            "reason": "确认该表外非结果区域为辅助用途（auxiliary）· 不入库",
                        }
                        if kind == "region" and region.get("role") == "unclassified"
                        else {}
                    )
                    task = ReviewTask(
                        id=tid,
                        code="region",
                        section=sheet["section"],
                        evidence=tuple(location),
                        detail="请核对这些来源格/对象的用途；含检测结果时应补录或重新解释区域，不能作为备注跳过。",
                        members=({"region_id": subject, "coordinates": region["coordinates"]},),
                        actions=("region_parse", "manual")
                        if kind == "unprojected_region"
                        else ("classify", "region_parse", "manual"),
                        proposal=region_proposal,
                        base_revision=preview.base_revision,
                    )
                elif c:
                    code = (
                        "approval"
                        if kind == "approval"
                        else "history"
                        if kind in {"missing_intent", "stale_decision", "previous_changed"}
                        else "identity"
                    )
                    fields = (
                        tuple(k for k, label in FIELD_LABELS.items() if label in c.detail)
                        if code == "identity"
                        else ()
                    )
                    fields = (
                        fields or ("test_item", "sample_type", "batch", "time_point")
                        if code == "identity"
                        else fields
                    )
                    tid = digest([preview.preview_id, kind, c.id, c.issue_code])
                    same_value_prev = (
                        flight.previous_versions.get(c.id)
                        if code == "history" and c.status == "same_value"
                        else None
                    )
                    history_proposal = (
                        {
                            "eligible": True,
                            "operation": "repeat_source",
                            "previous_version_id": same_value_prev,
                            "reason": "与库内已采用值严格一致，可批量登记为同值重复来源佐证",
                        }
                        if same_value_prev
                        else {}
                    )
                    task = ReviewTask(
                        id=tid,
                        code=code,
                        section=c.location.section,
                        fields=fields,
                        evidence=tuple(c.evidence[k] for k in fields if k in c.evidence) or (c.location,),
                        members=({"candidate_id": c.id, "candidate_revision": c.candidate_revision},),
                        detail=c.detail
                        if code == "identity"
                        else "草稿决定须必要权限批准，正式值保持不变。"
                        if code == "approval"
                        else "与库内历史采用值完全一致，可登记为同值重复来源佐证，或单独查看历史版本。"
                        if same_value_prev
                        else "请核对当前历史版本，选择保留旧值、更正或独立复测。",
                        actions=("approve",)
                        if code == "approval"
                        else ("repeat_source", "decision")
                        if same_value_prev
                        else ("decision",)
                        if code == "history"
                        else ("edit", "structure"),
                        proposal=history_proposal,
                        batch_key="repeat_source" if same_value_prev else (digest(["identity", fields]) if code == "identity" else None),
                        base_revision=preview.base_revision,
                    )
                else:
                    tid = digest([preview.preview_id, flight.section, blocker])
                    task = ReviewTask(
                        id=tid,
                        code="receipt" if kind == "not_received" else "unresolved",
                        section=flight.section,
                        detail="该来源尚未接收，请保存来源后继续核对。"
                        if kind == "not_received"
                        else "当前资格依据发生变化，请刷新并核对本表来源。",
                        actions=("receive",) if kind == "not_received" else ("refresh",),
                        base_revision=preview.base_revision,
                    )
                tasks[task.id] = task
                ids = [task.id]
            blocker_tasks[flight.section + "|" + blocker] = ids
            for tid in ids:
                task = tasks[tid]
                tasks[tid] = task.model_copy(
                    update={
                        "blockers": tuple(dict.fromkeys((*task.blockers, flight.section + "|" + blocker)))
                    }
                )
    from .review_guidance import guide_tasks
    guide_tasks(tasks, candidates)
    return list(tasks.values()), blocker_tasks


def saved_changes(conn, upload, preview):
    """Count effective source-field changes, not affected results or save events."""
    changes = {}
    candidates = {c.id: c for c in preview.candidates}
    undone = {
        json.loads(r[0])["batch_id"]
        for r in conn.execute(
            "SELECT detail_json FROM workflow_events WHERE subject_id=? AND action='undo_review_batch'",
            (upload["id"],),
        )
    }
    for c in preview.candidates:
        for field, value in c.corrections.items():
            if value == c.raw_fields.get(field, ""):
                continue
            loc = c.evidence.get(field, c.location)
            key = (loc.section, loc.row, loc.column, field)
            changes[key] = {
                "section": loc.section,
                "row": loc.row,
                "column": loc.column,
                "field": field,
                "before": c.raw_fields.get(field, ""),
                "after": value,
                "candidate_ids": [],
                "reason": "",
            }
    # Exclusion is an effective draft decision too, even without a field edit.
    # Mark the item origin only when its entire source scope is withdrawn.
    superseded = {
        r[0]
        for r in conn.execute(
            "SELECT subject_id FROM workflow_events WHERE project=? AND action IN ('split_source','supersede_projection')",
            (upload["project"],),
        )
    }
    # Index physical item origins once. Comparing Location models inside a full
    # candidate scan for every withdrawn result made this path quadratic.
    origin_scopes = defaultdict(list)
    for c in preview.candidates:
        if c.id not in superseded and c.raw_fields.get("result", "").strip():
            origin = c.evidence.get("test_item", c.location)
            origin_scopes[(origin.format, origin.section, origin.row, origin.column)].append(c)
    whole_origins = {
        key for key, scope in origin_scopes.items()
        if all(c.lifecycle == "withdrawn" for c in scope)
    }
    for c in preview.candidates:
        if c.lifecycle != "withdrawn" or c.id in superseded:
            continue
        origin = c.evidence.get("test_item", c.location)
        whole = (origin.format, origin.section, origin.row, origin.column) in whole_origins
        loc = origin if whole else c.location
        key = (loc.section, loc.row, loc.column, "source_decision")
        changes.setdefault(
            key,
            {
                "section": loc.section,
                "row": loc.row,
                "column": loc.column,
                "field": "source_decision",
                "before": c.raw_fields.get("test_item", "") if whole else c.raw_fields.get("result", ""),
                "after": "本次不采用；原文和历史正式值保留",
                "candidate_ids": [],
                "reason": "已保存的明确草稿范围决定",
            },
        )
        if c.id not in changes[key]["candidate_ids"]:
            changes[key]["candidate_ids"].append(c.id)
    raw_rows = {
        r["id"]: r["raw_json"]
        for r in conn.execute(
            "SELECT id,raw_json FROM workflow_candidates WHERE upload_id=?", (upload["id"],)
        )
    }
    for row in conn.execute(
        "SELECT e.subject_id,e.reason,e.detail_json FROM workflow_events e JOIN workflow_candidates c ON e.subject_id=c.id WHERE c.upload_id=? AND e.action='resolve_issue' ORDER BY e.sequence",
        (upload["id"],),
    ):
        data = json.loads(row["detail_json"])
        if data.get("batch_id") in undone:
            continue
        c = candidates[row["subject_id"]]
        from .models import RawObservation
        from .review_issues import source_issues

        raw = RawObservation.model_validate_json(raw_rows[c.id])
        issue = next((i for i in source_issues(c.id, raw) if i.id == data["issue_id"]), None)
        if issue:
            # Acknowledging evidence does not turn system interpretation into a human edit.
            for field in data.get('fields', {}):
                loc = c.evidence.get(field, c.location)
                key = (loc.section, loc.row, loc.column, field)
                after = c.corrections.get(field, c.interpreted_fields.get(field, c.raw_fields.get(field, "")))
                if after == c.raw_fields.get(field, ""):
                    continue
                changes.setdefault(
                    key,
                    {
                        "section": loc.section,
                        "row": loc.row,
                        "column": loc.column,
                        "field": field,
                        "before": c.raw_fields.get(field, ""),
                        "after": after,
                        "candidate_ids": [],
                    },
                )
                changes[key]["reason"] = row["reason"]
    projections = {}
    for e in conn.execute("SELECT subject_id,reason,detail_json FROM workflow_events WHERE project=? AND action='standard_projection' ORDER BY sequence",(upload['project'],)):
        c=candidates.get(e['subject_id'])
        if c is None or c.lifecycle=='withdrawn':
            continue
        key=(c.location.section,c.location.row,c.location.column,'reporting_basis')
        change=projections.setdefault(key,{'section':c.location.section,'row':c.location.row,'column':c.location.column,
            'field':'reporting_basis','before':c.raw_fields.get('result',''),'after':'','candidate_ids':[],'reason':e['reason']})
        change['candidate_ids'].append(c.id)
        change['after'] += (c.interpreted_fields.get('reporting_basis','')+'：'+c.interpreted_fields.get('result','')+'；')
    changes.update(projections)
    field_members = defaultdict(list)
    for field in {change['field'] for change in changes.values()}:
        for c in preview.candidates:
            loc = c.evidence.get(field, c.location)
            field_members[(loc.section, loc.row, loc.column, field)].append(c.id)
    for key, change in changes.items():
        known = set(change['candidate_ids'])
        change['candidate_ids'].extend(cid for cid in field_members[key] if cid not in known)
    return list(changes.values())


def checked_sources(conn, upload, preview):
    """Human acknowledgements remain visible without inventing field edits."""
    if preview is None:
        return []
    from .review_issues import source_issues
    from .models import RawObservation
    candidates = {c.id: c for c in preview.candidates}
    undone = {json.loads(r[0])['batch_id'] for r in conn.execute(
        "SELECT detail_json FROM workflow_events WHERE subject_id=? AND action='undo_review_batch'", (upload['id'],))}
    restored = {r[0]: r[1] for r in conn.execute(
        "SELECT e.subject_id,MAX(e.sequence) FROM workflow_events e JOIN workflow_candidates c ON c.id=e.subject_id WHERE c.upload_id=? AND e.action='restore_draft' GROUP BY e.subject_id", (upload['id'],))}
    checks = {}
    for row in conn.execute(
        "SELECT e.subject_id,e.sequence,e.reason,e.detail_json,c.raw_json FROM workflow_events e JOIN workflow_candidates c ON c.id=e.subject_id WHERE c.upload_id=? AND e.action='resolve_issue' ORDER BY e.sequence", (upload['id'],)):
        data = json.loads(row['detail_json'])
        if (data.get('action') not in {'keep_body', 'keep_single'} or data.get('fields') or data.get('batch_id') in undone
                or row['sequence'] <= restored.get(row['subject_id'], 0)):
            continue
        c = candidates[row['subject_id']]
        raw = RawObservation.model_validate_json(row['raw_json'])
        issue = next((i for i in source_issues(c.id, raw) if i.id == data['issue_id']), None)
        evidence = issue.evidence if issue else ()
        if data['action'] == 'keep_single':
            evidence = (c.location,)
        if not evidence:
            for hint in raw.system_hints:
                origin = Location.model_validate(hint['source'])
                if digest([c.id, 'source_comment', hint['text'], [origin.model_dump()]]) == data['issue_id']:
                    evidence = (origin,)
                    break
        evidence = evidence or (c.location,)
        key = tuple((e.section, e.row, e.column) for e in evidence)
        layout = data['action'] == 'keep_single'
        if layout:
            key = ('layout', c.location.section, c.logical_row or c.location.row,
                   *(c.evidence.get(k) for k in ('batch', 'test_item', 'method', 'criterion')))
        check = checks.setdefault(key, {'kind': 'checked_layout' if layout else 'checked_original',
            'label': '人工核对排版，沿用各处现有结果' if layout else '人工核对保留',
            'section': evidence[0].section, 'evidence': [e.model_dump(mode='json') for e in evidence],
            'candidate_ids': [], 'reason': row['reason'], 'identity_pending': False})
        if c.id not in check['candidate_ids']:
            check['candidate_ids'].append(c.id)
        for e in evidence:
            loc = e.model_dump(mode='json')
            if loc not in check['evidence']:
                check['evidence'].append(loc)
        check['identity_pending'] |= any(i.code in {'identity_conflict', 'method_conflict'} for i in c.issues)
    return list(checks.values())


def count_resolved_decisions(conn, upload, preview, sheets, changes, checks=None):
    """Count distinct resolved source decision nodes per section.

    A single source decision affecting multiple fields (e.g. criterion + subresult)
    or multiple timepoints counts as 1 resolved decision.
    Region classifications and structure resolutions also count toward resolved decisions.
    """
    resolved_by_section = defaultdict(set)
    for check in checked_sources(conn, upload, preview) if checks is None else checks:
        if check['kind'] == 'checked_layout':
            resolved_by_section[check['section']].add(('layout', tuple(check['candidate_ids'])))
            continue
        for e in check['evidence']:
            resolved_by_section[e['section']].add(('source_decision', e['section'], e['row'], e['column']))
    for c in changes:
        sec = c["section"]
        field = c.get("field", "")
        key = ("source_decision", sec, c["row"], c["column"] if field != "source_decision" else 0)
        resolved_by_section[sec].add(key)

    for sheet in sheets:
        sec = sheet["section"]
        for r in sheet.get("regions", []):
            if r.get("role") and r["role"] != "unclassified":
                if "classify_region" in str(r.get("basis", "")) or r.get("revision", 1) > 1:
                    resolved_by_section[sec].add(("region", sec, r["id"]))

    for row in conn.execute(
        "SELECT detail_json FROM workflow_events WHERE subject_id=? AND action='classify_region' ORDER BY sequence",
        (upload["id"],),
    ):
        data = json.loads(row[0])
        rid = data.get("region_id")
        for sheet in sheets:
            if any(r["id"] == rid for r in sheet.get("regions", [])):
                resolved_by_section[sheet["section"]].add(("region", sheet["section"], rid))

    for row in conn.execute(
        "SELECT detail_json FROM workflow_events WHERE subject_id=? AND action='resolve_structure' ORDER BY sequence",
        (upload["id"],),
    ):
        data = json.loads(row[0])
        sec = data.get("section")
        coord = data.get("coordinate")
        if sec and coord:
            resolved_by_section[sec].add(("structure", sec, coord))

    return {sheet["section"]: len(resolved_by_section[sheet["section"]]) for sheet in sheets}


def worksheet_states(preview, flights, sheets, tasks, changes, resolved_counts=None):
    resolved_counts = resolved_counts or {}
    states = []
    for sheet in sheets:
        section = sheet["section"]
        flight = next(f for f in flights if f.section == section)
        scope = [c for c in preview.candidates if c.location.section == section]
        relevant = [t for t in tasks if any(b.startswith(section + "|") for b in t.blockers)]
        field_changes_count = sum(c["section"] == section for c in changes)
        resolved_count = resolved_counts.get(section, field_changes_count)
        states.append(
            {
                "section": section,
                "hidden": sheet["hidden"],
                "state": flight.state,
                "source_only": not scope,
                "saved_changes": resolved_count,
                "remaining_tasks": len(relevant),
                "affected_results": len(
                    {m["candidate_id"] for t in relevant for m in t.members if "candidate_id" in m}
                ),
                "approval_count": len(flight.review_required),
                "can_commit": flight.can_commit,
                "diagnostics": {
                    "field_changes": field_changes_count,
                    "raw_blockers": len(flight.unresolved) + len(flight.review_required),
                },
            }
        )
    return states


def enrich_sheet_preflight(conn, upload, preview, view, physical_sheets=None, tasks=None, resolved_counts=None):
    if physical_sheets is None:
        from .worksheet_regions import coverage
        physical_sheets = coverage(conn, upload)
    if tasks is None:
        tasks, _ = project_tasks(preview, [view], physical_sheets)
    if resolved_counts is None:
        changes = saved_changes(conn, upload, preview)
        resolved_counts = count_resolved_decisions(conn, upload, preview, physical_sheets, changes)
    relevant = [t for t in tasks if any(b.startswith(view.section + "|") for b in t.blockers)]
    return view.model_copy(
        update={
            'pending_decision_count': len(relevant),
            'resolved_decision_count': resolved_counts.get(view.section, 0),
            'affected_result_count': len({m["candidate_id"] for t in relevant for m in t.members if "candidate_id" in m}),
        }
    )


def blocker_index(flight, tasks):
    index = defaultdict(list)
    prefix = flight.section + "|"
    for task in tasks:
        for blocker in task.blockers:
            if blocker.startswith(prefix):
                index[blocker[len(prefix):]].append(task)
    return {ref: index[ref] for ref in (
        *flight.unresolved, *("approval:" + cid for cid in flight.review_required)
    )}


def blocker_category(reference, task):
    return "unprojected_region" if reference.startswith("unprojected_region:") else task.code


def blocker_summary(index):
    categories = defaultdict(lambda: {"references": set(), "tasks": set(), "candidates": set()})
    tasks, affected, receipt = set(), set(), 0
    for reference, matching in index.items():
        kind, _, identifier = reference.partition(":")
        if kind == "not_received":
            receipt += bool(identifier)
            continue
        for task in matching:
            entry = categories[blocker_category(reference, task)]
            entry["references"].add(reference)
            entry["tasks"].add(task.id)
            candidates = {m["candidate_id"] for m in task.members if "candidate_id" in m}
            entry["candidates"].update(candidates)
            affected.update(candidates)
            tasks.add(task.id)
    return {"unreceived_candidates": receipt, "pending_receipt": "not_received" in index,
            "tasks": len(tasks), "affected_candidates": len(affected),
            "categories": {code: {key: len(values) for key, values in counts.items()}
                           for code, counts in categories.items()}}


_WORKBOOK_CELL_CACHE = {}


def get_sheet_cells_snapshot(path, source_hash: str, section: str):
    import hashlib
    from openpyxl import load_workbook
    from pathlib import Path
    from .workflow_common import WorkflowError

    path = Path(path)
    stat = path.stat()
    cache_key = (str(path.resolve()), source_hash, section)
    cached = _WORKBOOK_CELL_CACHE.get(cache_key)
    if cached is not None and cached["mtime_ns"] == stat.st_mtime_ns and cached["size"] == stat.st_size:
        return cached["cells"]

    file_bytes = path.read_bytes()
    if hashlib.sha256(file_bytes).hexdigest() != source_hash:
        raise WorkflowError("source_changed", "冻结 Excel 校验失败，无法核对原格。", 409)

    book = load_workbook(path, read_only=False, rich_text=True)
    try:
        sheet = book[section]
        cells = {}
        for row in sheet.iter_rows():
            for cell in row:
                if cell.value is not None or cell.comment:
                    cells[cell.coordinate] = (
                        str(cell.value) if cell.value is not None else "",
                        cell.comment.text if cell.comment else "",
                    )
        if len(_WORKBOOK_CELL_CACHE) >= 32:
            _WORKBOOK_CELL_CACHE.pop(next(iter(_WORKBOOK_CELL_CACHE)))
        _WORKBOOK_CELL_CACHE[cache_key] = {
            "mtime_ns": stat.st_mtime_ns,
            "size": stat.st_size,
            "cells": cells,
        }
        return cells
    finally:
        book.close()


def blocker_cards(conn, upload, preview, flight, sheets, tasks, *, index=None, references=None):
    """Expose each preflight reference once, even when several share a decision."""
    from openpyxl.utils import get_column_letter
    from pathlib import Path

    index = blocker_index(flight, tasks) if index is None else index
    candidates = {candidate.id: candidate for candidate in preview.candidates}
    regions = {region["id"]: region for sheet in sheets if sheet["section"] == flight.section
               for region in sheet["regions"]}
    references = list(index) if references is None else references
    if not references:
        return []
    path = Path(conn.execute("SELECT stored_path FROM documents WHERE sha256=?", (upload["source_hash"],)).fetchone()[0])
    cells_snapshot = get_sheet_cells_snapshot(path, upload["source_hash"], flight.section)
    cards = []
    for reference in references:
        kind, _, subject = reference.partition(":")
        matching = index[reference]
        candidate = candidates.get(subject)
        region = regions.get(subject)
        coordinates = list(region["coordinates"]) if region else []
        for location in [*(loc for task in matching for loc in task.evidence),
                         *([candidate.location] if candidate else [])]:
            if location.section == flight.section:
                coordinates.append(get_column_letter(location.column) + str(location.row))
        originals = []
        for coordinate in dict.fromkeys(coordinates):
            if ":" in coordinate:
                originals.append({"coordinate": coordinate, "text": "原件嵌入对象，请打开原件查看。"})
                continue
            text, comment = cells_snapshot.get(coordinate, ("", ""))
            originals.append({"coordinate": coordinate, "text": text, "comment": comment})
        cards.append({"id": reference, "kind": kind, "section": flight.section, "cells": originals,
                      "candidate_id": candidate.id if candidate else None, "tasks": matching,
                      "region_summary": region.get("summary") or region.get("basis", "") if region else ""})
    return cards


_STRUCTURED_DETAIL = '原格有待核对的结构信息，请打开来源任务。'

_CODE_TITLES = {
    'identity_conflict': '双语身份冲突', 'method_conflict': '方法中英冲突',
    'source_revision': '划线修订待核对', 'source_comment': '批注／说明待核对',
    'identity': '样品身份待核对', 'identity_ambiguity': '多重身份待核对',
    'structure': '排版结构待核对', 'formula_result': '公式结果待核对',
    'collision': '来源身份重复', 'region': '来源区域待核对', 'unprojected_region': '未投影区域待核对',
    'approval': '草稿决定待复核', 'history': '历史版本待处置', 'row_exclusion': '整行不采用建议',
    'unresolved': '资格依据已变化', 'receipt': '来源待接收',
}


def _source_revision(detail):
    """Mirror sourceReviewText.ts#sourceRevision: a JSON object with a segments array."""
    if not isinstance(detail, str) or not detail.lstrip().startswith('{'):
        return None
    try:
        revision = json.loads(detail)
    except ValueError:
        return None
    if isinstance(revision, dict) and isinstance(revision.get('segments'), list):
        return revision
    return None


def _revision_text(revision):
    """Mirror sourceReviewText.ts#sourceReviewText for one parsed revision.

    ``deleted_word`` is a boolean flag for an explicit “删／删除” marker, never the
    struck text. Struck text always comes from ``segments`` with ``struck: true``.
    """
    deleted = '、'.join(
        text for text in (str(segment.get('text') or '').strip()
                          for segment in revision.get('segments') or []
                          if isinstance(segment, dict) and segment.get('struck'))
        if text)
    if revision.get('deleted_word'):
        return '原件明确标记为“删／删除”。请核对删除依据或另有依据的正确结果。'
    active = str(revision.get('active_text') or '').strip()
    if revision.get('all_deleted') or not active:
        return ((f'原值 {deleted} 已全部划除。' if deleted else '原格内容已全部划除。')
                + '当前无有效保留值，请核对结果归属。')
    return '原格部分划线。未划线正文：' + active + (f'。已划除：{deleted}' if deleted else '') + '。请对照原件核对。'


def _readable_task_detail(detail: str, revision=None) -> str:
    """Same contract as sourceReviewText.ts; unstructured details stay verbatim."""
    detail = detail or ''
    revision = revision if revision is not None else _source_revision(detail)
    if revision is None:
        return _STRUCTURED_DETAIL if detail.lstrip().startswith('{') else detail
    return _revision_text(revision)


def _task_revisions(task, candidates):
    """Complete revision evidence for exactly the task's own fields."""
    from copy import deepcopy

    revisions = {}
    for field in task.fields:
        for member in task.members:
            if member.get('source_field') and member['source_field'] != field:
                continue
            candidate = candidates.get(member.get('candidate_id'))
            revision = (candidate.revisions or {}).get(field) if candidate else None
            if revision:
                revisions[field] = deepcopy(revision)
                break
    return revisions


_COMMENT_HIGH_RISK_PATTERNS = (
    (re.compile(r"(?<![A-Za-z])(?:OOS|OOE)(?![A-Za-z])", re.I), "含 OOS/OOE 编号"),
    (re.compile(r"无效|作废|未通过|系统适用性|偏差|调查", re.I), "含异常/无效说明"),
    (re.compile(r"变更|CC\s*\(|AR-|换法|变更为|新增", re.I), "含变更/方法调整"),
    (re.compile(r"样品量不够|复测|(?<![A-Za-z])N/A(?![A-Za-z])", re.I), "含复测/N/A 变更"),
)

_REGION_EVENT_PATTERN = re.compile(
    r"(?<![A-Za-z])(?:OOS|OOE|OOT)(?![A-Za-z])|(?<![A-Za-z])(?:AR|AE)\s*[-–—‑]\s*[A-Za-z0-9]"
    r"|无效|作废|偏差|未通过|系统适用性|复测|调查", re.I
)

_SINGLE_REVISION_PATTERN = re.compile(
    r"(?:由|将)?\s*([＜<>≤≥]?\s*\d+(?:\.\d+)?(?:\s*[%％a-zA-Z/]+)?)\s*(?:修改|改)[为成完]\s*([＜<>≤≥]?\s*\d+(?:\.\d+)?(?:\s*[%％a-zA-Z/]+)?)"
)


def _normalize_compare_val(val: str) -> str:
    s = (val or "").strip()
    s = s.replace("＜", "<").replace("＞", ">").replace("≤", "<=").replace("≥", ">=").replace("％", "%")
    s = re.sub(r"\s+", "", s)
    s = s.rstrip("。.,;；")
    return s


def _tokens_equivalent(a: str, b: str) -> bool:
    na, nb = _normalize_compare_val(a), _normalize_compare_val(b)
    if not na or not nb:
        return False
    if na.casefold() == nb.casefold():
        return True
    # Compare optional comparator + numeric value (e.g. "1.0" == "1", "<0.03" == "<0.030")
    ma = re.fullmatch(r"(<=|>=|<|>)?(\d+(?:\.\d+)?)(.*)", na)
    mb = re.fullmatch(r"(<=|>=|<|>)?(\d+(?:\.\d+)?)(.*)", nb)
    if ma and mb and (ma.group(1) or "") == (mb.group(1) or ""):
        ua, ub = ma.group(3).casefold(), mb.group(3).casefold()
        if (ua == ub or not ua or not ub) and abs(float(ma.group(2)) - float(mb.group(2))) < 1e-9:
            return True
    return False


def _classify_comment_risk(comment_text: str, cell_text: str) -> tuple[bool, str]:
    """Classify a source_comment as (is_routine_consistent_low_risk, risk_tag).

    Only single-step routine revisions ("由 A 改为 B") whose target value strictly matches
    the cell's active text AND carry zero OOS/change/deviation markers qualify for low-risk
    batch confirmation.
    """
    text = (comment_text or "").strip()
    if not text:
        return False, ""
    for pat, tag in _COMMENT_HIGH_RISK_PATTERNS:
        if pat.search(text):
            return False, tag
    rev_hits = re.findall(r"(?:修改|改)[为成完]", text)
    if len(rev_hits) >= 2:
        return False, "多次往返修改"
    m = _SINGLE_REVISION_PATTERN.search(text)
    if m and (cell_text or "").strip():
        target = m.group(2)
        if _tokens_equivalent(target, cell_text):
            return True, ""
        return False, "批注目标值与正文不一致"
    return False, "需人工核对批注"


def _extract_ambiguity_options(text: str) -> list[str]:
    """Extract distinct candidate options from a multiline/bilingual ambiguous header cell."""
    raw = (text or "").strip()
    if not raw:
        return []
    lines = [" ".join(ln.split()).strip() for ln in raw.splitlines() if ln.strip()]
    unique = list(dict.fromkeys(lines))
    if 2 <= len(unique) <= 4:
        return unique
    return []


def region_source_text(coords, cells_snapshot) -> str:
    snippets = []
    for coord in coords:
        for value in cells_snapshot.get(coord, ()):
            if value:
                snippets.append(" ".join(value.split()))
    return " / ".join(dict.fromkeys(piece for piece in snippets if piece))


def contains_region_event(text: str) -> bool:
    return bool(_REGION_EVENT_PATTERN.search(text))


def _describe_region_task(task, cells_snapshot: dict, chart_counter: list[int]) -> tuple[str, str, bool, str]:
    """Return (title, detail_text, is_high_risk, risk_tag) for a region review task."""
    coords = [str(c) for m in task.members for c in (m.get("coordinates") or ())]
    if coords and all(re.match(r"^(?:chart|image|drawing|object):", c, re.I) for c in coords):
        chart_counter[0] += 1
        row_m = re.search(r"@row(\d+)", coords[0])
        row_hint = f"（第 {row_m.group(1)} 行）" if row_m else ""
        title = f"内嵌图表对象 #{chart_counter[0]}{row_hint}"
        detail = "原表内嵌图表/图形对象（非数据单元格，通常为趋势图），确认后可一键归为辅助对象不入库。"
        return title, detail, False, ""

    if coords:
        range_lbl = f"{coords[0]}–{coords[-1]}" if len(coords) > 1 else coords[0]
        joined = region_source_text(coords, cells_snapshot)
        short_preview = (joined[:26] + "…") if len(joined) > 26 else joined
        if contains_region_event(joined):
            title = f"表外关键说明 · {range_lbl}（{short_preview}）"
            detail = (f"表外区域 {range_lbl} 含异常说明：「{joined[:180]}」。"
                      "只含说明的区域可保留原文。需要更正检测结果时，请另行核对相应结果格。")
            return title, detail, True, "含 OOS/AR/AE 等异常说明"
        title = f"表外区域 · {range_lbl}（{short_preview or '空白/辅助区'}）"
        detail = (
            f"表外非结果区域 {range_lbl}（内容摘要：{joined[:120]}），确认不含漏采检测结果后可一键归为辅助用途不入库。"
            if joined
            else f"表外区域 {range_lbl} 无检测结果正文，确认后可一键归为辅助用途不入库。"
        )
        return title, detail, False, ""

    return "来源区域待核对 · 来源格", task.detail, False, ""


def build_task_cards(conn, upload, preview, flight, sheets, tasks, *, index=None):
    from openpyxl.utils import get_column_letter
    from pathlib import Path

    index = blocker_index(flight, tasks) if index is None else index
    candidates = {candidate.id: candidate for candidate in preview.candidates}
    path = Path(conn.execute("SELECT stored_path FROM documents WHERE sha256=?", (upload["source_hash"],)).fetchone()[0])
    cells_snapshot = get_sheet_cells_snapshot(path, upload["source_hash"], flight.section)

    active_task_ids = {t.id for ref, matching in index.items() if not ref.startswith("not_received") for t in matching}
    section_tasks = [t for t in tasks if t.section == flight.section and t.id in active_task_ids]

    task_cards = []
    seen_tasks = set()
    chart_counter = [0]
    for task in section_tasks:
        if task.id in seen_tasks:
            continue
        seen_tasks.add(task.id)
        proposal = task.proposal or {}
        guidance = proposal.get("guidance") or None

        task_category = task.code
        for ref, matching in index.items():
            if ref.startswith("unprojected_region:") and any(t.id == task.id for t in matching):
                task_category = "unprojected_region"
                break

        coords = []
        for loc in task.evidence:
            if loc.section == flight.section:
                coords.append(get_column_letter(loc.column) + str(loc.row))
        for m in task.members:
            c = candidates.get(m.get("candidate_id"))
            if c and c.location.section == flight.section:
                for k, loc in (c.evidence or {}).items():
                    if loc.section == flight.section and k in task.fields:
                        coords.append(get_column_letter(loc.column) + str(loc.row))
        source_cells = []
        for coord in dict.fromkeys(coords):
            text, comment = cells_snapshot.get(coord, ("", ""))
            source_cells.append({"coordinate": coord, "text": text, "comment": comment})

        members_list = []
        for m in task.members:
            cid = m.get("candidate_id")
            c = candidates.get(cid)
            if not c:
                continue
            tp = ""
            if c.record and c.record.key:
                m_val = getattr(c.record.key, "month", None)
                d_val = getattr(c.record.key, "day", None)
                if m_val is not None:
                    tp = f"{m_val}M"
                elif d_val is not None:
                    tp = f"{d_val}D"
            if not tp:
                tp = c.raw_fields.get("time_point", "") or getattr(c, "interpreted_fields", {}).get("time_point", "")
            batch_val = ""
            if c.record and c.record.key:
                batch_val = getattr(c.record.key, "batch", "") or ""
            if not batch_val:
                batch_val = (c.raw_fields.get("batch", "") or getattr(c, "inherited_fields", {}).get("batch", "")
                             or getattr(c, "interpreted_fields", {}).get("batch", ""))
            raw_val = c.raw_fields.get("result", "")
            members_list.append({
                "candidate_id": cid,
                "coordinate": get_column_letter(c.location.column) + str(c.location.row),
                "time_point": tp or "未注明",
                "batch": batch_val,
                "current_value": c.record.result.raw_text if (c.record and c.record.result) else raw_val,
                "raw_value": raw_val,
            })

        primary_cell = source_cells[0] if source_cells else {"coordinate": "", "text": "", "comment": ""}
        coord_label = primary_cell["coordinate"] or "来源格"
        primary_cid = members_list[0]["candidate_id"] if members_list else None
        affected = len(members_list)

        revisions = _task_revisions(task, candidates)
        primary_revision = next((revisions[f] for f in task.fields if f in revisions), None)
        # Machine JSON never reaches a card as text; plain details (comments,
        # table-tail AE/AR notes, system hints) are passed through verbatim.
        readable_detail = _readable_task_detail(task.detail)
        field_name = task.fields[0] if task.fields else "subresult"
        quick_choices = []
        risk_tag = ""
        is_routine_comment = False
        is_high_risk_region = False

        if task.code in ("identity_conflict", "method_conflict"):
            identity_opts = proposal.get("identity_options") or {}
            zh_opt, en_opt = identity_opts.get("chinese"), identity_opts.get("english")
            title = (f"双语冲突：{zh_opt} vs {en_opt}" if zh_opt and en_opt
                     else f"{_CODE_TITLES[task.code]} · {coord_label}")
            detail_text = f"{readable_detail}（影响 {affected} 个时间点）"
            if "manual" in task.actions:
                if zh_opt:
                    quick_choices.append({"label": f"采用中文：{zh_opt}", "fields": {field_name: zh_opt},
                                          "operation": "manual", "default_reason": "原表英文标注笔误，以中文标注为准"})
                if en_opt:
                    quick_choices.append({"label": f"采用英文：{en_opt}", "fields": {field_name: en_opt},
                                          "operation": "manual", "default_reason": "以原表英文标注为准"})
                for k, val in identity_opts.items():
                    if k not in ("chinese", "english") and isinstance(val, str):
                        quick_choices.append({"label": f"采用{k}：{val}", "fields": {field_name: val},
                                              "operation": "manual", "default_reason": f"核对原件确认采用{val}"})
        elif task.code == "source_revision":
            title = f"划线修订待核对 · {coord_label}"
            revision_text = _readable_task_detail(task.detail, primary_revision)
            detail_text = f"原件单元格 {coord_label}：{revision_text}"
        elif task.code == "source_comment":
            if guidance:
                title = f"{guidance.get('title') or '明确检测分项'} · {coord_label}"
                detail_text = f"{guidance.get('question', '')} 原文：{readable_detail}".strip()
            elif proposal.get("source_kind") == "system_hint":
                title = f"系统提示待核对 · {coord_label}"
                detail_text = f"系统提示（{coord_label}）：{readable_detail}"
            else:
                cell_body = primary_cell["text"] or (members_list[0]["raw_value"] if members_list else "")
                is_routine_comment, risk_tag = _classify_comment_risk(readable_detail, cell_body)
                if is_routine_comment:
                    title = f"常规修订批注 · {coord_label}"
                    detail_text = f"原件 {coord_label} 正文「{cell_body}」与批注修订目标一致（{readable_detail}），可批量确认保留正文。"
                else:
                    title = f"批注／说明待核对 · {coord_label}"
                    detail_text = f"原件 {coord_label} 的批注／表后说明：{readable_detail}。请核对是否保留正文。"
        elif task.code in ("identity", "identity_ambiguity"):
            title = f"{_CODE_TITLES[task.code]} · {coord_label}"
            if task.code == "identity_ambiguity":
                label = FIELD_LABELS.get(field_name, field_name)
                detail_text = f"原格{label}含多种写法：{readable_detail}。请明确当前解释（影响 {affected} 条结果）。"
            else:
                detail_text = f"{readable_detail}（影响 {affected} 条结果）"
            ident_opts = proposal.get("identity_options") or {}
            if ident_opts:
                for k, val in ident_opts.items():
                    if isinstance(val, str):
                        quick_choices.append({"label": f"采用{k}：{val}", "fields": {field_name: val},
                                              "operation": "manual", "default_reason": f"核对原件确认采用{val}"})
            elif task.code == "identity_ambiguity":
                for opt_val in _extract_ambiguity_options(primary_cell["text"] or readable_detail):
                    quick_choices.append({
                        "label": f"采用：{opt_val}",
                        "fields": {field_name: opt_val},
                        "operation": "manual",
                        "default_reason": f"核对原件确认{FIELD_LABELS.get(field_name, field_name)}为「{opt_val}」",
                    })
        elif task.code == "region":
            title, detail_text, is_high_risk_region, risk_tag = _describe_region_task(task, cells_snapshot, chart_counter)
        else:
            title = f"{_CODE_TITLES.get(task_category, _CODE_TITLES.get(task.code, '来源待核对'))} · {coord_label}"
            detail_text = f"{readable_detail}（影响 {affected} 条结果）" if affected else readable_detail
        if task.exception:
            detail_text += f" 须人工处理：{task.exception}"

        # Operations are gated by (code, actions, proposal, exception), never by actions alone.
        if (task.code == "source_revision" and "keep_active" in task.actions
                and proposal.get("eligible") and proposal.get("operation") == "keep_active" and not task.exception):
            whole = proposal.get("kind") == "whole"
            row_wide = affected > 1 and "result" not in task.fields
            quick_choices.append({
                "label": (
                    f"确认整格划除并应用至整行 {affected} 个时间点"
                    if whole and row_wide
                    else "确认整格划除（无有效保留值）"
                    if whole
                    else f"按行一键应用至整行 {affected} 个时间点（保留未划线正文）"
                    if row_wide
                    else "核对并保留未划线正文"
                ),
                "fields": {}, "operation": "keep_active",
                "default_reason": (
                    f"核对原格已全部划除，按行应用至整行 {affected} 个时间点"
                    if whole and row_wide
                    else "核对原格已全部划除，确认无有效保留值"
                    if whole
                    else f"核对未划线正文无误，按行一键应用至整行 {affected} 个时间点"
                    if row_wide
                    else "核对未划线正文无误，采纳修订后数值"
                ),
            })
        if (task.code == "history" and "repeat_source" in task.actions
                and proposal.get("eligible") and proposal.get("operation") == "repeat_source"):
            quick_choices.append({
                "label": "确认为同值重复来源（沿用已采用值）",
                "fields": {}, "operation": "repeat_source",
                "default_reason": "核对与库内历史已采用值严格一致，登记为同值重复来源佐证",
            })
        if (task.code == "source_comment" and "keep_body" in task.actions
                and proposal.get("operation") == "keep_body"):
            quick_choices.append({"label": "确认批注并保留正文", "fields": {}, "operation": "keep_body",
                                  "default_reason": "核对批注确认有效，保留正文结果"})
        if (task.code == "structure" and "keep_single" in task.actions
                and proposal.get("operation") == "keep_single" and proposal.get("eligible")):
            quick_choices.append({"label": "确认合并排版", "fields": {}, "operation": "keep_single",
                                  "default_reason": "核对合并排版确认有效，保留记录"})
        if task.code == "region" and "classify" in task.actions and proposal.get("operation") == "classify":
            if is_high_risk_region:
                quick_choices.append({"label": "保留为异常说明", "fields": {}, "operation": "classify", "role": "note"})
            else:
                quick_choices.append({"label": "确认辅助用途（不入库）", "fields": {}, "operation": "classify",
                                      "role": proposal.get("role", "auxiliary"),
                                      "default_reason": "核对确认为辅助用途区域，不入库"})
        if "manual" in task.actions and guidance:
            for opt in guidance.get("name_options") or ():
                value = opt.get("value") if isinstance(opt, dict) else opt
                if isinstance(value, str) and value.strip():
                    quick_choices.append({"label": f"指定分项：{value}", "fields": {"test_item": value},
                                          "operation": "manual", "default_reason": f"核对说明，指定分项为{value}"})

        needs_history_review = task.code in ("approval", "history")
        needs_approval = task.code == "approval"
        needs_advanced_tool = (any(a in task.actions for a in ("region_parse", "structure"))
                               or task_category in ("region", "unprojected_region"))

        # Explicit human entry: never leave a card with nothing to act on.
        manual_entry = None
        if "manual" in task.actions or "edit" in task.actions:
            batch_manual = bool(task.fields and task.members) and (
                task.code == "identity" or ("manual" in task.actions
                                           and all("issue_id" in m for m in task.members)))
            if batch_manual:
                # Empty prefill: only fields the operator actually types are sent.
                manual_btn_label = "修改结果/字段值" if task.code == "source_comment" else "人工核对并填写"
                quick_choices.append({"label": manual_btn_label, "fields": {}, "operation": "manual",
                                      "requires_input": True, "input_fields": list(task.fields),
                                      "default_reason": "核对原件后人工填写当前有效解释"})
                manual_entry = {"type": "fields", "label": manual_btn_label, "fields": list(task.fields)}
            elif primary_cid:
                manual_entry = {"type": "drawer", "label": "单格抽屉修改", "candidate_id": primary_cid}
        if manual_entry is None:
            if needs_history_review:
                manual_entry = {"type": "history", "label": "复核历史采用" if needs_approval else "查看历史冲突",
                                "candidate_id": primary_cid}
            elif needs_advanced_tool:
                manual_entry = {"type": "advanced_tool", "label": "请核对原件及表结构"}
            elif primary_cid and not quick_choices:
                manual_entry = {"type": "drawer", "label": "单格抽屉修改", "candidate_id": primary_cid}
            elif "refresh" in task.actions:
                manual_entry = {"type": "refresh", "label": "刷新后重新核对"}

        # Detect stray table-footer / site-note cells (no test_item and no method, e.g. 'CCIT相城检测').
        primary_cand = candidates.get(primary_cid) if primary_cid else None
        is_stray_footer = bool(
            primary_cand is not None
            and not (primary_cand.raw_fields.get("test_item") or "").strip()
            and not (primary_cand.raw_fields.get("method") or "").strip()
            and "exclude" in task.actions
        )
        if is_stray_footer:
            quick_choices.insert(0, {
                "label": "标为表底备注（不入库）",
                "fields": {},
                "operation": "exclude",
                "default_reason": "核对原件确认为表底说明/检测地点备注，非正式检测结果，不予入库",
            })

        # Guardrail: hide dangerous "不采用此记录" on sheet-wide shared header cards (e.g. H1 spec affecting 250 rows)
        is_sheet_wide_header = task.code in ("identity", "identity_ambiguity") and affected >= 10
        if (
            "exclude" in task.actions
            and not is_sheet_wide_header
            and not (task.exception and task.code == "source_revision")
            and not any(q.get("operation") == "exclude" for q in quick_choices)
        ):
            quick_choices.append({"label": "不采用此记录", "fields": {}, "operation": "exclude",
                                  "default_reason": "确认为无效记录，不予采用"})

        # Graded anti-blind-click risk tiering:
        # Low-risk repeatable items (row-wide non-result strikethrough, pure charts/normal auxiliary regions,
        # routine consistent comments where cell text matches target, or strict same-value repeat sources)
        # may be batch-confirmed; high-risk items (OOS/change/conflict comments, OOS footer regions,
        # bilingual header conflicts, stray footer notes, collisions) require individual inspection.
        is_low_risk_batchable = (
            not is_stray_footer
            and not task.exception
            and (
                (task.code == "source_revision" and "result" not in task.fields and proposal.get("eligible") and proposal.get("operation") == "keep_active")
                or (task.code == "region" and proposal.get("operation") == "classify" and not is_high_risk_region)
                or (task.code == "source_comment" and proposal.get("operation") == "keep_body" and is_routine_comment)
                or (task.code == "history" and proposal.get("eligible") and proposal.get("operation") == "repeat_source")
            )
        )
        risk_level = "low" if is_low_risk_batchable else "high"

        task_cards.append({
            "task_id": task.id,
            "code": task.code,
            "category": task_category,
            "title": title,
            "detail_text": detail_text,
            "detail": readable_detail,
            "exception": task.exception,
            "source_cells": source_cells,
            "affected_count": affected,
            "members": members_list,
            "fields": list(task.fields),
            "quick_choices": quick_choices,
            "manual_entry": manual_entry,
            "proposal": proposal,
            "actions": list(task.actions),
            "can_exclude_members": affected > 1,
            "needs_history_review": needs_history_review,
            "needs_approval": needs_approval,
            "primary_candidate_id": primary_cid,
            "needs_advanced_tool": needs_advanced_tool,
            "revisions": revisions,
            "guidance": guidance,
            "risk_level": risk_level,
            "risk_tag": risk_tag,
            "allow_batch": is_low_risk_batchable,
            "is_stray_footer": is_stray_footer,
        })

    # Prioritize high-risk items (OOS, header conflicts, collisions) first while keeping sheet order within each tier
    task_cards.sort(key=lambda c: (0 if c["risk_level"] == "high" else 1))
    return task_cards


def build_action_groups(tasks, physical_sheets, section, preview, *, task_cards=None):
    from .v5_contracts import ActionGroup, TaskBatchScope
    sheet_tasks = [t for t in tasks if t.section == section and t.proposal.get("eligible") and not t.exception]
    card_by_id = {c["task_id"]: c for c in (task_cards or ())}
    groups = []

    # 1. Standard / item / method revisions (row-wide non-result strikethroughs)
    std_tasks = [
        t for t in sheet_tasks
        if (t.code in ("source_revision", "standard")
            or set(t.fields) <= {"criterion", "subresult", "test_item", "method", "method_version"})
        and "result" not in t.fields and t.code != "region"
    ]
    if std_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_std_{section}",
            title=f"标准/检项删改 {len(std_tasks)} 处",
            reason="按行批量采用本表质量标准、检项或方法划线修订（整行时间点同步应用）",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in std_tasks), operation='suggested'),
            decision_count=len(std_tasks),
            affected_result_count=len({m["candidate_id"] for t in std_tasks for m in t.members if "candidate_id" in m}),
            base_revision=preview.base_revision,
        ))

    # 2. Result revisions
    res_tasks = [t for t in sheet_tasks if t.code in ("source_revision", "result") and "result" in t.fields and t.code != "region" and t not in std_tasks]
    if res_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_res_{section}",
            title=f"结果删改 {len(res_tasks)} 处",
            reason="批量采用本表结果正文修改建议",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in res_tasks), operation='suggested'),
            decision_count=len(res_tasks),
            affected_result_count=len({m["candidate_id"] for t in res_tasks for m in t.members if "candidate_id" in m}),
            base_revision=preview.base_revision,
        ))

    # 3. Whole row exclusions
    row_tasks = [t for t in sheet_tasks if t.code == "row_exclusion"]
    if row_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_row_{section}",
            title=f"整行不采用 {len(row_tasks)} 处",
            reason="批量排除整行来源数据",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in row_tasks), operation='suggested'),
            decision_count=len(row_tasks),
            affected_result_count=len({m["candidate_id"] for t in row_tasks for m in t.members if "candidate_id" in m}),
            base_revision=preview.base_revision,
        ))

    # 4. Low-risk auxiliary regions & embedded charts (excludes high-risk OOS/invalid footer notes when card metadata is present)
    reg_tasks = [
        t for t in sheet_tasks
        if t.code == "region"
        and t.proposal.get("operation") == "classify"
        and (t.id not in card_by_id or card_by_id[t.id].get("allow_batch", True))
    ]
    if reg_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_reg_{section}",
            title=f"表外图表与普通辅助区 {len(reg_tasks)} 处（一键归为 auxiliary）",
            reason="核对预览中的图表和辅助区后，按辅助用途留存。异常说明需逐项核对。",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in reg_tasks), operation='classify', role=reg_tasks[0].proposal.get('role', 'auxiliary')),
            decision_count=len(reg_tasks),
            affected_result_count=0,
            base_revision=preview.base_revision,
        ))

    # 5. Longitudinal isomorphic structure tasks (反例 G)
    struct_tasks = [t for t in sheet_tasks if t.code in ("structure", "unsupported_structure")]
    if struct_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_struct_{section}",
            title=f"核对排版 {len(struct_tasks)} 组",
            reason="核对合并排版；各时间点仍沿用自身一条结果，不复制数值",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in struct_tasks), operation='suggested'),
            decision_count=len(struct_tasks),
            affected_result_count=len({m["candidate_id"] for t in struct_tasks for m in t.members if "candidate_id" in m}),
            base_revision=preview.base_revision,
        ))

    # 6. Low-risk routine consistent comments (keep_body); high-risk OOS/change/conflict comments stay individual!
    cmt_tasks = [
        t for t in sheet_tasks
        if t.code == "source_comment"
        and t.proposal.get("operation") == "keep_body"
        and (t.id not in card_by_id or card_by_id[t.id].get("allow_batch", False))
    ]
    if cmt_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_cmt_{section}",
            title=f"常规一致修订批注 {len(cmt_tasks)} 处（一键确认并保留正文）",
            reason="正文结果已与批注目标值完全一致（不含 OOS/变更/异常），核对预览后一键批量确认保留正文",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in cmt_tasks), operation='keep_body'),
            decision_count=len(cmt_tasks),
            affected_result_count=len({m["candidate_id"] for t in cmt_tasks for m in t.members if "candidate_id" in m}),
            base_revision=preview.base_revision,
        ))

    # 7. Strictly same-value historical repeat sources (B-2; never includes different-value conflicts)
    repeat_tasks = [t for t in sheet_tasks if t.code == "history" and t.proposal.get("operation") == "repeat_source"]
    if repeat_tasks:
        groups.append(ActionGroup(
            group_id=f"ag_repeat_{section}",
            title=f"同值重复来源 {len(repeat_tasks)} 条",
            reason="仅针对与库内已采用值严格一致的重复来源，一键登记重复来源佐证（不同值冲突仍需逐条人工决策）",
            scope=TaskBatchScope(section=section, task_ids=tuple(t.id for t in repeat_tasks), operation='repeat_source'),
            decision_count=len(repeat_tasks),
            affected_result_count=len({m["candidate_id"] for t in repeat_tasks for m in t.members if "candidate_id" in m}),
            base_revision=preview.base_revision,
        ))

    return groups


def build_bulk_identity_groups(tasks, section, preview):
    """Group multi-row/column missing-identity tasks on a sheet for B-3 batch fill."""
    from openpyxl.utils import get_column_letter
    from .v5_contracts import TaskBatchScope

    sheet_allowed = {"sample_type", "study", "condition", "presentation", "purpose", "batch", "study_id"}
    col_allowed = sheet_allowed | {"time_point"}
    candidates = {c.id: c for c in preview.candidates}
    active = [
        t for t in tasks
        if t.section == section
        and t.code == "identity"
        and t.blockers
        and t.fields
        and t.batch_key
        and set(t.fields) <= col_allowed
    ]
    groups = []

    by_fields = defaultdict(list)
    for t in active:
        if set(t.fields) <= sheet_allowed:
            by_fields[(t.batch_key, t.fields)].append(t)
    for (_, fields), bucket in by_fields.items():
        if len(bucket) < 2:
            continue
        cids = sorted({m["candidate_id"] for t in bucket for m in t.members if "candidate_id" in m})
        labels = [FIELD_LABELS.get(f, f) for f in fields]
        groups.append({
            "group_id": f"ag_id_sheet_{digest([section, fields])[:10]}",
            "mode": "sheet",
            "title": f"整表批量补齐{'、'.join(labels)}（{len(bucket)} 项 / {len(cids)} 条结果）",
            "fields": list(fields),
            "field_labels": {f: FIELD_LABELS.get(f, f) for f in fields},
            "task_count": len(bucket),
            "affected_result_count": len(cids),
            "scope": TaskBatchScope(
                section=section,
                task_ids=tuple(t.id for t in bucket),
                operation="manual",
            ).model_dump(mode="json"),
        })

    # Per-column grouping for columns sharing missing identity/time_point (e.g. result_panels)
    by_col = defaultdict(list)
    for t in active:
        cols = {
            candidates[m["candidate_id"]].location.column
            for m in t.members
            if m.get("candidate_id") in candidates
        }
        if len(cols) == 1:
            col = next(iter(cols))
            by_col[(col, t.batch_key, t.fields)].append(t)
    sheet_covered = {tuple(g["scope"]["task_ids"]) for g in groups}
    for (col, _, fields), bucket in sorted(by_col.items()):
        if len(bucket) < 2:
            continue
        tids = tuple(t.id for t in bucket)
        if tids in sheet_covered:
            continue
        cids = sorted({m["candidate_id"] for t in bucket for m in t.members if "candidate_id" in m})
        labels = [FIELD_LABELS.get(f, f) for f in fields]
        col_letter = get_column_letter(col)
        groups.append({
            "group_id": f"ag_id_col_{col_letter}_{digest([section, col, fields])[:8]}",
            "mode": "column",
            "column": col_letter,
            "title": f"按列批量补齐第 {col_letter} 列{'、'.join(labels)}（{len(bucket)} 项 / {len(cids)} 条结果）",
            "fields": list(fields),
            "field_labels": {f: FIELD_LABELS.get(f, f) for f in fields},
            "task_count": len(bucket),
            "affected_result_count": len(cids),
            "scope": TaskBatchScope(
                section=section,
                task_ids=tids,
                operation="manual",
            ).model_dump(mode="json"),
        })

    return groups

def build_review_blocks(physical_sheets, section, preview, tasks):
    from .v5_contracts import ReviewBlock
    sheet = next((s for s in physical_sheets if s.get("section") == section), None)
    if not sheet:
        return []
    blocks = []
    for region in sheet.get("regions", []):
        role = region.get("role", "unclassified")
        if role in ("auxiliary", "unclassified", "excluded"):
            coords = region.get("coordinates", [])
            span = f"{coords[0]}:{coords[-1]}" if coords else ""
            summary = region.get("summary") or f"{role} ({len(coords)} 单元格)"
            reg_tasks = [t.id for t in tasks if t.code == "region" and any(m.get("region_id") == region.get("id") for m in t.members)]
            blocks.append(ReviewBlock(
                block_id=region.get("id", ""),
                section=section,
                range_refs=(span,) if span else (),
                role=role,
                summary=summary,
                requires_human=role == "unclassified",
                collapsed=role in ("auxiliary", "excluded"),
                task_ids=tuple(reg_tasks),
            ))
    return blocks


def current_review(flow, conn, upload, actor, *, _shared=False):
    """Internal readers may share this snapshot; external callers receive a detached copy.

    Shared consumers only inspect frozen models and build new DTOs. They must not
    mutate nested dictionaries. No shared object is sent across the HTTP boundary.
    """
    from .worksheet_regions import coverage
    from .worksheet_commit import preflight
    from .workflow_common import project_row
    from copy import deepcopy

    if not conn.in_transaction:
        conn.execute('BEGIN')
    project = project_row(conn, upload['project'])
    key = (upload['id'], digest(dict(upload)), project['revision'], project['config_json'],
           actor.id, actor.role, actor.capabilities)
    local_key = (key, conn.total_changes)
    if local_key in getattr(conn, 'review_states', {}):
        flow.review_build_counts['request_hit'] += 1
        value = conn.review_states[local_key]
        return value if _shared else deepcopy(value)
    if conn.total_changes == 0:
        with flow._source_cache_lock:
            cached = flow._review_states.get(key)
        if cached is not None:
            flow.review_build_counts['revision_hit'] += 1
            return cached if _shared else deepcopy(cached)
    flow.review_build_counts['preview'] += 1

    preview = flow._preview(conn, upload, actor)
    sheets = coverage(conn, upload)
    flights = [
        preflight(flow, conn, upload, s["section"], actor, preview=preview, sheets=sheets)[0] for s in sheets
    ]
    tasks, links = project_tasks(preview, flights, sheets)
    updated_flights = []
    for f in flights:
        relevant = [t for t in tasks if any(b.startswith(f.section + "|") for b in t.blockers)]
        updated_flights.append(
            f.model_copy(
                update={
                    "pending_decision_count": len(relevant),
                    "affected_result_count": len({m["candidate_id"] for t in relevant for m in t.members if "candidate_id" in m}),
                }
            )
        )
    result = (preview, sheets, updated_flights, tasks, links)
    if hasattr(conn, 'review_states'):
        conn.review_states[local_key] = result

        def store_shared():
            with flow._source_cache_lock:
                flow._review_states[key] = result
                flow._review_states.move_to_end(key)
                while len(flow._review_states) > 4:
                    flow._review_states.popitem(last=False)

        if getattr(conn, 'read_only', False):
            # Store.read(): a SQLite read-only snapshot of committed data only.
            store_shared()
        elif hasattr(conn, 'after_commit'):
            def publish():
                # A later write in the same transaction must not publish an earlier state.
                if (project_row(conn, upload['project'])['revision'] != key[2]
                        or digest(dict(flow._upload(conn, upload['id']))) != key[1]):
                    return
                store_shared()
            conn.after_commit.append(publish)
    return result if _shared else deepcopy(result)


def candidate_states(preview, tasks, changes):
    """One backend projection; suggestions never stand in for unresolved facts."""
    from .v5_contracts import CandidateReviewState

    by_candidate = defaultdict(list)
    for task in tasks:
        if not task.blockers:
            continue
        for member in task.members:
            if member.get("candidate_id"):
                by_candidate[member["candidate_id"]].append(task)
    modified = {cid for change in changes for cid in change["candidate_ids"]}
    result = {}
    for candidate in preview.candidates:
        pending = by_candidate[candidate.id]
        suggestions = [t.id for t in pending if t.proposal.get("eligible") and not t.exception]
        unresolved = bool(pending or candidate.status == "needs_review" or candidate.issues)
        state = (
            "committed"
            if candidate.lifecycle == "submitted"
            else "excluded"
            if candidate.lifecycle == "withdrawn"
            else "suggested"
            if suggestions
            else "pending"
            if unresolved
            else "saved_draft"
            if candidate.id in modified
            else "normal_pending"
        )
        result[candidate.id] = CandidateReviewState(
            candidate_id=candidate.id,
            state=state,
            modified=candidate.id in modified,
            has_unresolved=unresolved and candidate.lifecycle == "draft",
            task_ids=tuple(dict.fromkeys(t.id for t in pending)),
            suggestion_ids=tuple(dict.fromkeys(suggestions)),
        ).model_dump(mode="json")
    return result

"""Structured original-layout matrix view, modification audit, and committed metadata updater for the Import page."""
from __future__ import annotations

import json
import re
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from .business_worksheets import (
    STUDY_ZH_LABELS,
    StudyIdentity,
    clean_placeholder,
    format_worksheet_display_name,
    infer_orientation_from_text,
)
from .coa import batch_profile_memory, update_sample_metadata
from .workflow_common import WorkflowError, bump, encoded, event
from .worksheet_seed import header_date, header_fields
from .xlsx_matrix import parse_matrix_sheet, text as cell_text

TEMP_RE = re.compile(r"-?\d+(?:\.\d+)?\s*(?:[~～—-]\s*\d+(?:\.\d+)?)?\s*℃(?:\s*±\s*\d+(?:\.\d+)?\s*℃?)?")
RH_RE = re.compile(r"\d+(?:\.\d+)?\s*%RH(?:\s*±\s*\d+(?:\.\d+)?\s*%RH)?", re.I)

FIELD_LABELS_ZH = {
    "batch": "批号",
    "presentation": "规格",
    "sample_type": "材料类别",
    "study": "考察类型",
    "study_id": "方案编号",
    "condition": "考察条件",
    "test_item": "检项",
    "subresult": "子检项/分项",
    "method": "方法",
    "method_version": "方法版本",
    "result": "结果",
    "unit": "单位",
    "time_point": "时间点",
    "criterion": "质量标准",
    "purpose": "用途",
    "reporting_basis": "报告体系",
}

ACTION_LABELS_ZH = {
    "correct_extraction": "单格抽屉修改",
    "edit_candidate": "批量身份/条件修改",
    "resolve_issue": "异常核对处理",
    "withdraw_candidate": "排除不入库",
    "restore_candidate": "恢复候选草稿",
    "classify_region": "表外区域归类（不入库）",
}


def split_condition_parts(condition: str, section: str = "") -> dict[str, str]:
    cond = (condition or "").strip()
    temp_match = TEMP_RE.search(cond)
    rh_match = RH_RE.search(cond)
    temperature = re.sub(r"\s+", "", temp_match.group(0)) if temp_match else ""
    humidity = re.sub(r"\s+", "", rh_match.group(0)) if rh_match else ""
    orientation = infer_orientation_from_text(cond) or infer_orientation_from_text(section)
    light = "避光" if ("避光" in cond or "protect from light" in cond.casefold()) else ""
    return {
        "temperature": temperature,
        "humidity": humidity,
        "orientation": orientation,
        "light": light,
    }


def _coord(row: int, col: int) -> str:
    return f"{get_column_letter(col)}{row}"


def _clean_timepoint_header(raw_label: str) -> dict[str, str]:
    raw = (raw_label or "").strip()
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    label = lines[0] if lines else raw
    planned_date = header_date(raw)
    signed_status = "已签报告" if "已签报告" in raw else "已签" if "已签" in raw else ""
    return {
        "raw": raw,
        "label": label,
        "planned_date": planned_date,
        "signed_status": signed_status,
    }


def _load_excel_blocks(conn, upload: dict[str, Any], section: str) -> tuple[list[dict[str, Any]], dict[tuple[int, int], str]]:
    """Read original Excel layout blocks and raw cell texts for the requested section."""
    doc = conn.execute("SELECT stored_path FROM documents WHERE sha256=?", (upload["source_hash"],)).fetchone()
    if not doc:
        return [], {}
    path = Path(doc["stored_path"])
    if not path.is_file() or path.suffix.lower() != ".xlsx":
        return [], {}
    try:
        book = load_workbook(BytesIO(path.read_bytes()), keep_links=False, data_only=False)
    except Exception:
        return [], {}
    try:
        if section not in book.sheetnames:
            return [], {}
        sheet = book[section]
        parsed = parse_matrix_sheet(sheet)
        if not parsed:
            return [], {}
        _, layout = parsed
        raw_blocks = layout.get("blocks") or []
        cell_texts: dict[tuple[int, int], str] = {}
        for cell in sheet._cells.values():
            if cell.value is not None:
                cell_texts[(cell.row, cell.column)] = cell_text(cell).strip()
        merges = tuple(sheet.merged_cells.ranges)

        def merged_text(r: int, c: int) -> str:
            if (r, c) in cell_texts:
                return cell_texts[(r, c)]
            for area in merges:
                if area.min_row <= r <= area.max_row and area.min_col <= c <= area.max_col:
                    return cell_texts.get((area.min_row, area.min_col), "")
            return ""

        enriched_blocks = []
        for idx, blk in enumerate(raw_blocks):
            if "header_row" not in blk:
                continue
            header_row = blk["header_row"]
            end_row = blk["end_row"]
            time_cols = list(blk.get("time_columns") or [])
            prev_end = raw_blocks[idx - 1]["end_row"] if idx > 0 and "end_row" in raw_blocks[idx - 1] else 0
            meta_start = max(1, header_row - 6, prev_end + 1)

            meta: dict[str, str] = {
                "study_title": "",
                "storage_location": "",
                "start_date": "",
                "equipment": "",
                "location": "",
                "protocol_number": "",
                "specification_text": "",
                "product_name": "",
                "header_batch": "",
                "header_condition": "",
            }
            for title, val_cell in header_fields(sheet, meta_start, header_row - 1):
                key_cf = title.casefold()
                val = cell_text(val_cell).strip()
                if not val:
                    continue
                if title in {"存放位置"} or "storage location" in key_cf:
                    meta["storage_location"] = val
                elif title in {"放入时间", "开始日期"} or "starting date" in key_cf:
                    meta["start_date"] = header_date(val) or val
                elif "设备" in title or "equipment" in key_cf:
                    meta["equipment"] = val
                elif "开展地点" in title or "stability location" in key_cf:
                    meta["location"] = val
                elif "方案编号" in title or "protocol no" in key_cf:
                    meta["protocol_number"] = val
                elif title in {"规格"} or "specification" in key_cf:
                    meta["specification_text"] = val
                elif "产品名称" in title or "product name" in key_cf:
                    meta["product_name"] = val
                elif "实验条件" in title or "考察条件" in title or "study condition" in key_cf:
                    meta["header_condition"] = val
                elif "批号" in title or "batch" in key_cf:
                    meta["header_batch"] = val

            for r in range(meta_start, header_row):
                t = merged_text(r, 1)
                if t and "稳定性" in t and not meta["study_title"]:
                    meta["study_title"] = t

            tp_columns = []
            for col in time_cols:
                hdr_info = _clean_timepoint_header(merged_text(header_row + 1, col))
                tp_columns.append({"column": col, **hdr_info})

            # Detect item/method/criterion column indices from header_row
            first_time_col = min(time_cols) if time_cols else 4
            item_col = 1
            method_col: int | None = None
            criterion_col: int | None = first_time_col - 1 if first_time_col > 1 else None
            for col in range(1, first_time_col):
                ht = merged_text(header_row, col)
                if any(k in ht for k in ("检测项目", "检验项目", "Test Item")):
                    item_col = col
                elif any(k in ht for k in ("方法", "Method")) and "编号" not in ht and "SOP" not in ht.upper():
                    method_col = col
                elif any(k in ht for k in ("质量标准", "可接受标准", "Criteria")):
                    criterion_col = col

            enriched_blocks.append({
                "index": idx + 1,
                "meta_start": meta_start,
                "header_row": header_row,
                "data_start": header_row + 2,
                "end_row": end_row,
                "item_col": item_col,
                "method_col": method_col,
                "criterion_col": criterion_col,
                "time_columns": tp_columns,
                "meta": meta,
                "merged_text_fn_rows": {
                    r: {
                        "item": merged_text(r, item_col),
                        "method": merged_text(r, method_col) if method_col else "",
                        "criterion": merged_text(r, criterion_col) if criterion_col else "",
                    }
                    for r in range(header_row + 2, end_row + 1)
                },
            })
        return enriched_blocks, cell_texts
    finally:
        book.close()


def _linked_worksheets_map(conn, upload_id: str, section: str) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    """Return (by_candidate_id, unique_worksheets_by_id) for submitted candidates in this upload+section."""
    rows = conn.execute(
        """SELECT candidate.id AS candidate_id,
                  version.id AS version_id,
                  version.slot_id AS slot_id,
                  inv.reason AS invalidation_reason,
                  inv.invalidated_at AS invalidated_at,
                  sheet.id AS sheet_id,
                  sheet.name AS sheet_name,
                  sheet.identity_json AS identity_json,
                  sheet.layout_json AS layout_json,
                  sheet.start_date AS start_date,
                  sheet.sample_id AS sample_id,
                  plan.plan_json AS plan_json,
                  sample.material_stage AS material_stage,
                  sample.process_scale AS process_scale,
                  sample.batch_phase AS batch_phase,
                  sample.presentation AS sample_presentation
           FROM workflow_candidates candidate
           LEFT JOIN workflow_events receipt ON receipt.subject_id = candidate.id
               AND receipt.project = candidate.project AND receipt.action = 'repeat_source_reference'
           JOIN workflow_versions version ON version.candidate_id = candidate.id
               OR version.id = json_extract(receipt.detail_json, '$.previous_version_id')
           LEFT JOIN workflow_invalidated_versions inv ON inv.version_id = version.id
           LEFT JOIN business_worksheet_slots slot ON slot.slot_id = version.slot_id
           LEFT JOIN business_worksheets sheet ON sheet.id = slot.sheet_id AND sheet.project = version.project
               AND sheet.deleted_at IS NULL
           LEFT JOIN business_worksheet_plans plan ON plan.sheet_id = sheet.id AND plan.version = sheet.plan_version
           LEFT JOIN sample_entities sample ON sample.id = sheet.sample_id AND sample.deleted_at IS NULL
           WHERE candidate.upload_id = ?
             AND json_extract(candidate.raw_json, '$.location.section') = ?""",
        (upload_id, section),
    ).fetchall()

    by_cand: dict[str, dict[str, Any]] = {}
    worksheets: dict[str, dict[str, Any]] = {}
    for row in rows:
        sheet_id = row["sheet_id"]
        display_name = ""
        ws_meta = None
        if sheet_id:
            if sheet_id not in worksheets:
                ident = json.loads(row["identity_json"]) if row["identity_json"] else {}
                layout = json.loads(row["layout_json"]) if row["layout_json"] else {}
                plan = json.loads(row["plan_json"]) if row["plan_json"] else {}
                orient = ident.get("orientation") or layout.get("display_orientation") or infer_orientation_from_text(
                    ident.get("condition", ""), section
                )
                header_meta = layout.get("header_metadata") or {}
                spec_text = clean_placeholder(plan.get("specification_text") or header_meta.get("specification_text") or ident.get("presentation"))
                proto_no = clean_placeholder(plan.get("protocol_number") or header_meta.get("protocol_number") or ident.get("study_id"))
                raw_name = row["sheet_name"] or ""
                if "原文未注明@" in raw_name or not raw_name:
                    display_name = format_worksheet_display_name(
                        ident.get("batch", ""),
                        sample_type=ident.get("sample_type", ""),
                        study=ident.get("study", ""),
                        condition=ident.get("condition", ""),
                        orientation=orient,
                        study_id=proto_no,
                        presentation=spec_text,
                    )
                else:
                    display_name = raw_name
                ws_meta = {
                    "id": sheet_id,
                    "name": display_name,
                    "raw_name": raw_name,
                    "batch": ident.get("batch", ""),
                    "sample_type": ident.get("sample_type", ""),
                    "study": ident.get("study", ""),
                    "condition": ident.get("condition", ""),
                    "orientation": orient,
                    "start_date": row["start_date"] or "",
                    "specification_text": spec_text,
                    "protocol_number": proto_no,
                    "storage_location": plan.get("storage_location") or header_meta.get("storage_location") or "",
                    "equipment": plan.get("equipment") or header_meta.get("equipment") or "",
                    "location": plan.get("location") or header_meta.get("location") or "",
                    "sample_id": row["sample_id"],
                    "material_stage": row["material_stage"] or "",
                    "process_scale": row["process_scale"] or "",
                    "batch_phase": row["batch_phase"] or "",
                }
                worksheets[sheet_id] = ws_meta
            else:
                ws_meta = worksheets[sheet_id]
                display_name = ws_meta["name"]
        by_cand[row["candidate_id"]] = {
            "version_id": row["version_id"],
            "slot_id": row["slot_id"],
            "worksheet_id": sheet_id,
            "worksheet_name": display_name,
            "is_invalidated": bool(row["invalidation_reason"] or row["invalidated_at"]),
            "invalidation_reason": row["invalidation_reason"] or "",
        }
    return by_cand, worksheets


def _build_modifications_audit(
    conn,
    upload_id: str,
    project: str,
    section: str,
    cand_by_id: dict[str, Any],
    linked_by_cand: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """Collect every manual edit, issue resolution, exclusion, and restoration for this sheet."""
    cand_ids = list(cand_by_id.keys())
    if not cand_ids:
        return []
    placeholders = ",".join("?" for _ in cand_ids)
    rows = conn.execute(
        f"""SELECT sequence, subject_id, action, reason, detail_json, created_at
            FROM workflow_events
            WHERE project = ?
              AND subject_id IN ({placeholders})
              AND action IN ('correct_extraction', 'edit_candidate', 'resolve_issue', 'withdraw_candidate', 'restore_candidate')
            ORDER BY sequence DESC
            LIMIT 250""",
        (project, *cand_ids),
    ).fetchall()

    # Map batch_id -> section from review_batch events so classify_region only includes this sheet's regions
    batch_sections: dict[str, str] = {}
    for br in conn.execute(
        """SELECT detail_json FROM workflow_events
           WHERE project = ? AND subject_id = ? AND action = 'review_batch'""",
        (project, upload_id),
    ).fetchall():
        bd = json.loads(br["detail_json"]) if br["detail_json"] else {}
        bid = bd.get("batch_id")
        bsec = (bd.get("scope") or {}).get("section")
        if bid and bsec:
            batch_sections[bid] = bsec

    region_rows = conn.execute(
        """SELECT sequence, subject_id, action, reason, detail_json, created_at
           FROM workflow_events
           WHERE project = ? AND subject_id = ? AND action = 'classify_region'
           ORDER BY sequence DESC LIMIT 100""",
        (project, upload_id),
    ).fetchall()

    items: list[dict[str, Any]] = []
    # Group multi-cell batch resolve_issue / edit_candidate on the same row into a single concise record
    grouped_batch_rows: dict[tuple[str, int, str], dict[str, Any]] = {}

    for row in rows:
        cid = row["subject_id"]
        cand = cand_by_id.get(cid)
        if not cand:
            continue
        detail = json.loads(row["detail_json"]) if row["detail_json"] else {}
        action = row["action"]
        loc = cand.location
        coord = _coord(loc.row, loc.column)
        batch = (
            (cand.record.key.batch if cand.record else "")
            or cand.interpreted_fields.get("batch")
            or cand.raw_fields.get("batch")
            or ""
        )
        item_name = (
            (cand.record.key.item if cand.record else "")
            or cand.interpreted_fields.get("test_item")
            or cand.raw_fields.get("test_item")
            or "（原表未标检项）"
        )
        tp = (
            (cand.record.key.time_label if cand.record else "")
            or cand.interpreted_fields.get("time_point")
            or cand.raw_fields.get("time_point")
            or ""
        )
        changes_desc = []
        if action in ("correct_extraction", "edit_candidate"):
            before_map = detail.get("before") or {}
            after_map = detail.get("after") or {}
            for f, new_val in after_map.items():
                old_val = before_map.get(f) or cand.raw_fields.get(f) or "空白"
                if old_val != new_val:
                    changes_desc.append(f"{FIELD_LABELS_ZH.get(f, f)}：{old_val} → {new_val}")
        elif action == "resolve_issue":
            res_action = detail.get("action", "")
            fields = detail.get("fields") or {}
            if fields:
                for f, new_val in fields.items():
                    old_val = cand.raw_fields.get(f) or "原文"
                    changes_desc.append(f"{FIELD_LABELS_ZH.get(f, f)}：{old_val} → {new_val}")
            elif res_action == "keep_body":
                changes_desc.append(f"核对批注后保留正文：{cand.raw_fields.get('result', '')}")
            elif res_action == "keep_active":
                changes_desc.append("保留未划线正文")
            elif res_action == "exclude":
                changes_desc.append("标记为不采用（不入库）")
            else:
                changes_desc.append(f"处理方式：{res_action}")
        elif action == "withdraw_candidate":
            changes_desc.append(f"已排除（不入库），原文：{cand.raw_fields.get('result', '')}")
        elif action == "restore_candidate":
            changes_desc.append("已恢复为有效候选")

        linked = linked_by_cand.get(cid) or {}
        summary_text = "；".join(changes_desc) or ACTION_LABELS_ZH.get(action, action)
        batch_id = detail.get("batch_id")

        if action == "resolve_issue" and batch_id:
            gkey = (batch_id, loc.row, summary_text)
            existing_grp = grouped_batch_rows.get(gkey)
            if existing_grp is not None:
                if coord not in existing_grp["_coords"]:
                    existing_grp["_coords"].append(coord)
                if tp and tp not in existing_grp["_tps"]:
                    existing_grp["_tps"].append(tp)
                continue
            entry = {
                "sequence": row["sequence"],
                "candidate_id": cid,
                "coordinate": coord,
                "row": loc.row,
                "column": loc.column,
                "batch": batch,
                "item": item_name,
                "time_point": tp,
                "raw_result": cand.raw_fields.get("result", ""),
                "action": action,
                "action_label": ACTION_LABELS_ZH.get(action, action),
                "summary": summary_text,
                "reason": row["reason"] or "",
                "created_at": row["created_at"],
                "lifecycle": cand.lifecycle,
                "committed_version_id": linked.get("version_id"),
                "worksheet_id": linked.get("worksheet_id"),
                "worksheet_name": linked.get("worksheet_name", ""),
                "is_manual_cell_edit": False,
                "_coords": [coord],
                "_tps": [tp] if tp else [],
            }
            grouped_batch_rows[gkey] = entry
            items.append(entry)
            continue

        items.append({
            "sequence": row["sequence"],
            "candidate_id": cid,
            "coordinate": coord,
            "row": loc.row,
            "column": loc.column,
            "batch": batch,
            "item": item_name,
            "time_point": tp,
            "raw_result": cand.raw_fields.get("result", ""),
            "action": action,
            "action_label": ACTION_LABELS_ZH.get(action, action),
            "summary": summary_text,
            "reason": row["reason"] or "",
            "created_at": row["created_at"],
            "lifecycle": cand.lifecycle,
            "committed_version_id": linked.get("version_id"),
            "worksheet_id": linked.get("worksheet_id"),
            "worksheet_name": linked.get("worksheet_name", ""),
            "is_manual_cell_edit": action in ("correct_extraction", "withdraw_candidate"),
        })

    for entry in grouped_batch_rows.values():
        coords = entry.pop("_coords", [])
        tps = entry.pop("_tps", [])
        if len(coords) > 1:
            entry["coordinate"] = f"第 {entry['row']} 行（{len(coords)} 格）"
            entry["time_point"] = " / ".join(tps[:6]) + ("…" if len(tps) > 6 else "")

    # Include only classify_region events belonging to this section, grouped by batch_id
    grouped_regions: dict[str, dict[str, Any]] = {}
    for row in region_rows:
        detail = json.loads(row["detail_json"]) if row["detail_json"] else {}
        bid = detail.get("batch_id") or str(row["sequence"])
        ev_sec = detail.get("section") or batch_sections.get(bid, "")
        if ev_sec != section:
            continue
        if bid in grouped_regions:
            grouped_regions[bid]["_count"] += 1
            continue
        grouped_regions[bid] = {
            "sequence": row["sequence"],
            "candidate_id": None,
            "coordinate": "表外区域",
            "row": 0,
            "column": 0,
            "batch": "",
            "item": "非结果表外区域",
            "time_point": "",
            "raw_result": "",
            "action": "classify_region",
            "action_label": ACTION_LABELS_ZH["classify_region"],
            "summary": "",
            "reason": row["reason"] or "",
            "created_at": row["created_at"],
            "lifecycle": "withdrawn",
            "committed_version_id": None,
            "worksheet_id": None,
            "worksheet_name": "",
            "is_manual_cell_edit": False,
            "_count": 1,
            "_role": detail.get("role", "auxiliary"),
        }
    for g in grouped_regions.values():
        cnt = g.pop("_count")
        role = g.pop("_role")
        g["summary"] = f"共 {cnt} 处表外区域归类为辅助说明（{role}），不入库"
        items.append(g)

    # Also include invalidate_result events for committed versions from this sheet
    ver_to_cand = {
        info["version_id"]: cid
        for cid, info in linked_by_cand.items()
        if info.get("version_id")
    }
    if ver_to_cand:
        v_placeholders = ",".join("?" for _ in ver_to_cand)
        inv_rows = conn.execute(
            f"""SELECT sequence, subject_id, action, reason, detail_json, created_at
                FROM workflow_events
                WHERE project = ? AND subject_id IN ({v_placeholders}) AND action = 'invalidate_result'
                ORDER BY sequence DESC""",
            (project, *ver_to_cand.keys()),
        ).fetchall()
        for row in inv_rows:
            cid = ver_to_cand.get(row["subject_id"])
            cand = cand_by_id.get(cid) if cid else None
            if not cand:
                continue
            detail = json.loads(row["detail_json"]) if row["detail_json"] else {}
            loc = cand.location
            linked = linked_by_cand.get(cid) or {}
            items.append({
                "sequence": row["sequence"],
                "candidate_id": cid,
                "coordinate": _coord(loc.row, loc.column),
                "row": loc.row,
                "column": loc.column,
                "batch": (cand.record.key.batch if cand.record else "") or cand.raw_fields.get("batch", ""),
                "item": (cand.record.key.item if cand.record else "") or cand.raw_fields.get("test_item", "") or "（原表未标检项）",
                "time_point": (cand.record.key.time_label if cand.record else "") or cand.raw_fields.get("time_point", ""),
                "raw_result": cand.raw_fields.get("result", ""),
                "action": "invalidate_result",
                "action_label": "已留痕作废",
                "summary": f"已作废原入库值：{detail.get('invalidated_value') or cand.raw_fields.get('result', '')}",
                "reason": row["reason"] or "",
                "created_at": row["created_at"],
                "lifecycle": "withdrawn",
                "committed_version_id": row["subject_id"],
                "worksheet_id": linked.get("worksheet_id"),
                "worksheet_name": linked.get("worksheet_name", ""),
                "is_manual_cell_edit": True,
            })

    items.sort(key=lambda x: (not x.get("is_manual_cell_edit", False), -x["sequence"]))
    return items


def build_sheet_matrix_view(
    conn,
    workflow,
    upload: dict[str, Any],
    preview,
    section: str,
    *,
    preflight=None,
    task_cards: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build original-layout sub-tables, sheet-level identity, template gaps, and modification summary."""
    project = upload["project"]
    section_cands = [c for c in preview.candidates if c.location.section == section]
    cand_by_id = {c.id: c for c in section_cands}
    linked_by_cand, linked_worksheets = _linked_worksheets_map(conn, upload["id"], section)
    memory = batch_profile_memory(conn, project)

    # Map candidate_id -> task card info (risk level, title, stray footer flag)
    card_by_cand: dict[str, dict[str, Any]] = {}
    for card in task_cards or []:
        for m in card.get("members") or []:
            cid = m.get("candidate_id")
            if cid and cid not in card_by_cand:
                card_by_cand[cid] = card
        pcid = card.get("primary_candidate_id")
        if pcid and pcid not in card_by_cand:
            card_by_cand[pcid] = card

    unresolved_cand_ids: set[str] = set()
    if preflight is not None:
        unresolved_cand_ids.update(preflight.review_required or ())
        for item in preflight.unresolved or ():
            if ":" in item and not item.startswith("not_received:"):
                unresolved_cand_ids.add(item.split(":", 1)[1])

    excel_blocks, _ = _load_excel_blocks(conn, upload, section)
    is_committed = bool(preflight and preflight.state == "committed")

    # Assign candidates into excel_blocks by row range, or synthesize blocks by batch
    grouped_blocks: list[tuple[dict[str, Any] | None, list[Any]]] = []
    if excel_blocks:
        assigned: set[str] = set()
        for blk in excel_blocks:
            blk_cands = [
                c for c in section_cands
                if blk["data_start"] <= c.location.row <= blk["end_row"]
            ]
            if blk_cands:
                assigned.update(c.id for c in blk_cands)
                grouped_blocks.append((blk, blk_cands))
        leftover = [c for c in section_cands if c.id not in assigned]
        if leftover:
            grouped_blocks.append((None, leftover))
    else:
        by_batch: dict[str, list[Any]] = {}
        for c in section_cands:
            b = (
                (c.record.key.batch if c.record else "")
                or c.interpreted_fields.get("batch")
                or c.raw_fields.get("batch")
                or "未注明批号"
            )
            by_batch.setdefault(b, []).append(c)
        for _, grp in by_batch.items():
            grouped_blocks.append((None, grp))

    def _effective_field(cands: list[Any], field: str) -> str:
        vals = []
        for c in cands:
            v = ""
            if c.corrections and c.corrections.get(field):
                v = str(c.corrections[field]).strip()
            elif c.record and hasattr(c.record.key, field):
                v = str(getattr(c.record.key, field) or "").strip()
            elif c.interpreted_fields and c.interpreted_fields.get(field):
                v = str(c.interpreted_fields[field]).strip()
            elif c.raw_fields and c.raw_fields.get(field):
                v = str(c.raw_fields[field]).strip()
            v = clean_placeholder(v)
            if v:
                vals.append(v)
        if not vals:
            return ""
        # Pick most frequent value
        return max(set(vals), key=vals.count)

    sub_tables: list[dict[str, Any]] = []
    for idx, (blk, blk_cands) in enumerate(grouped_blocks, 1):
        meta = (blk or {}).get("meta") or {}
        batch = _effective_field(blk_cands, "batch") or meta.get("header_batch") or f"小表 {idx}"
        sample_type = _effective_field(blk_cands, "sample_type")
        study = _effective_field(blk_cands, "study")
        condition = _effective_field(blk_cands, "condition") or meta.get("header_condition") or ""
        cond_parts = split_condition_parts(condition, section)
        presentation = _effective_field(blk_cands, "presentation") or clean_placeholder(meta.get("specification_text"))
        study_id = _effective_field(blk_cands, "study_id") or clean_placeholder(meta.get("protocol_number"))

        # Find linked worksheet for this sub-table (if committed & provisioned)
        ws_ids = [linked_by_cand[c.id]["worksheet_id"] for c in blk_cands if c.id in linked_by_cand and linked_by_cand[c.id].get("worksheet_id")]
        ws_id = max(set(ws_ids), key=ws_ids.count) if ws_ids else None
        ws_info = linked_worksheets.get(ws_id) if ws_id else None

        if ws_info:
            if ws_info.get("orientation"):
                cond_parts["orientation"] = ws_info["orientation"]
            if ws_info.get("specification_text") and not presentation:
                presentation = ws_info["specification_text"]
            if ws_info.get("protocol_number") and not study_id:
                study_id = ws_info["protocol_number"]

        bmem = memory.get(batch, {})
        material_stage = (ws_info.get("material_stage") if ws_info else "") or bmem.get("material_stage", "")
        process_scale = (ws_info.get("process_scale") if ws_info else "") or bmem.get("process_scale", "")
        batch_phase = (ws_info.get("batch_phase") if ws_info else "") or bmem.get("batch_phase", "")
        storage_location = (ws_info.get("storage_location") if ws_info else "") or meta.get("storage_location", "")
        start_date = (ws_info.get("start_date") if ws_info else "") or meta.get("start_date", "")
        equipment = (ws_info.get("equipment") if ws_info else "") or meta.get("equipment", "")
        location = (ws_info.get("location") if ws_info else "") or meta.get("location", "")

        # Template gap check against T1~T5 standard template
        missing_template_fields = []
        if not cond_parts["orientation"]:
            missing_template_fields.append("放置方式（正置/倒置）")
        if not presentation:
            missing_template_fields.append("规格")
        if not study_id:
            missing_template_fields.append("方案编号")
        if not start_date:
            missing_template_fields.append("放入时间")
        if not storage_location:
            missing_template_fields.append("存放位置")
        if not process_scale:
            missing_template_fields.append("工艺规模")
        if not batch_phase:
            missing_template_fields.append("批次阶段")
        if not equipment and not location:
            missing_template_fields.append("开展地点/设备编号")

        # Build columns
        if blk and blk.get("time_columns"):
            columns = blk["time_columns"]
            col_nums = [c["column"] for c in columns]
        else:
            col_map: dict[int, str] = {}
            for c in blk_cands:
                tp = (
                    (c.record.key.time_label if c.record else "")
                    or c.interpreted_fields.get("time_point")
                    or c.raw_fields.get("time_point")
                    or f"列{c.location.column}"
                )
                col_map.setdefault(c.location.column, tp)
            col_nums = sorted(col_map.keys())
            columns = [{"column": cn, **_clean_timepoint_header(col_map[cn])} for cn in col_nums]

        # Build rows in original Excel row order
        cands_by_row: dict[int, list[Any]] = {}
        for c in blk_cands:
            cands_by_row.setdefault(c.location.row, []).append(c)

        row_headers = (blk or {}).get("merged_text_fn_rows") or {}
        rows_out = []
        issue_count = 0
        modified_count = 0
        excluded_count = 0

        for row_num in sorted(cands_by_row.keys()):
            row_cands = cands_by_row[row_num]
            first = row_cands[0]
            rh = row_headers.get(row_num) or {}
            raw_item = rh.get("item") or first.raw_fields.get("test_item") or ""
            raw_method = rh.get("method") or first.raw_fields.get("method") or ""
            raw_criterion = rh.get("criterion") or first.raw_fields.get("criterion") or ""
            interpreted_item = first.interpreted_fields.get("test_item") or (first.record.key.item if first.record else "")
            is_stray_note = not raw_item.strip() and not raw_method.strip()

            cells_map: dict[str, dict[str, Any]] = {}
            row_has_issue = False
            row_has_modified = False
            row_all_excluded = True
            for c in row_cands:
                card = card_by_cand.get(c.id)
                has_issue = bool(
                    c.lifecycle == "draft"
                    and (
                        c.status in ("needs_review", "different_value")
                        or bool(c.issues)
                        or c.id in unresolved_cand_ids
                        or card is not None
                    )
                )
                is_modified = bool(c.corrections)
                is_excluded = c.lifecycle == "withdrawn"
                if not is_excluded:
                    row_all_excluded = False
                if has_issue:
                    issue_count += 1
                    row_has_issue = True
                if is_modified:
                    modified_count += 1
                    row_has_modified = True
                if is_excluded:
                    excluded_count += 1

                linked = linked_by_cand.get(c.id) or {}
                raw_val = c.raw_fields.get("result", "")
                disp_val = (
                    (c.record.result.raw_text if c.record and c.record.result else None)
                    or (c.corrections.get("result") if c.corrections else None)
                    or c.interpreted_fields.get("result")
                    or raw_val
                )
                corr_summary = [
                    f"{FIELD_LABELS_ZH.get(k, k)}→{v}"
                    for k, v in (c.corrections or {}).items()
                ]
                cells_map[str(c.location.column)] = {
                    "candidate_id": c.id,
                    "coordinate": _coord(c.location.row, c.location.column),
                    "row": c.location.row,
                    "column": c.location.column,
                    "raw_text": raw_val,
                    "display_text": disp_val,
                    "existing_text": c.existing_record.result.raw_text if c.existing_record and c.existing_record.result else "",
                    "lifecycle": c.lifecycle,
                    "status": c.status,
                    "has_issue": has_issue,
                    "issue_title": card["title"] if card else (c.detail if has_issue else ""),
                    "risk_level": card.get("risk_level", "high") if card else ("high" if has_issue else "none"),
                    "task_id": card.get("task_id") if card else None,
                    "is_stray_footer": bool(is_stray_note or (card and card.get("is_stray_footer"))),
                    "is_modified": is_modified,
                    "is_excluded": is_excluded,
                    "modifications_summary": "；".join(corr_summary),
                    "has_comment": bool(c.comment),
                    "comment": c.comment or "",
                    "committed_version_id": linked.get("version_id"),
                    "worksheet_id": linked.get("worksheet_id"),
                    "is_invalidated": bool(linked.get("is_invalidated")),
                    "invalidation_reason": linked.get("invalidation_reason", ""),
                }

            rows_out.append({
                "row": row_num,
                "test_item": raw_item or interpreted_item or "（原表未标检项／疑似表底备注）",
                "interpreted_item": interpreted_item,
                "method": raw_method or first.interpreted_fields.get("method") or "",
                "criterion": raw_criterion,
                "is_stray_note": is_stray_note,
                "has_issue": row_has_issue,
                "has_modified": row_has_modified,
                "all_excluded": row_all_excluded,
                "cells": cells_map,
            })

        sub_tables.append({
            "block_id": f"{section}:block:{idx}",
            "index": idx,
            "batch": batch,
            "study_title": meta.get("study_title") or "",
            "sample_type": sample_type,
            "study": study,
            "study_label": STUDY_ZH_LABELS.get(study, study or "未识别"),
            "condition": condition,
            "temperature": cond_parts["temperature"],
            "humidity": cond_parts["humidity"],
            "orientation": cond_parts["orientation"],
            "light": cond_parts["light"],
            "presentation": presentation,
            "study_id": study_id,
            "start_date": start_date,
            "storage_location": storage_location,
            "equipment": equipment,
            "location": location,
            "material_stage": material_stage,
            "process_scale": process_scale,
            "batch_phase": batch_phase,
            "linked_worksheet_id": ws_id,
            "linked_worksheet_name": ws_info["name"] if ws_info else "",
            "linked_sample_id": ws_info.get("sample_id") if ws_info else None,
            "missing_template_fields": missing_template_fields,
            "columns": columns,
            "rows": rows_out,
            "candidate_ids": [c.id for c in blk_cands],
            "draft_candidate_ids": [c.id for c in blk_cands if c.lifecycle == "draft"],
            "candidate_count": len(blk_cands),
            "issue_count": issue_count,
            "modified_count": modified_count,
            "excluded_count": excluded_count,
        })

    # Sheet-level identity summary (first non-empty consensus across sub-tables)
    sheet_sample_type = _effective_field(section_cands, "sample_type")
    sheet_study = _effective_field(section_cands, "study")
    sheet_condition = _effective_field(section_cands, "condition")
    sheet_cond_parts = split_condition_parts(sheet_condition, section)
    if linked_worksheets:
        ws_orients = [w["orientation"] for w in linked_worksheets.values() if w.get("orientation")]
        if ws_orients and not sheet_cond_parts["orientation"]:
            sheet_cond_parts["orientation"] = ws_orients[0]

    modifications = _build_modifications_audit(conn, upload["id"], project, section, cand_by_id, linked_by_cand)

    return {
        "section": section,
        "is_committed": is_committed,
        "sheet_identity": {
            "sample_type": sheet_sample_type,
            "study": sheet_study,
            "study_label": STUDY_ZH_LABELS.get(sheet_study, sheet_study or "未识别"),
            "condition": sheet_condition,
            "temperature": sheet_cond_parts["temperature"],
            "humidity": sheet_cond_parts["humidity"],
            "orientation": sheet_cond_parts["orientation"],
            "light": sheet_cond_parts["light"],
            "draft_candidate_ids": [c.id for c in section_cands if c.lifecycle == "draft"],
            "total_candidates": len(section_cands),
            "sub_table_count": len(sub_tables),
        },
        "sub_tables": sub_tables,
        "modifications": modifications,
        "linked_worksheets": list(linked_worksheets.values()),
        "batch_memory": memory,
    }


def update_committed_sheet_metadata(conn, upload: dict[str, Any], command, actor) -> dict[str, Any]:
    """Update display orientation, header metadata, sample scale/phase, and clean worksheet names on committed sheets."""
    project = upload["project"]
    _, linked_worksheets = _linked_worksheets_map(conn, upload["id"], command.section)
    targets = [
        ws for ws in linked_worksheets.values()
        if not command.batch or ws["batch"] == command.batch
    ]
    if not targets:
        raise WorkflowError("no_linked_worksheets", "当前范围尚未生成研究表，请先点击「同步/生成研究表」。", 404)

    updated_sheets = []
    for ws in targets:
        row = conn.execute(
            "SELECT * FROM business_worksheets WHERE id=? AND project=? AND deleted_at IS NULL",
            (ws["id"], project),
        ).fetchone()
        if not row:
            continue
        ident = StudyIdentity.model_validate_json(row["identity_json"])
        layout = json.loads(row["layout_json"]) if row["layout_json"] else {}
        header_meta = dict(layout.get("header_metadata") or {})
        changes: dict[str, Any] = {}

        orient = ws["orientation"]
        if command.orientation is not None:
            layout["display_orientation"] = command.orientation
            orient = command.orientation
            changes["display_orientation"] = command.orientation

        for field_name in ("specification_text", "protocol_number", "storage_location"):
            val = getattr(command, field_name)
            if val is not None:
                cleaned = val.strip()
                header_meta[field_name] = cleaned
                changes[field_name] = cleaned

        if header_meta:
            layout["header_metadata"] = header_meta

        plan_row = conn.execute(
            "SELECT plan_json FROM business_worksheet_plans WHERE sheet_id=? AND version=?",
            (ws["id"], row["plan_version"]),
        ).fetchone()
        new_plan_version = row["plan_version"]
        plan_changed = False
        if plan_row is not None:
            plan = json.loads(plan_row["plan_json"])
            for field_name in ("specification_text", "protocol_number", "storage_location"):
                val = getattr(command, field_name)
                if val is not None and val.strip() != (plan.get(field_name) or ""):
                    plan[field_name] = val.strip()
                    plan_changed = True
            if plan_changed:
                new_plan_version = row["plan_version"] + 1
                conn.execute(
                    "INSERT INTO business_worksheet_plans(sheet_id,version,plan_json,basis,actor_id) VALUES (?,?,?,?,?)",
                    (ws["id"], new_plan_version, encoded(plan), command.reason, actor.id),
                )

        new_name = format_worksheet_display_name(
            ident.batch,
            sample_type=ident.sample_type,
            study=ident.study,
            condition=ident.condition,
            orientation=orient or infer_orientation_from_text(ident.condition, command.section),
            study_id=header_meta.get("protocol_number") or clean_placeholder(ident.study_id),
            presentation=header_meta.get("specification_text") or clean_placeholder(ident.presentation),
        )
        if new_name != row["name"]:
            changes["name"] = {"before": row["name"], "after": new_name}

        conn.execute(
            "UPDATE business_worksheets SET name=?, layout_json=?, plan_version=?, revision=revision+1 WHERE id=?",
            (new_name, encoded(layout), new_plan_version, ws["id"]),
        )
        if changes:
            event(conn, project, ws["id"], "worksheet_metadata_update", actor, command.reason, changes)

        if row["sample_id"] and any(
            getattr(command, f) is not None for f in ("material_stage", "process_scale", "batch_phase")
        ):
            update_sample_metadata(
                conn,
                project,
                row["sample_id"],
                actor,
                material_stage=command.material_stage,
                process_scale=command.process_scale,
                batch_phase=command.batch_phase,
                reason=command.reason,
            )
        updated_sheets.append({"id": ws["id"], "name": new_name})

    rev = bump(conn, project)
    return {"project": project, "base_revision": rev, "updated_worksheets": updated_sheets}

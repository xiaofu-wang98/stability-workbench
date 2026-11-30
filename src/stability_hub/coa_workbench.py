"""0M Release CoA Workbench services (list sheets, import CN/US Word CoA, publish to release ledger, demand-sheet -> worksheets)."""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from .coa import SampleInput, _key, _standard, ensure_sample
from .identity_associations import adopted as get_adopted
from .models import (
    Location,
    RecordKey,
    Result,
    StabilityRecord,
    StandardApplicability,
    digest,
)
from .normalize import NeedsReview, normalize_result
from .parsing import parse_docx
from .permissions import Capability, require
from .workflow_common import WorkflowError, bump, event, project_row, resolve_canonical_project


def _norm_match(text: str) -> str:
    s = re.sub(r"[（(][^()（）]*[）)]", "", text or "")
    s = re.sub(r"[\s·•・/_\-:：,，]+", "", s).casefold()
    return s


def list_project_coa_sheets(conn, project: str) -> list[dict[str, Any]]:
    """List all 0M CoA workbench sheets in a project (latest version per sample × specification)."""
    canonical = resolve_canonical_project(conn, project)
    rows = conn.execute(
        """SELECT cv.sample_id, cv.specification_id, MAX(cv.version) AS version,
                  se.batch, se.material_stage, se.sample_type, se.presentation, se.packaging,
                  se.process_scale, se.batch_phase, se.product_name, se.manufacture_date,
                  se.expiry_date, se.storage_condition,
                  sp.filename AS spec_filename, sp.preview_json
           FROM coa_versions cv
           JOIN sample_entities se ON se.id = cv.sample_id AND se.deleted_at IS NULL
           JOIN specifications sp ON sp.id = cv.specification_id
           WHERE se.project = ?
           GROUP BY cv.sample_id, cv.specification_id
           ORDER BY MAX(cv.created_at) DESC""",
        (canonical,),
    ).fetchall()

    out = []
    for r in rows:
        latest = conn.execute(
            "SELECT values_json, created_at FROM coa_versions WHERE sample_id=? AND specification_id=? AND version=?",
            (r["sample_id"], r["specification_id"], r["version"]),
        ).fetchone()
        vals = json.loads(latest["values_json"]) if latest else {}
        preview = json.loads(r["preview_json"])
        total_rows = len(preview.get("rows", []))
        filled_rows = sum(1 for v in vals.values() if str(v or "").strip())
        # Count published formal release results for this batch
        pub_count = conn.execute(
            """SELECT COUNT(*) FROM workflow_adoptions a
               JOIN workflow_versions v ON v.id = a.version_id
               WHERE a.project=? AND json_extract(v.record_json, '$.key.batch')=?
                 AND json_extract(v.record_json, '$.key.study')='release'""",
            (canonical, r["batch"]),
        ).fetchone()[0]
        out.append({
            "sample_id": r["sample_id"],
            "specification_id": r["specification_id"],
            "spec_filename": r["spec_filename"],
            "version": r["version"],
            "batch": r["batch"],
            "product_name": r["product_name"] or "",
            "material_stage": r["material_stage"] or "",
            "sample_type": r["sample_type"] or "",
            "presentation": r["presentation"] or "",
            "packaging": r["packaging"] or "",
            "process_scale": r["process_scale"] or "",
            "batch_phase": r["batch_phase"] or "",
            "manufacture_date": r["manufacture_date"] or "",
            "expiry_date": r["expiry_date"] or "",
            "storage_condition": r["storage_condition"] or "",
            "filled_count": filled_rows,
            "total_rows": total_rows,
            "published_release_count": pub_count,
            "updated_at": latest["created_at"] if latest else "",
        })
    return out


def normalize_manufacture_date(raw: str) -> str:
    raw = (raw or "").strip()
    match = re.fullmatch(r"(\d{4})\s*[./年-]\s*(\d{1,2})\s*[./月-]\s*(\d{1,2})\s*日?", raw)
    if match:
        try:
            return date(*(int(part) for part in match.groups())).isoformat()
        except ValueError:
            pass
    return ""


def docx_manufacture_evidence(parsed, sample) -> dict[str, Any]:
    matches = {}
    for observation in parsed.observations:
        raw = observation.fields.get("manufacture_date", "")
        if raw:
            loc = observation.evidence.get("manufacture_date")
            matches.setdefault(raw, loc.model_dump(mode="json") if loc else None)
    if not matches and (raw := parsed.metadata.get("manufacture_date")):
        matches[raw] = None
    if not matches:
        return {}
    batch = re.sub(r"\s+", "", parsed.metadata.get("batch", "")).casefold()
    material = parsed.metadata.get("sample_type")
    identities = {
        (re.sub(r"\s+", "", obs.fields.get("batch", "")).casefold(), obs.fields.get("sample_type") or material)
        for obs in parsed.observations if obs.fields.get("manufacture_date")
    }
    expected = re.sub(r"\s+", "", sample["batch"]).casefold()
    if batch != expected or (material and material != sample["sample_type"]) or any(
        (b and b != expected) or (t and t != sample["sample_type"]) for b, t in identities
    ):
        raise WorkflowError("coa_sample_scope", "COA 生产日期对应的批号或材料类别与所选样品不一致。", 409)
    normalized = {normalize_manufacture_date(raw) for raw in matches}
    if len(normalized) != 1 or "" in normalized:
        return {"candidates": [{"raw": raw, "location": loc} for raw, loc in matches.items()],
                "warning": "COA 生产日期有冲突或无法识别，请核对原件。"}
    value = next(iter(normalized))
    current = sample["manufacture_date"]
    return {"value": value, "current": current,
            "candidates": [{"raw": raw, "location": loc} for raw, loc in matches.items()],
            **({"warning": "COA 生产日期与已登记日期不一致，请先核对样品资料。"}
               if current and normalize_manufacture_date(current) != value else {})}


def parse_imported_docx(data: bytes, filename: str):
    with TemporaryDirectory(prefix="coa-import-") as td:
        p = Path(td) / (Path(filename).name or "coa.docx")
        p.write_bytes(data)
        return parse_docx(p)


def import_docx_into_coa(conn, sample_id: str, specification_id: str, data: bytes, filename: str) -> dict[str, Any]:
    """Parse a controlled CN or US English Word CoA (.docx) and map results onto specification row keys."""
    sample_row = conn.execute("SELECT * FROM sample_entities WHERE id=? AND deleted_at IS NULL", (sample_id,)).fetchone()
    if sample_row is None:
        raise WorkflowError("sample_missing", "找不到所选样品。", 404)
    sample = dict(sample_row)
    spec, preview = _standard(conn, specification_id, sample)
    spec_rows = preview.get("rows", [])

    parsed = parse_imported_docx(data, filename)
    manufacture = docx_manufacture_evidence(parsed, sample)

    # Index spec rows by normalized (item, criterion) for deterministic matching
    used_keys: set[str] = set()
    mapped: dict[str, str] = {}
    unmatched: list[dict[str, str]] = []

    for obs in parsed.observations:
        o_item = obs.fields.get("test_item", "")
        o_method = obs.fields.get("method", "")
        o_crit = obs.fields.get("criterion", "")
        o_res = (obs.fields.get("result", "") or "").strip()
        if not o_res:
            continue

        o_item_norm = _norm_match(o_item)
        o_crit_norm = _norm_match(o_crit)
        best_row = None
        best_score = 0

        for sr in spec_rows:
            k = _key(sr)
            if k in used_keys:
                continue
            s_item_norm = _norm_match(sr.get("item", ""))
            s_crit_norm = _norm_match(sr.get("criterion", ""))
            s_method_norm = _norm_match(sr.get("method", ""))
            score = 0
            if o_item_norm and s_item_norm and (o_item_norm == s_item_norm or s_item_norm in o_item_norm or o_item_norm in s_item_norm):
                score += 5
            if o_crit_norm and s_crit_norm and (o_crit_norm[:12] in s_crit_norm or s_crit_norm[:12] in o_crit_norm):
                score += 4
            if o_method and s_method_norm and _norm_match(o_method) in s_method_norm:
                score += 2
            if score > best_score:
                best_score = score
                best_row = sr

        if best_row is not None and best_score >= 4:
            k = _key(best_row)
            used_keys.add(k)
            mapped[k] = o_res
        else:
            unmatched.append({"item": o_item, "method": o_method, "result": o_res})

    return {
        "filename": filename,
        "parsed_count": len(parsed.observations),
        "matched_count": len(mapped),
        "mapped_values": mapped,
        "unmatched": unmatched,
        "metadata": parsed.metadata,
        "manufacture_date": manufacture,
    }


def publish_coa_to_release(
    conn,
    versions,
    sample_id: str,
    specification_id: str,
    actor,
    *,
    reason: str = "从 0M 放行 CoA 工作台发布正式放行结果",
) -> dict[str, Any]:
    """Publish saved 0M CoA workbench values as formal adopted study='release' observations."""
    require(actor, Capability.CONFIRM_FACT)
    sample_row = conn.execute("SELECT * FROM sample_entities WHERE id=? AND deleted_at IS NULL", (sample_id,)).fetchone()
    if sample_row is None:
        raise WorkflowError("sample_missing", "找不到对应样品记录。", 404)
    sample = dict(sample_row)
    project = sample["project"]
    spec, preview = _standard(conn, specification_id, sample)
    latest = conn.execute(
        "SELECT version, values_json FROM coa_versions WHERE sample_id=? AND specification_id=? ORDER BY version DESC LIMIT 1",
        (sample_id, specification_id),
    ).fetchone()
    if latest is None:
        raise WorkflowError("coa_empty", "请先保存至少一条 0M 放行结果后再发布。", 400)

    values = json.loads(latest["values_json"])
    if not any(str(v or "").strip() for v in values.values()):
        raise WorkflowError("coa_empty", "当前 CoA 表尚无已填结果，无法发布。", 400)

    spec_by_key = {_key(r): r for r in preview.get("rows", [])}
    published_ids: list[str] = []
    skipped_same = 0
    coa_ref = f"coa_workbench:{sample_id}:{specification_id}:v{latest['version']}"

    for row_key, raw_val in values.items():
        val_txt = str(raw_val or "").strip()
        if not val_txt or row_key not in spec_by_key:
            continue
        sr = spec_by_key[row_key]
        item_label = (sr.get("item") or "").strip() or f"Item_{row_key}"
        method_label = (sr.get("method") or "").strip() or "未注明"
        criterion_txt = (sr.get("criterion") or "").strip()
        tbl_num, row_num = int(sr.get("table", 1)), int(sr.get("row", 1))

        try:
            parsed_res = normalize_result(val_txt, "", "numeric")
        except NeedsReview:
            parsed_res = Result(status="text", raw_text=val_txt)
        rec_key = RecordKey(
            project=project,
            sample_type=sample["sample_type"],
            sample_id=sample["id"],
            purpose=sample["purpose"] if sample.get("purpose") in {"routine", "reference", "unknown"} else "routine",
            reporting_basis="",
            batch=sample["batch"],
            presentation=sample["presentation"] or "未注明",
            study="release",
            study_id=spec["filename"],
            condition="release",
            month=None,
            day=None,
            item=item_label,
            method=method_label,
            method_version="not_reported",
        )
        loc = Location(format="docx", section=f"table {tbl_num}", row=row_num, column=3)
        record = StabilityRecord(
            key=rec_key,
            result=parsed_res,
            standards=(
                StandardApplicability(
                    criterion_text=criterion_txt,
                    source=loc,
                ),
            ) if criterion_txt else (),
        )
        slot_id = rec_key.slot_id
        existing = get_adopted(conn, project, slot_id)
        if existing:
            prev_rec = StabilityRecord.model_validate_json(existing["record_json"])
            if prev_rec.result.raw_text.strip() == val_txt:
                skipped_same += 1
                continue
            intent = "correction"
            previous = existing
            current = existing
        else:
            intent = "initial"
            previous = None
            current = None

        vid = versions.record_worksheet_result(
            conn,
            record,
            actor=actor,
            previous=previous,
            current=current,
            intent=intent,
            reason=reason,
            source={
                "kind": "coa_workbench",
                "worksheet_id": coa_ref,
                "sample_id": sample_id,
                "specification_id": specification_id,
                "coa_version": latest["version"],
                "row_key": row_key,
                "raw_text": val_txt,
            },
        )
        published_ids.append(vid)

    rev = bump(conn, project) if published_ids else project_row(conn, project)["revision"]
    if published_ids:
        event(
            conn,
            project,
            sample_id,
            "publish_coa_release",
            actor,
            reason,
            {
                "specification_id": specification_id,
                "coa_version": latest["version"],
                "published_count": len(published_ids),
                "skipped_same": skipped_same,
            },
        )
    return {
        "project": project,
        "sample_id": sample_id,
        "specification_id": specification_id,
        "coa_version": latest["version"],
        "published_count": len(published_ids),
        "skipped_same": skipped_same,
        "result_version_ids": published_ids,
        "base_revision": rev,
    }


def create_worksheets_from_demand_sheet(
    store,
    worksheets,
    project: str,
    payload: dict[str, Any],
    actor,
) -> dict[str, Any]:
    """Create Stability Worksheets directly from parsed Production Sample Demand Sheet studies."""
    from .business_worksheets import (
        CreateWorksheet,
        CustomWorksheetItem,
        PlannedPoint,
        StudyIdentity,
        WorksheetCriteria,
        format_worksheet_display_name,
    )
    from .platform_catalog import resolve_category_metadata

    require(actor, Capability.CONFIRM_FACT)
    batch = str(payload.get("batch") or "").strip()
    if not batch:
        raise WorkflowError("missing_batch", "请填写样品批号后再一键生成稳定性研究表。")
    sample_type = str(payload.get("sample_type") or "DP").strip()
    if sample_type not in {"DS", "DP", "placebo"}:
        sample_type = "DP"
    material_stage = str(payload.get("material_stage") or {"DS": "原液", "DP": "制剂", "placebo": "安慰剂"}[sample_type]).strip()
    presentation = str(payload.get("presentation") or "").strip()
    packaging = str(payload.get("packaging") or "").strip()
    product_name = str(payload.get("product_name") or "").strip()
    purpose = str(payload.get("purpose") or "routine").strip() or "routine"
    protocol_number = str(payload.get("protocol_number") or "").strip()
    process_scale = str(payload.get("process_scale") or "").strip()
    batch_phase = str(payload.get("batch_phase") or "").strip()
    start_str = str(payload.get("start_date") or "").strip()
    try:
        start_dt = date.fromisoformat(start_str) if start_str else date.today()
    except ValueError:
        start_dt = date.today()

    studies = payload.get("studies") or []
    if not studies:
        raise WorkflowError("empty_studies", "请至少选择一组稳定性研究矩阵。")

    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        canonical = resolve_canonical_project(conn, project)
        sample = ensure_sample(
            conn,
            canonical,
            SampleInput(
                batch=batch,
                material_stage=material_stage,
                sample_type=sample_type,
                presentation=presentation,
                packaging=packaging,
                purpose=purpose if purpose in {"routine", "reference", "unknown"} else "routine",
                process_scale=process_scale,
                batch_phase=batch_phase,
                product_name=product_name,
            ),
            actor,
        )
    created: list[dict[str, Any]] = []

    for st in studies:
        st_type = st.get("study") if st.get("study") in {"long_term", "accelerated", "stress"} else "long_term"
        cond = str(st.get("condition") or "").strip() or ("5℃±3℃" if st_type == "long_term" else "25℃±2℃ · 60%RH±5%RH")
        orient = str(st.get("orientation") or "").strip()
        spec_pres = str(st.get("presentation") or presentation or "未注明").strip()
        st_items = st.get("items") or []
        st_points = st.get("points") or []
        if not st_items or not st_points:
            continue

        custom_items: list[CustomWorksheetItem] = []
        item_ids: list[str] = []
        row_criteria: dict[str, WorksheetCriteria] = {}
        item_id_by_name: dict[str, str] = {}

        for idx, it in enumerate(st_items, 1):
            label = str(it.get("item") or "").strip()
            if not label:
                continue
            method = str(it.get("method") or "").strip() or "未注明"
            crit = str(it.get("criterion") or "").strip()
            cat = resolve_category_metadata(item_text=label, method_text=method)
            cid = f"local_demand_{digest([canonical, batch, st_type, label, method, idx])[:12]}"
            inferred_unit = "%" if ("%" in crit or "％" in crit) else ""
            custom_items.append(
                CustomWorksheetItem(
                    id=cid,
                    label=label,
                    method=method,
                    unit=inferred_unit,
                    result_type="numeric",
                    category_code=cat["category_code"],
                    display_order=cat["display_order"],
                )
            )
            item_ids.append(cid)
            item_id_by_name[label] = cid
            if crit:
                row_criteria[cid] = WorksheetCriteria(specification_links=(), criteria_text=crit)

        planned_points: list[PlannedPoint] = []
        for pt in st_points:
            if isinstance(pt, dict):
                unit = pt.get("unit", "M")
                amt = int(pt.get("amount", 0))
                lbl = pt.get("label") or f"{amt}{unit}"
            else:
                lbl = str(pt)
                m = re.match(r"(\d+)\s*([MD])?", lbl, re.I)
                amt = int(m.group(1)) if m else 0
                unit = (m.group(2) or "M").upper() if m else "M"
            p_date = start_dt + timedelta(days=amt if unit == "D" else amt * 30)
            req_ids = tuple(
                item_id_by_name[str(it.get("item") or "").strip()]
                for it in st_items
                if str(it.get("item") or "").strip() in item_id_by_name
                and lbl in (it.get("required_points") or [])
            )
            planned_points.append(
                PlannedPoint(
                    unit="D" if unit == "D" else "M",
                    amount=amt,
                    planned_date=p_date,
                    required_items=req_ids or tuple(item_ids),
                )
            )

        ws_name = format_worksheet_display_name(
            batch=batch,
            sample_type=sample_type,
            study=st_type,
            condition=cond,
            orientation=orient,
            study_id=protocol_number,
            presentation=spec_pres,
        )
        cmd = CreateWorksheet(
            idempotency_key=f"demand-{uuid4().hex}",
            name=ws_name,
            identity=StudyIdentity(
                sample_id=sample["id"],
                sample_type=sample_type,
                purpose=purpose if purpose in {"routine", "reference", "unknown"} else "routine",
                batch=batch,
                presentation=spec_pres,
                study=st_type,
                study_id=protocol_number or f"DEMAND-{canonical}",
                condition=cond,
                orientation=orient,
            ),
            start_date=start_dt,
            basis=f"由生产样品需求表《{payload.get('filename') or '样品需求表'}》生成",
            items=tuple(item_ids),
            custom_items=tuple(custom_items),
            points=tuple(planned_points),
            product_name=product_name,
            protocol_number=protocol_number,
            specification_text=spec_pres,
            sample_id=sample["id"],
            material_stage=material_stage,
            packaging=packaging,
            process_scale=process_scale,
            batch_phase=batch_phase,
            item_standards={},
            row_criteria=row_criteria,
            protocol_row_items={},
        )
        ws_view = worksheets.create(canonical, cmd, actor)
        created.append({"id": ws_view["id"], "name": ws_view.get("name") or ws_name, "study": st_type, "condition": cond})

    return {"project": canonical, "sample_id": sample["id"], "created": created, "count": len(created)}

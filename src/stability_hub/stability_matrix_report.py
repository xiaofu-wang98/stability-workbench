"""IP128 controlled stability report with frozen sources and editable trends."""
from collections import defaultdict
from datetime import date
from hashlib import sha256
import json
from pathlib import Path, PurePath
import re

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
    detect_orientation_from_entries,
    extract_abbreviations,
    orientation_sort_key,
    style_controlled_table,
)
from .display_formatting import format_numeric_by_criterion, translate_qc_text
from .models import StabilityRecord
from .platform_catalog import resolve_category_metadata
from .reporting import reported_text, source_result_notes
from .stability_summary import visible
from .workflow_common import WorkflowError
from .word_trend_chart import add_editable_trend, verify_editable_trends

TEMPLATE = "stability-ip128-1"
STUDY_ORDER = {"long_term": 0, "accelerated": 1, "stress": 2}
STUDIES_ZH = {"long_term": "长期稳定性", "accelerated": "加速稳定性", "stress": "强力破坏稳定性"}
STUDIES_EN = {"long_term": "Long-term Stability", "accelerated": "Accelerated Stability", "stress": "Stress Study"}
SAMPLE_TYPES = {"DS": ("原液", "Drug Substance"), "DP": ("成品", "Drug Product"), "placebo": ("安慰剂", "Placebo")}
PURPOSES = {"routine": "常规样品", "reference": "参考品", "unknown": ""}
_PROTOCOL_NUMBER = re.compile(r"STB\([A-Z]+\)-[A-Z0-9]+(?:-[A-Z0-9]+)+(?:\.\d+)?", re.I)


def _record(entry):
    return StabilityRecord.model_validate_json((entry["adopted"] or entry["display"])["record_json"])


def validate_stability_scope(snapshot):
    groups = defaultdict(set)
    categories = set()
    for entry in snapshot["entries"]:
        key = _record(entry).key
        if key.study == "release":
            raise WorkflowError("report_stability_scope", "此模板仅接受稳定性结果。请筛选考察类型或排除放行记录。")
        categories.add((key.sample_type, key.purpose))
        groups[key.batch].add((visible(key.presentation), key.sample_id))
    if len(categories) != 1 or any(
        len({presentation for presentation, _ in identities if presentation}) > 1 or
        len({sample_id for _, sample_id in identities if sample_id}) > 1
        for identities in groups.values()
    ):
        raise WorkflowError("report_stability_scope", "请选择同材料类别和用途的批次，并明确每批的样品身份及规格。")


def read_report_protocol(draft):
    from .protocol_preview import inspect_protocol

    if sha256(draft["source"]).hexdigest() != draft["id"]:
        raise WorkflowError("source_integrity", "原稳定性方案校验失败。", 409)
    preview = json.loads(draft["preview_json"])
    if "report" not in preview:
        preview = inspect_protocol(draft["source"])
    stem = PurePath(draft["filename"]).stem
    match = _PROTOCOL_NUMBER.search(stem)
    number = re.sub(r"-\d+\.\d+$", "", match[0]) if match else ""
    title = stem[match.end():].lstrip(" .-") if match else stem
    title = title.strip()
    return {**preview, "id": draft["id"], "filename": draft["filename"], "number": number, "title": title}


def _same_batch(left, right):
    return re.sub(r"\s+", "", left).casefold() == re.sub(r"\s+", "", right).casefold()


def _sample_in_protocol(protocol, batch, *, linked=False):
    rows = protocol["report"]["samples"]
    matching = [row for row in rows if _same_batch(row.get("batch", ""), batch)]
    if not matching and linked and len(rows) == 1 and re.fullmatch(r"\s*(?:待定|TBD)?\s*", rows[0].get("batch", ""), re.I):
        return rows
    return matching


def _select_protocol(conn, cache, batch, study_id, draft_id=None):
    if draft_id:
        if draft_id not in cache:
            draft = conn.execute("SELECT * FROM protocol_drafts WHERE id=?", (draft_id,)).fetchone()
            cache[draft_id] = read_report_protocol(draft) if draft else None
        return cache[draft_id]
    if not _PROTOCOL_NUMBER.fullmatch(study_id or ""):
        return None
    candidates = conn.execute(
        "SELECT * FROM protocol_drafts WHERE instr(upper(filename),upper(?))>0", (study_id,),
    )
    found = []
    for draft in candidates:
        if draft["id"] not in cache:
            cache[draft["id"]] = read_report_protocol(draft)
        protocol = cache[draft["id"]]
        if protocol["number"].upper() == study_id.upper() and _sample_in_protocol(protocol, batch):
            found.append(protocol)
    return found[0] if len(found) == 1 else None


def _release_manufacture_sources(conn, project, batches):
    from .coa_workbench import docx_manufacture_evidence, normalize_manufacture_date
    from .parsing import parse_docx
    from .result_queries import selected_rows
    from .workflow_contracts import ResultFilter

    found = defaultdict(dict)
    parsed = {}
    for _, adopted in selected_rows(conn, project, ResultFilter(study="release")):
        if not adopted:
            continue
        key = StabilityRecord.model_validate_json(adopted["record_json"]).key
        if key.batch not in batches:
            continue
        for source in json.loads(adopted["source_json"]):
            if not source.get("filename", "").lower().endswith(".docx") or not source.get("document_hash"):
                continue
            hash_id = source["document_hash"]
            token = (key.batch, key.sample_type, key.sample_id)
            if hash_id in found[token]:
                continue
            raw = source.get("raw_json") or {}
            fields = raw.get("fields", {})
            if raw_date := fields.get("manufacture_date"):
                if not _same_batch(fields.get("batch", ""), key.batch):
                    continue
                if fields.get("sample_type") not in (None, "", key.sample_type):
                    continue
                date_candidate = {"value": normalize_manufacture_date(raw_date),
                                  "candidates": [{"raw": raw_date, "location": raw.get("evidence", {}).get("manufacture_date")}]}
            else:
                # Older COA imports did not distinguish production and testing dates.
                if hash_id not in parsed:
                    doc = conn.execute("SELECT stored_path FROM documents WHERE sha256=?", (hash_id,)).fetchone()
                    path = Path(doc["stored_path"]) if doc else None
                    parsed[hash_id] = parse_docx(path) if path and path.is_file() and sha256(path.read_bytes()).hexdigest() == hash_id else None
                if not parsed[hash_id]:
                    continue
                try:
                    date_candidate = docx_manufacture_evidence(parsed[hash_id], {
                        "batch": key.batch, "sample_type": key.sample_type, "manufacture_date": "",
                    })
                except WorkflowError as exc:
                    if exc.code != "coa_sample_scope":
                        raise
                    continue
            if date_candidate:
                found[token][hash_id] = {
                    "source_id": hash_id, "filename": source["filename"], "result_version_id": adopted["id"], **date_candidate,
                }
    return found


def _sample_source(conn, project, records, protocols, release_sources, warnings):
    first = records[0].key
    sample_id = next((record.key.sample_id for record in records if record.key.sample_id), None)
    rows = conn.execute(
        "SELECT id,product_name,packaging,presentation,batch_phase,manufacture_date,material_stage,purpose "
        "FROM sample_entities WHERE project=? AND batch=? AND sample_type=? AND deleted_at IS NULL",
        (project, first.batch, first.sample_type),
    ).fetchall()
    presentations = {visible(record.key.presentation) for record in records} - {""}
    candidates = [row for row in rows if (
        row["id"] == sample_id if sample_id else (
            (row["material_stage"] == "参考品") == (first.purpose == "reference")
            and (not presentations or visible(row["presentation"]) in presentations)
        )
    )]
    if len(candidates) > 1:
        warnings.append(f"{first.batch}：有多个同批样品，生产日期待核对。")
    sample = dict(candidates[0]) if len(candidates) == 1 else {}
    date_evidence = []
    if sample.get("id") and sample.get("manufacture_date"):
        for row in conn.execute(
            """SELECT detail_json FROM workflow_events WHERE project=? AND subject_id=?
               AND action='coa_manufacture_confirmed' ORDER BY sequence""",
            (project, sample["id"]),
        ):
            detail = json.loads(row["detail_json"])
            if detail.get("value") == sample["manufacture_date"]:
                date_evidence.append(detail)

    registered_date = sample.get("manufacture_date", "")
    from .coa_workbench import normalize_manufacture_date

    if len(candidates) <= 1:
        for (batch, material, source_sample), refs in release_sources.items():
            if batch == first.batch and material == first.sample_type and (
                not source_sample or (sample.get("id") or sample_id) == source_sample
            ):
                date_evidence.extend(refs.values())
    dates = {source.get("value", "") for source in date_evidence}
    if registered_date:
        dates.add(normalize_manufacture_date(registered_date) or registered_date)
    if len(dates) > 1 or "" in dates:
        warnings.append(f"{first.batch}：COA 生产日期存在不同来源值，请核对。")
    manufacture_date = _one(dates) if "" not in dates else ""

    choices = [row for protocol in protocols.values() for row in _sample_in_protocol(protocol, first.batch, linked=True)]
    if not choices:
        warnings.append(f"{first.batch}：关联方案未识别到该批样品表。")
    base = {}
    for field in ("product_name", "packaging", "packaging_spec", "strength", "purpose"):
        text = {row[field] for row in choices if row.get(field)}
        if field == "product_name" and not text and choices:
            text = {p["report"]["product_name"] for p in protocols.values()
                    if _sample_in_protocol(p, first.batch, linked=True) and p["report"].get("product_name")}
        if len(text) == 1:
            base[field] = next(iter(text))
        elif text:
            warnings.append(f"{first.batch}：关联方案的{ {'product_name':'品名','packaging':'包装','packaging_spec':'包装及规格','strength':'规格','purpose':'用途'}[field]}不一致。")
    for field, label in (("product_name", "品名"), ("packaging", "包装信息")):
        if not base.get(field) and not (field == "packaging" and base.get("packaging_spec")):
            warnings.append(f"{first.batch}：{label}待核对。")
    packaging = base.get("packaging", "") or base.get("packaging_spec", "")
    strength = base.get("strength", "")
    if not strength and not base.get("packaging") and packaging:
        components = [re.split(r"[，,]", line, maxsplit=1) for line in packaging.splitlines()]
        if all(len(parts) == 2 and re.search(r"\b\d+(?:\.\d+)?\s*(?:mg|ml|μl)\s*[/／]", parts[1], re.I)
               for parts in components):
            packaging, strength = ("\n".join(parts[column].strip() for parts in components) for column in (0, 1))
    return {
        "sample_id": sample.get("id"),
        "sample_type": first.sample_type,
        "product_name": base.get("product_name", ""),
        "packaging": packaging,
        "strength": strength or _one(presentations),
        "purpose": base.get("purpose", "") or sample.get("batch_phase") or PURPOSES[first.purpose],
        "manufacture_date": manufacture_date,
        "manufacture_sources": date_evidence,
        "plan_samples": choices,
    }


def freeze_worksheet_evidence(flow, conn, snapshot, actor, *, include_release, include_planned):
    from .business_worksheets import BusinessWorksheets
    from .result_versions import ResultVersions

    project = snapshot["project"]
    entries = {entry["display"]["slot_id"]: entry for entry in snapshot["entries"]}
    sheet_ids = {
        row["sheet_id"]
        for row in conn.execute(
            """SELECT s.slot_id,s.sheet_id FROM business_worksheet_slots s
               JOIN business_worksheets w ON w.id=s.sheet_id WHERE w.project=? AND w.deleted_at IS NULL""", (project,),
        )
        if row["slot_id"] in entries
    }
    worksheets = BusinessWorksheets(flow, ResultVersions(flow))
    evidence, sheets, protocols, cache = {}, {}, {}, {}
    by_batch = defaultdict(dict)
    warnings = []
    as_of = date.today().isoformat()
    for sheet_id in sorted(sheet_ids):
        view = worksheets.get(sheet_id, actor, _conn=conn)
        identity = view["identity"]
        batch = identity["batch"]
        protocol = _select_protocol(conn, cache, batch, visible(identity["study_id"]), view.get("protocol_draft_id"))
        if protocol:
            protocols[protocol["id"]] = protocol
            by_batch[batch][protocol["id"]] = protocol
        points = view["points"]
        rows = {row["id"]: row for row in view["rows"]}
        release = {cell["row_id"]: cell for cell in view["cells"] if cell.get("release_reference")}
        present = {(cell["row_id"], cell["point_id"]): cell for cell in view["cells"]}
        completed = {
            point["id"] for point in points if point["required_row_ids"] and all(
                (cell := present.get((row_id, point["id"]), {}))
                and (cell.get("adopted") or (cell.get("release_reference") or {}).get("current"))
                for row_id in point["required_row_ids"]
            )
        }
        sheets[sheet_id] = {
            "identity": identity,
            "plan_version": view["plan_version"],
            "protocol_id": protocol["id"] if protocol else None,
            "protocol_table": view.get("protocol_table"),
            "protocol_number": visible(view.get("protocol_number") or identity["study_id"]),
            "placement_date": view["start_date"],
            "equipment": view.get("equipment", ""),
            "site": view.get("location", ""),
            "points": [{k: point[k] for k in ("unit", "amount")} for point in points],
            "completed_points": [(point["unit"], point["amount"]) for point in points if point["id"] in completed],
        }
        selected_by_row = defaultdict(set)
        for cell in view["cells"]:
            if cell["slot_id"] in entries:
                selected_by_row[cell["row_id"]].add(cell["point_id"])
        for cell in view["cells"]:
            slot = cell["slot_id"]
            if slot not in entries:
                continue
            row_id = cell["row_id"]
            selected_points = selected_by_row[row_id]
            item = {
                "worksheet_id": sheet_id,
                "worksheet_name": view.get("name", ""),
                "orientation": identity.get("orientation") or (view.get("layout") or {}).get("display_orientation") or "",
                "row_id": row_id,
                "plan_version": view["plan_version"],
                "criteria_text": rows[row_id].get("criteria_text", ""),
                "standards": rows[row_id].get("standards", []),
                "points": [{
                    "unit": p["unit"], "amount": p["amount"],
                    "state": ("N/A" if row_id not in p["required_row_ids"] else
                              "" if (row_id, p["id"]) in present else
                              "未到期" if p["planned_date"] > as_of else "已到期未录入"),
                } for p in points] if include_planned else [],
                "events": [
                    e for e in view.get("events", [])
                    if e["row_id"] in (None, row_id) and (e["point_id"] is None or e["point_id"] in selected_points)
                ],
            }
            if include_release and row_id in release:
                origin = release[row_id]
                item["release"] = {
                    **origin["release_reference"],
                    "raw": origin["raw"],
                    "source_ids": origin["display"]["source_ids"],
                }
            evidence[slot] = item

    records = defaultdict(list)
    slot_protocol = {}
    for slot, entry in entries.items():
        record = _record(entry)
        key = record.key
        records[key.batch].append(record)
        sheet = sheets.get(evidence.get(slot, {}).get("worksheet_id"), {})
        protocol = protocols.get(sheet.get("protocol_id"))
        if not protocol:
            protocol = _select_protocol(conn, cache, key.batch, visible(key.study_id))
        if protocol:
            protocols[protocol["id"]] = protocol
            by_batch[key.batch][protocol["id"]] = protocol
            slot_protocol[slot] = protocol["id"]
    release_sources = _release_manufacture_sources(conn, project, records)
    samples = {
        batch: _sample_source(conn, project, values, by_batch[batch], release_sources, warnings)
        for batch, values in sorted(records.items())
    }
    for batch, sample in samples.items():
        if not sample["manufacture_date"]:
            warnings.append(f"{batch}：缺少已核对的生产日期。")
        if not any(s["placement_date"] for s in sheets.values() if s["identity"]["batch"] == batch) and not any(
            row.get("start_date") for row in sample["plan_samples"]
        ):
            warnings.append(f"{batch}：缺少已核对的样品放入时间。")
    if not any(p["report"]["reference_standards"] for p in protocols.values()):
        warnings.append("关联方案未识别到参考品信息。")
    return evidence, {
        "sheets": sheets,
        "protocols": protocols,
        "slot_protocol": slot_protocol,
        "samples": samples,
        "warnings": list(dict.fromkeys(warnings)),
        "include_planned": include_planned,
    }



def _one(values):
    distinct = set(filter(None, values))
    return next(iter(distinct)) if len(distinct) == 1 else ""


def _date_text(value, pattern):
    from .coa_workbench import normalize_manufacture_date

    normalized = normalize_manufacture_date(value)
    return date.fromisoformat(normalized).strftime(pattern) if normalized else value


def _language_value(value, lang):
    first, _, second = value.partition("\n")
    return (second or first).strip() if lang == "en" else first.strip()


def _protocol_matrix(protocol, study, table):
    matrices = [m for m in protocol["matrices"] if m["study"] in (study, None)]
    if table:
        return next((m for m in matrices if m["table"] == table), {})
    return matrices[0] if len(matrices) == 1 else {}


def _condition_key(value):
    return re.sub(r"[\s,，.。·]", "", value.upper().replace("°C", "℃"))


def _planned_conditions(matrix):
    conditions = {}
    for candidate in matrix.get("conditions", []):
        text = candidate["text"].splitlines()[0]
        text = re.sub(r"^(?:[\d.]+\s*)?(?:考察条件|Storage condition|Study condition)\s*[:：]\s*", "", text, flags=re.I)
        text = re.sub(r"[,，]\s*\d+\s*[MD]\s*[。.]*$", "", text, flags=re.I).rstrip("。.")
        if text:
            conditions.setdefault(_condition_key(text), text)
    return conditions


def _report_groups(snapshot):
    evidence = snapshot.get("worksheet_evidence", {})
    context = snapshot.get("report_sources", {})
    groups = defaultdict(list)
    for entry in snapshot["entries"]:
        record = _record(entry)
        key = record.key
        origin = evidence.get(entry["display"]["slot_id"], {})
        groups[(key.study, key.batch, visible(key.study_id), key.condition, "D" if key.day is not None else "M",
                key.reporting_basis, origin.get("orientation", ""))].append((entry, record))

    out = []
    for (study, batch, study_id, condition, unit, basis, orientation), entries in groups.items():
        orientation = orientation or detect_orientation_from_entries(entries, snapshot, language="zh")
        origins = [evidence.get(entry["display"]["slot_id"], {}) for entry, _ in entries]
        sheets = [context["sheets"][sid] for sid in sorted({o["worksheet_id"] for o in origins if "worksheet_id" in o})]
        protocol_ids = {context.get("slot_protocol", {}).get(e["display"]["slot_id"]) for e, _ in entries}
        protocols = [context["protocols"][pid] for pid in sorted(protocol_ids - {None})]
        matrices = [_protocol_matrix(plan, study, next((s.get("protocol_table") for s in sheets
                                                       if s.get("protocol_id") == plan["id"]), None)) for plan in protocols]
        sourcepoints = {p["amount"] for m in matrices for p in m.get("points", []) if p["unit"] == unit}
        scheduled = sourcepoints or {p["amount"] for sheet in sheets for p in sheet["points"] if p["unit"] == unit}
        declared = _one(row.get("start_date", "") for plan in protocols for row in _sample_in_protocol(plan, batch, linked=True))
        placement = declared or _one(s["placement_date"] for s in sheets)
        if not placement and len(context.get("samples", {})) <= 1:
            placement = snapshot["stability_document"].get("start_date", "").strip()
        planned_conditions = {key: value for matrix in matrices for key, value in _planned_conditions(matrix).items()}
        condition_text = re.sub(r"\s+·\s+", "，", planned_conditions.get(_condition_key(condition), condition))
        if orientation and orientation not in condition_text:
            condition_text += f"，{orientation}"
        observed = {r.key.day if unit == "D" else r.key.month for e, r in entries if e["adopted"]}
        completed = {n for s in sheets for u, n in s["completed_points"] if u == unit}
        if not context.get("include_planned"):
            completed &= observed
        out.append({
            "study": study, "batch": batch, "study_id": study_id, "condition": condition,
            "condition_text": condition_text, "orientation": orientation, "unit": unit, "basis": basis,
            "entries": entries, "sheets": sheets, "protocols": protocols, "origins": origins,
            "scheduled": scheduled, "placement_date": placement, "observed": observed, "completed": completed,
        })
    return sorted(out, key=lambda g: (
        STUDY_ORDER[g["study"]], g["condition"], orientation_sort_key(g["orientation"]),
        g["batch"], g["study_id"], g["unit"], g["basis"],
    ))


def _table_contents(table):
    return [tuple(cell.text for cell in row.cells) for row in table.rows]


class ReportLayout:
    def __init__(self, doc, settings, title, project):
        self.doc = doc
        self.lang = settings["language"]
        self.header = {
            "title": title, "doc_type": "TD", "doc_number": settings["document_number"].strip() or f"STB(C)-QC-{project}-R",
            "version": settings["version"].strip() or "1.0", "language": self.lang,
        }
        self.expected = []
        self.landscape = False
        self.table_number = 0
        configure_section_geometry(doc.sections[0])
        apply_controlled_header_footer(doc.sections[0], **self.header)

    def section(self, landscape):
        if landscape != self.landscape:
            add_section_break(self.doc, landscape=landscape, **self.header)
            self.landscape = landscape

    def table(self, rows, widths, *, header_rows=1, merges=(), center=(), label_col=(), font=8.5):
        table = self.doc.add_table(rows=len(rows), cols=len(widths))
        for row, values in zip(table.rows, rows, strict=True):
            for cell, value in zip(row.cells, values, strict=True):
                cell.text = str(value)
        for r1, c1, r2, c2 in merges:
            text = table.cell(r1, c1).text
            table.cell(r1, c1).merge(table.cell(r2, c2)).text = text
        style_controlled_table(table, header_rows=header_rows, col_widths_in=widths, center_cols=center,
                               font_size=font, header_fill="D9D9D9")
        if label_col:
            from .controlled_docx import set_cell_shading
            for row in table.rows[header_rows:]:
                for i in label_col:
                    set_cell_shading(row.cells[i], "D9D9D9")
        self.expected.append(_table_contents(table))
        return table

    def caption(self, text, *, figure=None):
        if figure is None:
            self.table_number += 1
            prefix = f"Table {self.table_number}. " if self.lang == "en" else f"表{self.table_number} "
        else:
            prefix = f"Figure {figure}. " if self.lang == "en" else f"图{figure} "
        p = self.doc.add_paragraph(prefix + text)
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.keep_with_next = figure is None
        p.paragraph_format.space_before = Pt(3)
        p.paragraph_format.space_after = Pt(3)
        p.runs[0].font.size = Pt(9)


def _report_purpose(groups, subject, sample_type, lang):
    batches = list(dict.fromkeys(g["batch"] for g in groups))
    plans = {(p["title"], p["number"]) for g in groups for p in g["protocols"] if p["title"] or p["number"]}
    numbers = {number for _, number in plans}
    plans.update(("", g["study_id"]) for g in groups if g["study_id"] and g["study_id"] not in numbers)
    if lang == "en":
        plan_text = ", ".join(f"{t} ({n})" if t and n else t or n for t, n in sorted(plans))
        according = f" according to {plan_text}" if plan_text else ""
        text = (f"To understand the stability profile of {subject} and provide a basis for establishing its shelf life, "
                f"stability studies were conducted on batches {', '.join(batches)}{according}.")
    else:
        plan_text = "、".join(f"《{t}》（{n}）" if t and n else f"《{t}》" if t else n for t, n in sorted(plans))
        according = f"根据{plan_text}对" if plan_text else "对"
        text = f"为了解产品稳定性规律及为{subject}效期的制定提供依据，{according}{'、'.join(batches)}批次{sample_type}进行了稳定性考察。"
    transfers = {(e.get("reference") or "", e["description"]) for g in groups for o in g["origins"] for e in o.get("events", [])
                 if e["category"] == "设备转移" and e.get("description")}
    for number, description in sorted(transfers):
        basis = (f" Under change {number}, " if lang == "en" else f"依据变更{number}要求，") if number else " "
        text += basis + description.rstrip("。.") + ("." if lang == "en" else "。")
    progress = []
    for g in groups:
        points = g["completed"] or g["observed"]
        if not points:
            continue
        if lang == "en":
            unit = "days" if g["unit"] == "D" else "months"
            status = "completed through" if g["completed"] else "results available through"
            progress.append(f'{g["batch"]} {STUDIES_EN[g["study"]]} ({g["condition_text"]}), {status} {max(points)} {unit}')
        else:
            unit = "天" if g["unit"] == "D" else "个月"
            status = "已完成" if g["completed"] else "已取得"
            suffix = "考察" if g["completed"] else "考察结果"
            progress.append(f'{g["batch"]}批次{STUDIES_ZH[g["study"]]}（{g["condition_text"]}）{status}{max(points)}{unit}{suffix}')
    if lang == "en":
        detail = " Currently, " + ". ".join(dict.fromkeys(progress)) + "." if progress else ""
        return text + detail + " This report summarizes and analyzes the available stability study data."
    return text + ("目前" + "，".join(dict.fromkeys(progress)) + "，" if progress else "") + "本报告对已经完成的稳定性考察数据进行汇总并分析。"


def _summary_scope(snapshot, groups):
    context = snapshot["report_sources"]
    filters = snapshot["filters"]
    if not context["include_planned"] or filters.get("study") or filters.get("condition"):
        return groups
    additional = {}
    covered = {(g["batch"], g["study"], g["unit"]) for g in groups}
    for group in groups:
        batch = group["batch"]
        for plan in group["protocols"]:
            for matrix in plan["matrices"]:
                study = matrix["study"]
                conditions = _planned_conditions(matrix)
                units = {p["unit"] for p in matrix["points"]}
                if study not in STUDY_ORDER or len(conditions) != 1 or len(units) != 1:
                    continue
                unit = next(iter(units))
                if (batch, study, unit) in covered:
                    continue
                condition = next(iter(conditions.values()))
                token = batch, study, unit, _condition_key(condition)
                placement = _one(row.get("start_date", "") for row in _sample_in_protocol(plan, batch, linked=True))
                extra = additional.setdefault(token, {
                    "batch": batch, "study": study, "unit": unit, "condition_text": condition,
                    "placement_date": placement, "scheduled": set(), "observed": set(), "completed": set(),
                })
                extra["scheduled"].update(p["amount"] for p in matrix["points"])
    return sorted([*groups, *additional.values()], key=lambda g: (STUDY_ORDER[g["study"]], g["condition_text"], g["batch"]))


def _study_summary(layout, groups, samples):
    en = layout.lang == "en"
    columns = defaultdict(list)
    for group in groups:
        columns[(group["study"], group["condition_text"], group["unit"])].append(group)
    for start in range(0, len(columns), 4):
        if start:
            layout.caption("Stability Study Information (continued)" if en else "稳定性考察试验信息汇总（续）")
        column_sets = list(columns.values())[start:start + 4]
        rows = [
            ("Study Type" if en else "稳定性考察类别", *((STUDIES_EN if en else STUDIES_ZH)[col[0]["study"]] for col in column_sets)),
            ("Conditions" if en else "考察条件", *(col[0]["condition_text"] for col in column_sets)),
        ]
        merges = []
        for idx, batch in enumerate(samples):
            label = ("Start Date" if en else "考察开始时间") if idx == 0 else ""
            starts = [_one(g["placement_date"] for g in col if g["batch"] == batch) for col in column_sets]
            values = [f"{batch}：{_date_text(dt, '%Y.%m.%d')}" if dt else "" for dt in starts]
            r = len(rows)
            rows.append((label, *values))
            if len(values) > 1 and values[0] and len(set(values)) == 1:
                merges.append((r, 1, r, len(values)))
        if len(samples) > 1:
            merges.append((2, 0, 1 + len(samples), 0))
        points_text, progress_text = [], []
        for col in column_sets:
            points = sorted({n for group in col for n in group["scheduled"]})
            unit = (" months" if col[0]["unit"] == "M" else " days") if en else ("月" if col[0]["unit"] == "M" else "天")
            points_text.append((", " if en else "、").join(map(str, points)) + unit if points else "")
            statuses = []
            for g in col:
                observed = g["completed"] or g["observed"]
                if observed:
                    status = ("completed" if g["completed"] else "results through") if en else ("已完成" if g["completed"] else "已取得结果至")
                    statuses.append(f'{g["batch"]}：{status} {max(observed)}{g["unit"]}')
            progress_text.append("\n".join(dict.fromkeys(statuses)))
        rows.extend([("Study Time Points" if en else "考察时间节点", *points_text),
                     ("Study Progress" if en else "考察进度", *progress_text)])
        layout.table(rows, (1.18, *((6.09 - 1.18) / len(column_sets) for _ in column_sets)),
                     merges=merges, label_col=(0,), center=range(len(column_sets) + 1))


def _content_tables(layout, snapshot, groups, subject):
    doc, lang = layout.doc, layout.lang
    en = lang == "en"
    settings = snapshot["stability_document"]
    context = snapshot["report_sources"]
    samples = context["samples"]
    multiple = len(samples) > 1
    doc.add_heading("3.1 Sample and Packaging Material Information" if en else "3.1 样品及包装材料信息", 2)
    layout.caption(f"Sample and packaging material information for {subject}" if en else f"{subject}稳定性考察样品及包装材料信息")
    sample_rows = [
        ("Batch No.", "Sample Information", "", "Packaging Information", "") if en else ("批号", "样品信息", "", "包装信息", ""),
        ("", "Manufacture Date", "Purpose", "Name", "Strength") if en else ("", "生产日期", "用途", "名称", "规格"),
    ]
    for batch, sample in samples.items():
        mf = sample["manufacture_date"] or (settings["manufacture_date"] if not multiple else "")
        sample_rows.append((batch, _date_text(mf, "%Y.%m.%d"), _language_value(sample["purpose"], lang),
                            _language_value(sample["packaging"], lang) or (settings["packaging"] if not multiple else ""),
                            _language_value(sample["strength"], lang)))
    layout.table(sample_rows, (1.64, 0.98, 1.20, 1.18, 1.09), header_rows=2,
                 merges=((0, 0, 1, 0), (0, 1, 0, 2), (0, 3, 0, 4)), center=range(5))
    if settings.get("packaging_confirmed"):
        doc.add_paragraph("Note: The stability samples use the same container as production samples."
                          if en else "备注：稳定性考察样品使用的包装容器与规模化生产样品实际储存包装容器一致。")

    doc.add_heading("3.2 Equipment Information" if en else "3.2 设备信息", 2)
    doc.add_paragraph(f"See Table 2 for equipment information for {subject}." if en else f"{subject}稳定性考察设备信息见表2。")
    layout.caption(f"Equipment information for {subject}" if en else f"{subject}稳定性考察设备信息")
    equipment = []
    for group in groups:
        label = (STUDIES_EN if en else STUDIES_ZH)[group["study"]]
        planned = [row for plan in group["protocols"] for row in plan["report"]["equipment"]
                   if (not row.get("batch") or _same_batch(row["batch"], group["batch"]))
                   and (not row.get("condition") or row["condition"] in group["condition_text"])]
        if planned:
            for row in planned:
                equipment.append((label, group["batch"], row.get("equipment_name", ""), row.get("site", ""),
                                  row.get("equipment_id", ""), row.get("condition", "")))
        else:
            confirmed = [(s["equipment"], s["site"]) for s in group["sheets"] if s["equipment"] or s["site"]]
            if not confirmed and any(row["batch"] == group["batch"] for row in settings.get("equipment_rows", [])):
                continue
            for name, site in (confirmed or [("", "")]):
                equipment.append((label, group["batch"], name, site, "", group["condition"]))
    for row in settings.get("equipment_rows", []):
        if row["batch"] and row["batch"] not in samples:
            raise WorkflowError("report_equipment_scope", "设备信息包含未纳入报告的批次。")
        equipment.append(tuple(row[key] for key in ("study", "batch", "name", "site", "number", "temperature")))
    headers = ("Category", "Batch No.", "Equipment Name", "Site", "Equipment No.", "Temperature Range") if en else (
        "类别", "批号", "设备名称", "厂区", "设备编号", "温度范围")
    layout.table([headers, *dict.fromkeys(equipment)], (0.60, 1.47, 0.99, 0.87, 0.88, 1.28), center=range(6))
    if text := settings["equipment"].strip():
        doc.add_paragraph(text)

    doc.add_heading("3.3 Reference Standard" if en else "3.3 参考品", 2)
    doc.add_paragraph("The reference standard information is shown in the following table."
                      if en else "本方案考察使用的参考品信息见下表：")
    layout.caption(f"{snapshot['project']} Reference Standard Information" if en else f"{snapshot['project']}参考品信息")
    protocols = context["protocols"]
    ref_rows = [
        tuple(_language_value(row.get(field, ""), lang) for field in ("product_name", "batch", "strength", "packaging", "storage_condition"))
        for plan in protocols.values() for row in plan["report"]["reference_standards"]
    ]
    headers = ("Name", "Batch No.", "Strength", "Package", "Storage Condition") if en else ("品名", "批号", "规格", "包装", "储存条件")
    layout.table([headers, *(list(dict.fromkeys(ref_rows)) or [("",) * 5])], (1.28, 1.67, 0.79, 1.08, 1.27), center=range(5))
    for remark in dict.fromkeys(p["report"]["reference_remark"] for p in protocols.values()):
        if remark:
            doc.add_paragraph(_language_value(remark, lang))

    doc.add_heading("3.4 Acceptance Criteria and Stability Study Information" if en else "3.4 判定标准及考察试验信息", 2)
    criteria = [number for plan in protocols.values() for number in plan["standard_numbers"]]
    criteria += sorted({r["document_number"] for g in groups for o in g["origins"] for r in o.get("standards", [])
                        if r.get("document_number")})
    if criteria:
        text = (", " if en else "、").join(dict.fromkeys(criteria))
        criteria_p = doc.add_paragraph(f"The acceptance criteria for {subject} are specified in {text}." if en
                                       else f"{subject}稳定性考察判定标准为{text}。")
        criteria_p.paragraph_format.keep_with_next = True
    summary_p = doc.add_paragraph(f"See Table 4 for the {subject} stability study information." if en
                                  else f"{subject}稳定性考察试验信息汇总参见表4。")
    summary_p.paragraph_format.keep_with_next = True
    layout.caption(f"Stability study information for {subject}" if en else f"{subject}稳定性考察试验信息汇总")
    _study_summary(layout, _summary_scope(snapshot, groups), samples)



def _result_data(snapshot, group):
    matrix = defaultdict(dict)
    criteria = defaultdict(list)
    row_meta = {}
    notes = []
    release_used = False
    unit = group["unit"]
    en = snapshot["stability_document"]["language"] == "en"
    for (entry, record), origin in zip(group["entries"], group["origins"], strict=True):
        key = record.key
        row = (key.item, key.method, key.method_version, record.result.unit, key.reporting_basis)
        point = key.day if unit == "D" else key.month
        label = snapshot["item_labels"].get(key.item, key.item)
        if row not in row_meta:
            cat = resolve_category_metadata(item_text=label, method_text=key.method)
            row_meta[row] = (cat["category_order"], cat["display_order"], cat["category_name_zh"], label)
        criterion = tuple(dict.fromkeys(filter(None, (
            *(standard.criterion_text for standard in record.standards), origin.get("criteria_text"),
            *(standard.get("criterion") for standard in origin.get("standards", [])),
        ))))
        criteria[row].extend(criterion)
        if matrix[row].get(point, ("", ""))[1] == "result":
            raise WorkflowError("report_result_collision", "同一报告表格位置有多条检测结果，请缩小范围。")
        if entry["adopted"]:
            raw = reported_text(record.result.model_dump(mode="json"))
            if record.result.status in {"numeric", "limit"}:
                text = format_numeric_by_criterion(raw, "；".join(criterion), record.result.unit or "", append_percent=False)
            else:
                text = translate_qc_text(raw, "en") if en else raw
            notes.extend((key.time_label, label, source, note) for source, note in source_result_notes(entry["adopted"], record))
        else:
            text = "No adopted result" if en else "尚无采用值"
        matrix[row][point] = (text, "result")
        for p in origin.get("points", []):
            if p["unit"] == unit:
                state = p["state"]
                if en:
                    state = {"未到期": "Not yet due", "已到期未录入": "Due, result missing"}.get(state, state)
                matrix[row].setdefault(p["amount"], (state, "plan"))
        if unit == "M" and (release := origin.get("release")) and matrix[row].get(0, ("", ""))[1] != "result":
            if release["current"]:
                matrix[row][0] = (release["raw"] + (" (release data)" if en else "（引用放行）"), "release")
                release_used = True
            else:
                matrix[row][0] = ("Release reference pending" if en else "放行引用待复核", "release")
    points = {point for values in matrix.values() for point in values}
    if snapshot["report_sources"]["include_planned"]:
        points |= group["scheduled"]
    return matrix, criteria, row_meta, list(dict.fromkeys(notes)), release_used, sorted(points)


def _result_table(layout, group, data, subject):
    matrix, criteria, row_meta, notes, release_used, points = data
    doc, en = layout.doc, layout.lang == "en"
    batch, study, condition, unit, basis = (group[k] for k in ("batch", "study", "condition_text", "unit", "basis"))
    label = (STUDIES_EN if en else STUDIES_ZH)[study]
    placement = group["placement_date"]
    if en:
        title = f"{subject} {label} Study ({condition}) Results (Sample placement date: {placement or 'Pending'})"
    else:
        placement = _date_text(placement, "%Y年%m月%d日") or "待核对"
        title = f"{subject}{label}研究（{condition}）实验结果（样品放入时间{placement}）"
    node_label = ("Study Time Points (Days)" if unit == "D" else "Study Time Points (Months)") if en else (
        "考察节点（天）" if unit == "D" else "考察节点（月）")
    name, method_title, standard = ("Test Item", "Method", "Specification") if en else ("检验项目", "方法", "质量标准")
    ordered = sorted(matrix, key=lambda row: (*row_meta[row], row[1:]))
    for start in range(0, len(points), 12):
        columns = points[start:start + 12]
        layout.caption(f"{batch} {label} Results Summary" if en else f"{batch}{label}结果汇总表")
        count = len(columns)
        data_rows = [
            (title, *("" for _ in range(3 + count))),
            ((f"{batch}（{basis}）" if basis else batch), *("" for _ in range(3 + count))),
            (name, "", method_title, standard, node_label, *("" for _ in columns[1:])),
            ("", "", "", "", *columns),
        ]
        merges = [(0, 0, 0, 3 + count), (1, 0, 1, 3 + count), (2, 0, 3, 1), (2, 2, 3, 2), (2, 3, 3, 3)]
        if count > 1:
            merges.append((2, 4, 2, 3 + count))
        first_of_category = 4
        previous_category = None
        for idx, row in enumerate(ordered, 4):
            _, _, category, item = row_meta[row]
            if category != previous_category:
                if previous_category and first_of_category < idx - 1:
                    merges.append((first_of_category, 0, idx - 1, 0))
                first_of_category = idx
                previous_category = category
            _, method, method_version, result_unit, _ = row
            method = " / ".join(filter(None, (visible(method), visible(method_version))))
            item = f"{item}（{result_unit}）" if result_unit and result_unit not in item else item
            std = "\n".join(dict.fromkeys(criteria[row]))
            if en:
                category, item, method, std = (translate_qc_text(x, "en") for x in (category, item, method, std))
            data_rows.append((category, item, method, std, *(matrix[row].get(p, ("", ""))[0] for p in columns)))
        if previous_category and first_of_category < len(data_rows) - 1:
            merges.append((first_of_category, 0, len(data_rows) - 1, 0))
        fixed = (0.62, 1.15, 0.93, 1.82)
        layout.table(data_rows, (*fixed, *((10.19 - sum(fixed)) / count for _ in columns)), header_rows=4,
                     merges=merges, center=(0, *range(4, 4 + count)), font=8)
    if release_used:
        doc.add_paragraph("Note: Month 0 data are referenced from release data." if en else "备注：0月数据引用放行数据。")
    doc.add_paragraph("Note: N/A indicates that testing was not required at the given time point."
                      if en else "备注：N/A表示在该时间点不需要做相应方法的检测。")
    for time, item, source, text in notes:
        doc.add_paragraph(f"{batch} · {time} · {item} · {source} · {text}")


def _chart_sort_key(chart):
    label, _, data = chart
    scope = data["scope"]
    category = resolve_category_metadata(item_text=label, method_text=scope[6])
    return scope[4], category["category_order"], category["display_order"], label, scope[6], scope[7], scope[11]


def _write_results(layout, snapshot, groups, charts, subject):
    doc, lang = layout.doc, layout.lang
    en = lang == "en"
    expected_charts = []
    figure = 0
    layout.section(True)
    zh = "稳定性考察结果汇总及分析"
    eng = "Summary and Analysis of Stability Inspection Results"
    doc.add_heading(f"4 {eng if en else zh if lang == 'zh' else zh + eng}", 1)
    for index, (study, name_zh) in enumerate(STUDIES_ZH.items(), 1):
        study_groups = [g for g in groups if g["study"] == study]
        if not study_groups:
            continue
        layout.section(True)
        name = STUDIES_EN[study] if en else name_zh
        doc.add_heading(f"4.{index} {name}", 2)
        result_tables = [_result_data(snapshot, g) for g in study_groups]
        count = sum((len(table[-1]) + 11) // 12 for table in result_tables)
        first, last = layout.table_number + 1, layout.table_number + count
        span = str(first) if first == last else f"{first}~表{last}" if not en else f"{first}–{last}"
        doc.add_paragraph(f"4.{index}.1 {name} results are summarized in Table {span}." if en
                          else f"4.{index}.1 {name}结果汇总参见表{span}。")
        for group, table in zip(study_groups, result_tables, strict=True):
            _result_table(layout, group, table, subject)
        layout.section(False)
        series = sorted((chart for chart in charts if chart[2]["scope"][2] == study), key=_chart_sort_key)
        if series:
            chart_span = str(figure + 1) if len(series) == 1 else f"{figure + 1}~图{figure + len(series)}"
            doc.add_paragraph(f"4.{index}.2 Trend Analysis" if en
                              else f"4.{index}.2 趋势分析：{subject}{name}各检项的趋势分析图见图{chart_span}。")
            for label, _, data in series:
                figure += 1
                p = doc.add_paragraph()
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                p.paragraph_format.keep_with_next = True
                expected_charts.append(add_editable_trend(p, data, lang))
                method = visible(data["scope"][6])
                item = f"{label}（{method}）" if method and method.casefold() not in label.casefold() else label
                cond = data["scope"][4]
                label_matches = sum(c[0] == label for c in series)
                detail = f"（{cond}）" if label_matches > 1 else ""
                layout.caption(f"{subject} {name} {item} Trend Chart ({cond})" if en
                               else f"{subject}{name}{item}{detail}趋势分析图", figure=figure)
        suffix = f"{name} Data Summary" if en else f"{name}数据总结"
        doc.add_heading(f"4.{index}.3 {suffix}", 3)
        doc.add_paragraph("See the results tables above for details." if en else "各考察节点的检测结果见本节汇总表。")
    return expected_charts


def _abnormal_events(layout, settings, groups):
    doc, en = layout.doc, layout.lang == "en"
    header = ("Event No.", "Event Name", "Root Cause", "Event Conclusion", "Closed") if en else (
        "异常事件编号", "异常事件名称", "根本原因", "异常事件结论", "是否关闭")
    rows = {}
    for group in groups:
        for origin in group["origins"]:
            for event in origin.get("events", []):
                if event["category"] in {"异常调查", "复测", "设备转移"}:
                    rows[event["id"]] = (
                        event.get("reference", ""), event.get("description", ""), event.get("root_cause", ""),
                        event.get("conclusion", ""), event.get("closed", ""),
                    )
    values = list(rows.values()) + [
        tuple(row[field] for field in ("number", "name", "root_cause", "conclusion", "closed"))
        for row in settings.get("abnormal_events", [])
    ]
    layout.table([header, *(list(dict.fromkeys(values)) or [("",) * 5])],
                 (0.77, 1.53, 1.59, 1.70, 0.50), center=(0, 4))
    if text := settings["events"].strip():
        doc.add_paragraph(text)


def write_stability_matrix(path, snapshot, charts):
    settings = snapshot["stability_document"]
    context = snapshot["report_sources"]
    lang = settings["language"]
    project = snapshot["project"]
    en = lang == "en"
    groups = _report_groups(snapshot)
    batches = list(dict.fromkeys(g["batch"] for g in groups))
    first = groups[0]["entries"][0][1].key
    sample_type = SAMPLE_TYPES[first.sample_type][int(en)]
    subject = _one(_language_value(s["product_name"], lang) for s in context["samples"].values())
    subject = subject or settings["product_name"].strip() or (f"{project} {sample_type}" if en else f"{project}{sample_type}")
    title = (f"Stability Study Report for {subject} (Batch: {', '.join(batches)})" if en else
             f"{subject}稳定性考察报告（批号：{'、'.join(batches)}）")

    doc = Document()
    configure_document_styles(doc)
    layout = ReportLayout(doc, settings, title, project)
    add_approval_page(doc, language=lang, distribution=settings["distribution"].strip() or "QC",
                      issue_dept="QA", expected=layout.expected)
    doc.add_heading("1 Purpose" if en else "1 目的" if lang == "zh" else "1 目的Purpose", 1)
    doc.add_paragraph(_report_purpose(groups, subject, sample_type, lang))
    doc.add_heading("2 Abbreviation" if en else "2 缩略词" if lang == "zh" else "2 缩略词Abbreviation", 1)
    corpus = " ".join(snapshot["item_labels"].get(r.key.item, r.key.item) + " " + r.key.method
                      for group in groups for _, r in group["entries"])
    layout.table([("Abbreviation", "Full Name") if en else ("缩写", "全称"),
                  *extract_abbreviations(corpus, language=lang)], (1.55, 4.54), center=(0,))
    doc.add_heading("3 Content" if en else "3 内容" if lang == "zh" else "3 内容Content", 1)
    _content_tables(layout, snapshot, groups, subject)

    expected_charts = _write_results(layout, snapshot, groups, charts, subject)
    doc.add_heading("5 Conclusion" if en else "5 结论" if lang == "zh" else "5 结论Conclusion", 1)
    doc.add_paragraph(settings["evaluation"].strip() or (
        "See the results tables above. The stability conclusion is subject to review." if en else
        "各考察时间点的检测结果见汇总表，稳定性结论待审核。"
    ))
    doc.add_heading("6 Abnormal Event" if en else "6 异常事件" if lang == "zh" else "6 异常事件Abnormal Event", 1)
    _abnormal_events(layout, settings, groups)
    doc.add_heading("7 Change History" if en else "7 变更历史" if lang == "zh" else "7 变更历史Change History", 1)
    add_change_history_table(doc, version=layout.header["version"], description=settings["change_history"].strip(),
                             language=lang, expected=layout.expected)
    doc.save(path)
    if [_table_contents(t) for t in Document(path).tables] != layout.expected:
        raise WorkflowError("report_verification", "稳定性 Word 报告表格反读与所选结果不一致。", 409)
    verify_editable_trends(path, expected_charts)
    return {"template": TEMPLATE, "word_tables_checked": len(layout.expected), "word_charts_checked": len(expected_charts)}

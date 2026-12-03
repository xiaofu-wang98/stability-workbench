"""Parser for Production Sample Demand Sheets (生产样品需求表.xlsx) to seed stability worksheets & protocols."""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import re
from typing import Any

from openpyxl import load_workbook

from .platform_catalog import resolve_category_metadata


_STUDY_TITLE_RE = re.compile(r"稳定性|长期|加速|影响因素|强力破坏|long[\s-]*term|accelerat|stress", re.I)
_SKIP_SHEET_RE = re.compile(r"^(?:SOP|变更历史|外检取样|PD中间品|中间品|汇总目录)", re.I)
_ITEM_HEADER_RE = re.compile(r"检[测验]项目|test\s*item", re.I)
_CHECK_MARK_RE = re.compile(r"[√✓☑✔XxYy是]|检测")
_TOTAL_ROW_RE = re.compile(r"检测用量合计|备用样品量|总计|合计|total|backup", re.I)
_FOOTNOTE_ROW_RE = re.compile(r"^[\*＊注备注说明]", re.I)


def _split_item_method(raw_text: str) -> tuple[str, str]:
    txt = " ".join((raw_text or "").split()).strip()
    if not txt:
        return "", ""
    # Fix common duplicate words like "无菌检查检查"
    txt = re.sub(r"(检查){2,}", r"\1", txt)
    m = re.match(r"^(.*?)\s*[（(]\s*([^()（）]+?)\s*[）)]\s*$", txt)
    if m and ("法" in m.group(2) or re.search(r"HPLC|UPLC|CE-SDS|icIEF|UV|SoloVPE|ELISA|qPCR|Method", m.group(2), re.I)):
        return m.group(1).strip(), m.group(2).strip()
    return txt, ""


def _infer_study_type(title: str) -> str:
    if re.search(r"加速|accelerat", title, re.I):
        return "accelerated"
    if re.search(r"影响因素|强力破坏|应力|stress", title, re.I):
        return "stress"
    return "long_term"


def _infer_sample_type(title: str, filename: str = "") -> str:
    combined = f"{title} {filename}"
    if re.search(r"安慰剂|placebo", combined, re.I):
        return "placebo"
    if re.search(r"原液|\bDS\b", combined, re.I):
        return "DS"
    if re.search(r"制剂|成品|注射液|注射笔|\bDP\b", combined, re.I):
        return "DP"
    return "DP"


def _extract_condition_and_spec(title: str, study: str) -> tuple[str, str]:
    txt = " ".join((title or "").split())
    parts: list[str] = []
    # Temperature
    tm = re.search(r"(-?\d+(?:\.\d+)?\s*(?:±\s*\d+(?:\.\d+)?)?\s*℃(?:\s*±\s*\d+(?:\.\d+)?\s*℃?)?)", txt)
    if tm:
        parts.append(re.sub(r"\s+", "", tm.group(1)))
    elif re.search(r"\b2\s*[-~～]\s*8\b", txt):
        parts.append("5℃±3℃")
    elif study == "accelerated":
        parts.append("25℃±2℃")
    elif study == "long_term":
        parts.append("5℃±3℃")

    # Humidity
    hm = re.search(r"(\d+(?:\.\d+)?\s*%RH(?:\s*±\s*\d+(?:\.\d+)?\s*%RH)?)", txt, re.I)
    if hm:
        parts.append(re.sub(r"\s+", "", hm.group(1)))

    # Orientation / light
    if re.search(r"避光|protect\s+from\s+light", txt, re.I):
        parts.append("避光")
    for pat, lbl in ((r"倒置|inverted", "倒置"), (r"正置|upright", "正置"), (r"平放|horizontal", "平放")):
        if re.search(pat, txt, re.I):
            parts.append(lbl)
            break

    # Presentation / fill spec (e.g., 7.2ml/bottle, 0.5 ml/支)
    spec_m = re.search(r"(\d+(?:\.\d+)?\s*(?:mg|ml|mL|μg|ug)\s*/\s*(?:bottle|vial|syringe|pen|瓶|支))", txt, re.I)
    spec = spec_m.group(1).strip() if spec_m else ""
    return " · ".join(dict.fromkeys(parts)), spec


def _parse_timepoint_col(val: Any) -> dict[str, Any] | None:
    if val is None:
        return None
    s = str(val).strip()
    if not s:
        return None
    m_day = re.fullmatch(r"(\d{1,4})\s*(?:D|天|days?)", s, re.I)
    if m_day:
        amt = int(m_day.group(1))
        return {"label": f"{amt}D", "amount": amt, "unit": "D"}
    m_mon = re.fullmatch(r"(\d{1,3})(?:\s*(?:M|个月|月|months?))?", s, re.I)
    if m_mon:
        amt = int(m_mon.group(1))
        if amt <= 240:
            return {"label": f"{amt}M", "amount": amt, "unit": "M"}
    return None


def _norm_item_key(name: str) -> str:
    s = re.sub(r"[（(][^()（）]*[）)]", "", name or "")
    s = re.sub(r"[\s·•・/_\-:：]+", "", s).casefold()
    # Normalize common Chinese synonyms
    s = s.replace("蛋白质浓度", "蛋白含量").replace("蛋白浓度", "蛋白含量").replace("蛋白质含量", "蛋白含量")
    s = s.replace("无菌检查检查", "无菌").replace("无菌检查", "无菌")
    return s


def _load_project_spec_index(conn, project: str) -> list[dict[str, Any]]:
    """Load registered specification rows for auto-matching acceptance criteria."""
    rows_out: list[dict[str, Any]] = []
    if conn is None:
        return rows_out
    try:
        specs = conn.execute("SELECT id, filename, preview_json FROM specifications ORDER BY created_at DESC").fetchall()
    except Exception:
        return rows_out

    proj_token = re.sub(r"[^A-Za-z0-9]+", "", project or "").casefold()
    prioritized = []
    others = []
    for sp in specs:
        fn_norm = re.sub(r"[^A-Za-z0-9]+", "", sp["filename"] or "").casefold()
        if proj_token and proj_token in fn_norm:
            prioritized.append(sp)
        else:
            others.append(sp)

    for sp in (*prioritized, *others):
        try:
            preview = json.loads(sp["preview_json"])
        except Exception:
            continue
        for r in preview.get("rows", []):
            item_name = str(r.get("item") or "").strip()
            if not item_name:
                continue
            rows_out.append({
                "specification_id": sp["id"],
                "filename": sp["filename"],
                "item": item_name,
                "norm_key": _norm_item_key(item_name),
                "method": str(r.get("method") or "").strip(),
                "criterion": str(r.get("criterion") or "").strip(),
                "category": str(r.get("category") or "").strip(),
            })
    return rows_out


def parse_demand_sheet_bytes(data: bytes, filename: str = "demand.xlsx", *, conn=None, project: str = "") -> dict[str, Any]:
    """Parse stability study sheets inside a Production Sample Demand Sheet Excel workbook."""
    wb = load_workbook(BytesIO(data), data_only=True)
    spec_index = _load_project_spec_index(conn, project)
    studies: list[dict[str, Any]] = []

    try:
        for sn in wb.sheetnames:
            if _SKIP_SHEET_RE.match(sn.strip()):
                continue
            ws = wb[sn]
            if ws.max_row < 3 or ws.max_column < 3:
                continue

            # Find header row containing 检测项目/检验项目 + timepoint columns
            header_row = None
            item_col = None
            vol_col = None
            qty_col = None
            tp_cols: list[tuple[int, dict[str, Any]]] = []

            for r in range(1, min(ws.max_row + 1, 12)):
                row_vals = [ws.cell(r, c).value for c in range(1, min(ws.max_column + 1, 30))]
                found_item = None
                found_tps: list[tuple[int, dict[str, Any]]] = []
                found_vol = None
                found_qty = None
                for ci, val in enumerate(row_vals, 1):
                    txt = str(val).strip() if val is not None else ""
                    if not txt:
                        continue
                    if found_item is None and _ITEM_HEADER_RE.search(txt):
                        found_item = ci
                    elif found_vol is None and re.search(r"分装量|取样量|用量/ml", txt, re.I):
                        found_vol = ci
                    elif found_qty is None and re.search(r"全检量|瓶|支", txt, re.I) and not _parse_timepoint_col(val):
                        found_qty = ci
                    else:
                        tp = _parse_timepoint_col(val)
                        if tp is not None:
                            found_tps.append((ci, tp))
                if found_item is not None and len(found_tps) >= 2:
                    header_row = r
                    item_col = found_item
                    vol_col = found_vol
                    qty_col = found_qty
                    tp_cols = found_tps
                    break

            if header_row is None or item_col is None:
                continue

            # Gather title text above header_row
            title_pieces = [sn]
            for r in range(1, header_row):
                for c in range(1, min(ws.max_column + 1, 12)):
                    v = ws.cell(r, c).value
                    if v is not None and str(v).strip():
                        title_pieces.append(str(v).strip())
            combined_title = " ".join(title_pieces)
            if not _STUDY_TITLE_RE.search(combined_title):
                continue

            study_type = _infer_study_type(combined_title)
            sample_type = _infer_sample_type(combined_title, filename)
            condition, spec_text = _extract_condition_and_spec(combined_title, study_type)
            points = [tp for _, tp in tp_cols]

            items: list[dict[str, Any]] = []
            sample_totals: dict[str, str] = {}
            point_testing_qty: dict[str, str] = {}
            point_backup_qty: dict[str, str] = {}
            footnotes: list[str] = []

            for r in range(header_row + 1, ws.max_row + 1):
                raw_item = ws.cell(r, item_col).value
                item_str = str(raw_item).strip() if raw_item is not None else ""
                if not item_str:
                    continue
                if _FOOTNOTE_ROW_RE.match(item_str):
                    footnotes.append(item_str)
                    continue
                if _TOTAL_ROW_RE.search(item_str):
                    # Capture per-timepoint quantities + first numeric total in row
                    nums = [
                        str(ws.cell(r, c).value).strip()
                        for c in range(item_col + 1, min(ws.max_column + 1, 20))
                        if ws.cell(r, c).value is not None and str(ws.cell(r, c).value).strip() not in {"", "NA", "N/A"}
                    ]
                    if "备用" in item_str or "backup" in item_str.lower():
                        sample_totals["backup_qty"] = nums[0] if nums else ""
                        for ci, tp in tp_cols:
                            v = ws.cell(r, ci).value
                            if v is not None and str(v).strip() not in {"", "NA", "N/A"}:
                                point_backup_qty[tp["label"]] = str(v).strip()
                    elif "总计" in item_str or "total" in item_str.lower():
                        sample_totals["total_qty"] = nums[0] if nums else ""
                    else:
                        sample_totals["testing_qty"] = nums[0] if nums else ""
                        for ci, tp in tp_cols:
                            v = ws.cell(r, ci).value
                            if v is not None and str(v).strip() not in {"", "NA", "N/A"}:
                                point_testing_qty[tp["label"]] = str(v).strip()
                    continue

                item_name, method_name = _split_item_method(item_str)
                req_pts = []
                for ci, tp in tp_cols:
                    cell_val = ws.cell(r, ci).value
                    if cell_val is not None and _CHECK_MARK_RE.search(str(cell_val).strip()):
                        req_pts.append(tp["label"])

                # Match against registered project specification rows
                norm_k = _norm_item_key(item_name)
                matched_spec = next(
                    (s for s in spec_index if s["norm_key"] == norm_k or (norm_k and (norm_k in s["norm_key"] or s["norm_key"] in norm_k))),
                    None,
                )
                cat_meta = resolve_category_metadata(item_text=item_name, method_text=method_name or (matched_spec["method"] if matched_spec else ""))

                items.append({
                    "item": item_name,
                    "method": method_name or (matched_spec["method"] if matched_spec else ""),
                    "sample_volume": str(ws.cell(r, vol_col).value or "").strip() if vol_col else "",
                    "full_test_qty": str(ws.cell(r, qty_col).value or "").strip() if qty_col else "",
                    "required_points": req_pts,
                    "criterion": matched_spec["criterion"] if matched_spec else "",
                    "matched_spec_id": matched_spec["specification_id"] if matched_spec else "",
                    "matched_spec_filename": matched_spec["filename"] if matched_spec else "",
                    "matched": bool(matched_spec),
                    "matched_spec": bool(matched_spec),
                    "category_name_zh": cat_meta["category_name_zh"],
                    "category_order": cat_meta["category_order"],
                    "display_order": cat_meta["display_order"],
                })

            if items:
                orient = ""
                if "倒置" in combined_title or "inverted" in combined_title.lower():
                    orient = "倒置"
                elif "正置" in combined_title or "upright" in combined_title.lower():
                    orient = "正置"
                elif "平放" in combined_title or "horizontal" in combined_title.lower():
                    orient = "平放"
                study_zh = {"long_term": "长期试验", "accelerated": "加速试验", "stress": "影响因素试验"}.get(study_type, study_type)
                studies.append({
                    "section": sn,
                    "title": title_pieces[1] if len(title_pieces) > 1 else sn,
                    "study": study_type,
                    "study_label": study_zh,
                    "sample_type": sample_type,
                    "condition": condition,
                    "orientation": orient,
                    "presentation": spec_text,
                    "points": points,
                    "items": items,
                    "sample_totals": sample_totals,
                    "point_testing_qty": point_testing_qty,
                    "point_backup_qty": point_backup_qty,
                    "testing_qty": sample_totals.get("testing_qty", ""),
                    "backup_qty": sample_totals.get("backup_qty", ""),
                    "total_qty": sample_totals.get("total_qty", ""),
                    "footnotes": footnotes,
                    "matched_count": sum(1 for it in items if it["matched"]),
                })
    finally:
        wb.close()

    default_sample_type = studies[0]["sample_type"] if studies else _infer_sample_type(filename, filename)
    return {
        "filename": filename,
        "project": project,
        "project_hint": project,
        "product_name_hint": Path(filename).stem,
        "sample_type": default_sample_type,
        "studies": studies,
        "study_count": len(studies),
        "warnings": [] if studies else ["未在工作簿中识别到含时间点矩阵（0M/1M/3M...）的稳定性研究表。"],
    }

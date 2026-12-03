"""Dedicated OOXML parser for controlled Word CoA / release inspection report tables."""
from __future__ import annotations

import re
from typing import Any

from .models import Location, RawObservation

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"

CATEGORY_TOKENS = {
    "鉴别", "纯度和杂质", "纯度与杂质", "纯度及杂质", "效价", "含量",
    "安全性", "其它检定", "其他检定", "理化与其它", "理化与其他", "理化检验", "常规检验",
    "identity", "identification", "purity and impurity", "purity and impurities",
    "potency", "content", "safety", "general tests", "other tests", "others",
}

FOOTER_PREFIXES = (
    "结论", "检验结论", "备注", "说明", "起草", "审核", "复核", "批准",
    "qc批准", "qa批准", "签字", "签名", "conclusion", "remark", "note", "notes",
    "author", "prepared", "reviewed", "approved", "qc approver", "qa approver",
)

CHANGE_HISTORY_HEADERS = {"版本号", "版本", "变更内容", "修订历史", "变更历史", "revision", "version", "change", "change history"}

COA_ITEM_HEADER_RE = re.compile(r"检[验测]项目|test(?:ing)?\s*items?", re.I)
COA_RESULT_HEADER_RE = re.compile(r"检[测验]结果|放行.*结果|实测结果|^结果$|test(?:ing)?\s*results?|results?$", re.I)
COA_CRITERION_HEADER_RE = re.compile(r"质量标准|可接受标准|标准限度|acceptance\s*criteria|specification", re.I)
COA_METHOD_HEADER_RE = re.compile(r"分析方法|检[测验]方法|^方法$|method", re.I)
COA_EVAL_HEADER_RE = re.compile(r"结果判定|判定|结论|evaluation|conclusion", re.I)


def _cell_text(cell) -> str:
    """Extract readable text from an OOXML <w:tc>, ignoring deleted revision text (<w:del>)."""
    parts: list[str] = []
    for p_idx, p in enumerate(cell.findall(W + "p")):
        if p_idx > 0:
            parts.append("\n")
        for node in p.iter():
            # Skip text inside <w:del> (tracked deletions)
            if node.tag == W + "t" and not any(anc.tag == W + "del" for anc in node.iterancestors()):
                parts.append(node.text or "")
            elif node.tag == M + "t":
                parts.append(node.text or "")
            elif node.tag == W + "tab":
                parts.append(" ")
            elif node.tag in (W + "br", W + "cr"):
                parts.append("\n")
    text = "".join(parts)
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln).strip()


def _expand_docx_table(table) -> list[list[dict[str, Any]]]:
    """Expand OOXML <w:tbl> into a rectangular grid resolving gridSpan and vMerge."""
    raw_rows: list[list[dict[str, Any]]] = []
    active_vmerge: dict[int, dict[str, Any]] = {}
    max_cols = 0

    for ri, tr in enumerate(table.findall(W + "tr"), 1):
        row_cells: dict[int, dict[str, Any]] = {}
        before = tr.find(W + "trPr/" + W + "gridBefore")
        col = int(before.get(W + "val")) if before is not None and before.get(W + "val") else 0

        for tc in tr.findall(W + "tc"):
            tc_pr = tc.find(W + "tcPr")
            span_el = tc_pr.find(W + "gridSpan") if tc_pr is not None else None
            colspan = int(span_el.get(W + "val")) if span_el is not None and span_el.get(W + "val") else 1
            vmerge_el = tc_pr.find(W + "vMerge") if tc_pr is not None else None
            is_cont = vmerge_el is not None and vmerge_el.get(W + "val") != "restart"
            has_revision = any(tc.find(".//" + W + tag) is not None for tag in ("ins", "del", "commentRangeStart"))

            if is_cont and col in active_vmerge:
                anchor = active_vmerge[col]
                cell_info = {
                    "text": anchor["text"],
                    "row": anchor["row"],
                    "col": col,
                    "colspan": colspan,
                    "is_vmerge_cont": True,
                    "has_revision": anchor["has_revision"],
                }
            else:
                txt = _cell_text(tc)
                cell_info = {
                    "text": txt,
                    "row": ri,
                    "col": col,
                    "colspan": colspan,
                    "is_vmerge_cont": False,
                    "has_revision": has_revision,
                }
                if vmerge_el is not None:
                    for offset in range(colspan):
                        active_vmerge[col + offset] = cell_info
                else:
                    for offset in range(colspan):
                        active_vmerge.pop(col + offset, None)

            for offset in range(colspan):
                row_cells[col + offset] = {**cell_info, "anchor_col": col, "offset": offset}
            col += colspan

        max_cols = max(max_cols, col)
        raw_rows.append([row_cells.get(c, {"text": "", "row": ri, "col": c, "colspan": 1, "anchor_col": c, "offset": 0, "is_vmerge_cont": False, "has_revision": False}) for c in range(col)])

    # Pad all rows to max_cols
    grid: list[list[dict[str, Any]]] = []
    for ri, r in enumerate(raw_rows, 1):
        if len(r) < max_cols:
            r = r + [
                {"text": "", "row": ri, "col": c, "colspan": 1, "anchor_col": c, "offset": 0, "is_vmerge_cont": False, "has_revision": False}
                for c in range(len(r), max_cols)
            ]
        grid.append(r)
    return grid


def _unique_row_spans(row: list[dict[str, Any]], start: int = 0, end: int | None = None) -> list[tuple[int, int, str, dict[str, Any]]]:
    """Return deduplicated horizontal spans (start_col, end_col_excl, text, cell_info) in [start, end)."""
    limit = len(row) if end is None else min(end, len(row))
    spans: list[tuple[int, int, str, dict[str, Any]]] = []
    c = start
    while c < limit:
        cell = row[c]
        anchor = cell.get("anchor_col", c)
        c_end = c + 1
        while c_end < limit and row[c_end].get("anchor_col", c_end) == anchor and row[c_end].get("row") == cell.get("row"):
            c_end += 1
        spans.append((c, c_end, cell["text"], cell))
        c = c_end
    return spans


def _normalize_label(text: str) -> str:
    return re.sub(r"[\s.:：()（）/]+", "", (text or "")).casefold()


def _extract_header_metadata(grid: list[list[dict[str, Any]]], header_idx: int) -> tuple[dict[str, str], dict[str, Location], str]:
    """Parse multi-column key/value metadata rows above the CoA result header."""
    meta: dict[str, str] = {}
    evidence: dict[str, Location] = {}

    for r_idx in range(header_idx):
        spans = [(sc, ec, txt.strip()) for sc, ec, txt, _ in _unique_row_spans(grid[r_idx]) if txt.strip()]
        # Walk adjacent label->value pairs
        i = 0
        while i < len(spans):
            sc, _, raw_lbl = spans[i]
            lbl = _normalize_label(raw_lbl)
            val = spans[i + 1][2] if i + 1 < len(spans) else ""
            val_col = spans[i + 1][0] + 1 if i + 1 < len(spans) else sc + 1
            loc = Location(format="docx", section="table 1", row=r_idx + 1, column=val_col)

            matched = True
            if lbl in {"批号", "产品批号", "样品批号", "batch", "batchno", "lotno", "lotnumber"}:
                if val:
                    meta["batch"] = re.sub(r"\s+", "", val)
                    evidence["batch"] = loc
            elif lbl in {"类别", "样品类别", "材料类别", "样品类型", "category", "sampletype", "material"}:
                if re.search(r"安慰剂|placebo", val, re.I):
                    meta["sample_type"] = "placebo"
                elif re.search(r"原液|drug\s*substance|\bDS\b", val, re.I):
                    meta["sample_type"] = "DS"
                elif re.search(r"制剂|成品|注射液|drug\s*product|\bDP\b", val, re.I):
                    meta["sample_type"] = "DP"
                if "sample_type" in meta:
                    evidence["sample_type"] = loc
            elif lbl in {"品名", "产品名称", "样品名称", "productname", "samplename"}:
                if "sample_type" not in meta:
                    if re.search(r"安慰剂|placebo", val, re.I):
                        meta["sample_type"] = "placebo"
                    elif re.search(r"原液|drug\s*substance|\bDS\b", val, re.I):
                        meta["sample_type"] = "DS"
                    elif re.search(r"制剂|成品|注射液|drug\s*product|\bDP\b", val, re.I):
                        meta["sample_type"] = "DP"
                    if "sample_type" in meta:
                        evidence["sample_type"] = loc
            elif lbl in {"规格", "浓度范围", "装量规格", "包装规格", "规格包装", "concentrationrange", "specification", "strength", "presentation"}:
                if val and not meta.get("presentation"):
                    meta["presentation"] = val
                    evidence["presentation"] = loc
            elif lbl in {"生产日期", "制造日期", "mfgdate", "manufacturingdate", "dateofmanufacture", "manufacturedate",
                         "生产日期mfgdate", "生产日期dateofmanufacture"}:
                if val and not meta.get("manufacture_date"):
                    meta["manufacture_date"] = val
                    evidence["manufacture_date"] = loc
            elif lbl in {"检验日期", "检测日期", "报告日期", "testdate", "reportdate", "检测日期testdate"}:
                if val and not meta.get("test_date"):
                    meta["test_date"] = val
                    evidence["test_date"] = loc
            elif lbl in {"检验依据", "质量标准", "检测依据", "标准编号", "testbasis", "specificationno", "testingprotocol", "testprotocol"}:
                if val:
                    code_match = re.search(r"(?:STP|SOP|STB|QMS)\([A-Za-z]+\)-[A-Za-z0-9.-]+", val)
                    meta["study_id"] = code_match.group(0) if code_match else val
                    evidence["study_id"] = loc
            elif lbl in {"报告编号", "检测编号", "文件编号", "reportno", "documentno"}:
                if val:
                    meta["source_number"] = val
                    evidence["source_number"] = loc
            elif lbl in {"项目编号", "projectno"}:
                if val:
                    meta["project"] = val.strip()
                    evidence["project"] = loc
            else:
                matched = False

            i += 2 if matched and i + 1 < len(spans) else 1

    return meta, evidence, ""


def _split_item_and_method(raw_parts: list[str]) -> tuple[str, str, str]:
    """Split left-side columns (Category, Item, Method) into (category, item_name, method_name)."""
    cleaned = [p.strip() for p in raw_parts if p and p.strip()]
    if not cleaned:
        return "", "", ""

    category = ""
    rest = list(cleaned)
    first_norm = re.sub(r"^\d+[.、．\s]*", "", rest[0]).strip()
    if len(rest) >= 2 and (first_norm in CATEGORY_TOKENS or first_norm.casefold() in CATEGORY_TOKENS):
        category = rest.pop(0)

    if len(rest) >= 2:
        # e.g. ["纯度", "SEC-HPLC法"] or ["纯度", "还原型CE-SDS法"]
        item_name = rest[0]
        method_name = " ".join(rest[1:])
        return category, item_name, method_name

    single = rest[0]
    # Extract trailing parenthetical method e.g. "等电点（icIEF法）", "电荷变异体（阳离子交换色谱法）", "pH（pH值测定法）"
    m = re.match(r"^(.*?)\s*[（(]\s*([^()（）]+?)\s*[）)]\s*$", single)
    if m:
        left, paren = m.group(1).strip(), m.group(2).strip()
        if left and (
            "法" in paren
            or re.search(r"HPLC|UPLC|CE-SDS|icIEF|ELISA|qPCR|UV|Method|Assay|法", paren, re.I)
        ):
            return category, left, paren
    return category, single, ""


def _extract_subitem_label(criterion: str, result: str) -> str:
    """Derive a concise, distinct sub-item label from acceptance criterion when multiple rows share an item+method."""
    crit = (criterion or "").strip()
    res = (result or "").strip()
    if not crit:
        return ""

    # Numbered / specific peaks first so 碱性峰1 and 碱性峰2 never collide!
    specific_patterns = [
        (r"碱性峰\s*\d+|Basic\s*Peaks?\s*\d+", None),
        (r"酸性峰\s*\d+|Acidic\s*Peaks?\s*\d+", None),
        (r"主峰\s*\d+|Main\s*Peak\s*\d+", None),
        (r"A链[、,，]?B链[和与]C链|Chain\s*A[,、\s]+Chain\s*B\s+and\s+Chain\s*C", "A链、B链和C链"),
        (r"重链\s*[%％]?\s*[+＋]\s*轻链|\bHC\s*[%％]?\s*\+\s*LC\b", "HC+LC"),
        (r"高分子(?:组分|量|聚体)|High[\s-]*molecular[\s-]*weight|\bHMW\b", "高分子组分"),
        (r"低分子(?:组分|量)|Low[\s-]*molecular[\s-]*weight|\bLMW\b", "低分子组分"),
        (r"总碎片峰|Total\s+minor\s+species", "总碎片峰"),
        (r"酸性(?:峰|组分)|\bAcidic\b", "酸性峰"),
        (r"碱性(?:峰|组分)|\bBasic\b", "碱性峰"),
        (r"O\s*糖修饰(?:和|与)主峰相关物\s*质|O-glycosylation\s+and\s+main\s+peak[\s-]*related\s+species", "O糖修饰和主峰相关物质"),
        (r"主峰相关物\s*质|main\s+peak[\s-]*related\s+species", "主峰相关物质"),
        (r"主峰|Main\s*peak|\bMonomer\b|单体", "主峰"),
        (r"需氧菌总数|Total\s+Aerobic\s+Microbial\s+Count|\bTAMC\b", "需氧菌总数"),
        (r"霉菌和酵母菌总数|Total\s+(?:Combined\s+)?Yeasts?\s+and\s+Molds?\s+Count|\bTYMC\b", "霉菌和酵母菌总数"),
    ]
    for pat, fixed in specific_patterns:
        m = re.search(pat, crit, re.I)
        if m:
            return fixed if fixed is not None else re.sub(r"\s+", "", m.group(0))

    # Fallback: take prefix before comparator or colon
    prefix = re.split(r"[:：≤≥<>应为]", crit, maxsplit=1)[0].strip()
    prefix = re.sub(r"峰面积百分比(?:之和)?$", "", prefix).strip()
    if 1 <= len(prefix) <= 24:
        return prefix
    if res:
        res_prefix = re.split(r"[:：≤≥<>]", res, maxsplit=1)[0].strip()
        if 1 <= len(res_prefix) <= 18:
            return res_prefix
    return ""


def _extract_unit(criterion: str, result: str) -> str:
    combined = f"{criterion} {result}"
    for pat, canonical in (
        (r"cfu\s*/\s*10\s*m[lL]", "cfu/10mL"),
        (r"mOsmol\s*/\s*kg", "mOsmol/kg"),
        (r"EU\s*/\s*m[gl]", None),
        (r"pg\s*/\s*mg", "pg/mg"),
        (r"ng\s*/\s*mg", "ng/mg"),
        (r"mg\s*/\s*m[lL]", "mg/mL"),
        (r"\bNTU\b", "NTU"),
        (r"[%％]", "%"),
    ):
        m = re.search(pat, combined, re.I)
        if m:
            return canonical or re.sub(r"\s+", "", m.group(0))
    return ""


def is_auxiliary_docx_table(grid: list[list[dict[str, Any]]]) -> bool:
    """Detect non-result auxiliary tables such as change history (版本号 | 变更内容) or signature blocks."""
    if not grid:
        return True
    first_texts = [t.strip() for _, _, t, _ in _unique_row_spans(grid[0]) if t.strip()]
    if not first_texts:
        return True
    first_norm = {_normalize_label(t) for t in first_texts}
    if first_norm & {_normalize_label(h) for h in CHANGE_HISTORY_HEADERS}:
        return True
    if all(any(t.casefold().startswith(fp) for fp in FOOTER_PREFIXES) for t in first_texts):
        return True
    return False


def parse_docx_coa_table(
    table,
    table_index: int,
) -> tuple[dict[str, str], list[RawObservation]] | None:
    """Parse an integrated controlled Word CoA table with header metadata, merged categories/methods, and footer rows.

    Returns None if the table is NOT a CoA result table (caller falls back to v1 long_table / metadata).
    """
    grid = _expand_docx_table(table)
    if not grid:
        return None

    # Find the result header row (within first 12 rows)
    header_idx: int | None = None
    item_range: tuple[int, int] | None = None
    method_col: int | None = None
    criterion_col: int | None = None
    result_col: int | None = None

    for r_idx in range(min(len(grid), 15)):
        spans = _unique_row_spans(grid[r_idx])
        found_item = None
        found_result = None
        found_criterion = None
        found_method = None
        for sc, ec, txt, _ in spans:
            t = txt.strip()
            if not t:
                continue
            if found_item is None and COA_ITEM_HEADER_RE.search(t):
                found_item = (sc, ec)
            elif found_result is None and COA_RESULT_HEADER_RE.search(t) and not COA_EVAL_HEADER_RE.search(t):
                found_result = sc
            elif found_criterion is None and COA_CRITERION_HEADER_RE.search(t):
                found_criterion = sc
            elif found_method is None and COA_METHOD_HEADER_RE.search(t) and not COA_ITEM_HEADER_RE.search(t):
                found_method = sc
        if found_item is not None and found_result is not None:
            # Guard: only take over as CoA adapter when this is NOT a simple row-0 v1 flat table
            # (i.e. has metadata rows above, OR merged columns, OR 质量标准/检验项目（方法）/结果判定 columns).
            is_coa_layout = (
                r_idx > 0
                or found_criterion is not None
                or any(ec - sc > 1 for sc, ec, _, _ in spans)
                or any("（" in txt or "(" in txt for _, _, txt, _ in spans)
            )
            if not is_coa_layout:
                return None
            header_idx = r_idx
            item_range = found_item
            method_col = found_method
            criterion_col = found_criterion
            result_col = found_result
            break

    if header_idx is None or item_range is None or result_col is None:
        return None

    section = f"table {table_index}"
    metadata, meta_evidence, _ = _extract_header_metadata(grid, header_idx)
    # Fix section name inside evidence
    meta_evidence = {
        k: Location(format="docx", section=section, row=v.row, column=v.column)
        for k, v in meta_evidence.items()
    }

    # Determine left-hand item+method column boundary (everything before criterion_col or result_col)
    left_limit = min(c for c in (criterion_col, result_col) if c is not None)
    if method_col is not None and method_col < left_limit:
        item_limit = method_col
    else:
        item_limit = left_limit

    raw_entries: list[dict[str, Any]] = []
    for r_idx in range(header_idx + 1, len(grid)):
        row = grid[r_idx]
        non_empty = [txt.strip() for _, _, txt, _ in _unique_row_spans(row) if txt.strip()]
        if not non_empty:
            continue
        # Stop at footer rows (结论 / 备注 / 起草人 / QA批准人)
        first_cell_txt = row[0]["text"].strip()
        if first_cell_txt and any(first_cell_txt.casefold().startswith(fp) for fp in FOOTER_PREFIXES):
            break

        res_cell = row[result_col]
        result_txt = res_cell["text"].strip()
        crit_txt = row[criterion_col]["text"].strip() if criterion_col is not None else ""

        left_spans = _unique_row_spans(row, 0, item_limit)
        left_texts = [t.strip() for _, _, t, _ in left_spans if t.strip()]
        category, item_name, method_name = _split_item_and_method(left_texts)
        if method_col is not None:
            explicit_m = row[method_col]["text"].strip()
            if explicit_m:
                method_name = explicit_m

        if not item_name and not result_txt:
            continue

        has_rev = any(cell.get("has_revision") for cell in row)
        raw_entries.append({
            "row_num": r_idx + 1,
            "res_col": result_col + 1,
            "crit_col": (criterion_col + 1) if criterion_col is not None else None,
            "category": category,
            "item_name": item_name,
            "method_name": method_name,
            "criterion": crit_txt,
            "result": result_txt,
            "has_revision": has_rev,
        })

    if not raw_entries:
        return None

    # Disambiguate rows sharing the same (item_name, method_name) using acceptance criterion sub-item labels
    pair_counts: dict[tuple[str, str], int] = {}
    for entry in raw_entries:
        key = (entry["item_name"], entry["method_name"])
        pair_counts[key] = pair_counts.get(key, 0) + 1

    seen_full_items: dict[tuple[str, str], int] = {}
    observations: list[RawObservation] = []

    for entry in raw_entries:
        base_item = entry["item_name"]
        method_clean = entry["method_name"].removesuffix("法").strip() if entry["method_name"] else ""
        pair_key = (base_item, entry["method_name"])

        if pair_counts[pair_key] > 1:
            sub = _extract_subitem_label(entry["criterion"], entry["result"])
            parts = [p for p in (base_item, method_clean, sub) if p]
            full_item = " · ".join(dict.fromkeys(parts))
        else:
            full_item = base_item

        # Guarantee uniqueness even if two rows had identical sub-labels
        fk = (full_item, entry["method_name"])
        seen_full_items[fk] = seen_full_items.get(fk, 0) + 1
        if seen_full_items[fk] > 1:
            full_item = f"{full_item} ({seen_full_items[fk]})"

        unit = _extract_unit(entry["criterion"], entry["result"])
        fields: dict[str, str] = {
            **metadata,
            "study": "release",
            "condition": "release",
            "test_item": full_item,
            "method": entry["method_name"] or "未注明",
            "criterion": entry["criterion"],
            "result": entry["result"],
        }
        if entry["category"]:
            fields["category"] = entry["category"]
        if unit:
            fields["unit"] = unit

        ev = dict(meta_evidence)
        ev["test_item"] = Location(format="docx", section=section, row=entry["row_num"], column=1)
        ev["result"] = Location(format="docx", section=section, row=entry["row_num"], column=entry["res_col"])
        if entry["crit_col"] is not None:
            ev["criterion"] = Location(format="docx", section=section, row=entry["row_num"], column=entry["crit_col"])

        hazards = ("Word 单元格含修订或批注，请核对原件",) if entry["has_revision"] else ()
        observations.append(
            RawObservation(
                adapter="long_table",
                fields=fields,
                evidence=ev,
                location=Location(format="docx", section=section, row=entry["row_num"], column=entry["res_col"]),
                hazards=hazards,
            )
        )

    return metadata, observations

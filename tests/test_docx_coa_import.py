"""Tests for controlled Word (.docx) CoA / release report parsing, workspace preview, confirm, and formal CoA export."""
from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from stability_hub.api import create_app
from stability_hub.models import ProjectConfig
from stability_hub.parsing import parse_source
from stability_hub.permissions import Role, actor_for_role
from stability_hub.storage import Store


def _set_cell_span(cell, grid_span: int | None = None, vmerge: str | None = None) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    if grid_span is not None and grid_span > 1:
        gs = OxmlElement("w:gridSpan")
        gs.set(qn("w:val"), str(grid_span))
        tc_pr.append(gs)
    if vmerge is not None:
        vm = OxmlElement("w:vMerge")
        if vmerge == "restart":
            vm.set(qn("w:val"), "restart")
        tc_pr.append(vm)


def _add_custom_row(table, cells: list[tuple[str, int, str | None]]) -> None:
    """Append an OOXML <w:tr> with explicit (text, gridSpan, vMerge) definitions."""
    tr = OxmlElement("w:tr")
    for text, span, vmerge in cells:
        tc = OxmlElement("w:tc")
        tc_pr = OxmlElement("w:tcPr")
        if span > 1:
            gs = OxmlElement("w:gridSpan")
            gs.set(qn("w:val"), str(span))
            tc_pr.append(gs)
        if vmerge is not None:
            vm = OxmlElement("w:vMerge")
            if vmerge == "restart":
                vm.set(qn("w:val"), "restart")
            tc_pr.append(vm)
        tc.append(tc_pr)
        p = OxmlElement("w:p")
        if text:
            r = OxmlElement("w:r")
            t = OxmlElement("w:t")
            t.text = text
            r.append(t)
            p.append(r)
        tc.append(p)
        tr.append(tc)
    table._tbl.append(tr)


def _build_ip294_word_coa(path: Path, *, standard_suffix="001", color="BR-0.5") -> Path:
    """Create a realistic 12-column merged controlled Word CoA + Table 2 变更历史."""
    doc = Document()
    doc.add_paragraph("IP294原液放行检验报告")

    # Table 1: 12-column merged CoA table matching real GMP Word CoA layout
    tbl1 = doc.add_table(rows=0, cols=12)
    # Rows 1-5: header metadata
    _add_custom_row(tbl1, [("品名", 2, None), ("IP294原液（ZG006原液）", 4, None), ("批号", 2, None), ("IP294DSC20260902", 4, None)])
    _add_custom_row(tbl1, [("浓度范围", 2, None), ("目标蛋白浓度：1.00 mg/mL", 4, None), ("类别", 2, None), ("原液", 4, None)])
    _add_custom_row(tbl1, [("生产日期", 2, None), ("2026.10.13", 4, None), ("有效期至", 2, None), ("暂定2029.10.12", 4, None)])
    _add_custom_row(tbl1, [("贮存条件", 2, None), ("≤–35℃", 10, None)])
    _add_custom_row(tbl1, [("检验依据", 2, None), (f"《IP294原液质量标准》（STP(C)-QC-IP294-2-{standard_suffix}）", 10, None)])
    # Row 6: result header
    _add_custom_row(tbl1, [("检验项目（方法）", 5, None), ("质量标准", 3, None), ("检测结果", 3, None), ("结果判定", 1, None)])

    # Rows 7-32: 26 result rows with category / item / method vMerge
    rows_26 = [
        # 鉴别 (2)
        [("鉴别", 1, "restart"), ("等电点（icIEF法）", 4, None), ("供试品与标准品图谱一致，供试品与标准品的主峰等电点相差应≤0.2", 3, None), ("供试品与标准品图谱一致，供试品与标准品的主峰等电点相差为0.001", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("肽图（RP-UPLC法）", 4, None), ("与标准品图谱一致", 3, None), ("与标准品图谱一致", 3, None), ("合格", 1, None)],
        # 纯度和杂质 (14)
        [("纯度和杂质", 1, "restart"), ("纯度", 2, "restart"), ("SEC-HPLC法", 2, "restart"), ("主峰峰面积百分比应≥90.0%", 3, None), ("97.7%", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("", 2, "cont"), ("", 2, "cont"), ("高分子组分峰面积百分比应≤5.0%", 3, None), ("2.2%", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("", 2, "cont"), ("", 2, "cont"), ("低分子组分峰面积百分比：报告结果", 3, None), ("ND", 3, None), ("N/A", 1, None)],
        [("", 1, "cont"), ("", 2, "cont"), ("还原型CE-SDS法", 2, "restart"), ("A链、B链和C链峰面积百分比之和应≥90.0%", 3, None), ("99.1%", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("", 2, "cont"), ("", 2, "cont"), ("总碎片峰峰面积百分比：报告结果", 3, None), ("0.9%", 3, None), ("N/A", 1, None)],
        [("", 1, "cont"), ("", 2, "cont"), ("非还原型CE-SDS法", 2, "restart"), ("主峰峰面积百分比应≥90.0%", 3, None), ("99.1%", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("", 2, "cont"), ("", 2, "cont"), ("总碎片峰峰面积百分比：报告结果", 3, None), ("0.9%", 3, None), ("N/A", 1, None)],
        [("", 1, "cont"), ("电荷变异体（阳离子交换色谱法）", 4, "restart"), ("主峰峰面积百分比应≥70.0%", 3, None), ("90.2%", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("", 4, "cont"), ("酸性峰峰面积百分比：报告结果", 3, None), ("3.8%", 3, None), ("N/A", 1, None)],
        [("", 1, "cont"), ("", 4, "cont"), ("碱性峰1峰面积百分比：报告结果", 3, None), ("2.0%", 3, None), ("N/A", 1, None)],
        [("", 1, "cont"), ("", 4, "cont"), ("碱性峰2峰面积百分比：报告结果", 3, None), ("4.0%", 3, None), ("N/A", 1, None)],
        [("", 1, "cont"), ("CHO宿主DNA残留（RT-qPCR法）", 4, None), ("≤ 10.0 pg/mg", 3, None), ("BQL(QL=3.0 pg/mg)", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("Protein A残留（ELISA法）", 4, None), ("≤ 10.0 ng/mg", 3, None), ("BQL(QL=0.8 ng/mg)", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("宿主细胞蛋白残留（ELISA法）", 4, None), ("≤ 100.0 ng/mg", 3, None), ("BQL(QL:11.9 ng/mg)", 3, None), ("合格", 1, None)],
        # 效价 (1)
        [("效价", 1, None), ("细胞生物学活性（报告基因法）", 4, None), ("60% ~ 140%相对比活", 3, None), ("106%相对比活", 3, None), ("合格", 1, None)],
        # 含量 (1)
        [("含量", 1, None), ("蛋白含量（UV法）", 4, None), ("应为0.90~1.10 mg/mL", 3, None), ("1.01 mg/mL", 3, None), ("合格", 1, None)],
        # 安全性 (3)
        [("安全性", 1, "restart"), ("细菌内毒素（凝胶限度法）", 4, None), ("<0.50 EU/mg", 3, None), ("<0.24 EU/mg", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("微生物限度（薄膜过滤法）", 4, "restart"), ("需氧菌总数≤ 1 cfu/10mL", 3, None), ("需氧菌总数< 1 cfu/10mL", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("", 4, "cont"), ("霉菌和酵母菌总数≤ 1 cfu/10mL", 3, None), ("霉菌和酵母菌总数< 1 cfu/10mL", 3, None), ("合格", 1, None)],
        # 其它检定 (5)
        [("其它检定", 1, "restart"), ("外观（目视法）", 4, None), ("应为澄明液体", 3, None), ("澄明液体", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("颜色（色差计法）", 4, None), ("不深于5号标准比色液（参考中国药典）", 3, None), (color, 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("澄清度（浊度计法）", 4, None), ("≤ 30.0 NTU", 3, None), ("0.7 NTU", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("pH（pH值测定法）", 4, None), ("4.7~5.7", 3, None), ("5.3", 3, None), ("合格", 1, None)],
        [("", 1, "cont"), ("渗透压摩尔浓度（冰点下降法）", 4, None), ("260 - 360 mOsmol/kg", 3, None), ("288 mOsmol/kg", 3, None), ("合格", 1, None)],
    ]
    for r in rows_26:
        _add_custom_row(tbl1, r)

    # Footer rows
    _add_custom_row(tbl1, [("结论", 2, None), ("本品经检验，结果符合规定。", 10, None)])
    _add_custom_row(tbl1, [("备注", 2, None), ("N/A表示不适用；ND表示未检出。", 10, None)])
    _add_custom_row(tbl1, [("起草人/日期", 6, None), ("QC批准人/日期", 6, None)])
    _add_custom_row(tbl1, [("QA批准人/日期", 12, None)])

    doc.add_paragraph("变更历史")
    tbl2 = doc.add_table(rows=2, cols=2)
    tbl2.cell(0, 0).text = "版本号"
    tbl2.cell(0, 1).text = "变更内容"
    tbl2.cell(1, 0).text = "00"
    tbl2.cell(1, 1).text = "新起草"

    doc.save(path)
    return path


def test_parse_controlled_word_coa_extracts_all_26_rows(tmp_path):
    docx_path = _build_ip294_word_coa(tmp_path / "IP294DSC20260902-00_中国.docx")
    parsed = parse_source(docx_path)

    assert parsed.metadata["batch"] == "IP294DSC20260902"
    assert parsed.metadata["sample_type"] == "DS"
    assert parsed.metadata["study_id"] == "STP(C)-QC-IP294-2-001"
    assert parsed.metadata["manufacture_date"] == "2026.10.13"
    assert "test_date" not in parsed.metadata
    assert parsed.observations[0].evidence["manufacture_date"].row == 3
    assert "project" not in parsed.metadata

    assert len(parsed.observations) == 26
    items = [o.fields["test_item"] for o in parsed.observations]
    assert len(set(items)) == 26
    assert "纯度 · SEC-HPLC · 主峰" in items
    assert "纯度 · 还原型CE-SDS · A链、B链和C链" in items
    assert "电荷变异体 · 阳离子交换色谱 · 碱性峰1" in items
    assert "电荷变异体 · 阳离子交换色谱 · 碱性峰2" in items
    assert "微生物限度 · 薄膜过滤 · 需氧菌总数" in items
    assert "微生物限度 · 薄膜过滤 · 霉菌和酵母菌总数" in items
    assert all(o.fields["study"] == "release" for o in parsed.observations)
    assert all(o.fields["condition"] == "release" for o in parsed.observations)
    assert all("结论" not in o.fields["test_item"] and "00" != o.fields["test_item"] for o in parsed.observations)


def test_word_coa_end_to_end_import_confirm_and_formal_export(tmp_path):
    docx_path = _build_ip294_word_coa(tmp_path / "IP294DSC20260902-00_中国.docx")
    raw_bytes = docx_path.read_bytes()

    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="294", name="IP294", items=())], actor)
    client = TestClient(app)

    # 1. Uploading under default stability_source surfaces clear source_role guidance instead of crashing
    r_wrong = client.post(
        "/api/v1/projects/294/previews",
        headers={"Idempotency-Key": "wrong-role-1"},
        files={"file": (docx_path.name, raw_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"context": "{}"},
    )
    assert r_wrong.status_code == 200
    wrong_cands = r_wrong.json()["candidates"]
    assert len(wrong_cands) == 26
    assert all(c["issue_code"] == "source_role" for c in wrong_cands)
    assert "放行检验" in (wrong_cands[0].get("detail") or "")

    # 2. Uploading under role=release_coa succeeds cleanly (all 26 new, zero conflicts)
    r_up = client.post(
        "/api/v1/projects/294/previews?compact=true",
        headers={"Idempotency-Key": "coa-upload-1"},
        files={"file": (docx_path.name, raw_bytes, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
        data={"context": json.dumps({"role": "release_coa"})},
    )
    assert r_up.status_code == 200, r_up.text
    preview_id = r_up.json()["preview_id"]

    # 3. /workspace and /sheet-matrix both load with HTTP 200 for non-sheet .docx CoA
    r_ws = client.get(f"/api/v1/previews/{preview_id}/workspace")
    assert r_ws.status_code == 200, r_ws.text
    ws = r_ws.json()
    assert ws["preflight"] is None
    cands = ws["preview"]["candidates"]
    assert len(cands) == 26
    assert all(c["status"] == "new" for c in cands)

    r_mat = client.get(f"/api/v1/previews/{preview_id}/sheet-matrix")
    assert r_mat.status_code == 200, r_mat.text
    assert sum(len(t["rows"]) for t in r_mat.json()["sub_tables"]) == 26

    # 4. Confirm all 26 release observations
    r_conf = client.post(
        f"/api/v1/previews/{preview_id}/confirm",
        json={
            "base_revision": ws["preview"]["base_revision"],
            "idempotency_key": "coa-confirm-1",
            "items": [
                {
                    "candidate_id": c["id"],
                    "candidate_revision": c["candidate_revision"],
                    "detection_id": c["detection_id"],
                    "identity_confirmed": True,
                    "intent": "initial",
                    "reason": "Word CoA 放行检验报告核对入库",
                }
                for c in cands
            ],
        },
    )
    assert r_conf.status_code == 200, r_conf.text
    assert len(r_conf.json()["result_version_ids"]) == 26
    from stability_hub.stability_matrix_report import _release_manufacture_sources

    with store.read() as conn:
        found = _release_manufacture_sources(conn, "294", {"IP294DSC20260902"})
    source = next(iter(found[("IP294DSC20260902", "DS", None)].values()))
    assert source["value"] == "2026-10-13"
    assert source["candidates"][0]["location"]["row"] == 3

    # 5. Delivery catalog recognizes IP294DSC20260902 as having formal CoA (26 results)
    cat = client.get("/api/v1/projects/294/delivery-catalog").json()
    assert len(cat["batches"]) == 1
    b = cat["batches"][0]
    assert b["batch"] == "IP294DSC20260902"
    assert b["sample_type"] == "DS"
    assert b["has_formal_coa"] is True
    assert b["release_result_count"] == 26

    # 6. Formal CoA exports succeed in both Excel and Word
    for fmt in ("xlsx", "docx"):
        r_exp = client.post(
            "/api/v1/projects/294/deliveries/coa",
            json={"batch": "IP294DSC20260902", "source_mode": "formal_coa", "format": fmt},
        )
        assert r_exp.status_code == 200, r_exp.text
        payload = r_exp.json()
        assert payload["is_draft"] is False
        assert payload["item_count"] == 26
        dl = client.get(payload["download_url"])
        assert dl.status_code == 200
        assert len(dl.content) > 1000


def test_formal_coa_requires_one_source_and_exports_only_its_results(tmp_path):
    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    client = TestClient(create_app(store, [ProjectConfig(project="294", name="IP294", items=())], actor))
    project_url = "/api/v1/projects/294"
    batch = "IP294DSC20260902"
    cases = (("001", "中国", "TEST-COLOR-A"), ("002", "美国", "TEST-COLOR-B"))
    for suffix, market, color in cases:
        path = _build_ip294_word_coa(tmp_path / f"{batch}_{market}.docx", standard_suffix=suffix, color=color)
        uploaded = client.post(
            f"{project_url}/previews", headers={"Idempotency-Key": f"upload-{suffix}"},
            files={"file": (path.name, path.read_bytes())}, data={"context": '{"role":"release_coa"}'},
        )
        assert uploaded.status_code == 200, uploaded.text
        preview = uploaded.json()
        assert len(preview["candidates"]) == 26
        assert all(c["status"] == "new" for c in preview["candidates"])
        confirmed = client.post(
            f"/api/v1/previews/{preview['preview_id']}/confirm",
            json={
                "base_revision": preview["base_revision"], "idempotency_key": f"confirm-{suffix}",
                "items": [
                    {"candidate_id": c["id"], "candidate_revision": c["candidate_revision"],
                     "detection_id": c["detection_id"], "identity_confirmed": True,
                     "intent": "initial", "reason": "放行检验报告核对入库"}
                    for c in preview["candidates"]
                ],
            },
        )
        assert confirmed.status_code == 200, confirmed.text

    catalog = client.get(f"{project_url}/delivery-catalog").json()["batches"][0]
    choices = {scope["standard"]: scope for scope in catalog["formal_coa_sources"]}
    assert len(choices) == 2
    endpoint = f"{project_url}/deliveries/coa"
    ambiguous = client.post(endpoint, json={"batch": batch})
    assert ambiguous.status_code == 409 and "formal_coa_ambiguous" in ambiguous.text
    stale = client.post(endpoint, json={"batch": batch, "formal_source_id": "release_stale"})
    assert stale.status_code == 409 and "formal_coa_scope_missing" in stale.text
    mismatched = client.post(endpoint, json={"batch": batch, "specification_id": "wrong-standard"})
    assert mismatched.status_code == 409 and "formal_coa_scope_missing" in mismatched.text
    with store.read() as conn:
        assert conn.execute("SELECT count(*) FROM workflow_exports").fetchone()[0] == 0

    names = set()
    for suffix, market, color in cases:
        standard = f"STP(C)-QC-IP294-2-{suffix}"
        choice = choices[standard]
        assert choice["item_count"] == 26
        assert market in choice["source_filename"]
        for fmt in ("xlsx", "docx"):
            response = client.post(endpoint, json={"batch": batch, "format": fmt, "formal_source_id": choice["id"]})
            assert response.status_code == 200, response.text
            export = response.json()
            assert export["item_count"] == 26
            assert export["formal_source_id"] == choice["id"]
            names.add(export["download_filename"])
            content = BytesIO(client.get(export["download_url"]).content)
            if fmt == "xlsx":
                sheet = load_workbook(content, read_only=True).active
                assert sheet["B5"].value == "2026-10-13"
                assert standard in sheet["A2"].value and choice["source_filename"] in sheet["A2"].value
                assert sheet.max_row == 33
                values = [cells[0] for cells in sheet.iter_rows(min_row=8, min_col=5, max_col=5, values_only=True)]
            else:
                doc = Document(content)
                assert doc.tables[0].cell(2, 1).text == "2026-10-13"
                assert doc.tables[0].cell(3, 3).text == standard
                assert any(choice["source_filename"] in p.text for p in doc.paragraphs)
                assert len(doc.tables[1].rows) == 27
                values = [row.cells[4].text for row in doc.tables[1].rows[1:]]
            assert color in values
            assert all(other_color not in values for _, _, other_color in cases if other_color != color)
    assert len(names) == 4
    with store.read() as conn:
        snapshots = [json.loads(row[0]) for row in conn.execute("SELECT snapshot_json FROM workflow_exports")]
    for snapshot in snapshots:
        source = snapshot["formal_source"]
        assert snapshot["reuse_params"]["formal_source_id"] == source["id"] == choices[source["standard"]]["id"]
        assert len(source["document_hashes"]) == 1
        assert len(source["result_version_ids"]) == 26

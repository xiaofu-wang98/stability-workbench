"""Comprehensive regression tests for Phase 4 (SME alignment upgrade)."""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook
from PIL import Image
import pytest

from stability_hub.api import create_app
from stability_hub.demand_sheet_parser import parse_demand_sheet_bytes
from stability_hub.display_formatting import bilingual_label, format_numeric_by_criterion, infer_criterion_decimals, translate_qc_text
from stability_hub.parsing import parse_docx
from stability_hub.matrix_fields import presentation_lines
from stability_hub.models import ProjectConfig
from stability_hub.permissions import Role, actor_for_role
from stability_hub.protocol_export import ProtocolDeliveryRequest, ProtocolStudyItem, ProtocolStudySpec, render_protocol_docx
from stability_hub.storage import Store


def _build_us_coa_docx(path: Path) -> Path:
    doc = Document()
    meta_tbl = doc.add_table(rows=3, cols=4)
    meta_tbl.rows[0].cells[0].text = "Product Name"
    meta_tbl.rows[0].cells[1].text = "IP294 Drug Substance"
    meta_tbl.rows[0].cells[2].text = "Batch No."
    meta_tbl.rows[0].cells[3].text = "B20260902US"
    meta_tbl.rows[1].cells[0].text = "Strength"
    meta_tbl.rows[1].cells[1].text = "100 mg/vial"
    meta_tbl.rows[1].cells[2].text = "Testing Protocol"
    meta_tbl.rows[1].cells[3].text = "STP(C)-QC-IP294-2-001"
    meta_tbl.rows[2].cells[0].text = "Date of Manufacture"
    meta_tbl.rows[2].cells[1].text = "2026.10.13"
    meta_tbl.rows[2].cells[2].text = "Test Date"
    meta_tbl.rows[2].cells[3].text = "2026.10.18"
    tbl = doc.add_table(rows=5, cols=4)
    headers = ["Testing Items (Method)", "Specification", "Testing Results", "Result Evaluation"]
    for i, h in enumerate(headers):
        tbl.rows[0].cells[i].text = h
    rows = [
        ("Appearance (Visual)", "Clear to slightly opalescent liquid", "Complies", "Pass"),
        ("pH (Potentiometry)", "5.8 ± 0.3", "5.8", "Pass"),
        ("Purity (SEC-HPLC)", "Monomer ≥ 95.0%", "99.1%", "Pass"),
        ("Impurity (SEC-HPLC)", "HMW ≤ 2.0%", "0", "Pass"),
    ]
    for ri, row in enumerate(rows, 1):
        for ci, val in enumerate(row):
            tbl.rows[ri].cells[ci].text = val
    doc.save(path)
    return path


def _build_spec_docx(path: Path) -> Path:
    doc = Document()
    doc.add_paragraph("范围 SCOPE")
    doc.add_paragraph("本文件规定了 IP294 原液（DS）质量标准。")
    tbl = doc.add_table(rows=5, cols=4)
    for i, h in enumerate(["检验项目", "分析方法", "方法编号", "质量标准"]):
        tbl.rows[0].cells[i].text = h
    rows = [
        ("Appearance", "Visual", "SOP-001", "Clear to slightly opalescent liquid"),
        ("pH", "Potentiometry", "SOP-002", "5.8±0.3"),
        ("Purity", "SEC-HPLC", "SOP-003", "Monomer ≥ 95.0%"),
        ("Impurity", "SEC-HPLC", "SOP-003", "HMW ≤ 2.0%"),
    ]
    for ri, row in enumerate(rows, 1):
        for ci, val in enumerate(row):
            tbl.rows[ri].cells[ci].text = val
    doc.save(path)
    return path


def _build_demand_sheet_xlsx() -> bytes:
    wb = Workbook()
    ws1 = wb.active
    ws1.title = "长期稳定性研究"
    ws1["A1"] = "IP304 长期稳定性研究（5℃±3℃ 正置）"
    ws1["A3"], ws1["B3"], ws1["C3"], ws1["D3"], ws1["E3"], ws1["F3"] = "序号", "检测项目", "0M", "3M", "6M", "12M"
    ws1["A4"], ws1["B4"], ws1["C4"], ws1["D4"], ws1["E4"], ws1["F4"] = 1, "外观", "√", "√", "√", "√"
    ws1["A5"], ws1["B5"], ws1["C5"], ws1["D5"], ws1["E5"], ws1["F5"] = 2, "pH值", "√", "", "√", "√"
    ws1["A6"], ws1["B6"], ws1["C6"], ws1["D6"], ws1["E6"], ws1["F6"] = 3, "纯度（SEC-HPLC）", "√", "√", "√", "√"
    ws1["A7"], ws1["B7"], ws1["C7"] = "", "检测样品数量", 20
    ws1["A8"], ws1["B8"], ws1["C8"] = "", "备用样品数量", 10
    ws1["A9"], ws1["B9"], ws1["C9"] = "", "总计样品数量", 30

    ws2 = wb.create_sheet("加速稳定性研究")
    ws2["A1"] = "IP304 加速稳定性研究（25℃±2℃ 60%RH 倒置）"
    ws2["A3"], ws2["B3"], ws2["C3"], ws2["D3"], ws2["E3"] = "序号", "检测项目", "0M", "1M", "3M"
    ws2["A4"], ws2["B4"], ws2["C4"], ws2["D4"], ws2["E4"] = 1, "外观", "√", "√", "√"
    ws2["A5"], ws2["B5"], ws2["C5"], ws2["D5"], ws2["E5"] = 2, "pH值", "√", "√", "√"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_follow_protocol_container_rule_and_dose_guard():
    # Bilingual container wording mismatch with identical dose/volume is resolved cleanly ("将错就错")
    assert presentation_lines("0.5 ml/支\n0.5ml/vial") == ["0.5 ml/支"]
    assert presentation_lines("100mg/瓶\n100 mg/syringe") == ["100mg/瓶"]
    assert presentation_lines("1.0 mL/支\n1.0mL/pen") == ["1.0 mL/支"]
    # True dose/volume discrepancy MUST still remain multi-line so it is flagged
    assert len(presentation_lines("0.5 ml/支\n1.0ml/vial")) == 2
    assert len(presentation_lines("50mg/支\n100mg/vial")) == 2


def test_decimal_precision_and_curated_bilingual_dict():
    assert infer_criterion_decimals("≤0.5%") == 1
    assert infer_criterion_decimals("0.010%~0.030%") == 3
    assert infer_criterion_decimals("≤100 EU/mL") == 0

    assert format_numeric_by_criterion("0", "≤0.5%", append_percent=True) == "0.0%"
    assert format_numeric_by_criterion("0%", "≤0.5%") == "0.0%"
    assert format_numeric_by_criterion("1", "≤9.0%", append_percent=True) == "1.0%"
    assert format_numeric_by_criterion("0.02", "0.010%~0.030%", append_percent=True) == "0.020%"
    # Never truncate higher precision than criterion
    assert format_numeric_by_criterion("0.25", "≤0.5%", append_percent=True) == "0.25%"
    # Keep integer standards integer
    assert format_numeric_by_criterion("5", "≤100 EU/mL") == "5"

    assert bilingual_label("外观", "zh") == "外观"
    assert bilingual_label("外观", "en") == "Appearance"
    assert "外观" in bilingual_label("外观", "bilingual") and "Appearance" in bilingual_label("外观", "bilingual")
    # Never hallucinate unknown Chinese strings in English mode
    assert translate_qc_text("自定义未知测试项XYZ", "en") == "自定义未知测试项XYZ"


def test_us_english_word_coa_parser(tmp_path: Path):
    coa_path = _build_us_coa_docx(tmp_path / "IP294_US_CoA.docx")
    parsed = parse_docx(coa_path)
    assert parsed is not None
    assert len(parsed.observations) == 4
    items = [o.fields["test_item"] for o in parsed.observations]
    assert any("Appearance" in it for it in items)
    assert any("pH" in it for it in items)
    assert parsed.metadata.get("batch") == "B20260902US"


def test_demand_sheet_parser_create_worksheets_and_protocol_word(tmp_path: Path):
    xlsx_bytes = _build_demand_sheet_xlsx()
    parsed = parse_demand_sheet_bytes(xlsx_bytes, "IP304_样品需求表.xlsx")
    assert len(parsed["studies"]) == 2
    lt = next(s for s in parsed["studies"] if s["study"] == "long_term")
    assert [p["label"] for p in lt["points"]] == ["0M", "3M", "6M", "12M"]
    assert lt["total_qty"] == "30"
    ph_row = next(it for it in lt["items"] if "pH" in it["item"])
    assert ph_row["required_points"] == ["0M", "6M", "12M"]

    # End-to-end API: parse -> create worksheets -> export protocol Word
    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="IP304", name="IP304 测试", items=())], actor)
    client = TestClient(app)

    r_parse = client.post(
        "/api/v1/projects/IP304/demand-sheet/parse",
        files={"file": ("IP304_demand.xlsx", xlsx_bytes, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
    )
    assert r_parse.status_code == 200, r_parse.text
    p_data = r_parse.json()
    assert len(p_data["studies"]) == 2

    r_create = client.post(
        "/api/v1/projects/IP304/demand-sheet/create-worksheets",
        json={
            "filename": p_data["filename"],
            "batch": "E20260301",
            "product_name": "IP304 注射液",
            "sample_type": "DP",
            "presentation": "100mg/支",
            "packaging": "西林瓶",
            "purpose": "routine",
            "protocol_number": "STB-IP304-001",
            "start_date": "2026-03-01",
            "studies": p_data["studies"],
        },
    )
    assert r_create.status_code == 201, r_create.text
    created = r_create.json()["created"]
    assert len(created) == 2

    # Export controlled Protocol Word directly from the created worksheet IDs (bilingual & English)
    for lang in ("bilingual", "en"):
        r_proto = client.post(
            "/api/v1/projects/IP304/deliveries/protocol",
            json={
                "protocol_number": "STB-IP304-001",
                "product_name": "IP304 注射液",
                "batch": "E20260301",
                "presentation": "100mg/支",
                "packaging": "西林瓶",
                "purpose": "常规稳定性考察",
                "language": lang,
                "worksheet_ids": [c["id"] for c in created],
            },
        )
        assert r_proto.status_code == 200, r_proto.text
        dl = client.get(r_proto.json()["download_url"])
        assert dl.status_code == 200
        doc = Document(BytesIO(dl.content))
        hdr_text = "\n".join(c.text for s in doc.sections for t in s.header.tables for r in t.rows for c in r.cells)
        full_text = hdr_text + "\n" + "\n".join(p.text for p in doc.paragraphs)
        assert "STB-IP304-001" in full_text or any("STB-IP304-001" in c.text for t in doc.tables for r in t.rows for c in r.cells)
        assert len(doc.tables) >= 4


def test_confirmation_date_free_excel_and_controlled_word_plus_decimal_unification(tmp_path: Path):
    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="IP166E", name="IP166E", items=())], actor)
    client = TestClient(app)

    # Create worksheet via demand-sheet endpoint and enter '0' for a '≤0.5%' item
    r_create = client.post(
        "/api/v1/projects/IP166E/demand-sheet/create-worksheets",
        json={
            "filename": "plan.xlsx",
            "batch": "E202501001A1",
            "product_name": "依苏帕格鲁肽α注射液",
            "sample_type": "DP",
            "presentation": "0.5ml/支",
            "studies": [
                {
                    "section": "长期",
                    "study": "long_term",
                    "condition": "5℃±3℃",
                    "orientation": "正置",
                    "points": [{"label": "0M", "unit": "M", "amount": 0}, {"label": "3M", "unit": "M", "amount": 3}],
                    "items": [{"item": "纯度-聚体", "method": "SEC-HPLC", "criterion": "≤0.5%", "required_points": ["0M", "3M"]}],
                }
            ],
        },
    )
    assert r_create.status_code == 201, r_create.text
    sid = r_create.json()["created"][0]["id"]
    sheet = client.get(f"/api/v1/worksheets/{sid}").json()
    lease = client.post(f"/api/v1/worksheets/{sid}/lease").json()
    row_id = sheet["rows"][0]["id"]
    p0_id = sheet["points"][0]["id"]
    r_save = client.post(
        f"/api/v1/worksheets/{sid}/save",
        json={
            "token": lease["token"],
            "revision": sheet["revision"],
            "idempotency_key": "save-1",
            "reason": "实测录入",
            "changes": [{"row_id": row_id, "point_id": p0_id, "value": "0", "intent": "initial"}],
        },
    )
    assert r_save.status_code == 200, r_save.text
    sheet = client.get(f"/api/v1/worksheets/{sid}").json()

    # 1. Excel confirmation: no Planned Date row, E9 first data cell, unified '0.0%'
    r_xlsx = client.post(
        f"/api/v1/worksheets/{sid}/confirmation",
        params={"revision": sheet["revision"], "selection_id": sheet["selection_id"], "format": "xlsx", "language": "bilingual"},
    )
    assert r_xlsx.status_code == 200, r_xlsx.text
    wb = load_workbook(BytesIO(client.get(r_xlsx.json()["download_url"]).content))
    ws = wb["稳定性确认表"]
    assert ws.freeze_panes == "E9"
    all_header_txt = " ".join(str(ws.cell(r, c).value or "") for r in (7, 8) for c in range(1, 8))
    assert "计划日期" not in all_header_txt and "Planned Date" not in all_header_txt
    assert ws["E9"].value == "0.0%"

    # 2. Word confirmation: controlled layout, no Planned Date, includes Stability Summary & Change History
    r_docx = client.post(
        f"/api/v1/worksheets/{sid}/confirmation",
        params={
            "revision": sheet["revision"],
            "selection_id": sheet["selection_id"],
            "format": "docx",
            "language": "bilingual",
            "stability_summary": "本批样品 0M 数据均符合质量标准。",
            "document_version": "01",
        },
    )
    assert r_docx.status_code == 200, r_docx.text
    doc = Document(BytesIO(client.get(r_docx.json()["download_url"]).content))
    full_docx_text = "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert "计划日期" not in full_docx_text
    assert "0.0%" in full_docx_text
    assert "本批样品 0M 数据均符合质量标准。" in full_docx_text
    assert "变更历史" in full_docx_text or "Change History" in full_docx_text


def test_coa_workbench_end_to_end_import_publish_and_export(tmp_path: Path):
    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="IP294", name="IP294", items=())], actor)
    client = TestClient(app)

    spec_path = _build_spec_docx(tmp_path / "IP294_DS_Spec.docx")
    r_spec = client.post(
        "/api/v1/specifications",
        files={"file": (spec_path.name, spec_path.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert r_spec.status_code == 200, r_spec.text
    spec = r_spec.json()

    # Create sample with Phase 4 CoA metadata
    r_smp = client.post(
        "/api/v1/projects/IP294/samples",
        json={
            "batch": "B20260902US",
            "sample_type": "DS",
            "material_stage": "原液",
            "purpose": "routine",
            "product_name": "IP294 Drug Substance",
            "presentation": "100 mg/vial",
            "packaging": "5L 冻存袋",
            "expiry_date": "2028-08-01",
            "storage_condition": "-70℃±10℃",
        },
    )
    assert r_smp.status_code == 201, r_smp.text
    sample = r_smp.json()
    assert sample["product_name"] == "IP294 Drug Substance"

    # PATCH metadata
    r_patch = client.patch(
        f"/api/v1/projects/IP294/samples/{sample['id']}",
        json={"storage_condition": "-80℃±10℃"},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["storage_condition"] == "-80℃±10℃"

    # Import US English Word CoA into CoA Workbench
    us_coa_path = _build_us_coa_docx(tmp_path / "IP294_US.docx")
    r_imp = client.post(
        f"/api/v1/samples/{sample['id']}/coa/{spec['id']}/import-docx",
        files={"file": (us_coa_path.name, us_coa_path.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert r_imp.status_code == 200, r_imp.text
    imp_data = r_imp.json()
    assert imp_data["parsed_count"] == 4
    assert imp_data["matched_count"] >= 3
    assert imp_data["manufacture_date"]["value"] == "2026-10-13"
    assert imp_data["metadata"]["test_date"] == "2026.10.18"
    assert client.get(f"/api/v1/coa-sources/{imp_data['source_id']}/file").content == us_coa_path.read_bytes()

    # Save 0M CoA draft
    coa_state = client.get(f"/api/v1/samples/{sample['id']}/coa/{spec['id']}").json()
    r_save = client.post(
        f"/api/v1/samples/{sample['id']}/coa/{spec['id']}",
        json={
            "revision": coa_state["revision"],
            "version": coa_state["version"],
            "idempotency_key": "coa-save-1",
            "docx_source_id": imp_data["source_id"],
            "values": imp_data["mapped_values"],
        },
    )
    assert r_save.status_code == 200, r_save.text
    assert r_save.json()["manufacture_date"] == "2026-10-13"
    changed = Document(us_coa_path)
    changed.tables[0].rows[2].cells[1].text = "2026.10.14"
    conflicting = BytesIO()
    changed.save(conflicting)
    r_conflict = client.post(
        f"/api/v1/samples/{sample['id']}/coa/{spec['id']}/import-docx",
        files={"file": ("conflicting.docx", conflicting.getvalue())},
    )
    assert r_conflict.is_success and r_conflict.json()["manufacture_date"]["warning"]
    latest = client.get(f"/api/v1/samples/{sample['id']}/coa/{spec['id']}").json()
    r_refuse = client.post(
        f"/api/v1/samples/{sample['id']}/coa/{spec['id']}",
        json={"revision": latest["revision"], "version": latest["version"], "idempotency_key": "conflict",
              "values": imp_data["mapped_values"], "docx_source_id": r_conflict.json()["source_id"]},
    )
    assert r_refuse.status_code == 409 and "coa_manufacture_date" in r_refuse.text

    # Publish 0M CoA to formal release ledger
    r_pub = client.post(
        f"/api/v1/samples/{sample['id']}/coa/{spec['id']}/publish-release",
        json={"reason": "测试发布 0M 放行结果"},
    )
    assert r_pub.status_code == 200, r_pub.text
    assert r_pub.json()["published_count"] == len(imp_data["mapped_values"])

    # List project 0M CoA sheets
    sheets = client.get("/api/v1/projects/IP294/coa-sheets").json()
    assert len(sheets) == 1
    assert sheets[0]["batch"] == "B20260902US"
    assert sheets[0]["manufacture_date"] == "2026-10-13"
    assert sheets[0]["published_release_count"] == len(imp_data["mapped_values"])

    catalog = client.get("/api/v1/projects/IP294/delivery-catalog").json()
    scopes = catalog["batches"][0]["formal_coa_sources"]
    assert len(scopes) == 1
    assert scopes[0]["specification_id"] == spec["id"]

    # Export formal CoA in English Word & verify formatted decimals & headers
    r_exp = client.post(
        "/api/v1/projects/IP294/deliveries/coa",
        json={
            "batch": "B20260902US",
            "source_mode": "formal_coa",
            "format": "docx",
            "language": "en",
            "sample_id": sample["id"],
            "specification_id": spec["id"],
        },
    )
    assert r_exp.status_code == 200, r_exp.text
    assert r_exp.json()["formal_source_id"] == scopes[0]["id"]
    doc = Document(BytesIO(client.get(r_exp.json()["download_url"]).content))
    hdr_txt = "\n".join(c.text for s in doc.sections for t in s.header.tables for r in t.rows for c in r.cells)
    ftr_txt = "\n".join(p.text for s in doc.sections for p in s.footer.paragraphs)
    txt = hdr_txt + "\n" + "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert "Certificate of Analysis" in txt
    assert "B20260902US" in txt
    assert "Company Confidential-Internal Use Only" in ftr_txt


def test_stability_report_new_sections_and_multi_batch_guard(tmp_path: Path):
    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="IP501", name="IP501", items=())], actor)
    client = TestClient(app)

    # Create worksheet + save two points so report can be generated
    r_create = client.post(
        "/api/v1/projects/IP501/demand-sheet/create-worksheets",
        json={
            "filename": "plan.xlsx",
            "batch": "B001",
            "product_name": "IP501 注射液",
            "sample_type": "DP",
            "presentation": "10mg/支",
            "packaging": "西林瓶",
            "studies": [
                {
                    "section": "长期",
                    "study": "long_term",
                    "condition": "5℃±3℃ 正置",
                    "orientation": "正置",
                    "points": [{"label": "0M", "unit": "M", "amount": 0}, {"label": "3M", "unit": "M", "amount": 3}],
                    "items": [{"item": "纯度-单体", "method": "SEC-HPLC", "criterion": "≥95.0%", "required_points": ["0M", "3M"]}],
                }
            ],
        },
    )
    sid = r_create.json()["created"][0]["id"]
    sheet = client.get(f"/api/v1/worksheets/{sid}").json()
    lease = client.post(f"/api/v1/worksheets/{sid}/lease").json()
    r_s2 = client.post(
        f"/api/v1/worksheets/{sid}/save",
        json={
            "token": lease["token"],
            "revision": sheet["revision"],
            "idempotency_key": "s1",
            "reason": "0M 和 3M 录入",
            "changes": [
                {"row_id": sheet["rows"][0]["id"], "point_id": sheet["points"][0]["id"], "value": "99", "intent": "initial"},
                {"row_id": sheet["rows"][0]["id"], "point_id": sheet["points"][1]["id"], "value": "98.5", "intent": "initial"},
            ],
        },
    )
    assert r_s2.status_code == 200, r_s2.text
    cfg = client.get("/api/v1/projects/IP501/configuration").json()

    # Stability report includes Purpose & Responsibilities, Product Name, Packaging, and Study Information Summary Table
    r_rep = client.post(
        "/api/v1/reports",
        json={
            "project": "IP501",
            "base_revision": cfg["base_revision"],
            "filters": {"batch": "B001", "study": "long_term"},
            "language": "bilingual",
            "stability_document": {
                "product_name": "IP501 注射液",
                "packaging": "2R 硼硅玻璃西林瓶",
                "manufacture_date": "2026-01-10",
                "start_date": "2026-01-20",
                "equipment": "ST-001 稳定性试验箱",
                "evaluation": "本批长期稳定性各指标均符合质量标准。",
                "version": "01",
                "language": "bilingual",
            },
        },
    )
    assert r_rep.status_code == 200, r_rep.text
    word_bytes = client.get(r_rep.json()["word_download_url"]).content
    doc = Document(BytesIO(word_bytes))
    hdr_txt = "\n".join(c.text for s in doc.sections for t in s.header.tables for r in t.rows for c in r.cells)
    ftr_txt = "\n".join(p.text for s in doc.sections for p in s.footer.paragraphs)
    full_txt = hdr_txt + "\n" + "\n".join(p.text for p in doc.paragraphs) + "\n" + "\n".join(c.text for t in doc.tables for r in t.rows for c in r.cells)
    # Controlled Intellective BIO header, footer, approval page, orientation switch & clean labels
    assert len(doc.sections) == 3  # Portrait -> Landscape (data table) -> Portrait (charts & conclusion)
    assert "文件类型" in hdr_txt and "页码" in hdr_txt
    assert "公司机密-仅供内部使用" in ftr_txt and "Company Confidential-Internal Use Only" in ftr_txt
    assert "审批页" in full_txt and "APPROVAL PAGE" in full_txt
    assert "文件分发" in full_txt
    assert "缩略词" in full_txt
    assert "local_demand_" not in full_txt  # Raw internal IDs must NEVER appear in rendered reports!
    assert "纯度-单体" in full_txt
    assert "1 目的Purpose" in full_txt
    assert "稳定性考察试验信息汇总" in full_txt
    assert "IP501 注射液" in full_txt
    assert "2R 硼硅玻璃西林瓶" in full_txt
    assert "2026.01.10" in full_txt
    assert "样品放入时间" in full_txt
    assert "99.0" in full_txt  # Unified decimal alignment for '99' against '≥95.0%'

    # Multi-batch guard rejects <2 batches when require_multi_batch=True
    cat = client.get("/api/v1/projects/IP501/comparison-catalog").json()
    r_bad = client.post(
        "/api/v1/reports",
        json={
            "project": "IP501",
            "base_revision": cfg["base_revision"],
            "kind": "quick",
            "require_multi_batch": True,
            "quick": {
                "base_revision": cat["base_revision"],
                "sample_ids": [cat["samples"][0]["id"]],
                "filters": {},
                "members": [{"sample_id": cat["samples"][0]["id"], "role": "selected"}],
            },
        },
    )
    assert r_bad.status_code == 400
    assert "min_two_batches" in r_bad.text and "2 个不同批号" in r_bad.text


def test_multi_batch_quick_report_merges_placeholder_charts_and_uses_ip294_matrix_tables(tmp_path, config, xlsx, context):
    from docx import Document
    from stability_hub.api import create_app
    from stability_hub.models import ImportContext
    from stability_hub.permissions import Role, actor_for_role
    from stability_hub.storage import Store
    from test_v5_regressions import confirm_initial

    admin = actor_for_role("admin", "Admin", Role.ADMIN)
    store = Store(tmp_path / "mb_ip294")
    app = create_app(store, [config], admin)
    flow = app.state.workflow

    # Two distinct batches with per-sheet '原文未注明@upload_...' placeholders (just like real Excel imports)
    ctx1 = ImportContext(defaults={
        **context.defaults, "batch": "B202501", "sample_type": "DS", "study": "long_term",
        "condition": "-40℃±5℃", "presentation": "原文未注明@upload_x:sheet1", "study_id": "原文未注明@upload_x:sheet1",
    })
    ctx2 = ImportContext(defaults={
        **context.defaults, "batch": "B202502", "sample_type": "DS", "study": "long_term",
        "condition": "-40℃±5℃", "presentation": "原文未注明@upload_x:sheet2", "study_id": "原文未注明@upload_x:sheet2",
    })
    p1 = xlsx([["HMW", "0M", 0.5, "%"], ["HMW", "3M", 0.6, "%"], ["HMW", "6M", 0.7, "%"]], name="b1.xlsx")
    p2 = xlsx([["HMW", "0M", 0.4, "%"], ["HMW", "3M", 0.5, "%"], ["HMW", "6M", 0.5, "%"]], name="b2.xlsx")
    confirm_initial(flow, flow.upload("PROJECT-P", p1.name, p1.read_bytes(), ctx1, "k1", actor=admin))
    confirm_initial(flow, flow.upload("PROJECT-P", p2.name, p2.read_bytes(), ctx2, "k2", actor=admin))

    with TestClient(app) as client:
        cat = client.get("/api/v1/projects/PROJECT-P/comparison-catalog").json()
        sids = [s["id"] for s in cat["samples"]]
        assert len(sids) == 2
        # Call quick report WITHOUT manual aligned_fields — backend safety net must auto-merge placeholder scopes!
        resp = client.post("/api/v1/reports", json={
            "project": "PROJECT-P",
            "base_revision": cat["base_revision"],
            "kind": "quick",
            "require_multi_batch": True,
            "quick": {
                "base_revision": cat["base_revision"],
                "sample_ids": sids,
                "filters": {"study": "long_term"},
                "members": [{"sample_id": sid, "role": "selected"} for sid in sids],
            },
        })
        assert resp.status_code == 200, resp.text
        data = resp.json()
        # MUST be 1 combined 2-batch chart, NOT 2 split 1-batch charts!
        assert data["chart_count"] == 1
        doc = Document(BytesIO(client.get(data["word_download_url"]).content))
        assert len(doc.sections) == 3  # Portrait -> Landscape IP294 matrix -> Portrait charts & conclusion
        assert len(doc.inline_shapes) == 1
        full_txt = "\n".join([p.text for p in doc.paragraphs] + [c.text for t in doc.tables for r in t.rows for c in r.cells])
        assert "检测项目及方法" in full_txt and "质量标准" in full_txt and "考察节点（月）" in full_txt
        assert "原文未注明（独立来源）" not in full_txt
        assert "多批次趋势对比图" in full_txt


def test_worksheet_edit_study_type_blank_and_with_results(tmp_path: Path):
    """SME #2 & #3: header_remark persists, wrong study type editable when blank, and safely migrated with 409 confirm when results exist."""
    from stability_hub.models import ItemDefinition

    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    item_def = ItemDefinition(id="item_appearance", label="外观", method="目视法", method_version="V1", unit="", result_type="qualitative")
    app = create_app(store, [ProjectConfig(project="IP501", name="IP501", items=(item_def,))], actor)
    client = TestClient(app)

    # 1. Create worksheet with wrong study ('accelerated') + header_remark
    r_new = client.post(
        "/api/v1/projects/IP501/worksheets",
        json={
            "idempotency_key": "create-p5-err-study",
            "name": "IP501-错误类型表",
            "identity": {
                "batch": "E20250101",
                "sample_type": "DS",
                "presentation": "50mL/瓶",
                "study": "accelerated",
                "condition": "-40℃±5℃",
                "orientation": "正置",
                "study_id": "STB-IP501-01",
                "purpose": "routine",
            },
            "material_stage": "原液",
            "start_date": "2026-01-10",
            "header_remark": "0M 引用放行数据，-40℃暂存",
            "items": ["item_appearance"],
            "points": [
                {"unit": "M", "amount": 0, "planned_date": "2026-01-10", "required_items": ["item_appearance"]},
                {"unit": "M", "amount": 3, "planned_date": "2026-04-10", "required_items": ["item_appearance"]},
            ],
        },
    )
    assert r_new.status_code == 201, r_new.text
    sid = r_new.json()["id"]
    sh = client.get(f"/api/v1/worksheets/{sid}").json()
    assert sh["header_remark"] == "0M 引用放行数据，-40℃暂存"
    assert sh["identity"]["study"] == "accelerated"

    lease = client.post(f"/api/v1/worksheets/{sid}/lease").json()

    # 2. Blank worksheet: direct audited study type correction works immediately without 409
    r_fix1 = client.post(
        f"/api/v1/worksheets/{sid}/header-metadata",
        json={
            "token": lease["token"],
            "idempotency_key": "fix-study-blank-1",
            "revision": sh["revision"],
            "equipment": "",
            "location": "",
            "study": "long_term",
            "condition": "-40℃±5℃",
            "name": "IP501-长期稳定性",
            "header_remark": "已更正为长期稳定性考察",
            "basis": "新建时选错考察类型",
        },
    )
    assert r_fix1.status_code == 200, r_fix1.text
    sh = client.get(f"/api/v1/worksheets/{sid}").json()
    assert sh["identity"]["study"] == "long_term"
    assert sh["name"] == "IP501-长期稳定性"
    assert sh["header_remark"] == "已更正为长期稳定性考察"

    # 3. Enter an adopted result on 0M
    r_save = client.post(
        f"/api/v1/worksheets/{sid}/save",
        json={
            "token": lease["token"],
            "revision": sh["revision"],
            "idempotency_key": "save-p5-1",
            "reason": "录入 0M 数据",
            "changes": [{"row_id": sh["rows"][0]["id"], "point_id": sh["points"][0]["id"], "value": "澄明液体", "intent": "initial"}],
        },
    )
    assert r_save.status_code == 200, r_save.text
    sh = client.get(f"/api/v1/worksheets/{sid}").json()

    # 4. Changing study when results exist without confirmation MUST return 409 warning
    r_guard = client.post(
        f"/api/v1/worksheets/{sid}/header-metadata",
        json={
            "token": lease["token"],
            "idempotency_key": "fix-study-guard-1",
            "revision": sh["revision"],
            "equipment": "",
            "location": "",
            "study": "accelerated",
            "condition": "25℃±2℃",
            "basis": "二次核对实为加速试验",
            "confirm_result_migration": False,
        },
    )
    assert r_guard.status_code == 409, r_guard.text
    assert "已录入正式结果" in r_guard.text

    # 5. Confirming atomic migration updates identity & preserves result under new study!
    r_mig = client.post(
        f"/api/v1/worksheets/{sid}/header-metadata",
        json={
            "token": lease["token"],
            "idempotency_key": "fix-study-mig-1",
            "revision": sh["revision"],
            "equipment": "",
            "location": "",
            "study": "accelerated",
            "condition": "25℃±2℃",
            "basis": "二次核对实为加速试验，确认原子迁移",
            "confirm_result_migration": True,
        },
    )
    assert r_mig.status_code == 200, r_mig.text
    sh_after = client.get(f"/api/v1/worksheets/{sid}").json()
    assert sh_after["identity"]["study"] == "accelerated"
    assert sh_after["identity"]["condition"] == "25℃±2℃"
    cell_0m = next(c for c in sh_after["cells"] if c["point_id"] == sh_after["points"][0]["id"])
    assert cell_0m["adopted"]["text"] == "澄明液体"


def test_protocol_docx_single_batch_ip501_and_multi_batch_fx01():
    """SME #4-#12: Both single-batch (IP501) and multi-batch (FX01) controlled protocols match exact 12-chapter template."""
    from stability_hub.protocol_export import ProtocolReferenceStandard, ProtocolSampleEntry

    items = [
        ProtocolStudyItem(category="鉴别", item="肽图", method="RP-HPLC", criterion="与参考品一致", sample_volume_ml="1.0", full_test_vials="1", required_points=["0M", "12M", "24M"]),
        ProtocolStudyItem(category="理化性质", item="外观", method="目视法", criterion="无色至微黄色液体", sample_volume_ml="2.0", full_test_vials="1", required_points=["0M", "3M", "6M", "12M", "24M"]),
        ProtocolStudyItem(category="理化性质", item="pH值", method="电位测定法", criterion="5.8±0.3", sample_volume_ml="1.0", full_test_vials="1", required_points=["0M", "3M", "6M", "12M", "24M"]),
        ProtocolStudyItem(category="纯度", item="SEC-HPLC", method="SEC-HPLC", criterion="单体≥95.0%", sample_volume_ml="1.0", full_test_vials="1", required_points=["0M", "3M", "6M", "12M", "24M"]),
    ]
    studies = [
        ProtocolStudySpec(
            section="长期稳定性考察",
            study="long_term",
            condition="-40℃±5℃",
            orientation="正置",
            points=["0M", "3M", "6M", "12M", "24M"],
            items=items,
            point_testing_qty={"0M": "0", "3M": "2", "6M": "2", "12M": "3", "24M": "3"},
            backup_mode="pooled",
            backup_qty="6",
            criteria_mode="specification",
        ),
        ProtocolStudySpec(
            section="加速稳定性考察",
            study="accelerated",
            condition="5℃±3℃",
            orientation="正置",
            points=["0M", "1M", "3M", "6M"],
            items=[ProtocolStudyItem(**{**it.model_dump(), "required_points": ["0M", "1M", "3M", "6M"]}) for it in items],
            point_testing_qty={"0M": "0", "1M": "2", "3M": "2", "6M": "3"},
            backup_mode="pooled",
            backup_qty="4",
            criteria_mode="report_result",
        ),
    ]

    # Case A: Single-batch IP501 protocol
    req_single = ProtocolDeliveryRequest(
        protocol_number="STB(C)-QC-IP501-P-2-003",
        document_version="1.0",
        product_name="IP501原液",
        batch="20260101A",
        sample_type="DS",
        presentation="50mL/瓶",
        packaging="100mL PETG瓶",
        purpose="临床批",
        specification_name="IP501原液质量标准",
        specification_number="STP(C)-QC-IP501-2-001",
        temp_storage_condition="-40℃±5℃",
        reference_standards=[
            ProtocolReferenceStandard(
                name="IP501参考品",
                lot_no="RS202601",
                strength="10mg/mL, 0.5mL/支",
                packaging="2mL冻存管",
                storage_condition="-80℃±10℃",
            )
        ],
        studies=studies,
    )
    doc_s = Document(BytesIO(render_protocol_docx("IP501", req_single)))
    paras_s = [p.text for p in doc_s.paragraphs]
    full_s = "\n".join(paras_s) + "\n" + "\n".join(c.text for t in doc_s.tables for r in t.rows for c in r.cells)

    # Exact 12 chapter titles & ordering (SME #4, #5, #6, #7, #8, #9, #10, #11, #12)
    assert "目的与职责" not in full_s
    assert "1 目的" in full_s and "2 范围" in full_s and "3 样品" in full_s and "4 研究内容" in full_s
    assert "5 参考品" in full_s and "6 职责" in full_s
    assert full_s.index("5 参考品") < full_s.index("6 职责")
    assert "7 取样规定Sampling Regulations" in full_s and "8 详细内容" in full_s
    assert "9 数据汇总与分析" in full_s and "10 稳定性考察报告" in full_s
    assert "11 参考文件" in full_s and "12 变更历史" in full_s
    # Responsibilities 7-row exact template roles
    for role in ("QC样品管理员", "QC分析员", "QC文控", "QC运营经理", "QA", "客户", "质量负责人"):
        assert role in full_s
    # Reference standard details
    assert "IP501参考品" in full_s and "RS202601" in full_s
    # Matrix remark boilerplate (SME #8)
    assert "N/A" in full_s and "√" in full_s and "引用放行检测数据" in full_s
    # Sampling quantity statistics table (SME #9) & Criteria citing spec + report_result toggle (SME #10)
    assert "取样量统计表" in full_s
    assert "16" in full_s  # 2+2+3+3=10 testing + 6 backup = 16 total
    assert "IP501原液质量标准" in full_s and "STP(C)-QC-IP501-2-001" in full_s
    assert "报告数据" in full_s
    # Sample management temporary storage condition (SME #11) & windows (SME #12)
    assert "样品管理" in full_s and "-40℃±5℃" in full_s
    assert "取样窗口" in full_s and "检测窗口" in full_s and "±7天" in full_s and "±14天" in full_s and "4周之内完成测试" in full_s

    # Case B: Multi-batch FX01 protocol (3 batches)
    req_multi = ProtocolDeliveryRequest(
        protocol_number="STB(C)-QC-FX01-P-2-001",
        document_version="2.0",
        product_name="FX01原液",
        sample_type="DS",
        specification_name="FX01原液质量标准",
        specification_number="STP(C)-QC-FX01-2-001",
        temp_storage_condition="-80℃±10℃",
        samples=[
            ProtocolSampleEntry(product_name="FX01原液", batch="2025060101", packaging_spec="100mL PETG瓶，50mL/瓶", purpose="PPQ批1"),
            ProtocolSampleEntry(product_name="FX01原液", batch="2025060202", packaging_spec="100mL PETG瓶，50mL/瓶", purpose="PPQ批2"),
            ProtocolSampleEntry(product_name="FX01原液", batch="2025060303", packaging_spec="100mL PETG瓶，50mL/瓶", purpose="PPQ批3"),
        ],
        studies=studies,
    )
    doc_m = Document(BytesIO(render_protocol_docx("FX01", req_multi)))
    full_m = "\n".join(p.text for p in doc_m.paragraphs) + "\n" + "\n".join(c.text for t in doc_m.tables for r in t.rows for c in r.cells)
    assert "2025060101" in full_m and "2025060202" in full_m and "2025060303" in full_m
    assert "FX01原液质量标准" in full_m and "-80℃±10℃" in full_m
    assert full_m.index("4 参考品") < full_m.index("5 研究内容") < full_m.index("6 职责")

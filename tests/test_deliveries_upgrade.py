"""Tests for Phase-2 Deliveries upgrade: delivery-catalog, dual-mode CoA, readable filenames, and structured history."""
from __future__ import annotations

import io
import json
from urllib.parse import unquote

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from stability_hub.api import create_app
from stability_hub.delivery_center import build_download_filename
from stability_hub.models import ProjectConfig
from stability_hub.permissions import Role, actor_for_role
from stability_hub.storage import Store


def _seed_project_with_0m(tmp_path):
    store = Store(tmp_path)
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="IP180", name="IP180B", items=())], actor)
    client = TestClient(app)

    # Seed sample with process_scale & batch_phase, plus 2 adopted 0M stability results
    with store.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute(
            """INSERT INTO sample_entities(id,project,batch,material_stage,sample_type,presentation,packaging,purpose,process_scale,batch_phase,source)
               VALUES ('sample_1','IP180','IP180BDPC20231001','制剂','DP','原文未注明@upload_x:123','','unknown','200L','毒理批','manual')"""
        )
        for idx, (item, method, raw_val, unit, crit) in enumerate([
            ("体积排阻色谱 · Monomer", "SEC-HPLC", "99.4", "%", "单体%：≥95.0%"),
            ("蛋白浓度", "UV", "30.6", "mg/mL", "30.0±3.0mg/mL"),
            ("内毒素", "动态浊度法", "<0.01", "EU/mg", "≤0.10EU/mg"),
        ], 1):
            rec = {
                "key": {
                    "project": "IP180",
                    "sample_type": "DP",
                    "purpose": "unknown",
                    "reporting_basis": "",
                    "batch": "IP180BDPC20231001",
                    "presentation": "原文未注明@upload_x:123",
                    "study": "long_term",
                    "study_id": "原文未注明@upload_x:123",
                    "condition": "5℃±3℃",
                    "month": 0,
                    "day": None,
                    "item": item,
                    "method": method,
                    "method_version": "not_reported",
                },
                "result": {
                    "interpretation": {"version": "excel-number-2", "raw_value": raw_val, "number_format": "General", "rule": "literal"},
                    "status": "text",
                    "raw_text": raw_val,
                    "report_references": [],
                    "value": None,
                    "comparator": None,
                    "unit": unit,
                },
                "standards": [{"source": {"format": "xlsx", "section": "DP长期倒置", "row": idx + 5, "column": 3}, "criterion_text": crit}],
            }
            det_id = f"det_{idx}"
            ver_id = f"ver_{idx}"
            slot_id = f"slot_{idx}"
            conn.execute("INSERT INTO workflow_detections(id,project) VALUES (?,?)", (det_id, "IP180"))
            conn.execute(
                """INSERT INTO workflow_versions(id,project,slot_id,record_json,detection_id,source_json,upload_sequence,intent,reason,references_json,submitted_by)
                   VALUES (?,?,?,?,?,?,1,'initial','seed','[]','tester')""",
                (ver_id, "IP180", slot_id, json.dumps(rec, ensure_ascii=False), det_id, "[]"),
            )
            conn.execute("INSERT INTO workflow_version_states(version_id,state) VALUES (?, 'confirmed')", (ver_id,))
            conn.execute("INSERT INTO workflow_adoptions(project,slot_id,version_id) VALUES ('IP180', ?, ?)", (slot_id, ver_id))
    return client


def test_build_download_filename():
    assert build_download_filename("IP180", "coa", batches=["IP180BDPC20231001"], ext="xlsx", is_draft=True, date_str="20261124") == "COA_IP180BDPC20231001_草稿0M_20261124.xlsx"
    assert build_download_filename("IP180", "controlled", batches=["B1", "B2", "B3"], scope_tag="DP长期倒置", ext="xlsx", date_str="20261124") == "IP180_DP长期倒置_3批_受控汇总表_20261124.xlsx"


def test_delivery_catalog_and_0m_draft_coa_xlsx_and_docx(tmp_path):
    client = _seed_project_with_0m(tmp_path)

    # 1. Delivery catalog shows batch with scale/phase, no formal CoA, 3 0M items, no leaked placeholder
    cat_resp = client.get("/api/v1/projects/IP180/delivery-catalog")
    assert cat_resp.status_code == 200
    cat = cat_resp.json()
    assert len(cat["batches"]) == 1
    b = cat["batches"][0]
    assert b["batch"] == "IP180BDPC20231001"
    assert b["process_scale"] == "200L"
    assert b["batch_phase"] == "毒理批"
    assert b["presentation"] == ""
    assert b["has_formal_coa"] is False
    assert b["can_0m_draft"] is True
    assert b["zero_m_result_count"] == 3

    # 2. Formal CoA is blocked cleanly when no formal release CoA exists
    r_formal = client.post(
        "/api/v1/projects/IP180/deliveries/coa",
        json={"batch": "IP180BDPC20231001", "source_mode": "formal_coa", "format": "xlsx"},
    )
    assert r_formal.status_code == 409

    # 3. 0M draft CoA requires explicit disclaimer confirmation
    r_no_ack = client.post(
        "/api/v1/projects/IP180/deliveries/coa",
        json={"batch": "IP180BDPC20231001", "source_mode": "stability_0m_draft", "format": "xlsx", "confirm_draft_disclaimer": False},
    )
    assert r_no_ack.status_code == 400

    # 4. Confirmed 0M draft CoA Excel succeeds, has 6-category layout, draft disclaimer, no placeholder, and readable filename
    r_xlsx = client.post(
        "/api/v1/projects/IP180/deliveries/coa",
        json={"batch": "IP180BDPC20231001", "source_mode": "stability_0m_draft", "format": "xlsx", "confirm_draft_disclaimer": True},
    )
    assert r_xlsx.status_code == 200
    payload = r_xlsx.json()
    assert payload["is_draft"] is True
    assert payload["item_count"] == 3
    assert "COA_IP180BDPC20231001_草稿0M_" in payload["download_filename"]

    dl_xlsx = client.get(payload["download_url"])
    assert dl_xlsx.status_code == 200
    assert "spreadsheetml" in dl_xlsx.headers["content-type"]
    assert "草稿0M" in unquote(dl_xlsx.headers["content-disposition"])
    wb = load_workbook(io.BytesIO(dl_xlsx.content))
    ws = wb.active
    sheet_text = "\n".join(str(c.value) for row in ws.iter_rows() for c in row if c.value is not None)
    assert "非正式放行" in sheet_text
    assert "200L" in sheet_text
    assert "毒理批" in sheet_text
    assert "原文未注明@" not in sheet_text

    # 5. Confirmed 0M draft CoA Word succeeds with proper docx media type and draft disclaimer
    r_docx = client.post(
        "/api/v1/projects/IP180/deliveries/coa",
        json={"batch": "IP180BDPC20231001", "source_mode": "stability_0m_draft", "format": "docx", "confirm_draft_disclaimer": True},
    )
    assert r_docx.status_code == 200
    dl_docx = client.get(r_docx.json()["download_url"])
    assert dl_docx.status_code == 200
    assert "wordprocessingml" in dl_docx.headers["content-type"]
    doc = Document(io.BytesIO(dl_docx.content))
    doc_text = "\n".join(p.text for p in doc.paragraphs)
    assert "非正式放行" in doc_text
    assert "原文未注明@" not in doc_text

    # 6. Structured /deliveries history includes both CoA exports with kind/batches/reuse_params and supports filters
    hist = client.get("/api/v1/deliveries?project=IP180&kind=coa").json()
    assert len(hist) == 2
    assert hist[0]["delivery_kind"] == "coa"
    assert hist[0]["is_draft"] is True
    assert hist[0]["batches"] == ["IP180BDPC20231001"]
    assert hist[0]["reuse_params"]["kind"] == "coa"

"""Tests for Phase 3 review guardrails & UX upgrades:
- operation='exclude' works on source_comment cards (no empty changes bug)
- graded comment risk tiering (routine consistent vs OOS/change/multi-step/mismatch)
- auto-extracted clickable pills for bilingual header identity_ambiguity + sheet-header exclude guard
- readable region titles separating embedded charts from OOS footer notes
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
from openpyxl import Workbook
from openpyxl.comments import Comment

from stability_hub.api import create_app
from stability_hub.models import ProjectConfig
from stability_hub.permissions import Role, actor_for_role
from stability_hub.review_tasks import (
    _classify_comment_risk,
    _describe_region_task,
    _extract_ambiguity_options,
)
from stability_hub.storage import Store


def test_comment_risk_classifier_separates_routine_consistent_from_high_risk():
    # Routine consistent revisions -> low risk batchable
    assert _classify_comment_risk("C11: 批注:\n作者:\n由98.8改为99.6", "99.6") == (True, "")
    assert _classify_comment_risk("E11: 98.8改为98.2", "98.2") == (True, "")
    assert _classify_comment_risk("C16: 由1.0改完1.5", "1.5") == (True, "")
    assert _classify_comment_risk("C44: 2026.09.10根据06版COA将数据由＜0.1修改为＜0.03", "＜0.03") == (True, "")
    assert _classify_comment_risk("D14: 根据记录修改，将98.2修改为98.1", "98.1") == (True, "")

    # High risk: OOS, change control, back-and-forth edits, N/A switch, target mismatch
    ok, tag = _classify_comment_risk("G17: OOS-C-166E-2025003", "27.2")
    assert not ok and "OOS" in tag

    ok, tag = _classify_comment_risk("D20: 依据检验记录。0.2修改为0.1 郑宏格: 0.1修改为0.2", "0.2")
    assert not ok and "多次" in tag

    ok, tag = _classify_comment_risk("B15: 2026.11.25根据变更“CC(C)2026442”，新增O糖修饰", "13.4")
    assert not ok and "变更" in tag

    ok, tag = _classify_comment_risk("G36: 0.019修改完N/A", "N/A")
    assert not ok and "N/A" in tag

    ok, tag = _classify_comment_risk("C11: 由98.8改为99.6", "98.8")
    assert not ok and "不一致" in tag


def test_extract_ambiguity_options_from_bilingual_presentation():
    opts = _extract_ambiguity_options("0.5 ml/支\n0.5ml/vial")
    assert opts == ["0.5 ml/支", "0.5ml/vial"]
    assert _extract_ambiguity_options("单一规格") == []


def test_describe_region_task_separates_charts_and_oos_footer_notes():
    counter = [0]
    chart_task = SimpleNamespace(
        members=({"region_id": "r1", "coordinates": ["chart:0@row93,col1"]},),
        detail="raw",
    )
    title, _, high, tag = _describe_region_task(chart_task, {}, counter)
    assert "内嵌图表对象 #1" in title and "第 93 行" in title
    assert high is False and tag == ""

    oos_task = SimpleNamespace(
        members=({"region_id": "r2", "coordinates": ["G57", "G58"]},),
        detail="raw",
    )
    snapshot = {
        "G57": ("C25080776 此本N端缺失 无效 系统适用性未通过", ""),
        "G58": ("电荷变异体：OOS-C-IP166E-2025003", ""),
    }
    title2, _, high2, tag2 = _describe_region_task(oos_task, snapshot, counter)
    assert "G57–G58" in title2
    assert high2 is True and "OOS" in tag2


def _build_comment_and_header_xlsx(path):
    wb = Workbook()
    ws = wb.active
    ws.title = "加速试验"
    ws["A1"], ws["B1"] = "项目编号", "IP166E"
    ws["C1"], ws["D1"] = "产品名称", "依苏帕格鲁肽α注射液"
    ws["E1"], ws["F1"] = "产品批号", "E202501001A1"
    ws["G1"], ws["H1"] = "规格", "0.5 ml/支\n1.0ml/vial"
    ws["A2"], ws["B2"] = "开始日期", "2025.04.16"
    ws["C2"], ws["D2"] = "稳定性试验方案编号", "STB(C)-QC-IP166E-P-2-003"
    ws["E2"], ws["F2"] = "稳定性类型", "√加速试验"
    ws["A3"], ws["B3"] = "考察条件", "温度：√25℃±2℃ 相对湿度：√60%RH±5%RH"
    ws["A4"], ws["B4"], ws["C4"] = "检验项目", "可接受标准", "考察时间（月）"
    ws["C5"], ws["D5"], ws["E5"] = "0", "1", "3"

    # 4 items x 3 timepoints = 12 candidates (>=10 to exercise sheet-wide header exclude guard)
    rows = [
        ("纯度（SEC-HPLC法）", "单体：≥95.0%", "99.5", "99.0", "98.5"),
        ("纯度（NR CE-SDS法）", "主峰：≥94.0%", "99.6", "99.0", "98.2"),
        ("电荷变异体（icIEF法）", "主峰：≥40.0%", "59.6", "53.5", "27.2"),
        ("蛋白质含量（UV法）", "1.8~2.2mg/ml", "2.1", "2.1", "2.1"),
    ]
    for idx, (item, crit, v0, v1, v3) in enumerate(rows, start=6):
        ws[f"A{idx}"] = item
        ws[f"B{idx}"] = crit
        ws[f"C{idx}"] = v0
        ws[f"D{idx}"] = v1
        ws[f"E{idx}"] = v3

    # Add one routine consistent comment (C6: 99.6 -> 99.5) and one OOS comment (E8)
    ws["C6"].comment = Comment("由99.6改为99.5", "QC")
    ws["E8"].comment = Comment("OOS-C-166E-2025003", "QC")
    wb.save(path)
    return path


def test_end_to_end_exclude_comment_and_header_pills(tmp_path):
    xlsx_path = _build_comment_and_header_xlsx(tmp_path / "ip166e_case.xlsx")
    store = Store(tmp_path / "hub")
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    app = create_app(store, [ProjectConfig(project="IP166E", name="IP166E", items=())], actor)
    client = TestClient(app)

    r_up = client.post(
        "/api/v1/projects/IP166E/previews?compact=true",
        headers={"Idempotency-Key": "up-1"},
        files={"file": (xlsx_path.name, xlsx_path.read_bytes(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"context": json.dumps({"role": "stability_source"})},
    )
    assert r_up.status_code == 200, r_up.text
    pid = r_up.json()["preview_id"]

    # Receive candidates
    ws0 = client.get(f"/api/v1/previews/{pid}/workspace?section=加速试验").json()
    r_rec = client.post(
        f"/api/v1/previews/{pid}/receive",
        json={
            "base_revision": ws0["preflight"]["base_revision"],
            "defer_confirmation": True,
            "candidate_ids": [c["id"] for c in ws0["preview"]["candidates"]],
            "idempotency_key": "rec-1",
        },
    )
    assert r_rec.status_code == 200, r_rec.text

    ra = client.get(f"/api/v1/previews/{pid}/v5/review-actions?section=加速试验").json()
    cards = ra["task_cards"]

    # 1. H1 identity_ambiguity has clickable pills AND hides dangerous 'exclude' button
    h1_card = next(c for c in cards if c["code"] == "identity_ambiguity")
    choice_labels = [q["label"] for q in h1_card["quick_choices"]]
    assert "采用：0.5 ml/支" in choice_labels
    assert "采用：1.0ml/vial" in choice_labels
    assert all(q.get("operation") != "exclude" for q in h1_card["quick_choices"])

    # 2. Routine consistent comment (C6) is low risk & in batch group; OOS comment (E8) is high risk & NOT in batch group
    c6_card = next(c for c in cards if c["code"] == "source_comment" and c["source_cells"][0]["coordinate"] == "C6")
    e8_card = next(c for c in cards if c["code"] == "source_comment" and c["source_cells"][0]["coordinate"] == "E8")
    assert c6_card["risk_level"] == "low" and c6_card["allow_batch"] is True
    assert e8_card["risk_level"] == "high" and e8_card["allow_batch"] is False
    assert "OOS" in e8_card["risk_tag"]

    cmt_group = next(g for g in ra["groups"] if g["group_id"].startswith("ag_cmt_"))
    assert c6_card["task_id"] in cmt_group["scope"]["task_ids"]
    assert e8_card["task_id"] not in cmt_group["scope"]["task_ids"]

    # 3. Clicking '不采用此记录' (operation='exclude') on OOS comment card E8 previews & applies cleanly!
    excl_scope = {
        "section": "加速试验",
        "task_ids": [e8_card["task_id"]],
        "operation": "exclude",
        "fields": {},
        "exclude_candidate_ids": [],
    }
    prev_excl = client.post(f"/api/v1/previews/{pid}/v5/tasks/preview", json=excl_scope)
    assert prev_excl.status_code == 200, prev_excl.text
    prev_data = prev_excl.json()
    assert len(prev_data["changes"]) == 1, prev_data
    assert prev_data["exceptions"] == []

    apply_excl = client.post(
        f"/api/v1/previews/{pid}/v5/tasks/apply",
        json={
            "base_revision": prev_data["base_revision"],
            "fingerprint": prev_data["fingerprint"],
            "reason": "OOS 无效数据不予采用",
            "idempotency_key": "apply-excl-e8",
            "scope": excl_scope,
        },
    )
    assert apply_excl.status_code == 200, apply_excl.text

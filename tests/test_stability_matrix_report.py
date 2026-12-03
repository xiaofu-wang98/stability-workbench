from io import BytesIO
from zipfile import ZipFile

from docx import Document
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from stability_hub.api import create_app
from stability_hub.permissions import Role, actor_for_role
from stability_hub.storage import Store
from test_workflow import LEAD, confirm, upload


def test_stability_document_separates_conditions_and_keeps_manual_evaluation(tmp_path, config, context, xlsx):
    app = create_app(Store(tmp_path / "report"), [config], LEAD)
    flow = app.state.workflow
    for study, condition, value in (("long_term", "5C", "98.1"), ("accelerated", "25C", "97.2")):
        scoped = context.model_copy(update={"defaults": {**context.defaults, "study": study, "condition": condition}})
        rows = [["Purity", "0M", value, "%"]]
        if study == "long_term":
            rows.append(["Purity", "3M", "本次结果不汇报，详见 AR-C-123", "%"])
            rows.append(["Purity", "6M", "≤0.10", "%"])
        path = xlsx(rows, name=f"{study}.xlsx")
        if study == "long_term":
            book = load_workbook(path)
            book.active["C2"] = 0.981
            book.active["C2"].number_format = "0.0%"
            book.save(path)
            book.close()
        confirm(flow, upload(flow, path, scoped))
    with TestClient(app) as client:
        revision = client.get("/api/v1/projects/PROJECT-P/result-cells").json()["base_revision"]
        response = client.post("/api/v1/reports", json={
            "project": "PROJECT-P", "base_revision": revision,
            "stability_document": {"equipment": "设备记录 A01", "events": "变更记录 C01",
                                   "evaluation": "人工核对范围，结论待复核", "version": "0.1"},
        })
        assert response.status_code == 200, response.text
        data = response.json()
        document = Document(BytesIO(client.get(data["word_download_url"]).content))
        paragraphs = [paragraph.text for paragraph in document.paragraphs]
        assert "4.1 长期稳定性" in paragraphs
        assert "4.2 加速稳定性" in paragraphs
        assert "设备记录 A01" in paragraphs and "变更记录 C01" in paragraphs
        assert "人工核对范围，结论待复核" in paragraphs
        matrices = [table for table in document.tables if "样品放入时间" in table.cell(0, 0).text]
        assert len(matrices) == 2
        assert {table.cell(4, 4).text for table in matrices} == {"98.100", "97.2"}
        assert any("本次结果不汇报，详见 AR-C-123" in cell.text
                   for table in matrices for row in table.rows for cell in row.cells)
        assert any(text.endswith(" · AR-C-123") for text in paragraphs)
        assert len(document.inline_shapes) == data["chart_count"] == 2
        body = list(document.element.body)
        first_chart = next(i for i, block in enumerate(body) if block.xpath(".//w:drawing"))
        assert body.index(matrices[0]._tbl) < first_chart < body.index(matrices[1]._tbl)
        assert all(not row.cells[1].text for row in document.tables[0].rows[1:])
        general = client.post("/api/v1/reports", json={"project": "PROJECT-P", "base_revision": revision})
        assert general.is_success, general.text
        document = Document(BytesIO(client.get(general.json()["word_download_url"]).content))
        cells = {cell.text for table in document.tables for row in table.rows for cell in row.cells}
        assert {"98.100%", "≤0.10%", "本次结果不汇报，详见 AR-C-123", "AR-C-123"} <= cells


def test_stability_document_distinguishes_missing_plan_dates_from_na(tmp_path, config, context):
    actor = actor_for_role("local", "Local", Role.ADMIN)
    app = create_app(Store(tmp_path / "report"), [config], actor)
    with TestClient(app) as client:
        base = "/api/v1/projects/PROJECT-P"
        created = client.post(base + "/worksheets", json={
            "idempotency_key": "dated-plan", "name": "Dated plan", "identity": context.defaults,
            "start_date": "2024-01-01", "items": ["purity"],
            "points": [
                {"unit": "M", "amount": amount, "planned_date": date, "required_items": ["purity"]}
                for amount, date in ((0, "2024-01-01"), (3, "2024-04-01"), (6, "2099-01-01"))
            ],
        })
        assert created.status_code == 201, created.text
        path = "/api/v1/worksheets/" + created.json()["id"]
        view = client.get(path).json()
        token = client.post(path + "/lease").json()["token"]
        saved = client.post(path + "/save", json={
            "idempotency_key": "initial-na", "token": token, "revision": view["revision"],
            "changes": [{"row_id": view["rows"][0]["id"], "point_id": view["points"][0]["id"],
                         "intent": "initial", "value": "N/A"}],
        })
        assert saved.is_success, saved.text
        result = client.get(base + "/result-cells").json()
        command = {"project": "PROJECT-P", "base_revision": result["base_revision"],
                   "stability_document": {}, "include_charts": False}
        from openpyxl import load_workbook

        summary = client.post("/api/v1/exports", json={
            "project": "PROJECT-P", "base_revision": result["base_revision"],
            "format": "stability_summary",
        })
        assert summary.is_success, summary.text
        workbook = load_workbook(BytesIO(client.get(summary.json()["download_url"]).content))
        sheet = workbook.active
        assert sheet.title == "稳定性汇总表"
        assert [sheet.cell(6, c).value for c in (5, 6, 7)] == ["N/A", "已到期未录入", "未到期"]
        assert sheet.freeze_panes == "E6"
        assert sheet["A4"].fill.fgColor.rgb == "001E3A5F"
        assert sheet["E6"].fill.patternType is None
        workbook.close()
        for scope, expected in (({}, ("N/A", "已到期未录入", "未到期")),
                                ({"filters": {"month": 0}}, ("N/A",)),
                                ({"slot_ids": [result["cells"][0]["slot_id"]]}, ("N/A",))):
            report = client.post("/api/v1/reports", json={**command, **scope})
            assert report.is_success, report.text
            data = report.json()
            assert data["result_count"] == 1
            doc = Document(BytesIO(client.get(data["word_download_url"]).content))
            matrix = next(table for table in doc.tables if "样品放入时间" in table.cell(0, 0).text)
            assert tuple(cell.text for cell in matrix.rows[4].cells[4:]) == expected



def test_ip128_multi_batch_report_links_plan_and_writes_native_trends(tmp_path, config, context):
    actor = actor_for_role("local", "Local", Role.ADMIN)
    app = create_app(Store(tmp_path / "report"), [config], actor)
    doc = Document()
    doc.add_paragraph("考察示例成品的稳定性，包括长期试验及加速试验。")
    book = doc.add_table(rows=3, cols=3)
    for row, values in zip(book.rows, [
        ("批号", "包装及规格", "用途"),
        ("B-01", "5mL PC瓶，3mL/瓶", "临床批次"),
        ("B-02", "6R西林瓶，2mL/瓶", "临床批次"),
    ], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    doc.add_paragraph("参考品Reference Standard")
    book = doc.add_table(rows=2, cols=5)
    for row, values in zip(book.rows, [
        ("品名", "批号", "规格", "包装", "储存条件"),
        ("对照品", "R-123", "0.2mL/支", "螺帽管", "-80℃±10℃"),
    ], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    doc.add_paragraph("长期稳定性试验Long-term Stability Test")
    doc.add_paragraph("考察条件：5℃±3℃")
    doc.add_paragraph("长期稳定性考察项目统计表")
    book = doc.add_table(rows=2, cols=4)
    for row, values in zip(book.rows, [("考察项目", "0月", "3月", "6月"), ("Purity", "√", "√", "√")], strict=True):
        for cell, value in zip(row.cells, values, strict=True):
            cell.text = value
    source = BytesIO()
    doc.save(source)
    base = "/api/v1/projects/PROJECT-P"
    with TestClient(app) as client:
        uploaded = client.post("/api/v1/intake/protocol", files={
            "file": ("STB(C)-QC-PROJECT-P-P-2-001-1.0 示例成品稳定性考察方案.docx", source.getvalue()),
        })
        assert uploaded.is_success, uploaded.text
        plan = uploaded.json()
        assert plan["report"]["samples"][0]["packaging_spec"] == "5mL PC瓶，3mL/瓶"
        assert plan["report"]["reference_standards"][0]["batch"] == "R-123"

        for index, batch in enumerate(("B-01", "B-02"), 1):
            sample = client.post(base + "/samples", json={
                "batch": batch, "material_stage": "制剂", "sample_type": "DP", "presentation": "pen-1mg",
                "purpose": "routine", "manufacture_date": f"2025-01-0{index}",
            })
            assert sample.status_code == 201, sample.text
            create = client.post(base + "/worksheets", json={
                "idempotency_key": f"new-{batch}", "name": f"{batch} 长期", "sample_id": sample.json()["id"],
                "identity": {**context.defaults, "batch": batch, "condition": "5℃±3℃",
                             "orientation": "正置", "study_id": "STB(C)-QC-PROJECT-P-P-2-001", "purpose": "routine"},
                "start_date": f"2025-02-0{index}", "items": ["purity"],
                "equipment": f"试验箱 {index}", "location": "常熟工厂",
                "points": [{"unit": "M", "amount": n, "required_items": ["purity"]} for n in (0, 3, 6)],
                "protocol_draft_id": plan["draft_id"], "protocol_table": plan["matrices"][0]["table"],
            })
            assert create.status_code == 201, create.text
            path = "/api/v1/worksheets/" + create.json()["id"]
            sheet = client.get(path).json()
            token = client.post(path + "/lease").json()["token"]
            saved = client.post(path + "/save", json={
                "idempotency_key": f"save-{batch}", "token": token, "revision": sheet["revision"],
                "changes": [
                    {"row_id": sheet["rows"][0]["id"], "point_id": point["id"],
                     "intent": "initial", "value": value}
                    for point, value in zip(sheet["points"][:2], (str(98 + index), "<97" if index == 1 else "98.2"), strict=True)
                ],
            })
            assert saved.is_success, saved.text

        revision = client.get(base + "/configuration").json()["base_revision"]
        request = {
            "project": "PROJECT-P", "base_revision": revision,
            "stability_document": {
                "batch_numbers": ["B-01", "B-02"],
                "abnormal_events": [{"number": "EV-1", "name": "复测", "root_cause": "样品记录待核对", "closed": "否"}],
            },
        }
        preview = client.post("/api/v1/reports/stability-preview", json=request)
        assert preview.is_success, preview.text
        assert preview.json()["samples"]["B-01"]["product_name"] == "示例成品"
        assert preview.json()["samples"]["B-01"]["packaging"] == "5mL PC瓶"
        assert preview.json()["result_count"] == 4
        report = client.post("/api/v1/reports", json=request)
        assert report.is_success, report.text
        payload = report.json()
        assert payload["chart_count"] == 1
        output = client.get(payload["word_download_url"]).content
        (tmp_path / "ip128.docx").write_bytes(output)
        report_doc = Document(BytesIO(output))
        assert [p.text for p in report_doc.paragraphs if p.style.name == "Heading 1"] == [
            "1 目的Purpose", "2 缩略词Abbreviation", "3 内容Content",
            "4 稳定性考察结果汇总及分析Summary and Analysis of Stability Inspection Results",
            "5 结论Conclusion", "6 异常事件Abnormal Event", "7 变更历史Change History",
        ]
        assert "临时批次对比" not in [p.text for p in report_doc.paragraphs]
        tables = report_doc.tables
        samples = next(t for t in tables if t.cell(0, 1).text == "样品信息")
        assert [c.text for c in samples.rows[2].cells] == ["B-01", "2025.01.01", "临床批次", "5mL PC瓶", "3mL/瓶"]
        equipment = next(t for t in tables if t.cell(0, 4).text == "设备编号")
        assert {equipment.cell(i, 2).text for i in (1, 2)} == {"试验箱 1", "试验箱 2"}
        references = next(t for t in tables if t.cell(0, 4).text == "储存条件")
        assert references.cell(1, 1).text == "R-123"
        summary = next(t for t in tables if t.cell(0, 0).text == "稳定性考察类别")
        assert summary.cell(4, 1).text == "0、3、6月"
        matrices = [t for t in tables if "实验结果（样品放入时间" in t.cell(0, 0).text]
        assert [t.cell(0, 0).text for t in matrices] == [
            f"示例成品长期稳定性研究（5℃±3℃，正置）实验结果（样品放入时间2025年02月0{i}日）" for i in (1, 2)
        ]
        events = next(t for t in tables if t.cell(0, 0).text == "异常事件编号")
        assert events.cell(1, 0).text == "EV-1" and events.cell(1, 4).text == "否"
        with ZipFile(BytesIO(output)) as archive:
            embeddings = [name for name in archive.namelist() if name.startswith("word/embeddings/")]
            assert len(embeddings) == 1
            workbook = load_workbook(BytesIO(archive.read(embeddings[0])), data_only=True)
            assert list(workbook["Trend"].values) == [
                ("考察节点（月）", "B-01", "B-02"), (0, 99, 100), (3, None, 98.2),
            ]
            workbook.close()
        wrong_scope = client.post("/api/v1/reports/stability-preview", json={
            **request, "stability_document": {"batch_numbers": ["B-01", "B-MISSING"]},
        })
        assert wrong_scope.status_code == 422 and "B-MISSING" in wrong_scope.text

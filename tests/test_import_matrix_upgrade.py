"""Tests for Phase-1 Import Page upgrades (denoised cleaning, matrix view, batch tags, clean display names)."""
from __future__ import annotations

from stability_hub.business_worksheets import format_worksheet_display_name, infer_orientation_from_text
from stability_hub.cleaning import clean_observation_events, summarize_cleaning_audit
from stability_hub.coa import SampleInput, batch_profile_memory, ensure_sample, update_sample_metadata
from stability_hub.import_matrix_view import split_condition_parts
from stability_hub.models import Location, RawObservation
from stability_hub.permissions import Role, actor_for_role
from stability_hub.storage import Store


def _obs(fields: dict[str, str], section: str = "DP长期倒置", row: int = 10, col: int = 5) -> RawObservation:
    return RawObservation(
        adapter="stability_matrix",
        location=Location(format="xlsx", section=section, row=row, column=col),
        fields=fields,
    )


def test_cleaning_denoises_unchanged_comparators():
    unchanged = _obs({"result": "< 0.01EU/mg"})
    assert clean_observation_events(unchanged) == []

    fullwidth = _obs({"result": "＜0.45"})
    events = clean_observation_events(fullwidth)
    assert len(events) == 1
    assert events[0]["rule_code"] == "comparator_numeric_fix"
    assert events[0]["raw_value"] == "＜0.45"
    assert events[0]["cleaned_value"] == "<0.45"

    summary = summarize_cleaning_audit([unchanged, fullwidth])
    assert summary["total"] == 1
    assert len(summary["samples"]) == 1


def test_friendly_worksheet_display_name_hides_internal_placeholders():
    name = format_worksheet_display_name(
        batch="IP180BDPC20231001",
        sample_type="DP",
        study="long_term",
        condition="5℃±3℃",
        orientation=infer_orientation_from_text("5℃±3℃", "DP长期倒置"),
        study_id="原文未注明@upload_91987e42130d4d6fb821c72e8735d902:5089788b5746",
        presentation="原文未注明@upload_91987e42130d4d6fb821c72e8735d902:5089788b5746",
    )
    assert "原文未注明" not in name
    assert "upload_" not in name
    assert name == "IP180BDPC20231001 · DP长期倒置 · 5℃±3℃"


def test_split_condition_parts_infers_orientation_from_section():
    parts = split_condition_parts("40℃±2℃ · 75%RH±5%RH", "DP强力破坏倒置√")
    assert parts["temperature"] == "40℃±2℃"
    assert parts["humidity"] == "75%RH±5%RH"
    assert parts["orientation"] == "倒置"


def test_sample_scale_and_batch_phase_memory(tmp_path):
    store = Store(tmp_path)
    actor = actor_for_role("tester", "测试员", Role.ADMIN)
    with store.connect() as conn:
        conn.execute(
            "INSERT INTO workflow_projects(project, config_json, startup_config_json) VALUES (?, ?, ?)",
            ("IP180", '{"project":"IP180","name":"IP180B","items":[]}', '{"project":"IP180","name":"IP180B","items":[]}'),
        )
        sample = ensure_sample(
            conn,
            "IP180",
            SampleInput(
                batch="IP180BDPC20231001",
                material_stage="制剂",
                sample_type="DP",
                presentation="",
                packaging="",
                purpose="unknown",
                process_scale="200L",
                batch_phase="毒理批",
            ),
            actor,
        )
        assert sample["process_scale"] == "200L"
        assert sample["batch_phase"] == "毒理批"

        mem = batch_profile_memory(conn, "IP180")
        assert mem["IP180BDPC20231001"] == {
            "material_stage": "制剂",
            "process_scale": "200L",
            "batch_phase": "毒理批",
        }

        updated = update_sample_metadata(
            conn,
            "IP180",
            sample["id"],
            actor,
            process_scale="2000L",
            batch_phase="临床批(GMP)",
        )
        assert updated["process_scale"] == "2000L"
        assert updated["batch_phase"] == "临床批(GMP)"


def test_item_text_distinguishes_o_glyco_main_peak_related_from_main_peak():
    from stability_hub.matrix_fields import item_text

    parent = "纯度\n（还原型\nCE-SDS法）\nPurity\n（R CE-SDS Method）"
    main_item = item_text(parent, "主峰：≥94.0%\nMain Peak: ≥94.0%", "R CE-SDS")
    oglyco_item = item_text(
        parent,
        "O 糖修饰和主峰相关物\n质：≤20.0%\nO-glycosylation and main\npeak-related    species: ≤20.0%",
        "R CE-SDS",
    )
    assert main_item == "纯度 · R CE-SDS · 主峰"
    assert oglyco_item == "纯度 · R CE-SDS · O糖修饰和主峰相关物质"
    assert main_item != oglyco_item

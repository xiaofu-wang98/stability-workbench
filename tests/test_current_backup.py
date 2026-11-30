from pathlib import Path
from runpy import run_path

from stability_hub.permissions import Role, actor_for_role
from stability_hub.storage import Store
from stability_hub.workflow import Workflow
from stability_hub.workflow_contracts import ExportRequest
from stability_hub.workflow_excel import ExcelExports
from test_v5_regressions import TECH, confirm_initial, preview


def test_current_backup_reopens_with_verified_results(tmp_path, xlsx, context):
    flow, imported = preview(tmp_path, xlsx([['Purity', '0M', 99, '%']]), context)
    confirm_initial(flow, imported)
    lead = actor_for_role('lead', 'Lead', Role.PROJECT_LEAD)
    cells = flow.results('PROJECT-P', actor=TECH)
    original = ExcelExports(flow).create(
        ExportRequest(project='PROJECT-P', base_revision=cells.base_revision), actor=lead)
    assert original.state == 'verified'
    backup = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/backup.py'))['backup']

    copied_home = tmp_path / 'delivery-backup'
    assert backup(flow.store.home, copied_home)['business_rows_equal']
    restored = Workflow(Store(copied_home))
    restored_cells = restored.results('PROJECT-P', actor=TECH)
    assert restored_cells == cells
    assert restored_cells.cells[0].display.text == '99%'
    assert ExcelExports(restored).download(original.export_id, actor=lead).is_file()

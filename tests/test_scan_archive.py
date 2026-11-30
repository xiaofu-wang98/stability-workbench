import hashlib
import json

from fastapi.testclient import TestClient

from stability_hub.api import create_app
from stability_hub.permissions import Role, actor_for_role
from stability_hub.storage import Store

SCANS = "/api/v1/pdf-ocr"
PDF = b"%PDF-1.4\n"
OPERATOR = actor_for_role("scan-test", "Synthetic scan operator", Role.TECHNICIAN)


def archive(client):
    response = client.post(SCANS, files={"file": ("synthetic.pdf", PDF, "application/pdf")})
    assert response.status_code == 201
    identifier = response.json()["id"]
    assert identifier == hashlib.sha256(PDF).hexdigest()
    return identifier


def test_archive_and_manual_registration_without_recognition_provider(tmp_path):
    with TestClient(create_app(Store(tmp_path), [], OPERATOR)) as client:
        assert client.get(SCANS + "/capabilities").json() == {"recognition_available": False}
        assert client.get(SCANS).json() == []
        identifier = archive(client)
        assert archive(client) == identifier
        path = f"{SCANS}/{identifier}"
        folder = tmp_path / "pdf-ocr" / identifier
        assert set(p.name for p in folder.iterdir()) == {"source.pdf", "name.json"}
        assert client.get(path + "/file").content == PDF
        assert client.get(path).json()["status"] == "archived"
        for action in ("start", "cancel"):
            response = client.post(f"{path}/{action}")
            assert (response.status_code, response.json()["code"]) == (503, "ocr_provider_unconfigured")
        assert set(p.name for p in folder.iterdir()) == {"source.pdf", "name.json"}

        criteria = {"page": 1, "manual_page": True, "material_scope": "DS", "scope": "Synthetic specification",
                    "rows": [{"table": 0, "row": 1, "column": 0, "item": "Purity",
                              "method": "SEC", "criterion": "≥ 95%"}]}
        registered = client.post(path + "/specification", json=criteria)
        assert registered.status_code == 201, registered.text
        assert registered.json()["scan_id"] == identifier
        assert client.get(path + "/file").content == PDF


def test_archived_pages_can_be_reviewed_without_provider(tmp_path):
    with TestClient(create_app(Store(tmp_path), [], OPERATOR)) as client:
        identifier = archive(client)
        path = f"{SCANS}/{identifier}"
        folder = tmp_path / "pdf-ocr" / identifier
        state = folder / "state"
        state.write_text("running", encoding="ascii")
        assert client.get(path).json()["status"] == "interrupted"
        assert state.read_text(encoding="ascii") == "running"

        page = {"page": 1, "tables": [], "lines": [{"text": "Original", "score": 1, "polygon": []}]}
        archived_pages = json.dumps(page) + "\n"
        (folder / "pages.jsonl").write_text(archived_pages, encoding="utf-8")
        state.write_text("completed", encoding="ascii")
        review = path + "/pages/1/review"
        decision = {"revision": 0, "lines": {"0": "Checked"}}
        assert client.put(review, json=decision).json() == {"revision": 1, "lines": {"0": "Checked"}}
        assert client.put(review, json=decision).status_code == 409
        checked = client.get(path).json()["pages"][0]
        assert checked["review"]["lines"] == {"0": "Checked"}
        assert checked["lines"][0]["text"] == "Original"
        assert (folder / "pages.jsonl").read_text(encoding="utf-8") == archived_pages


def test_provider_uses_verified_original_and_is_closed(tmp_path):
    class Provider:
        status = "archived"
        closed = False

        def state(self, _identifier, _archived_state):
            return self.status

        def start(self, scan):
            assert scan.identifier == hashlib.sha256(PDF).hexdigest()
            assert scan.filename == "synthetic.pdf"
            assert scan.source.read_bytes() == PDF
            self.status = "running"
            return self.status

        def cancel(self, _scan):
            self.status = "cancelled"
            return self.status

        def close(self):
            self.closed = True

    provider = Provider()
    with TestClient(create_app(Store(tmp_path), [], OPERATOR, ocr_provider=provider)) as client:
        assert client.get(SCANS + "/capabilities").json() == {"recognition_available": True}
        path = f"{SCANS}/{archive(client)}"
        assert client.post(path + "/start").json()["status"] == "running"
        assert client.get(path).json()["status"] == "running"
        assert client.post(path + "/cancel").json()["status"] == "cancelled"
    assert provider.closed

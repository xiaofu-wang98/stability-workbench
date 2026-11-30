"""Frozen PDF originals and reviewed scan pages, independent of the recognition provider."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import Protocol

from .workflow_common import WorkflowError


@dataclass(frozen=True)
class ArchivedScan:
    identifier: str
    filename: str
    source: Path


class OcrProvider(Protocol):
    """Normalize company OCR results to the scan page contract."""

    def state(self, identifier: str, archived_state: str) -> str: ...
    def start(self, scan: ArchivedScan) -> str: ...
    def cancel(self, scan: ArchivedScan) -> str: ...
    def close(self) -> None: ...


class ScanArchive:
    def __init__(self, home: Path, provider: OcrProvider | None = None):
        self.directory = home / "pdf-ocr"
        self.provider = provider
        self.lock = Lock()

    def capabilities(self):
        return {"recognition_available": self.provider is not None}

    def close(self):
        if self.provider is not None:
            self.provider.close()

    def _folder(self, identifier):
        if not re.fullmatch(r"[a-f0-9]{64}", identifier):
            raise WorkflowError("ocr_not_found", "找不到该扫描件。", 404)
        folder = self.directory / identifier
        if not (folder / "source.pdf").is_file():
            raise WorkflowError("ocr_not_found", "找不到该扫描件。", 404)
        return folder

    def _status(self, identifier, folder):
        state_file = folder / "state"
        state = state_file.read_text(encoding="ascii") if state_file.exists() else "archived"
        if self.provider is not None:
            return self.provider.state(identifier, state)
        return "interrupted" if state == "running" else state

    def archive(self, data, filename):
        if not data.startswith(b"%PDF-") or len(data) > 20 * 1024 * 1024:
            raise WorkflowError("invalid_pdf", "请选择不超过 20MB 的 PDF 文件。")
        identifier = hashlib.sha256(data).hexdigest()
        with self.lock:
            folder = self.directory / identifier
            folder.mkdir(parents=True, exist_ok=True)
            if not (folder / "source.pdf").exists():
                (folder / "name.json").write_text(json.dumps(Path(filename).name, ensure_ascii=False), encoding="utf-8")
                temporary = folder / "source.tmp"
                temporary.write_bytes(data)
                temporary.replace(folder / "source.pdf")
        return identifier

    def list(self):
        if not self.directory.exists():
            return []
        with self.lock:
            return [{"id": folder.name, "filename": json.loads((folder / "name.json").read_text(encoding="utf-8")),
                     "status": self._status(folder.name, folder)}
                    for folder in sorted(self.directory.iterdir()) if (folder / "source.pdf").is_file()]

    def original(self, identifier):
        folder = self._folder(identifier)
        source = folder / "source.pdf"
        if hashlib.sha256(source.read_bytes()).hexdigest() != identifier:
            raise WorkflowError("source_integrity", "PDF 原件校验失败。", 409)
        return source

    def filename(self, identifier):
        return json.loads((self._folder(identifier) / "name.json").read_text(encoding="utf-8"))

    def _provider_scan(self, identifier: str) -> tuple[OcrProvider, ArchivedScan]:
        self._folder(identifier)
        provider = self.provider
        if provider is None:
            raise WorkflowError("ocr_provider_unconfigured", "公司 OCR 识别服务尚未接入。", 503)
        return provider, ArchivedScan(identifier, self.filename(identifier), self.original(identifier))

    def start(self, identifier):
        with self.lock:
            provider, scan = self._provider_scan(identifier)
            return {"id": identifier, "status": provider.start(scan)}

    def cancel(self, identifier):
        with self.lock:
            provider, scan = self._provider_scan(identifier)
            return {"id": identifier, "status": provider.cancel(scan)}

    def read(self, identifier):
        with self.lock:
            folder = self._folder(identifier)
            state = self._status(identifier, folder)
            pages = self._pages(folder)
            for page in pages:
                page["review"] = self._review(folder, page["page"])
            return {"id": identifier, "status": state, "pages": pages,
                    "filename": json.loads((folder / "name.json").read_text(encoding="utf-8"))}

    @staticmethod
    def _pages(folder):
        path = folder / "pages.jsonl"
        return [json.loads(line) for line in path.read_bytes().splitlines(keepends=True)
                if line.endswith(b"\n")] if path.is_file() else []

    @staticmethod
    def _review(folder, number):
        path = folder / f"review-{number}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"revision": 0, "lines": {}}

    def save_review(self, identifier, number, revision, lines):
        with self.lock:
            folder = self._folder(identifier)
            if self._status(identifier, folder) != "completed":
                raise WorkflowError("ocr_review_unavailable", "识别完成后才能保存核对结果。", 409)
            page = next((page for page in self._pages(folder) if page["page"] == number), None)
            if page is None:
                raise WorkflowError("ocr_page_missing", "找不到对应的识别页。", 404)
            current = self._review(folder, number)
            if revision != current["revision"]:
                raise WorkflowError("ocr_review_changed", "此页核对内容已更新，请重新读取。", 409)
            if any(index < 0 or index >= len(page["lines"]) for index in lines):
                raise WorkflowError("ocr_line_missing", "选择的文字行不存在。")
            reviewed = {index: value for index, value in lines.items() if value != page["lines"][index]["text"]}
            result = {"revision": revision + 1, "lines": reviewed}
            temporary = folder / f"review-{number}.tmp"
            temporary.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            temporary.replace(folder / f"review-{number}.json")
            return result

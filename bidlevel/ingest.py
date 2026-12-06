from __future__ import annotations

import hashlib
import os
from pathlib import Path
from io import BytesIO

import pdfplumber
from .schemas import Document, Page, Report


def line_key(line: str) -> str:
    return __import__("re").sub(r"\d+", "#", " ".join(line.split()).casefold())


def repeated_lines(texts: list[str]) -> set[str]:
    """Lines (digits ignored) printed on at least half of a 3+ page document."""
    if len(texts) < 3:
        return set()
    counts: dict[str, int] = {}
    for text in texts:
        for key in {line_key(l) for l in text.splitlines() if l.strip()}:
            counts[key] = counts.get(key, 0) + 1
    return {k for k, n in counts.items() if n >= max(2, len(texts) / 2)}


class Store:
    def __init__(self, root: str | Path | None = None):
        self.root = Path(root or os.getenv("BIDLEVEL_STORE", ".bidlevel")).resolve()
        (self.root / "documents").mkdir(parents=True, exist_ok=True)
        (self.root / "runs").mkdir(exist_ok=True)

    def register(self, name: str, data: bytes) -> Document:
        if not data.startswith(b"%PDF-"):
            raise ValueError(f"{name}: expected PDF bytes.")
        if len(data) > 20 * 1024 * 1024:
            raise ValueError("PDF exceeds the 20 MB prototype limit.")
        digest = hashlib.sha256(data).hexdigest()
        doc_id = "doc_" + digest[:24]
        pages, issues = [], []
        try:
            with pdfplumber.open(BytesIO(data)) as pdf:
                if not 1 <= len(pdf.pages) <= 100:
                    raise ValueError("Provide PDFs with 1-100 pages each.")
                raw = []
                for i, page in enumerate(pdf.pages, 1):
                    text = page.extract_text(layout=False) or ""
                    # Tables retain row context and stay on their original page.
                    for table in page.extract_tables():
                        table_text = "\n".join(" | ".join(c or "" for c in row) for row in table)
                        if table_text:
                            text += "\n[TABLE]\n" + table_text
                    raw.append((text, bool(page.images)))
                boilerplate = repeated_lines([t for t, _ in raw])
                for i, (text, has_images) in enumerate(raw, 1):
                    # A repeated header/footer is not readable content: an image-only
                    # scan with a printed footer is still an unread page.
                    body = "\n".join(l for l in text.splitlines() if line_key(l) not in boilerplate)
                    readable = len(body.strip()) >= 20
                    if not readable:
                        issues.append(f"Page {i} has little or no readable text beyond repeated headers/footers"
                                      f"{' and contains images (likely scanned)' if has_images else ''}; OCR is not "
                                      "implemented, so its terms are unresolved, not absent.")
                    elif has_images:
                        issues.append(f"Page {i} contains images: review for text missing from extraction.")
                    pages.append(Page(number=i, text=text, readable=readable))
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"Could not read {name}; encrypted or malformed PDFs are unsupported.") from exc
        doc = Document(id=doc_id, name=Path(name).name, sha256=digest, pages=pages, issues=issues)
        (self.root / "documents" / f"{doc_id}.pdf").write_bytes(data)
        (self.root / "documents" / f"{doc_id}.json").write_text(doc.model_dump_json(indent=2), encoding="utf-8")
        return doc

    def load(self, doc_id: str) -> Document:
        if not __import__("re").fullmatch(r"doc_[0-9a-f]{24}", doc_id):
            raise ValueError("Invalid registered document ID.")
        path = self.root / "documents" / f"{doc_id}.json"
        if not path.exists():
            raise ValueError(f"SOURCE_UNAVAILABLE: {doc_id}; register its PDF first.")
        data = (path.with_suffix(".pdf")).read_bytes()
        doc = Document.model_validate_json(path.read_text(encoding="utf-8"))
        if hashlib.sha256(data).hexdigest() != doc.sha256:
            raise ValueError("Registered PDF integrity check failed.")
        # Re-extract source bytes; never trust client-supplied page text.
        return self.register(doc.name, data)

    def pdf_bytes(self, doc_id: str) -> bytes:
        self.load(doc_id)
        return (self.root / "documents" / f"{doc_id}.pdf").read_bytes()

    def save(self, report: Report) -> None:
        if not __import__("re").fullmatch(r"[0-9a-f]{32}", report.run_id):
            raise ValueError("Invalid run ID.")
        path = self.root / "runs" / f"{report.run_id}-v{report.report_version}.json"
        path.write_text(report.model_dump_json(indent=2), encoding="utf-8")

    def latest_live_report(self) -> Report:
        """Open a completed analysis; partial stages and demo reports are excluded."""
        import re
        paths=sorted((p for p in (self.root / "runs").glob("*.json")
                      if re.fullmatch(r"[0-9a-f]{32}-v[1-9][0-9]*\.json",p.name)),
                     key=lambda p:p.stat().st_mtime_ns,reverse=True)
        for path in paths:
            try:
                report=Report.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError:
                raise ValueError("A saved analysis could not be read. Run a new analysis or inspect the local run files.") from None
            if path.name != f"{report.run_id}-v{report.report_version}.json":
                raise ValueError("Saved analysis identity does not match its file.")
            if report.mode=="live":return report
        raise ValueError("No completed live analysis is saved yet.")

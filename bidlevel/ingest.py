from __future__ import annotations

import hashlib
import os
from pathlib import Path
from io import BytesIO

import pdfplumber
from .schemas import Document, Page, Report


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
                for i, page in enumerate(pdf.pages, 1):
                    text = page.extract_text(layout=False) or ""
                    # Tables retain row context and stay on their original page.
                    for table in page.extract_tables():
                        table_text = "\n".join(" | ".join(c or "" for c in row) for row in table)
                        if table_text:
                            text += "\n[TABLE]\n" + table_text
                    readable = len(text.strip()) >= 20
                    if not readable:
                        issues.append(f"Page {i} has little or no readable text; OCR is not implemented.")
                    elif page.images:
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

"""Bounded PDF-byte transfer for the local MCP interface."""
import base64
import binascii
import hashlib
import re

from pydantic import Field

from .ingest import Store
from .schemas import Record

# One JSON tool message per PDF; chunked large-file transfer is future work.
MAX_MCP_PDF_BYTES = 4 * 1024 * 1024
MAX_BASE64_CHARS = 4 * ((MAX_MCP_PDF_BYTES + 2) // 3)


class DocumentReceipt(Record):
    document_id: str = Field(pattern=r"^doc_[0-9a-f]{24}$")
    filename: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(ge=1, le=MAX_MCP_PDF_BYTES)
    page_count: int = Field(ge=1, le=100)
    issues: list[str]


def receive_pdf(filename: str, pdf_base64: str, expected_sha256: str, store: Store) -> DocumentReceipt:
    if (not filename or len(filename) > 200 or filename in (".", "..")
            or any(c in filename for c in '/\\:') or any(ord(c) < 32 for c in filename)
            or not filename.lower().endswith(".pdf")):
        raise ValueError("Provide a PDF filename only, not a path (maximum 200 characters).")
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
        raise ValueError("expected_sha256 must be a lowercase SHA-256 digest of the original PDF bytes.")
    if not pdf_base64 or len(pdf_base64) > MAX_BASE64_CHARS:
        raise ValueError("MCP PDF upload exceeds the 4 MiB per-file limit or is empty.")
    try:
        data = base64.b64decode(pdf_base64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("PDF content must use standard base64 encoding without whitespace.") from None
    if not data or len(data) > MAX_MCP_PDF_BYTES:
        raise ValueError("MCP PDF upload exceeds the 4 MiB per-file limit or is empty.")
    digest = hashlib.sha256(data).hexdigest()
    if digest != expected_sha256:
        raise ValueError("PDF content does not match expected_sha256; upload was not registered.")
    # Only the server parses/saves the received bytes. Client names never become
    # storage paths; the content-addressed Store generates the document ID.
    doc = store.register(filename, data)
    return DocumentReceipt(document_id=doc.id, filename=doc.name, sha256=doc.sha256,
                           size_bytes=len(data), page_count=len(doc.pages), issues=doc.issues)

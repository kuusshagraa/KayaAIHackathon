import base64
import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from bidlevel.ingest import Store
from bidlevel.uploads import receive_pdf, MAX_BASE64_CHARS

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def pdf():
    data = (ROOT/"data/demo/project-spec.pdf").read_bytes()
    return data, base64.b64encode(data).decode("ascii"), hashlib.sha256(data).hexdigest()


def test_pdf_bytes_registered_in_server_only_store(pdf, tmp_path):
    data, encoded, digest = pdf
    server_store = Store(tmp_path/"server-only")
    receipt = receive_pdf("uploaded-spec.pdf", encoded, digest, server_store)
    assert receipt.sha256 == digest and receipt.size_bytes == len(data)
    assert receipt.page_count == 2 and receipt.filename == "uploaded-spec.pdf"
    assert server_store.pdf_bytes(receipt.document_id) == data
    duplicate = receive_pdf("same-bytes.pdf", encoded, digest, server_store)
    assert duplicate.document_id == receipt.document_id


@pytest.mark.parametrize("name",["../spec.pdf","C:\\private\\spec.pdf","/tmp/spec.pdf","spec.txt","bad\x00.pdf","x"*201+".pdf"])
def test_path_names_and_invalid_names_are_rejected_before_storage(pdf, name):
    _, encoded, digest = pdf
    store = Mock()
    with pytest.raises(ValueError, match="filename"):
        receive_pdf(name, encoded, digest, store)
    store.register.assert_not_called()


def test_invalid_base64_and_checksum_never_write_files(pdf):
    _, encoded, digest = pdf
    store = Mock()
    with pytest.raises(ValueError, match="base64"):
        receive_pdf("spec.pdf", "not base64!!", digest, store)
    with pytest.raises(ValueError, match="does not match"):
        receive_pdf("spec.pdf", encoded, "0"*64, store)
    with pytest.raises(ValueError, match="lowercase SHA"):
        receive_pdf("spec.pdf", encoded, "bad hash", store)
    store.register.assert_not_called()


def test_size_limit_rejects_before_decode_or_storage(pdf):
    store = Mock()
    with pytest.raises(ValueError, match="4 MiB"):
        receive_pdf("spec.pdf", "A"*(MAX_BASE64_CHARS+1), pdf[2], store)
    store.register.assert_not_called()


def test_non_pdf_bytes_rejected_by_server_parser(tmp_path):
    data = b"This is not PDF data."
    with pytest.raises(ValueError, match="PDF bytes"):
        receive_pdf("pretend.pdf", base64.b64encode(data).decode(), hashlib.sha256(data).hexdigest(), Store(tmp_path))
    assert not list((tmp_path/"documents").iterdir())

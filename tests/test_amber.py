"""Host policy, binary transfer and MCP routing without model API calls."""
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bidlevel.amber import Trace, next_action, simulate, live_inputs, parser, prepare_files
from bidlevel.ingest import Store
from bidlevel.pipeline import demo, demo_data
from bidlevel.uploads import DocumentReceipt

ROOT = Path(__file__).resolve().parents[1]


def result(data):
    return SimpleNamespace(is_error=False, structured_content=data)


@pytest.fixture
def sample(tmp_path):
    report = demo(Store(tmp_path))
    fixture = demo_data()
    uploads = prepare_files([ROOT/"data/demo"/n for n in fixture["documents"]])
    docs = {d.name: d for d in report.documents}
    receipts = [DocumentReceipt(document_id=docs[u.filename].id, filename=u.filename, sha256=u.sha256,
                                size_bytes=u.size_bytes, page_count=len(docs[u.filename].pages), issues=[]).model_dump()
                for u in uploads]
    return report, fixture, uploads, receipts


def client_for(responses, tools=None):
    names = tools or ["upload_document", "level_bids", "analyze_package", "draft_clarifications"]
    return SimpleNamespace(list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(name=n) for n in names])),
                           call_tool=AsyncMock(side_effect=[result(r) for r in responses]))


def test_host_uploads_bytes_before_leveling_and_hands_off(sample):
    report, fixture, uploads, receipts = sample
    client = client_for([*receipts, report.model_dump(mode="json"), {"result": report.clarifications}])
    trace = Trace(echo=False)
    _, action, _, returned = asyncio.run(simulate(client, trace, uploads=uploads, sample_fixture=fixture))
    assert [c.args[0] for c in client.call_tool.call_args_list] == ["upload_document"]*4+["level_bids", "draft_clarifications"]
    assert action["action"] == "HUMAN_REVIEW_REQUIRED"
    payload = client.call_tool.call_args_list[4].args[1]
    assert payload["source_mode"] == "demo"
    assert payload["scope"][0]["source"]["document_id"] == receipts[0]["document_id"]
    assert not action["automatic_award"] and not action["messages_sent"]
    assert len(returned) == 4 and trace.events[-1]["stage"] == "STOP"
    assert uploads[0].pdf_base64 not in json.dumps(trace.events)


def test_live_host_uses_uploaded_document_ids_not_client_paths(sample):
    report, _, uploads, receipts = sample
    report.mode = "live"
    client = client_for([*receipts, report.model_dump(mode="json"), {"result": report.clarifications}])
    asyncio.run(simulate(client, Trace(echo=False), uploads=uploads))
    assert [c.args[0] for c in client.call_tool.call_args_list] == ["upload_document"]*4+["analyze_package", "draft_clarifications"]
    payload = client.call_tool.call_args_list[4].args[1]
    assert payload["spec_document_id"] == receipts[0]["document_id"]
    assert payload["bid_document_ids"] == [r["document_id"] for r in receipts[1:]]
    assert "pdf_base64" not in payload and "path" not in str(payload)


def test_upload_only_never_calls_analysis(sample):
    _, _, uploads, receipts = sample
    client = client_for(receipts, ["upload_document"])
    report, action, _, returned = asyncio.run(simulate(client, Trace(echo=False), uploads=uploads, upload_only=True))
    assert report is None and action["action"] == "UPLOAD_VERIFIED" and len(returned) == 4
    assert {c.args[0] for c in client.call_tool.call_args_list} == {"upload_document"}


def test_withheld_always_requires_review_even_if_flag_is_inconsistent(tmp_path):
    report = demo(Store(tmp_path), priced_warranty=False)
    report.decision.needs_human_review = False
    assert next_action(report)["action"] == "HUMAN_REVIEW_REQUIRED"
    assert next_action(report)["candidate_bid_id"] is None


def test_tool_failure_stops_before_analysis(sample):
    _, fixture, uploads, _ = sample
    client = client_for([])
    client.call_tool = AsyncMock(return_value=SimpleNamespace(is_error=True, structured_content=None))
    with pytest.raises(RuntimeError, match="failed"):
        asyncio.run(simulate(client, Trace(echo=False), uploads=uploads, sample_fixture=fixture))
    assert client.call_tool.await_count == 1


def test_live_validation_rejects_incomplete_inputs_before_api_work():
    args = parser().parse_args(["--live", "--spec", "missing.pdf", "--bids", "one.pdf"])
    with pytest.raises(ValueError, match="2-8"):
        live_inputs(args)


def test_sample_cannot_silently_claim_to_be_no_cost(sample):
    report, fixture, uploads, receipts = sample
    report.run_stats["calls"] = 1
    client = client_for([*receipts, report.model_dump(mode="json")])
    with pytest.raises(ValueError, match="unexpectedly reported"):
        asyncio.run(simulate(client, Trace(echo=False), uploads=uploads, sample_fixture=fixture))


def test_corrupt_receipt_stops_before_analysis(sample):
    _, fixture, uploads, receipts = sample
    receipts[0]["sha256"] = "0"*64
    client = client_for(receipts)
    with pytest.raises(ValueError, match="receipt does not match"):
        asyncio.run(simulate(client, Trace(echo=False), uploads=uploads, sample_fixture=fixture))
    assert client.call_tool.await_count == 1


def test_prepared_upload_survives_removal_of_client_source(tmp_path):
    path = tmp_path/"client-only.pdf"
    data = (ROOT/"data/demo/project-spec.pdf").read_bytes()
    path.write_bytes(data)
    uploaded = prepare_files([path])[0]
    path.unlink()  # Only this test's temporary source; server receives bytes.
    assert uploaded.size_bytes == len(data) and uploaded.filename == "client-only.pdf"
    assert uploaded.pdf_base64 and not hasattr(uploaded, "path")

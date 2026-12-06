"""Real MCP stdio file upload and comparison; no model API calls."""
import asyncio
import json
import os
import sys
import uuid
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bidlevel.amber import prepare_files, fixture_arguments
from bidlevel.pipeline import demo_data
from bidlevel.uploads import DocumentReceipt


async def main():
    fixture = demo_data()
    uploads = prepare_files([ROOT/"data/demo"/name for name in fixture["documents"]])
    # Empty server-only storage proves registration does not rely on CLI/UI runs.
    server_store = ROOT/"prototype-artifacts"/"mcp-tests"/uuid.uuid4().hex
    env = {k:v for k,v in os.environ.items() if k not in {"ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"}}
    env["BIDLEVEL_STORE"] = str(server_store)
    params = StdioServerParameters(command=sys.executable, args=["-m", "bidlevel.server"], cwd=str(ROOT), env=env)
    async with Client(params) as client:
        listing = await client.list_tools()
        names = {t.name for t in listing.tools}
        assert {"upload_document", "sample_comparison", "analyze_package", "extract_bid", "extract_scope", "level_bids", "draft_clarifications"} <= names
        receipts = []
        for upload in uploads:
            sent = await client.call_tool("upload_document", {"filename":upload.filename, "pdf_base64":upload.pdf_base64,
                                                             "expected_sha256":upload.sha256})
            assert not sent.is_error, "Upload failed"
            receipt = DocumentReceipt.model_validate(sent.structured_content)
            assert receipt.sha256 == upload.sha256 and receipt.size_bytes == upload.size_bytes
            receipts.append(receipt)
        payload = fixture_arguments(fixture, receipts)
        leveled = await client.call_tool("level_bids", payload)
        assert not leveled.is_error, "Structured leveling failed"
        data = leveled.structured_content
        assert data["mode"] == "demo" and data["decision"]["status"] == "provisional"
        assert data["totals"][0]["known_subtotal"] == "9500000"
        unpriced = await client.call_tool("level_bids", fixture_arguments(fixture, receipts, priced_warranty=False))
        assert not unpriced.is_error and unpriced.structured_content["decision"]["status"] == "withheld"
        questions = await client.call_tool("draft_clarifications", {"report":data})
        assert not questions.is_error
        tampered = json.loads(json.dumps(payload))
        tampered["bids"][0]["facts"][1]["source"]["verified"] = True
        assert (await client.call_tool("level_bids", tampered)).is_error
        bad = await client.call_tool("upload_document", {"filename":"../escape.pdf", "pdf_base64":uploads[0].pdf_base64,
                                                         "expected_sha256":uploads[0].sha256})
        assert bad.is_error, "Client paths must be rejected"
        bad_hash = await client.call_tool("upload_document", {"filename":"spec.pdf", "pdf_base64":uploads[0].pdf_base64,
                                                              "expected_sha256":"0"*64})
        assert bad_hash.is_error
        print(json.dumps({"transport":"stdio subprocess", "tools":sorted(names), "uploaded_pdfs":len(receipts),
                          "upload_checksums":"passed", "shared_source_paths":False, "server_store":str(server_store),
                          "priced":"provisional", "unpriced":"withheld", "structured_leveling":"passed",
                          "clarifications":"passed", "forged_verification":"rejected", "path_traversal":"rejected",
                          "wrong_checksum":"rejected"}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())

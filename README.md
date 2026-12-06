# BidLevel prototype

A local bid-leveling workspace built from the revised Kaya PDFs. Compare scope and technical compliance separately, review source evidence, price gaps, recalculate without new extraction, and export a versioned Excel/JSON report.

## Try it

Python 3.11+ is required; the checked environment is Python 3.12 on Windows. From the project folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open **http://localhost:8501**. On this workspace the virtual environment is already installed; you can also run `./start-prototype.ps1`.

`requirements.lock` pins the tested Windows dependency graph. For another platform, install the package with `python -m pip install -e .` instead. The standalone checkout is the supported distribution: sample data and `app.py` live alongside the package.

The app initially displays **fictional sample mode**. It registers four actual sample PDFs and uses a disclosed fixture extraction, then verifies the evidence and runs the real comparison engine. PDFs are gitignored; the sample PDFs are automatically generated locally on first use after a fresh clone. It does not perform AI extraction in that mode. Arbitrary uploads never fall back to sample answers.

## Live PDFs with Gemini (default)

1. Create a key at [Google AI Studio](https://aistudio.google.com/apikey).
2. For zero-cost testing, use a free-tier project without enabling paid billing, and select an eligible free-tier model. The app cannot detect your billing tier or guarantee free usage on a paid project.
3. Copy `.env.example` to `.env` and set `GEMINI_API_KEY`, or paste the key into the **Gemini API key (this session only)** password field under **Analyze your PDFs**. Do not commit or share the key.
4. Keep **Google Gemini** selected. The default is `gemini-4-hydrogen`, listed with a free tier in Google's pricing documentation checked December 6, 2026. Availability and quotas depend on the project; `GEMINI_MODEL` or the app's Model field can select another available model.

```dotenv
BIDLEVEL_PROVIDER=gemini
GEMINI_API_KEY=your_private_key_here
GEMINI_MODEL=gemini-4-hydrogen
```

The app, CLI and MCP server all use this provider configuration. An API key entered in the web UI applies only to that web session; configure `.env` or the host environment separately for CLI/MCP. Keys are not written into reports. Gemini and Claude password fields use separate widget state so switching providers cannot reuse the other provider's key.

Google's free-tier terms may allow submitted content to improve its products. Use the disclosed fictional/public hackathon data rather than confidential bids. See [pricing and free-tier details](https://ai.google.dev/gemini-api/docs/pricing).

Upload one specification and **2–8 distinct digital bid PDFs**, one PDF per vendor. Each file is limited to 20 MB and 100 pages; a package is limited to 350,000 extracted characters. Live extraction transmits text to the selected provider (Google for Gemini, Anthropic for Claude). The prototype makes one scope call and extraction/matching calls per bid; it has no automatic second opinion. Extraction schemas share the domain enums (fact kind, scope status, requirement category and comparator). A complete but schema-invalid Gemini answer gets at most one fresh generation from the original evidence on the same model; no field values are silently coerced. This extra call is included in token/call statistics, with `schema_regenerations` recorded separately. Gemini uses a 120-second request timeout and at most 3 attempts on the same model for temporary HTTP 502/503/504 failures (short exponential backoff); the SDK may also retry connection/time-out failures. Quota/rate-limit and access errors stop without an application retry. **There is no automatic model or provider fallback**. It never enables paid billing. A paid project may still incur charges, and there is no aggregate spend cap yet. Error messages distinguish temporary unavailability, connection failures and invalid access. Completed extraction stages are cached; clicking Analyze bids again after a failure resumes them without repeating model calls.

The Gemini adapter uses the official `google-genai` SDK with JSON-schema-constrained `generate_content` output, explicit finish-reason checks and Pydantic validation. Blocked, truncated or invalid output is not used. Requirements and bids are extracted independently; the matching call links facts to requirements. The backend rechecks citations, copied values, units, comparisons, pricing and eligibility. A located quote is not proof that its interpretation is correct.

Usage records identify the provider, configured/returned model, input, output, thinking and cached-input tokens. Cost remains unknown unless provider-specific prices are configured; choosing a free-tier-capable model does not prove your project's billing tier. Optional `GEMINI_INPUT_PRICE` / `GEMINI_OUTPUT_PRICE` are per million tokens; thinking tokens count toward output estimates. Cache discounts are not applied in this simple estimate.

The transport is tested using actual SDK types and mocked responses, including a full PDF-to-report pipeline, quota/auth/model errors, invalid JSON and truncation. Live quality and real API access still require a configured key and independent data validation; mocked tests are not a claim of model accuracy.

### Optional Claude provider

Claude remains available via the provider selector or `BIDLEVEL_PROVIDER=claude`, `ANTHROPIC_API_KEY` and optional `CLAUDE_MODEL`. It uses the installed Anthropic SDK's structured `messages.parse`; its bounded retry policy permits one retry. A Claude Pro subscription does not itself supply this API key/usage. Legacy `BIDLEVEL_MODEL` is honored only when its prefix matches the selected provider, preventing an old Claude model setting from being sent to Gemini.

The first draft is generated before the review tab. It can never be **preferred** until a reviewer approves the requirement baseline and confirms must-have semantic matches (see *Review gates* below). The review tab's requirement editor corrects comparators, values, units, criticality and cost relevance, and adds requirements the extraction missed. The common-basis checkbox is a user assertion about quantity, taxes, freight and currency; extracted commercial issues remain visible and prevent a clean preferred outcome. Automatic FX, tax normalization and full line-item arithmetic reconciliation are not implemented.

## Review gates: what a located quote does not prove

An external judge audit showed that genuine quotes with wrong interpretations could reach `preferred` with readiness 1.0 and no human review. Five cases reproduced it: a reversed comparator, a quote about the wrong service, an unreadable spec page, a requirement omitted from extraction, and a price-only revision clause used to erase a scope exclusion. Each case is now a regression test in `tests/test_trust_gates.py`, and none of them can produce a preferred outcome:

| Audit case | Now |
| --- | --- |
| Spec says "at least 65 kA", extraction types `lte` | The comparator is checked against explicit wording (at least / not less than / maximum / within / not exceed …); a contradiction fails the requirement check, the cells become unknown, and the decision is withheld. Ambiguous or absent wording is left to baseline review. |
| "Operator training is included" linked to "Include site installation" | A presence requirement must share its subject with its evidence. Context words such as *site* or *panel* don't count, so "Site survey" does not match "site installation". If the subjects don't match, the cell is `qualified/unknown` with an issue until a reviewer corrects the classification. Limiting wording that the requirement itself doesn't use (*supervision*, *assistance*, *only*, *limited to* …) makes the cell `qualified/unknown`, never `meets`. Until a reviewer confirms a must-have match that rests on wording alone, the matrix shows it as `meets (unconfirmed)`. |
| Spec page is image-only | Unread specification pages become a blocker and leave every bid's eligibility unresolved (withheld). This clears only when the approved baseline states the unread pages were reviewed. |
| A spec clause is missing from the requirement list | Readable requirement-like sentences (shall / must / at least / maximum …) that no requirement cites are listed as possible omissions. This is a recall check, not proof. The reviewer adds them in the requirement editor or approves the list as complete. |
| "Revision B supersedes Revision A price only" | A limited precedence clause (only / except / limited to …) covers a superseded fact only when the fact's subject appears in the clause. Otherwise the older statement stays live and conflicts. |

**Preferred requires two human gates.** (1) `baseline_approval` is bound to a fingerprint of the exact typed requirement list, and any later edit voids it. (2) An `interpretation_approval` (or a human override) is needed for each of the candidate's **financially material** presence requirements (must-have *or* cost-bearing) that it meets only through a semantic match. Missing installation changes the comparison even when it is not mandatory. Each approval is bound to the cell's `interpretation_fingerprint`, which covers the requirement content, the supplier document hash, the linked quotes and copied values, and the scope/compliance reading. Changing any of these reopens review, and the gate names the stale approval. The baseline and the interpretation approvals have separate fingerprints and are invalidated separately. Until both gates are cleared, the best outcome is `provisional`, `needs_human_review` is true, and `decision.review_gates` lists what is open.

### Evidence support and numeric values

Every matrix cell records `support`: **supported**, **contradicted**, **partial** or **insufficient**. Support is judged only from the supplier's quote and its verified context. The model's `attribute` label and paraphrased value never establish it, so training evidence labelled "installation" leaves installation unresolved. A presence requirement listing several deliverables ("installation and commissioning") is only `partial` when the quote names some of them. Location phrases ("between the sets and the panel") are not counted as deliverables.

A numeric value establishes compliance only when four things hold:

- **The quote affirms it.** "The rating is not 65 kA" is contradicted, whatever the extraction said. "Not less than 65 kA" is a comparator, not a denial.
- **It describes the required quantity.** Named properties are checked explicitly: peak withstand, short-time withstand, short-circuit rating, rated current, sound, autonomy. "Peak withstand current 80 kA" does not establish a short-circuit rating, because the same unit is not the same property. A unit with one meaning (Hz, V, kVA) settles the property. An ambiguous one (kA, days, %) needs the quote to name it, or the cell is `unknown`.
- **Units are compatible.**
- **The load, schedule start event and day basis match.**

### Revision precedence

Each precedence clause is read into an explicit record:

- which revisions it names
- which subjects it replaces: all, or only the listed ones ("price only")
- which subjects it exempts ("except installation")
- whether it is binding at all

A clause with no supersession verb, or one marked draft, unsigned, for discussion or non-binding, authorizes nothing. Extracted `subjects` and `excluded_subjects` can only narrow this reading. A superseded fact outside the record stays live and conflicts, so the exclusion is preserved.

These are conservative lexical checks. They reject or escalate interpretations that the wording contradicts, but they do not certify meaning. Paraphrases with no shared subject word are sent to a reviewer instead of being accepted.

## What works

- Immutable PDF registration with SHA-256, page-numbered extraction and original-page evidence views. Exact word spans are highlighted only when found.
- Exact normalized citation checks; no fuzzy automatic approval. Copied values must appear in the cited quote as whole tokens, but equivalent number formats verify (`10400000.00` = `1,04,00,000.00` = `1.04 crore`; `50` never matches `150`). Units/currency must be in the quote, its cited heading, or the header row of the same extracted table. Negated statements ("designed to UL 891 but not listed"), exclusion wording, tax basis and schedule anchors are checked against the quote.
- Requirement-guided extraction: each fact names the generated requirement IDs it answers; one coverage re-read targets uncovered IDs. Cells record *why* evidence is absent: `explicit_silence` (the bid says it states nothing), `not_found_after_recheck`, or `not_extracted` — none of these is an exclusion.
- Separate scope (`included`, `excluded`, `qualified`, `not_mentioned`) and compliance (`meets`, `deviates`, `unknown`, `not_applicable`). Numeric thresholds convert A/kA, V/kV, Hz/kHz, percent, hours/minutes, months/years and days/weeks; counts (sections, kits, lineups, ways) never convert into each other. Working days and a different schedule anchor (e.g. "after approved drawings" vs "from purchase order") stay qualified/unknown. Text requirements compare codes (IP42 vs IP54, RTU vs TCP); paraphrases stay unknown.
- Offer basis: optional alternates, conditional offers and allowances are never treated as the base offer; superseded evidence is kept on the cell when a verified precedence clause supports it.
- Prices by role: stated ex-tax package total is the base; tax-inclusive totals, superseded totals, conflicting stated totals and an independently calculated qty × unit-price line sum are preserved as separate branches. Foreign-currency bids need an approved FX rate (with provenance); unelected discounts and expedite options are listed, not applied. Quotation expiry is checked against the evaluation date.
- Every bid's price has a plain-language state: **verified** (a stated total passed every check), **needs confirmation**, **confirmed by reviewer** or **no price found**. Needs confirmation covers two cases. In the first, the amount was found on its page with its currency but a label check failed, for example the quote does not say whether it includes tax; the amount is shown with the reason, not hidden. In the second, the bid states no total, and BidLevel adds up its own price lines and shows the formula, e.g. `2 × INR 79,20,000 + INR 5,40,000`. Per-unit wording ("per set") is multiplied only by a stated quantity. Lots in two currencies are combined only at an approved FX rate. A needs-confirmation price never ranks. The reviewer ticks *Confirm* in the review tab; the name, note and source facts go into the inputs and audit log. A confirmed amount that matches no extracted amount stays flagged. A verified total is never overridden by a confirmation. Each run and benchmark reports the price-verification rate (`price_states`) as a regression metric.
- Owner estimates are mapped to generated requirement IDs and charged once per bid; an evidenced included allowance must be confirmed by the reviewer before it offsets the estimate. Estimates never apply to cells whose evidence was simply not extracted, and no estimate is invented.
- Image-only pages (after ignoring repeated headers/footers) are flagged. Only the requirements whose governing terms a readable page says are on that unread page become unknown; other evidence is not downgraded and no unread text is claimed.
- Eligibility is three-state: `eligible`, `ineligible` (a verified must-have deviation) or `unresolved` (must-have unknown, unread governing terms, or expired validity).
- Decimal adjustment ledger, net allowance replacement, shared economic groups to avoid duplicate charges, and explicit unpriced gaps.
- Preferred, provisional or withheld decisions. Must-have deviations exclude a bid; incomplete costs prevent a definitive winner. User estimates produce conditional scenarios.
- Review adjustments, criticality and classifications; audit before/after state; deterministic recalculation and fresh exports with a new report version. Evidence problems remain visible after manual overrides.
- Excel snapshot with Summary, Grid, Evidence, Adjustments, Clarifications and Run/Audit; matching JSON; question drafts. No emails, orders or award actions are sent.
- Local MCP server with seven independently discoverable tools, PDF-byte upload and structured results. Incoming evidence is rechecked against registered source bytes; client verification flags are rejected.

The **coverage & review** score (`decision.score`) is the mean of three parts: (a) source/value checks passed, (b) resolved, issue-free matrix cells and (c) completed review gates. It measures how much was checked and reviewed. It is **not** a probability that the recommendation is correct, and it never overrides decision blockers.

## Demo and CLI

From the checkout:

```powershell
.\.venv\Scripts\python.exe -m bidlevel.cli demo
.\.venv\Scripts\python.exe -m bidlevel.cli demo --unpriced-warranty
```

The first command yields a **provisional** Shaktiman scenario at INR 9,200,000, versus VoltEdge at INR 9,500,000, using fictional user estimates. Northstar misses the 24-week must-have. The second command withholds a winner because Shaktiman has an unknown warranty cost. JSON and Excel are written to `prototype-artifacts/`.

```powershell
.\.venv\Scripts\python.exe -m bidlevel.cli analyze --provider gemini --spec path/to/spec.pdf --bids path/to/a.pdf path/to/b.pdf
```

Optional `--inputs comparison-inputs.json` accepts the `ComparisonInputs` schema in `bidlevel/schemas.py`. The default commercial basis is unconfirmed. Outputs are not an automatic award recommendation.

All sample names, prices and documents are made up. `data/demo/PROVENANCE.txt` documents their origin; `scripts/create_demo.py` regenerates them with the included ReportLab dependency. The fixture is not a held-out accuracy benchmark. User PDFs, revised guides, generated archives, local keys and run data are excluded from the repository.

## MCP

```powershell
.\.venv\Scripts\python.exe -m bidlevel.cli serve
```

The server stays **local stdio**; no online hosting or public endpoint is needed. A caller sends file contents through the custom `upload_document` MCP tool, gets document IDs back, then calls `analyze_package`. The caller never needs access to the server's document directory, and the server never opens a caller-supplied source path.

Upload contract (one file per call): `filename` is a basename such as `vendor-a.pdf`; `pdf_base64` is standard base64 of the raw PDF bytes; `expected_sha256` is the lowercase SHA-256 digest of those bytes. The **host application**, not an LLM, encodes the file and calculates its hash. The server validates the name, encoding, size, checksum and PDF parser results before registering it. The receipt contains `document_id`, `filename`, `sha256`, `size_bytes`, `page_count` and extraction issues.

MCP upload limits are **4 MiB per PDF and 100 pages**; larger-file chunking is future work. The existing Streamlit/direct-CLI ingest limit remains 20 MB. Base64 adds transport overhead but is not stored in the call trace. No model API calls are made during upload.

The server's `BIDLEVEL_STORE` determines where it stores received documents and reports. The default configured store uses `.bidlevel/documents` and `.bidlevel/runs`. This is a single-user local prototype, not an authenticated hosted service. CLI registration remains an alternative for files already on the server: `python -m bidlevel.cli register path/to/file.pdf --input-root path/to/input-folder`; it is no longer required for the simulator.

Tools:

| Tool | Contract |
| --- | --- |
| `upload_document` | Filename + base64 PDF bytes + expected SHA-256 → registered document receipt. No model calls or source-path access. |
| `sample_comparison` | Explicit fictional fixture run; no key needed. |
| `extract_scope` | Registered spec ID → `draft_unverified` envelope: requirements plus per-requirement checks (including comparator conflicts), unread spec pages, requirement-like clauses missing from the list, and the `scope_fingerprint` to approve. `review_required` is always true. |
| `extract_bid` | Registered bid ID + bid ID → `draft_unverified` envelope: facts plus per-fact source checks and failed IDs. Not conclusions: use `level_bids`. |
| `analyze_package` | Spec ID + 2–8 bid document IDs + comparison inputs → live full report (Gemini by default). |
| `level_bids` | Typed scope, bid extractions, evidence matches and inputs → revalidated report. Optional `source_mode` labels caller-declared demo/live extraction provenance; this tool makes no model calls. |
| `draft_clarifications` | Revalidate a report and return question drafts; never send them. |

### Connect an MCP host, end to end

1. **Install** (Quick start above) and, for live tools, put `GEMINI_API_KEY` in the checkout's `.env`. The server loads that `.env` from the checkout regardless of the host's working directory, so the key never needs to go in the host config.
2. **Add the server to the host.** Replace `<CHECKOUT>` with the absolute path of this folder, using forward slashes (for example `D:/code/kayaAiHackathon`):

```json
{
  "mcpServers": {
    "bidlevel": {
      "command": "<CHECKOUT>/.venv/Scripts/python.exe",
      "args": ["-m", "bidlevel.server"],
      "env": {
        "PYTHONPATH": "<CHECKOUT>",
        "BIDLEVEL_PROVIDER": "gemini",
        "BIDLEVEL_STORE": "<CHECKOUT>/.bidlevel"
      }
    }
  }
}
```

   `PYTHONPATH` is required: `requirements.lock` installs the dependencies but not the `bidlevel` package itself, and some hosts (Claude Desktop, for example) ignore `cwd`. Without it the server fails with `ModuleNotFoundError: No module named 'bidlevel'`. Installing with `pip install -e . --no-deps` is an alternative. On macOS/Linux the interpreter is `<CHECKOUT>/.venv/bin/python`.
   - **Claude Desktop:** paste the block into `claude_desktop_config.json` (Settings → Developer → Edit Config), then restart the app.
   - **Claude Code:** `claude mcp add bidlevel -e PYTHONPATH=<CHECKOUT> -e BIDLEVEL_STORE=<CHECKOUT>/.bidlevel -- <CHECKOUT>/.venv/Scripts/python.exe -m bidlevel.server`
   - **Your own client (Amber-style):** launch the same command over stdio with the MCP SDK; `bidlevel/amber.py` and `scripts/smoke_mcp.py` are working examples.
3. **Check the connection:** the host should list the seven tools above. Ask it to run `sample_comparison`; this needs no API key.
4. **Get documents to the server.**
   - **Programmatic client:** call `upload_document` per PDF. Your code, not the model, base64-encodes the bytes and computes the SHA-256.
   - **Chat host** (a model cannot reliably write megabytes of base64): register the PDFs on the server machine instead, with `BIDLEVEL_STORE` set to the same store the host config uses (from the checkout, the default `.bidlevel` matches the config above):

     ```powershell
     .\.venv\Scripts\python.exe -m bidlevel.cli register data/demo/project-spec.pdf --input-root data/demo
     ```

     Each call prints a `document_id`; give those IDs to the host.
5. **Run the comparison:** `analyze_package(spec_id, bid_ids, comparison_inputs)`. As a two-step alternative, call `extract_scope` / `extract_bid`, review the drafts, then call `level_bids`.
6. **Read the result:**
   - `decision.status` (preferred / provisional / withheld)
   - `decision.needs_human_review`
   - `decision.review_gates`
   - blockers and cited evidence

   If review is needed, call `draft_clarifications` and hand the drafts to a person. The server never sends messages or awards contracts.

Verified on Windows with the official Python SDK 2.3.0: the server was launched as a real stdio subprocess from an unrelated working directory with `PYTHONPATH` set; it listed all seven tools, `sample_comparison` succeeded, and the `.env` key was found. The Claude Desktop and Claude Code steps follow those hosts' documented config formats but were not run here. **Direct private Amber integration has not been tested.** The server speaks stdio only, so the host must run on the same machine. A cloud-hosted caller would need an HTTP transport and authentication, which are not built.

## Verification

### Simulate an Amber-like caller

This is a **scripted MCP client, not Kaya's Amber and not an LLM planner**. It demonstrates the integration boundary by launching a separate MCP server, discovering tools, delegating comparison, validating the structured result, requesting clarification drafts and handing uncertain results to a person. It never sends supplier messages or awards a contract.

No-cost fictional sample, independent of Streamlit:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bidlevel.amber --sample
.\.venv\Scripts\python.exe -X utf8 -m bidlevel.amber --sample --unpriced-warranty
```

Both sample runs **send all four actual PDF files through `upload_document` first**. The client links disclosed fixture extractions to the returned IDs, then calls `level_bids` and `draft_clarifications`. The second shows an unknown warranty cost causing a withheld candidate and human handoff. These are real PDF transfers and MCP connections with fixture extraction, not live model accuracy tests. `sample_comparison` remains available as a separate convenience tool but is not used by this transfer simulation.

To test sending your own PDFs without consuming Gemini quota:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bidlevel.amber --upload-only --spec data/demo/project-spec.pdf --bids data/demo/voltedge.pdf data/demo/shaktiman.pdf
```

This mode stops after verifying the server's upload receipts. It does not analyze bids or make AI calls. Optional `--server-store path/to/empty-server-folder` makes the server use an isolated storage directory; the simulator does not read or write that directory itself.

Live PDF analysis through MCP (uses the configured Gemini/API quota):

```powershell
.\.venv\Scripts\python.exe -X utf8 -m bidlevel.amber --live --spec data/demo/project-spec.pdf --bids data/demo/voltedge.pdf data/demo/shaktiman.pdf data/demo/northstar.pdf
```

Replace those paths with the PDFs to test. Run sample mode first if generated sample PDFs do not exist. Live mode reads the caller's PDF bytes, sends them over MCP, validates returned receipts and calls `analyze_package` with those IDs. Only the server registers/parses the uploaded bytes. Use `--confirm-basis` only after checking matching currency, quantity, tax and freight terms; alternatively pass reviewed `ComparisonInputs` JSON via `--inputs`. No missing costs are invented, and a withheld result is valid.

The simulator writes `upload-receipts.json`, `report.json`, `leveling.xlsx`, `handoff.json` and `mcp-trace.json` into a new run-specific subfolder under `prototype-artifacts/amber/`, so a failed run cannot be mistaken for an earlier successful report. Upload-only runs write just the receipts and trace. It prints the transfer/tool-call sequence and human-review decision for the demo video. The output folder is gitignored. The trace contains no API keys or base64 file bodies; the returned report naturally contains source text it cites.

### Automated tests

```powershell
.\.venv\Scripts\python.exe -m pip install "pytest==9.2.0"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/smoke_mcp.py
```

Windows UI/MCP tests need local socket and subprocess access. If a restrictive sandbox blocks socketpair creation, run the same commands in a normal local terminal. Do not change production logic to bypass socket restrictions.

`tests/test_regressions.py` reproduces each failure seen in the original four-bid stress-test export with synthetic documents checked by the real verifier. Tests also cover price reversals, missing costs, allowance net deltas, overlap de-duplication, wrong values and negation, technical noncompliance, unread evidence, forged IDs/verification fields, 1/9 rejection and 8-bid handling, workbook consistency, and Streamlit state transitions. These are implementation checks, not a measured real-world accuracy claim.

### Four-bid benchmark (evaluation harness only)

```powershell
.\.venv\Scripts\python.exe scripts/run_benchmark.py --label run1
.\.venv\Scripts\python.exe scripts/run_benchmark.py --from-report output/benchmark/run1-initial.json --label relevel
.\.venv\Scripts\python.exe scripts/score_benchmark.py output/benchmark/run1-reviewed.json --rows
```

The harness maps generated requirement IDs to the answer key by quote similarity and bids by SHA-256, then scores all 128 cells, prices and the decision. Production code and prompts never read the answer key. The "reviewed" pass applies the owner's estimate table, FX rate and only those allowance confirmations that the bid's own evidence supports, as a reviewer would.

A second, unseen package with a different equipment domain is generated by `scripts/create_edge_package.py` into `output/pdf/heron-six-bidder-edge-suite/`. It has 6 bidders, 24 requirements, 144 cells and 34 documented edge cases (spec amendment, EUR/INR lots, kW vs kVA, unsigned draft revision, per-set pricing, rounding line, scanned datasheet, prompt injection, derived validity dates). Score an exported report with `scripts/score_benchmark.py <report.json> --package output/pdf/heron-six-bidder-edge-suite --rows`. Its expected decision is a recommendation (Alder), so it also tests over-conservative withholding. Birch (EUR/INR lots) and Elm (per-set price) state no package total; they reach the ranking only after an approved EUR rate and a reviewer price confirmation.

### Measured runtime and tokens (fresh extractions only)

Saved reports in `output/benchmark/` include **replays**: one saved extraction re-levelled by a newer engine (`*-reviewed`, `*-relevel`, `r2`–`r4`, `finalc`). Replays make no model calls and are not new evidence of model accuracy. The distinct fresh live extractions, all on `gemini-3.5-flash-lite` (free tier, no thinking tokens), were:

| Run | Bids | Model calls | Wall time | Input tokens | Output tokens |
| --- | --- | --- | --- | --- | --- |
| live1 | 4 | 5 | 55.8 s | 22,630 | 29,539 |
| live2 | 4 | 6 | 65.3 s | 26,755 | 36,402 |
| holdout | 4 | 6 | 67.4 s | 26,099 | 35,858 |
| final | 4 | 6 | 66.0 s | 26,265 | 35,929 |
| desktop | 4 | 6 | 62.3 s | 26,104 | 33,589 |
| heron-user | 6 | 7 | 57.6 s | 22,195 | 29,167 |
| heron-live2 | 6 | 9 | 60.7 s | 27,148 | 29,275 |

A package takes about one minute and roughly 22–27k input and 29–36k output tokens, including coverage rereads. On a free-tier project the cost is zero. Otherwise it is `input_tokens × input price + output_tokens × output price`; set `GEMINI_INPUT_PRICE` / `GEMINI_OUTPUT_PRICE` to have it recorded in `run_stats`. No price is assumed. The current default `gemini-4-hydrogen` has not been benchmarked here.

Current-engine replays of the saved extractions (`scripts/score_benchmark.py`): the four-bid holdout gets 123/128 exact cells with 0 unsafe classifications and is correctly withheld. The six-bid Heron package gets 127/144 exact cells with 0 unsafe classifications, but it is still withheld, while the answer key expects a recommendation for Alder (a known open gap).

## Current limits

No OCR: governing terms on image-only pages stay unresolved (flagged `qualified/unknown`), never read or guessed. No business-day calendars (working days are not converted), no automatic election of alternates or discounts, no fuzzy text-equivalence. Live extraction varies between runs; the deterministic checks reject wrong values but a missed or mis-linked fact can still leave a cell unknown. No attachment/revision bundles, certified technical interpretation, vendor identity validation, independent second-pass extraction, aggregate API budget, authenticated multi-user deployment or calibrated probability.

**Recovery:** every analysis writes a unique run manifest, `runs/manifest-<run_id>.json`. It records the configuration, the document hashes and each stage's status (`done`, `resumed`, `running`, `failed`). Completed stages are cached in `stages/` under a key built from the document hashes, provider, model, a hash of the prompts and extraction schemas, and the extractor version. Running the same package again after a failure reuses those stages without model calls, and `run_stats.resumed_stages` lists them. Changing any part of that key, for example the model, runs the stage fresh. Two runs never overwrite each other's files. Explanations and clarification questions use deterministic templates.

This prototype supports the main workflow, not every requirement in the full revised PDFs. The review gates are lexical, not semantic validation; requirement recall is a heuristic over readable sentences. Benchmark packages and answer keys were written by the team, not annotated independently. Property identification covers common electrical, acoustic and fuel quantities, not every engineering quantity. Next: a frozen independent evaluation (unfamiliar packages prepared and annotated by someone outside the team, run through the app, with review time, corrections and decision correctness recorded), live provider validation, stricter commercial reconciliation, OCR with provenance, and a procurement reviewer walkthrough.

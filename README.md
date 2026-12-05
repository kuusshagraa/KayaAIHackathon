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

Upload one specification and **2–8 distinct digital bid PDFs**, one PDF per vendor. Each file is limited to 20 MB and 100 pages; a package is limited to 350,000 extracted characters. Live extraction transmits text to the selected provider (Google for Gemini, Anthropic for Claude). The prototype makes one scope call and extraction/matching calls per bid; it has no automatic second opinion. Gemini uses one request attempt and a 120-second timeout. A quota/rate-limit error stops the run with an actionable message; **there is no automatic model or provider fallback**. It never enables paid billing. A paid project may still incur charges, and there is no aggregate spend cap yet.

The Gemini adapter uses the official `google-genai` SDK with JSON-schema-constrained `generate_content` output, explicit finish-reason checks and Pydantic validation. Blocked, truncated or invalid output is not used. Requirements and bids are extracted independently; the matching call links facts to requirements. The backend rechecks citations, copied values, units, comparisons, pricing and eligibility. A located quote is not proof that its interpretation is correct.

Usage records identify the provider, configured/returned model, input, output, thinking and cached-input tokens. Cost remains unknown unless provider-specific prices are configured; choosing a free-tier-capable model does not prove your project's billing tier. Optional `GEMINI_INPUT_PRICE` / `GEMINI_OUTPUT_PRICE` are per million tokens; thinking tokens count toward output estimates. Cache discounts are not applied in this simple estimate.

The transport is tested using actual SDK types and mocked responses, including a full PDF-to-report pipeline, quota/auth/model errors, invalid JSON and truncation. Live quality and real API access still require a configured key and independent data validation; mocked tests are not a claim of model accuracy.

### Optional Claude provider

Claude remains available via the provider selector or `BIDLEVEL_PROVIDER=claude`, `ANTHROPIC_API_KEY` and optional `CLAUDE_MODEL`. It uses the installed Anthropic SDK's structured `messages.parse`; its bounded retry policy permits one retry. A Claude Pro subscription does not itself supply this API key/usage. Legacy `BIDLEVEL_MODEL` is honored only when its prefix matches the selected provider, preventing an old Claude model setting from being sent to Gemini.

The first draft is generated before the review tab. Review extracted requirements/criticality, missing scope and classifications before relying on its candidate. Numeric requirement editing is not exposed in this first UI. The common-basis checkbox is a user assertion about quantity, taxes, freight and currency; extracted commercial issues remain visible and prevent a clean preferred outcome. Automatic FX, tax normalization and full line-item arithmetic reconciliation are not implemented.

## What works

- Immutable PDF registration with SHA-256, page-numbered extraction and original-page evidence views. Exact word spans are highlighted only when found.
- Exact normalized citation checks; no fuzzy automatic approval. Copied numeric/vendor values and units are checked; obvious inclusion/exclusion contradictions are flagged.
- Separate scope (`included`, `excluded`, `qualified`, `not_mentioned`) and compliance (`meets`, `deviates`, `unknown`, `not_applicable`). Numeric thresholds support compatible A/kA, V/kV, months/years and days/weeks conversions.
- Decimal adjustment ledger, net allowance replacement, shared economic groups to avoid duplicate charges, and explicit unpriced gaps.
- Preferred, provisional or withheld decisions. Must-have deviations exclude a bid; incomplete costs prevent a definitive winner. User estimates produce conditional scenarios.
- Review adjustments, criticality and classifications; audit before/after state; deterministic recalculation and fresh exports with a new report version. Evidence problems remain visible after manual overrides.
- Excel snapshot with Summary, Grid, Evidence, Adjustments, Clarifications and Run/Audit; matching JSON; question drafts. No emails, orders or award actions are sent.
- Local MCP server with six independently discoverable tools and structured results. Incoming evidence is rechecked against registered source bytes; client verification flags are rejected.

The evidence readiness score is the mean of (a) source/value checks passed and (b) resolved, issue-free matrix cells. It is explicitly **uncalibrated**, not a probability of correctness, and never overrides decision blockers.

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
.\.venv\Scripts\python.exe -m bidlevel.cli register data/demo/project-spec.pdf --input-root data/demo
.\.venv\Scripts\python.exe -m bidlevel.cli serve
```

Register bid PDFs similarly and use the returned document IDs. Registration only accepts a file resolving inside the explicitly selected input root. The local server stores registered PDFs in `.bidlevel/documents` and versioned reports in `.bidlevel/runs`. This is a single-user localhost prototype, not an authenticated hosted service.

Tools:

| Tool | Contract |
| --- | --- |
| `sample_comparison` | Explicit fictional fixture run; no key needed. |
| `extract_scope` | Registered spec ID → source-cited requirements; selected provider's key needed. |
| `extract_bid` | Registered bid ID + bid ID → independent extraction; selected provider's key needed. |
| `analyze_package` | Spec ID + 2–8 bid document IDs + comparison inputs → live full report (Gemini by default). |
| `level_bids` | Typed scope, bid extractions, evidence matches and inputs → revalidated report. |
| `draft_clarifications` | Revalidate a report and return question drafts; never send them. |

Example host configuration; replace the absolute paths with your checkout location:

```json
{
  "mcpServers": {
    "bidlevel": {
      "command": "C:/Users/Kusha/Desktop/kayaAiHackathon/.venv/Scripts/python.exe",
      "args": ["-m", "bidlevel.server"],
      "cwd": "C:/Users/Kusha/Desktop/kayaAiHackathon",
      "env": {"BIDLEVEL_PROVIDER": "gemini", "BIDLEVEL_STORE": "C:/Users/Kusha/Desktop/kayaAiHackathon/.bidlevel"}
    }
  }
}
```

If a host ignores `cwd`, start from the checkout or install the package editable first. Configure `GEMINI_API_KEY` securely in the host environment or checkout's `.env` for live tools. Tested against the official Python SDK 2.3.0 over an actual stdio subprocess. **Direct private Amber integration has not been tested.**

## Verification

```powershell
.\.venv\Scripts\python.exe -m pip install "pytest==9.2.0"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/smoke_mcp.py
```

Windows UI/MCP tests need local socket and subprocess access. If a restrictive sandbox blocks socketpair creation, run the same commands in a normal local terminal. Do not change production logic to bypass socket restrictions.

Tests cover price reversals, missing costs, allowance net deltas, overlap de-duplication, wrong values and negation, technical noncompliance, unread evidence, forged IDs/verification fields, 1/9 rejection and 8-bid handling, workbook consistency, and Streamlit state transitions. These are implementation checks, not a measured real-world accuracy claim.

## Current limits

No OCR; image-heavy/mixed PDFs are conservatively flagged. No attachment/revision bundles, certified technical interpretation, vendor identity validation, independent second-pass extraction, aggregate API budget, automatic partial-run resume, authenticated multi-user deployment or calibrated probability. Completed live extraction stages are retained locally after failures, but retries start a new analysis; extraction caching/resume remains future work. Explanations and clarification questions use deterministic templates.

This prototype supports the main workflow, not every requirement in the full revised PDFs. Next: validate live provider responses with a key, independent annotated bids, stricter commercial reconciliation and quote validity, structured spec corrections, resumable extraction, OCR with provenance, and a procurement reviewer walkthrough.

# TradeLens AI — Daily EOD Research Briefing Workflow (Learning Guide)

## 1. What Workflow State Is

`DailyEodBriefingState` (`TypedDict` in `backend/app/workflows/daily_eod_briefing.py`) is the single shared dictionary passed through every step of the workflow. Instead of hidden global variables or ad-hoc return values, every node reads from and writes explicit keys:

- `requested_date`, `session_date`, `eod_status`
- `canonical_report`, `strategy_hash`
- `missing_fields`, `validation_errors`
- `briefing`, `workflow_status`, `trace`

## 2. What Each Node Does

1. **`load_research_status(state, service)`** — Calls `ResearchExportService.get_research_status()` to discover the latest persisted research date (`latest_research_date`), EOD validation status, and expected frozen `strategy_hash`. If no eligible date exists, marks `workflow_status = "INCOMPLETE_OR_UNAVAILABLE"`.
2. **`load_canonical_report(state, service)`** — Calls `ResearchExportService.get_canonical_report(session_date)` to load the persisted canonical daily report dict without re-running any trading strategy.
3. **`validate_report_and_provenance(state, expected_strategy_hash)`** — Deterministically verifies required canonical fields (`identification`, `market_overview`, `signal_analysis`, `provenance`) and checks that `identification.strategy_hash` matches the expected frozen hash. Records missing/unavailable fields without fabricating defaults.
4. **`build_operator_briefing(state)`** — Formats a deterministic, read-only summary (`briefing`) keeping source values, provenance status, missing fields, and explanatory text clearly separated.

## 3. How the Workflow Transitions Between Nodes

```text
  [START]
     │
     ▼
  load_research_status
     ├── FAILED / no eligible date ──────────────────────┐
     ▼ (STATUS_LOADED)                                   │
  load_canonical_report                                  │
     ├── FAILED / FileNotFoundError ─────────────────────┤
     ▼ (REPORT_LOADED)                                   │
  validate_report_and_provenance                         │
     ├── PROVENANCE_INVALID (missing/mismatched hash) ───┤
     ├── INCOMPLETE_OR_UNAVAILABLE (missing core fields) ┤
     ▼ (VALIDATED_BRIEFING)                              ▼
  build_operator_briefing ◄──────────────────────────────┘
     │
     ▼
   [END]
```

## 4. Why Deterministic Validation Happens Before Any Future LLM

An LLM must never decide whether market data is fresh, complete, or authentic—and must never guess missing numbers. By running `validate_report_and_provenance` *before* any future LLM synthesis node, a future model only ever receives verified facts plus an explicit `missing_fields` / `workflow_status` boundary it cannot override.

## 5. Why This Implementation Does Not Need LangGraph Yet

Right now, the workflow is a short, deterministic, single-pass pipeline with 4 functions and 3 conditional branches. Plain Python functions + `TypedDict` + `run_daily_eod_briefing()` give us the exact same state-graph mental model with **zero** new dependencies and full unit-testability.

## 6. What Would Justify Introducing LangGraph Later

- Multi-step **conditional loops or retries** (e.g., an agent deciding whether to re-check a gap, query `evaluate_fundamentals`, or inspect `evaluate_option_chain_for_underlying` when `accepted_signals_count > 0`).
- **Human-in-the-loop pause/resume** checkpoints (e.g., waiting for owner approval on a corporate-action-flagged position).
- **Persistent multi-turn or multi-agent state** across sessions.

## 7. Example State Execution Trace

```text
1. Initial state:
   {requested_date: None, session_date: None, workflow_status: "PENDING", ...}
2. After load_research_status:
   {session_date: "2026-12-15", eod_status: "EOD_VALIDATED", strategy_hash: "5acafc02...", workflow_status: "STATUS_LOADED"}
3. After load_canonical_report:
   {canonical_report: {...}, workflow_status: "REPORT_LOADED"}
4. After validate_report_and_provenance:
   {eod_status: "EOD_VALIDATED_NO_FO", missing_fields: ["provenance.nse_fo_bhavcopy (UNAVAILABLE — HTTP 404)"], workflow_status: "VALIDATED_BRIEFING"}
5. After build_operator_briefing:
   {briefing: {session_date: "2026-12-15", workflow_status: "VALIDATED_BRIEFING", ...}, workflow_status: "VALIDATED_BRIEFING"}
```

---

# Lesson 2 — Local LLM Research Narrator (Learning Guide)

## 1. What an LLM Is
A Large Language Model (LLM) such as `qwen2.5:1.5b` is a next-token prediction model trained on text. It is good at summarizing structured facts into plain English, **not** at performing exact arithmetic, reading live market feeds, or verifying cryptographic hashes.

## 2. System Prompt vs. User Input
- **System prompt (`SYSTEM_PROMPT` in `local_narrator.py`):** Sets non-negotiable behavioral rules (e.g., never invent numbers, preserve `UNAVAILABLE`, never make buy/sell recommendations).
- **User input:** The per-session minimal JSON payload (`build_minimal_narration_payload(briefing)`), containing only `session_date`, `workflow_status`, `eod_validation_status`, `source_values`, `provenance_status`, and `missing_fields`.

## 3. Context Supplied & Why Structured Input/Output Matters
We pass a small, explicit JSON dictionary instead of raw logs, `.env` files, or arbitrary prose. Structured input prevents credential leakage and reduces hallucination; structured output (`NarrationResult` with `narration_status`, `narrative`, `latency_ms`, `error`) lets the workflow fall back cleanly if Ollama is offline, slow, or returns malformed JSON.

## 4. What `temperature=0` Controls
`temperature` controls randomness in token sampling. Setting `temperature=0` makes responses as deterministic and repeatable as possible for factual summarization.

## 5. Why LLM Output Must Be Evaluated & Is Never Authoritative
Even at `temperature=0`, a 1.5B model can paraphrase imprecisely (for example, turning `EOD_VALIDATED_NO_FO` into *"no further validation was needed"* or omitting a `SIDEWAYS` label). Therefore:
- Deterministic nodes (`validate_report_and_provenance`, `build_operator_briefing`) remain the sole authority.
- `LocalResearchNarrator` runs **only after** validation succeeds (`VALIDATED_BRIEFING`) and writes to separate fields (`llm_narrative`, `narration_status`) without ever mutating `briefing`.

## 6. Actual Synthetic Request / Response Example (`qwen2.5:1.5b`)

**Synthetic Request Payload (`build_minimal_narration_payload`):**
```json
{
  "session_date": "2026-12-99-SYNTHETIC",
  "workflow_status": "VALIDATED_BRIEFING",
  "eod_validation_status": "EOD_VALIDATED_NO_FO",
  "source_values": {
    "nifty_regime": "SIDEWAYS",
    "market_decision": "NO TRADE",
    "accepted_signals_count": 0,
    "rejected_signals_count": 5,
    "report_strategy_hash": "5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e"
  },
  "provenance_status": "VERIFIED",
  "missing_fields": [
    "provenance.nse_fo_bhavcopy (UNAVAILABLE — HTTP 404)",
    "options_iv: UNAVAILABLE"
  ]
}
```

**Observed Model Response (`latency_ms: 8412.2`):**
> "The session on December 99-SYNTHETIC is validated and no further validation was needed. The market decision for the day is to not trade, as there are no accepted signals and five rejected ones. The report's strategy hash is 5acafc020e5c6a83c2c06737ca92daaa9b477b5f9920ab0f69d236127394b36e. The provenance status is verified, but the NSE BHAVCOPY and options IV data are unavailable."

---

# Lesson 3 — Deterministic Narration Evaluation Engine (Learning Guide)

## 1. Accuracy vs. Completeness
- **Accuracy (Precision):** Every fact the model *does* state matches the authoritative source (e.g., `0` accepted, `5` rejected, exact 64-char SHA-256 hash).
- **Completeness (Recall):** The model includes *all* mandatory facts from the briefing (e.g., `SIDEWAYS` regime, `NO TRADE` decision, and unavailable-data disclosures). A narrative can be accurate on the facts it mentions yet still incomplete (like omitting `SIDEWAYS`).

## 2. Faithfulness vs. Hallucination
- **Faithfulness:** Every claim in the narrative is directly supported by the supplied payload.
- **Hallucination:** The model introduces unsupported claims, numbers, probabilities, or overstatements not grounded in the input (e.g., *"no further validation was needed"* when `nse_fo_bhavcopy` was `HTTP 404`).

## 3. Evaluation Status Criteria (`evaluate_narration`)
- **`FAIL`**: Empty/missing narrative, any direct contradiction (e.g., claiming an incomplete report is validated or suggesting a trade on `NO TRADE`), any accepted/rejected count mismatch, or any provenance/hash mismatch.
- **`REVIEW_REQUIRED`**: No `FAIL` condition, but at least one mandatory available fact is omitted, an unsupported/risky claim is detected, or an unexpected standalone number appears.
- **`PASS_WITH_WARNINGS`**: No `FAIL` or `REVIEW_REQUIRED` condition, but an optional fact (`session_date` or `provenance_status`) was omitted.
- **`PASS`**: All available mandatory and optional facts covered, with zero contradictions, unsupported claims, unexpected numbers, or provenance issues.

## 4. Why Deterministic Evaluation Is Useful — and Its Limits
- **Useful because:** It is fast, $0-cost, 100% reproducible, independent of the model being evaluated, and catches exact regressions (wrong counts, wrong hashes, missing disclosures, known risky phrases).
- **What it cannot understand (false-positive / false-negative limits):**
  - *False negatives:* Novel paraphrases of unsupported claims not covered by regex rules, or subtle semantic tone shifts.
  - *False positives:* Unusual date formatting or synonyms not listed in deterministic matchers.
- **Why human review remains necessary:** Deterministic rules guard hard invariants, while human review is still needed for nuanced phrasing and novel failure modes.
- **Why evaluation must be independent of the model:** Using the same LLM to judge itself risks shared blind spots and non-deterministic grading.

## 5. How the Original Qwen Failure Is Detected
On `ORIGINAL_QWEN_SYNTHETIC_RESPONSE`, `evaluate_narration` returns **`REVIEW_REQUIRED`** (`review_required=True`) because:
1. `missing_required_facts` flags `["nifty_regime"]` (omitted `SIDEWAYS`).
2. `unsupported_claims` flags `"no further validation"` while `eod_validation_status=EOD_VALIDATED_NO_FO` and `missing_fields=2`.

---

# Lesson 4 — Evidence-Grounded Research Narrator (Learning Guide)

## 1. Free-Form vs. Structured LLM Output
- **Free-form text:** Easy for humans to read, hard for software to verify reliably.
- **Structured JSON (`StructuredNarrativePayload`, `schema_version = "1.0.0"`):** Separates `facts` (key + exact value + explanation), `interpretations` (statement + `evidence_keys` + `interpretation_type`), `limitations` (statement + `evidence_keys`), and `overall_summary`, making every claim machine-checkable.

## 2. JSON Mode vs. JSON Schema Enforcement
- **Ollama `format: "json"` (JSON mode):** Guarantees syntactic JSON (parsable by `json.loads`), *not* that the JSON obeys our required keys, types, or values.
- **Deterministic schema + evidence validation (`validate_structured_evidence`):** Enforces exact top-level keys, `schema_version`, per-item fields, valid `source_key` / `evidence_keys`, exact fact value equality, numeric consistency, and missing-data preservation.

## 3. Why Syntactically Valid JSON Can Still Be Factually Wrong
A model can emit valid JSON with `"source_key": "invented_alpha"`, `"value": "UPTREND"` instead of `"SIDEWAYS"`, or an interpretation with `evidence_keys: []`. Deterministic validators constrain probabilistic output so invalid or unsupported interpretations are flagged (`FAIL` or `REVIEW_REQUIRED`) and never silently promoted to `PASS`.

## 4. Actual Synthetic Structured Request & Response (`qwen2.5:1.5b`, `latency_ms: 23763.85`)
- **Result from `narrate_structured` + `validate_structured_evidence`:**
  - `schema_validation_status`: `PASS` (valid JSON matching all required top-level and item keys)
  - `evidence_validation_status`: **`FAIL`** (`review_required: true`)
  - `invalid_source_keys`: `["options_iv", "provenance.nse_fo_bhavcopy"]` (the model copied substrings from inside `missing_fields` instead of using valid top-level key `"missing_fields"`).
  - Also demonstrates why human/deterministic review is essential: `overall_summary` claimed *"no accepted or rejected signals identified"* despite `rejected_signals_count: 5`.

---

# Lesson 5 — First Controlled AI Research Agent (Learning Guide)

## 1. Architecture Diagram

```text
  User Question
        │
        ▼
  plan_tool_action (qwen2.5:1.5b, temp=0, JSON mode)
        │  proposes {"action": "...", "arguments": {...}, "reason": "..."}
        ▼
  validate_proposed_action (Python Permission Gate)
        ├── REJECTED (bad JSON / unknown tool / bad args / code pattern / max_steps)
        │      └─► retry up to max_steps, else STOP_INVALID_ACTION
        ▼ APPROVED
  execute_approved_tool (ResearchToolRegistry allow-list, read_only=True)
        │  returns tool_result
        ▼
  synthesize_agent_response (qwen2.5:1.5b) ──► evaluate_agent_answer (deterministic)
        │
        ▼
  AgentState (COMPLETED or COMPLETED_WITH_REVIEW_REQUIRED)
```

## 2. Beginner-Friendly Concepts
- **Tool vs. Function:** A regular Python function can do anything (write files, call APIs). A **tool** (`ToolSpec` in `research_tools.py`) is a curated function wrapped with a stable name, description, strict input/output contracts, and `read_only=True`.
- **Tool Registry (`ResearchToolRegistry`):** An explicit allow-list of approved tools (`get_market_regime`, `get_signal_summary`, `get_data_freshness`). Anything not in the registry cannot be called.
- **Tool Description:** Plain-English guidance shown to the planner so the LLM knows *when* to pick each tool.
- **Agent Planner (`plan_tool_action`):** Asks the LLM to propose *one* JSON action—it never runs code itself.
- **Tool Selection vs. Native Function Calling:** Instead of relying on model-specific native tool-calling APIs, we ask for a plain JSON object (`{"action": ..., "reason": ...}`) and validate it in Python.
- **Permission Gate (`validate_proposed_action`):** Deterministic Python checks JSON syntax, required fields, allow-list membership, argument format, disallowed code patterns, and `max_steps` before anything executes.
- **Tool Execution (`execute_approved_tool`):** Runs only the approved Python handler and captures `tool_result` or `error`.
- **Agent Loop & Agent State (`AgentState`):** A `TypedDict` tracking `question`, `step_count`, `max_steps`, `proposed_action`, `validation_decision`, `tool_result`, `final_answer`, `evaluation`, and `trace`. Bounded by `max_steps` so it can never loop forever.
- **Why the LLM is not trusted & why this is not fully autonomous:** The LLM only *proposes* JSON and *drafts* text; Python controls every permission, execution, and evaluation gate, and no orders or mutations exist.

## 3. End-to-End Synthetic Example (`qwen2.5:1.5b`, `14620.46 ms`)
1. **Question:** `"Why were breakout signals rejected on 2026-12-99?"`
2. **Qwen Proposed Action:** `{"action": "get_signal_summary", "arguments": {"date": null}, "reason": "To retrieve the accepted and rejected breakout signal counts for a specific date."}`
3. **Permission Gate:** `APPROVED` (tool in allow-list, `date` defaulted to `"2026-12-99"`).
4. **Tool Result:** `accepted_count: 0`, `rejected_count: 5`, all 5 `REGIME_SIDEWAYS`.
5. **Final Answer & Evaluation:** Qwen explained `REGIME_SIDEWAYS`, and `evaluate_agent_answer` flagged `REVIEW_REQUIRED` (`"Answer omits tool_result rejected_count=5."`).

---

# Lesson 5 Part 2 — Evidence-Preserving Agent Responses (Learning Guide)

## 1. Key Concepts
- **Why LLMs omit information:** Small models (`1.5B`) summarize toward brevity and often drop exact counts (`0`, `5`) or slightly rename keys (`rejected_reasons` vs `rejection_reasons`).
- **Omission vs. Contradiction vs. Fabrication:**
  - *Omission:* Leaving out an authoritative fact (`rejected_count=5`).
  - *Contradiction:* Stating a conflicting value (`4 rejected` when `rejected_count=5`).
  - *Fabrication:* Inventing a non-existent key (`rejected_reasons`) or rejection reason (`REGIME_BEARISH_CRASH`).
- **Deterministic Fact Extraction (`extract_required_facts`):** Python extracts authoritative facts directly from `tool_result` (marking missing fields `UNAVAILABLE`) before the model speaks.
- **Structured Synthesis (`explanation`, `referenced_fact_keys`, `limitations`):** Python supplies `tool_result` + `required_facts` and asks the LLM for an explanation, referenced keys, and limitations.
- **Independent Validation (`evaluate_agent_answer`):** Checks `referenced_fact_keys`, numeric consistency, rejection reasons, and unavailable disclosures without calling Ollama.
- **Deterministic Rendering (`render_evidence_preserving_response`):** Python renders the authoritative facts directly from `tool_result` and labels the AI explanation separately as non-authoritative. Rendering missing facts **never** promotes `REVIEW_REQUIRED` or `FAIL` to `PASS`.
- **Remaining Limitations:** Rule-based checks catch exact key/number/regex errors, not subtle semantic paraphrases; human review remains required when `review_required=True`.

## 2. Live Synthetic Experiment (`qwen2.5:1.5b`, `14262.16 ms`)
- **Tool Execution:** `SUCCESS` (`accepted_count=0`, `rejected_count=5`, `rejection_reasons=["REGIME_SIDEWAYS"]`)
- **Model Generation:** `GENERATED`, but `evaluate_agent_answer` returned **`FAIL`** (`unknown_fact_keys: ["rejected_reasons"]`, `missing_fact_references: ["accepted_count", "rejection_reasons"]`, `Explanation omits rejected_count=5.`, `Explanation omits accepted_count=0.`)
- **Rendered Response:** Visibly prefixed with `[FAIL] Human review required; authoritative facts below are rendered deterministically.` followed by `Authoritative Signal Summary (2026-12-99): 5 breakout signal(s) were rejected and 0 were accepted. Recorded rejection reason(s): REGIME_SIDEWAYS.`

---

# Lesson 6 Part 1 — Tool Selection Experiment (Learning Guide)

## 1. Core Concepts
- **What tool selection means:** Given a user's question and a list of approved tools, the LLM predicts which tool(s) would best answer the question.
- **How a tool description helps an LLM choose:** The model never reads Python source code; it relies entirely on each tool's `name`, `description`, and `input_contract` to match user intent (e.g., *"regime / NO TRADE"* -> `get_market_regime`, *"rejected signals / counts"* -> `get_signal_summary`, *"freshness / missing files / hash"* -> `get_data_freshness`).
- **Why tool selection is a prediction, not a guarantee:** An LLM is probabilistic. It can pick the wrong tool, invent an unregistered tool name, or misread an ambiguous question.
- **Tool selection vs. argument generation:** Choosing *which* tool (`get_signal_summary`) is separate from generating valid *arguments* (`{"date": "2026-12-99"}`). A model can pick the right tool with invalid arguments, or valid arguments with the wrong tool.
- **Python's permission gate vs. model selection:** Model selection is a *proposal*; Python's permission gate (`ResearchToolRegistry.get` + `validate_args`) is the *enforcer* that rejects unknown tools and invalid arguments before any code runs.
- **Why successful execution does not prove correct tool selection:** If the user asks *"Why were signals rejected?"* and the model picks `get_data_freshness`, Python may execute `get_data_freshness` cleanly (`SUCCESS`), yet the answer is wrong because the wrong tool was selected!
- **What a confusion matrix measures:** A grid of `expected_tool` (rows) vs. `predicted_tool` (columns) showing not just overall accuracy, but *which* tools the model confuses with one another.
- **Why ambiguous questions should not be forced into a single-tool answer:** A question like *"Give me a full market regime and rejected signal breakdown"* needs multiple tools (or clarification). Forcing a single tool hides half the answer.

## 2. Worked Example & Flow Diagram
```text
  Question ─► Planner (qwen2.5:1.5b, temp=0, JSON mode)
                 │ proposes {"selected_tools": [...], "arguments": {...}, "needs_clarification": bool, "multi_tool_needed": bool}
                 ▼
              Python Validation (Registry allow-list + validate_args)
                 │ separates: (1) Python validation outcome vs (2) Selection accuracy vs (3) Argument accuracy
                 ▼
              Confusion Matrix & Per-Tool Accuracy Report (no broker/write execution)
```
- *Worked example:* `"How many breakout signals were rejected and why?"` -> Expected tool: `get_signal_summary`, `single_tool_appropriate: True`, `expected_arguments: {}`.

---

# Lesson 6 Part 2 — Improving Tool Selection & Argument Extraction (Learning Guide)

## 1. Key Concepts
- **Zero-shot vs. Few-shot Prompting:** Zero-shot gives only rules; few-shot includes concrete input/output examples inside the system prompt so the model sees exact JSON behavior.
- **Why Tool Descriptions Influence Selection:** Adding *"SELECT ONLY this tool for..."* and *"DO NOT select this tool for..."* boundaries directly raised `get_market_regime` selection accuracy from `50%` (`2/4`) to `100%` (`4/4`).
- **Why More Prompt Instructions Can Still Regress Other Metrics:** On a small 1.5B model (`qwen2.5:1.5b`), adding 6 few-shot examples where most had `"arguments": {}` biased the model toward `"arguments": {}` even when explicit `YYYY-MM-DD` dates were present.
- **Date Extraction vs. Tool Selection:** Picking the right tool (`get_market_regime`) is a semantic classification task; copying an explicit `YYYY-MM-DD` date is a deterministic string-extraction task (where Python regex is far more reliable than a 1.5B LLM).
- **Limitations of a 14-Question Dataset:** With `N=14`, each single question shifts accuracy by `7.1%`, so small-sample experiments are useful for spotting failure modes rather than proving statistical optimality.

## 2. Actual Before/After Controlled Comparison (`qwen2.5:1.5b`, `temp=0`, JSON mode)

| Metric | Baseline (Part 1) | Updated (Part 2) |
|---|---:|---:|
| Valid JSON responses | `14/14` | `14/14` |
| Correct tool selections | `12/14 (85.71%)` | `12/14 (85.71%)` |
| `get_market_regime` accuracy | `2/4 (50.0%)` | **`4/4 (100.0%)`** |
| `get_signal_summary` accuracy | `4/4 (100.0%)` | `3/4 (75.0%)` |
| `get_data_freshness` accuracy | `3/3 (100.0%)` | `3/3 (100.0%)` |
| Exact argument matches | `12/14 (85.71%)` | `8/14 (57.14%)` |
| Ambiguous handling | `3/3` | `2/3` |
| Average latency | `4.44s` | `4.83s` |

---

# Lesson 6 Part 3 — Hybrid AI Tool Selection & Deterministic Argument Extraction

## 1. Hybrid Architecture & Precedence
```text
  User Question
       │
       ├──► Qwen Planner (intent + selected_tools)
       │
       └──► Python extract_explicit_date(question)
                 ├── INVALID / CONFLICTING / UNSUPPORTED_RELATIVE ──► REJECT proposal
                 ├── VALID (YYYY-MM-DD) ────────────────────────────► Overrides AI date
                 └── NOT_PRESENT ───────────────────────────────────► Drops any AI-invented date
                 │
                 ▼
            validate_multi_tool_consistency + ResearchToolRegistry.validate_args (strict_calendar=True)
                 │
                 ▼
            Permission Gate (APPROVED / REJECTED)
```

- **Supported date formats:** `YYYY-MM-DD`, `DD Month YYYY` (e.g. `15 December 2026`), `Month DD, YYYY` (e.g. `December 15, 2026`), with strict `datetime(y, m, d)` calendar validation.
- **Unsupported / rejected:** Impossible calendar dates (`2026-02-30`, `2025-02-29`), multiple conflicting dates (`2026-12-14` and `2026-12-15`), and relative expressions (`today`, `yesterday`, `last Friday`).

## 2. Three-Way Comparison (`qwen2.5:1.5b`, 14 Questions)

| Metric | Part 1 (Zero-Shot) | Part 2 (Few-Shot) | Part 3 (Hybrid) |
|---|---:|---:|---:|
| Valid JSON rate | `14/14` | `14/14` | `14/14 (100%)` |
| Tool-selection accuracy | `12/14 (85.71%)` | `12/14 (85.71%)` | **`13/14 (92.86%)`** |
| Explicit-date extraction | `12/14` (by AI) | `8/14` (by AI) | **`14/14 (100%)`** (by Python) |
| Exact argument accuracy | `12/14 (85.71%)` | `8/14 (57.14%)` | **`13/14 (92.86%)`** |
| Multi-tool flag consistency | Not checked | `13/14` | `13/14` (1 flagged) |
| Average latency | `4.44s` | `4.83s` | `4.45s` |

---

# Lesson 7 — Bounded Multi-Tool Orchestration (Learning Guide)

## 1. Architecture Diagram
```text
  User Question
       │
       ▼
  plan_multi_tool_request (Qwen: proposes 1-2 tools in JSON)
       │
       ▼
  validate_multi_tool_plan (Python Gate: schema, allow-list, no duplicates, <=2 tools, strict date, flags)
       ├── INVALID / >2 TOOLS / AMBIGUOUS ──► REJECTED (0 tools executed)
       ▼ APPROVED
  execute_multi_tool_plan (Sequential, max 2 calls, no retries, no recursion)
       │  SUCCESS / PARTIAL_SUCCESS / FAILED
       ▼
  aggregate_multi_tool_evidence (preserves each tool's status, result, empty vs failed, missing_data)
       │
       ▼
  Qwen Synthesis ──► evaluate_multi_tool_synthesis ──► render_multi_tool_response
```

## 2. Core Concepts
- **Tool Selection vs. Planning vs. Execution vs. Orchestration:**
  - *Tool selection:* Choosing which tool(s) match the question.
  - *Tool planning:* Ordering 1–2 tools with per-tool arguments and reasons.
  - *Tool execution:* Running the approved Python handlers sequentially.
  - *Orchestration:* Coordinating the full lifecycle (Plan → Validate → Execute → Aggregate → Synthesize → Evaluate → Render) under strict bounds (`MAX_ORCHESTRATION_TOOLS = 2`, no recursion, no parallel execution).
- **Failure Handling & Statuses:** `SUCCESS` (all planned tools succeeded), `PARTIAL_SUCCESS` (1 of 2 succeeded, 1 failed), `FAILED` (all failed), `REJECTED` (plan invalid; 0 executed).
- **Evidence Aggregation:** Keeps each tool's output under its own key, distinguishes `is_empty_result` (valid 0-signal day) from `FAILED` or `missing_data`, and never overwrites one tool with another.

---

# Lesson 8 — Intent Verification & Requirement Coverage Validation (Learning Guide)

## 1. Architecture Flow
```text
  User Question
       │
       ├──► Qwen Planner (flat 4-field JSON proposal)
       │
       └──► Python extract_required_tools(question)
                 │ extracts supported capabilities, negation, ambiguity, >2 count
                 ▼
            validate_requirement_coverage(question, proposed_tools)
                 ├── MISSING / UNEXPECTED / DUPLICATE / AMBIGUOUS / >2 ──► REJECTED (0 executed)
                 ▼ COVERAGE_APPROVED
            execute_multi_tool_plan (max 2 sequential tools) ──► Aggregate ──► Synthesize ──► Render
```

## 2. Safeguards Added
- **Semantic completeness beyond valid JSON:** Even when Qwen outputs valid flat JSON (e.g. selecting 2 of 3 asked capabilities), Python compares independent requirement extraction against Qwen's proposal and blocks execution with `REJECTED_INCOMPLETE_COVERAGE` or `REJECTED_EXCEEDS_MAX_TOOLS`.
- **Negation & Ambiguity:** Explicit exclusions (`but don't check data freshness`) are placed in `negated_tools` and kept out of `required_tools`; ambiguous negation scopes and vague prompts (`Check everything.`, `Analyse the market.`) trigger clarification rather than guessing.
- **No silent truncation:** 3-tool questions cannot be quietly narrowed to 2 executed tools or overridden by planner flags.

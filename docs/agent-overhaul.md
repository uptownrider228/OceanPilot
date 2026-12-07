# OceanPilot — Agent Architecture Overhaul

## Observed defects, not hypotheses

Rollback baseline: `430f9766e38f909363a9d6af74d9c3156a975a46` (`oceanpilot-agent-overhaul-base`).
The prior web runtime selected a canonical route in a separate model phase, intersected it with
heuristic local/transport gates, and could stop after the first local missing-field result. Its
normal successful exit discarded the answer returned by Qwen and concatenated tool-derived
paragraphs from `render_canonical()`. The HTTP projector then offered every component inferred
from the tool types. This turned valid recovery attempts or supporting lookups into visible
contradictions, expanded simple counts into lists, and blurred which evidence answered a question.

Examples from the **live Qwen baseline**, using independent synthetic data:

- D14: invoice query returned the correct SKU and quantity; the provider's prose was replaced
  by raw records including file and row references.
- D20: native reconciliation returned the correct conflicting values; the final render added
  an unrelated raw records result.
- D22: a deliberately injected transient read fault was followed by a successful aggregate
  equal to 3. The old final text still led with “No verified result is available”.
- A projection limited to SKU/quantity produced a product card with missing contract/store.
  Those values existed on precisely the same verified rows, but never reached the renderer.

## Web runtime after the change

1. Bind the request to a visitor, current data-source generation and independently scoped session.
   When needed, the model asks the source-inspection tool for capability metadata from that
   turn's snapshot. There is no ambient source state injected into casual chats.
2. Give the selected model the latest user message, bounded context, workspace capabilities and
   native, read-only tool schemas. A normal conversational answer does not need a logistics tool.
   A previously verified filter can resolve a follow-up; prior answers, ETA and records are not
   re-used as fresh evidence. Changes to the import generation invalidate old scopes.
3. Execute only registered/validated calls with deadlines, round and call budgets. Schema errors,
   missing fields, empty fields, ambiguity, conflicts, no match and execution errors are distinct.
   The model can retry or switch tools; other useful observations are not dropped on an error.
   Request-specific external calls use explicitly supplied public Sandbox numbers or numbers
   returned by scoped tools. Ambiguous imported container/voyage relations are not automatically
   queried. An explicit local-only restriction vetoes external dispatch. Writes keep the independent
   existing intent and per-record permission check. The existing per-turn Safecube cache still deduplicates actual upstream requests.
4. Give the model compact typed evidence. The private snapshot—not original rows, source headers,
   credentials, or raw HTTP responses—backs the user-visible response and components.
5. The model writes a relevant answer with fact references and requests only relevant components.
   The backend fills references with original deterministic values, validates view bindings, and
   checks the draft against evidence. It accepts unchanged evidence-backed literals as well as
   resolved fact references. A proposal may follow a provider preamble; only the verified proposal
   is used, and no extra prose is appended. A rejected draft gets one correction opportunity, not a
   fallback dump of primary rows. The final semantic review is probabilistic; it does not replace
   deterministic aggregation or make every free-text implication provably true.
6. HTTP sends only requested, supported projections. Generic record and conflict tables keep
   provenance under disclosure. Product display copies only approved columns from the same exact
   filtered rows and page. No model-provided row data, coordinates or ETA become card content.

The default web backend uses this runtime. Older execution paths are retained as baseline and
Terminal CLI compatibility rather than being called by the normal browser flow. Existing
permissions, feature flags and local explicit-edit policy are preserved; Feishu stays disabled
by default. There are no new dependencies, external data providers or deployment requirements.

## Reproducing the paired evaluation

Use the baseline checkout at the tag above and the candidate checkout of this change. From the
candidate root run `evaluation/evaluate_overhaul.py` for each checkout with `--project`,
`--version`, `--output`, and `--live --suite paired`. For fixture checks with zero Qwen requests,
use `--prepare-only` instead of `--live`. Each run must use the configured Qwen3.8 Flash profile.
The runner verifies credentials without printing them, imports only generated synthetic CSV/XLSX
fixtures into temporary visitor profiles, forbids Safecube external traffic and disables Feishu.
Two injected read errors test behavior against a real model but simulated faults. Browser smoke
in `frontend/tests/overhaul-chat.mjs` separately checks genuine Safecube Sandbox using a public
sample and operates on an isolated, synthetic test workspace.

The paired corpus has 58 turns in 20 independent scenarios. Development and holdout manifests are
versioned separately; the holdout is not used for tuning. The runner records raw provider drafts
for these **synthetic-only** cases, validated user text, selected views, native tool calls, exact
outcomes, token counts and timing. Draft capture is not enabled in the production application.
Strict success requires the expected tool class, deterministic fixture evidence, a relevant and
concise answer, and the specified view behavior. “Business fact/evidence error” includes an omitted
expected fact or invalid evidence, and is not synonymous with inventing a fact; unsupported
identifiers/dates are separately counted. Provider calls and latency are measured, not estimated.

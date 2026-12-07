# OceanPilot

**International ocean freight assistant · v1.0.0 MVP**

OceanPilot helps a logistics coordinator answer two different questions in one conversation: **what did we ship?** and **what does the carrier report about that container?** The first answer comes from the visitor’s selected worksheets; the second comes from **Safecube Sandbox**, not a production carrier feed.

![OceanPilot desktop home](docs/images/home.png)

## Why it exists

Shipment ledgers are often maintained by SKU, while carrier events and ETA revisions are keyed by container. One contract can span several boxes; one box can contain goods for several stores. Asking a colleague for a store’s ETA can mean finding the right sheet, resolving the box, checking its destination and deciding which date is relevant. OceanPilot lets the model coordinate those steps while Python handles identifiers, arithmetic and joins.

## Try the MVP

**Live demo:** no public deployment is active. Run the local demo below. An interviewer can use synthetic data without connecting an enterprise account.

1. Start the two processes below; open **Data Sources → Sandbox demo** and enable the demo in your own browser workspace.
2. Ask **“Which containers are in my tracker?”**, then **“Which of those has item details?”** Demo data intentionally does not assign products to every container.
3. With an authorized Sandbox key, ask **“Show the transport events and latest available ETA for ZZZZ0000000.”** A missing ETA or AIS position is a valid result.
4. To try import instead, turn off demo mode and upload the two [synthetic example CSVs](examples/). Assign the ledger and tracker separately. Either table can also be used alone.

### Screenshots

![Example timeline, map and provenance controls in the browser](docs/images/sandbox-evidence.png)

The second screenshot uses an explicit **UI test fixture**. It illustrates presentation, not a live ship position or an actual business event.

## Features and data boundaries

| Workflow | What OceanPilot does |
|---|---|
| Business records | Imports XLSX or CSV, previews worksheets, maps bilingual headers, preserves text identifiers and separates contract/invoice fields. Replace, remove, or export a derived version without overwriting the original. |
| Cross-sheet investigation | Groups by store, contract, SKU and container; distinguishes an absent column, a blank value, conflicts and inconclusive links. Displaying a container inventory does not subscribe every container to monitoring. |
| External tracking | Normalizes Sandbox carrier events, actual versus estimated times, AIS vessel observations and reference routes. No global live-vessel lookup. |
| Schedule monitoring | Saves local ETA observations; compares compatible voyages and destinations. Manual refresh is separate from the optional polling process. |
| Conversation | Supports English and Chinese, follow-ups, general questions without tools and workspace-specific queries with native tool calls. |

## System and tool-calling architecture

```text
React / TypeScript browser ── same-origin local proxy ── FastAPI
                                                        │
                           browser profile → session → native agent loop
                                                        │
                                approved model ↔ tool calls / evidence
                                                  ├─ Python query engine → selected sheets
                                                  └─ tracking tools → Safecube Sandbox
                                                        │
                                      answer + typed, source-backed UI blocks
```

- **Model:** OpenAI-compatible Chat Completions via the Python SDK; default configuration targets Qwen3.8 Flash. A configured model must pass a tool-call probe before use. Model credentials and allowed endpoints are operator-controlled.
- **Execution:** The model can answer directly, inspect the current workspace, call multiple tools and synthesize an answer. Python executes bounded, schema-checked operations; no arbitrary code or SQL execution. Tables, maps, timelines and source metadata come from structured results, not coordinates invented by the model.
- **Data:** Each browser profile has a separate file-backed source catalog. Source revisions invalidate obsolete workspace context. Conversations live in backend memory. External transport data is always labelled Sandbox; online Feishu access is off.
- **Stack:** Python, FastAPI, Uvicorn, Pydantic, openpyxl, React, TypeScript, Vite and Leaflet. No database, hosted identity service or agent framework is required.

## Installation and configuration

From the repository root, with **Python 3.12**, **Node 24** and **pnpm 11.25.0** (the version in the frontend manifest):

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env              # first install only; do not overwrite an existing key file
chmod 600 .env
```

Set **LLM_API_KEY** on the backend for chat, and **SAFECUBE_API_KEY** for external Sandbox queries. The template includes the model, model ID, provider, HTTPS base URL and provider options. Optional additional models belong in the ignored local model catalog, not in client code. Never put keys in a Vite variable. Browser uploads and their tool results may be sent to the configured model when you ask about them; use synthetic data for demonstrations.

**Terminal 1 — backend**

```sh
.venv/bin/python run_backend.py --port 8001
```

**Terminal 2 — frontend** (from the same repository root)

```sh
cd frontend
pnpm install --frozen-lockfile
OCEANPILOT_BACKEND_PORT=8001 pnpm dev
```

Open <http://127.0.0.1:5173>. <http://127.0.0.1:8001/health> reports configuration readiness, **not** provider authorization. For a local production-build preview, run `pnpm build` and then `OCEANPILOT_BACKEND_PORT=8001 pnpm preview` **instead of** `pnpm dev`.

## Testing and evaluation

```sh
.venv/bin/python -m unittest discover -s tests
cd frontend
pnpm build
node --test tests/map-geometry.test.mjs
```

The public checkout skips one opt-in import test unless a separately supplied workbook is present. Other import tests generate independent synthetic sheets. See the [release test report](docs/RELEASE-CHECK.md) and [native agent design](docs/agent-autonomy.md). Historical model evaluations in [evaluation/](evaluation/) are research artifacts; old baseline hashes refer to private development history and are not release tags. Live model evaluations incur provider usage and are not part of the default suite.

## Known limitations & operations

This MVP is a **trusted local tool**, not an authenticated enterprise multi-tenant service. Do not expose the Vite server or remove the loopback/origin checks to publish it. A browser cookie identifies a visitor, not a person. Chat history is lost on restart; local files require an operator retention policy. Model answers can be wrong even when tool data is correct. No production tracking service is bundled or implied.

See [deployment, costs and maintenance](docs/OPERATIONS.md) and the [MVP release notes](docs/RELEASE.md).

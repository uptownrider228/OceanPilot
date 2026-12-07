# Release validation — v1.0.0 MVP

Run on macOS ARM64, Python 3.12.7, Node 24.23.0, pnpm 11.25.0. Clean checkout, new virtual environment, frozen frontend lockfile, separate visitor directory and loopback test ports. No developer credentials or existing visitor state were copied into the test instance.

| Release check | Result |
|---|---|
| Python dependency installation and pip check | Passed in a fresh venv. Updated the bootstrap installer to pip 26.3 after an advisory check flagged the old bundled pip; no application packages were changed. |
| Python unittest discovery | **348 passed**, including the optional original-workbook regression supplied privately at test time. The original spreadsheet is not part of the distribution. Without it, one test skips by design. |
| Frontend clean install, TypeScript and Vite production build | Passed with pnpm’s frozen lockfile. Production preview successfully forwarded health requests to an isolated FastAPI process. |
| Map geometry | **4 passed**: date-line crossing, missing points, distinct observation sources and no fabricated AIS positions. |
| Real Chrome and local FastAPI | Workbook discovery, multiple sheets, CSV, mapping, original preservation, failed/successful replacement, export, removal and separate browser visitors passed. No live carrier or paid inference in this run. |
| Browser presentation tests | Navigation at 320/390/768/1024/1280 px, draft continuity, bilingual UI and language persistence, brand assets, hero playback and reduced motion passed. Some browser tests use mocked API responses. |
| Synthetic permission UI | Passed with mocked ownership and cancellation; zero Feishu writes. Feishu is disabled by default. |
| Dependency advisories | pip-audit: no known findings after upgrading the test installer. pnpm audit: zero reported advisories for the resolved tree, including development dependencies. Point-in-time results, not a guarantee. |
| Included examples | Both CSV files parsed and mapped. Two item rows, two distinct SKU strings (leading zeros preserved), one container in the ledger; two containers in the tracker. |

**Non-green historical check:** the Phase 07B file browser script stops waiting for the former “Shipment Ledger / Not connected” card. Its later assertions require a store column and expect a SKU-only source with known containers to produce an empty shipment list. Both are superseded by Phase 07D. This is not reported as a pass. The current core-workbooks browser suite and current data/query tests exercise the supported behavior; the application was not changed to satisfy an obsolete contract.

**Not release evidence:** historical live benchmarks, legacy CLI/Feishu integration scripts and scenarios requiring a paid model or a live carrier. No fresh Qwen or Safecube request, cloud cold-start measurement, public tenant-isolation certification or public cost-control test was performed for this release. Health confirms model configuration, not upstream authorization.

## Publication boundary

The public history starts at the release snapshot. No development branches, author history, access tokens, .env files, user workspaces, original workbooks, remote provider credentials, or private evaluation transcripts are included. The shipped carrier response fixtures represent official Sandbox scenarios, not production shipments. Strings deliberately shaped like fake secrets in redaction tests are test inputs. Sample CSVs are authored for this release. Screenshots were taken with empty/synthetic workspaces.

## Recheck before updating a hosted demo

Run unit discovery and the frozen frontend build, then test with two fresh browser profiles: select the synthetic demo in just one, confirm the other still has no data, create a chat and verify the other visitor cannot fetch its ID, run an authorized Sandbox query and check its label. Reject foreign origins, enforce an actual global cost stop and try exceeding it. Never treat a mock response as verification of that live path.

Git review covered all 11 reachable development commits (including local refs and reflogs) and separately the clean public tree. Gitleaks identified one generic-key finding in the old backend API test. It was a literal fixture for a nonexistent provider; the public version uses a per-run dummy value for that test. Independent exact-value comparison against configured secrets found no matches. Source inspection also found and removed developer-specific paths and overlapping contract/SKU/test-label literals. Pattern scans and synthetic fixtures are not a proof that arbitrary data is safe to publish.

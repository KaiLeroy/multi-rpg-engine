# Ironsworn: Starforged Digital — Project State

Date: 2026-12-11 | Phase: SF-001 implemented, acceptance pending review | Next after acceptance: SF-002.

## Established direction
- Persistent single-player text RPG with AI adjudication and official Starforged mechanics. Player agency, mechanical integrity, world persistence, minimal bookkeeping and complete playable increments are priorities.
- Central ChatGPT design conversation is the decision forum; GitHub is the intended durable source of truth for approved specifications, code and tests. Codex performs bounded implementation tasks.
- SF-001 development is based on GitHub main at `e2d3dee` in `KaiLeroy/multi-rpg-engine`.

## Decisions
- F1 approved: constrained AI GM (B).
- F2 agreed in principle: progressive generation (C) and dynamic object granularity explicitly approved; other representation principles provisional, not separately confirmed.
- F3 approved: gameplay loop, hybrid mechanical display (B).
- F4 approved: hybrid rules implementation (C).
- F5 approved: purpose-specific AI requests, structured proposals, bounded tools, provider independence.
- F6 approved: current state plus event journal, autosave and optional checkpoint/branch saves (C).
- F7 approved: local browser app, Python/FastAPI/SQLite/Pydantic/pytest, vanilla web frontend, modular monolith.
- F8 approved: small research-station first playable slice, The Silent Station (working title). Exact fixture, initial character and supported rules dependencies to be specified and verified later.

See `docs/DESIGN.md` for full decisions and `docs/ROADMAP.md` for gates. When this file is used outside the repo, the same files are available in the bootstrap bundle.

## Reference inventory
- Official rulebook PDF: digital edition updated December 2025. Asset cards PDF: updated January 2023. Official references govern discrepancies. PDFs remain in project sources; do not redistribute or commit them by default.
- Supplied Datasworn archive: `datasworn-main.zip`; SHA-256 `18fa9f25baccad8a0c35bf7a0fed51504af69133481aac26717ff71a8c5508c9`.
- Candidate source JSON: `datasworn-main/datasworn/starforged/starforged.json`; SHA-256 `b42678352dbe0f547fa8b89d8978690db0efd2985594332b8334dde2614b5ce5`. Prior inspection reported v0.0.10, 56 move records and 87 asset records; verify counts/schema/IDs during import. Package license in archive distinguishes CC BY 4.0 text/data from artwork with other restrictions. Retain attribution and verify license before distribution. Datasworn is not executable rules logic.

## Current gate and blockers
- SF-001 adds an installable Python 3.12 package, loopback FastAPI service, static health page, isolated SQLite smoke test and Linux/Windows GitHub Actions workflow. Acceptance is pending review.
- On Linux with Python 3.12.14, `python3.12 -m venv .venv`, `.venv/bin/python -m pip install -c constraints.txt '.[test]'` and `.venv/bin/python -m pip check` succeeded. `.venv/bin/python -m pytest` passed all 4 tests, with one Starlette/AnyIO deprecation warning. Tests covered both HTTP routes, SQLite persistence across connection close/reopen and repeatable initialization.
- A live Uvicorn smoke check on `127.0.0.1:8765` served the development page and returned HTTP 200 with `{"status":"ok"}` from `/health`. Executing the page script in Node with a stub DOM showed the healthy message against the live service and the failed message for simulated HTTP, payload, JSON parsing and network failures.
- Headless Chromium could not start due to the cloud machine's Chromium sandbox configuration. Browser rendering, manual PowerShell execution and remote CI were unverified in the local validation run.
- Rules coverage remains unimplemented. F2 details remain provisional. AI provider/model, scenario fixture and campaign database schema remain open.
- Next after accepted SF-001: SF-002 import pinned reference data, build source ID index and verify first rules subset. Provide supplied archive to implementation environment if required; do not substitute a newer snapshot silently.

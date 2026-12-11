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
- SF-001 adds the loopback FastAPI skeleton and isolated SQLite smoke test. The original skeleton was run locally by the user after installing Python 3.12. The revised setup uses uv and a committed lockfile for CPython 3.12–3.15.
- `Launch.bat` can provision user-scoped uv and Python, synchronize the locked app environment, verify the HTTP backend and then open the browser. Repeat launch reuses the environment. The launcher leaves campaign data and settings alone.
- Linux validation passed all four tests on Python 3.12.16, 3.13.18, 3.14.10 and 3.15.2. A non-editable runtime sync reused all installed packages offline and served both HTTP routes on loopback. GitHub Actions runs the four-minor matrix on Linux and Windows and checks Windows bootstrap and offline repeat startup without opening a browser.
- Physical double-click and default-browser opening remain pending desktop validation. The scheduled latest-stable probe is configured for use from the default branch. Review and acceptance remain pending in PR #1.
- Rules coverage remains unimplemented. F2 details remain provisional. AI provider/model, scenario fixture and campaign database schema remain open.
- Next after accepted SF-001: SF-002 import pinned reference data, build source ID index and verify first rules subset. Provide supplied archive to implementation environment if required; do not substitute a newer snapshot silently.

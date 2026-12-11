# Ironsworn: Starforged Digital — Project State

Date: 2026-12-11 | Phase: SF-006 implementation pending review | Proposed next task: core oracle RNG and fate foundations.

## Established direction
- Persistent single-player text RPG with AI adjudication and official Starforged mechanics. Player agency, mechanical integrity, world persistence, minimal bookkeeping and complete playable increments are priorities.
- Central ChatGPT design conversation is the decision forum; GitHub is the intended durable source of truth for approved specifications, code and tests. Codex performs bounded implementation tasks.
- SF-002 was accepted by the central design chat and merged in PR #2. SF-003 merged in PR #3 at `c80d902` and was independently reviewed and retrospectively accepted by the central design chat. No revert is required. SF-004 was accepted by the central design chat and merged in PR #4 at `3c55d16`. The central design chat accepted SF-005 and independently confirmed [CI run 48866783246](https://github.com/KaiLeroy/multi-rpg-engine/actions/runs/48866783246). SF-005 merged in PR #5 at `f47fe53`.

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
- Candidate source JSON: `datasworn-main/datasworn/starforged/starforged.json`; SHA-256 `b42678352dbe0f547fa8b89d8978690db0efd2985594332b8334dde2614b5ce5`. The supplied v0.0.10 JSON and schema match the documented hashes and upstream commit `e4dbbd92`. The data is CC BY 4.0. The upstream MIT declaration for the schema is verified, and the full MIT notice is outstanding. The schema remains in a verified, ignored local cache populated by setup, the Windows launcher or CI. See `data/datasworn/PROVENANCE.md`.

## Current gate and blockers
- SF-001 adds the loopback FastAPI skeleton and isolated SQLite smoke test. The original skeleton was run locally by the user after installing Python 3.12. The revised setup uses uv and a committed lockfile for CPython 3.12–3.15.
- `Launch.bat` can provision user-scoped uv and Python, synchronize the locked app environment, verify the HTTP backend and then open the browser. Repeat launch reuses the environment. The launcher leaves campaign data and settings alone.
- Linux validation passed all four tests on Python 3.12.16, 3.13.18, 3.14.10 and 3.15.2. A non-editable runtime sync reused all installed packages offline and served both HTTP routes on loopback. GitHub Actions runs the four-minor matrix on Linux and Windows and checks Windows bootstrap and offline repeat startup without opening a browser.
- Physical double-click and default-browser opening remain pending desktop validation. The scheduled latest-stable probe is configured for use from the default branch. SF-001 was accepted and merged in PR #1.
- SF-002 indexes 833 explicit IDs, including 56 standard moves in 12 categories, 12 nested asset moves, 87 assets in 6 collections, and 262 oracle tables across 14 top-level oracle collections. Lookup is read-only. Core oracle rows use explicit input and inclusive ranges.
- SF-002 passed all 25 tests on Linux with non-editable locked installs on CPython 3.12.16, 3.13.18, 3.14.10 and 3.15.2. A clean-cache fetch produced the expected schema hash, and its next run succeeded offline. The SF-002 Windows and Linux CI matrix and Windows launcher smoke test also passed.
- SF-003 adds a deterministic, immutable result for the basic action roll and match flag, plus an engine-owned dice source. The central design chat verified printed pp. 32–34 of the December 2025 rulebook. The official PDFs were unavailable in this workspace.
- SF-003 passed all 108 tests on Linux CPython 3.12.16, 3.13.18, 3.14.10 and 3.15.2 using locked non-editable installations. A reused uv cache initially held the SF-002 wheel. Adding `--reinstall-package starforged` to the locked sync rebuilt the local package before testing. The deterministic suite checks all 21,600 ordered dice cases across 36 base/add pairs.
- SF-004 adds pure momentum meter changes, negative action-die cancellation, burn preview and explicit finalization. The central design chat verified December 2025 printed pp. 35–38, 50–52 and 199. The official PDF was unavailable here. Changing applicable impact count clamps current momentum to a reduced maximum as an implementation invariant.
- SF-004 passed 194 tests each on Linux CPython 3.12.16, 3.13.18, 3.14.10 and 3.15.2 using `uv sync --locked --group test --no-editable` and offline pytest. A clean merged-main export reproduced the stale wheel on a source-only addition. With source-aware uv cache keys, locked offline sync rebuilt the local wheel for the new module and its subsequent edit, then reused it on unchanged sync. The lockfile and launcher commands are unchanged. [SF-004 CI run 48864967687](https://github.com/KaiLeroy/multi-rpg-engine/actions/runs/48864967687) passed the matrix, source-cache regression and Windows launcher checks.
- SF-005 adds immutable health, spirit and supply meters, explicit authorized personal and vehicle impact changes, and momentum limits derived from applicable impacts. The central design chat verified printed pp. 47–53 and relevant loss text on pp. 200–205. The official PDF was unavailable in this workspace. SF-005 follows p. 51 for Battered recovery while preserving the pinned Datasworn record.
- SF-005 passed all 227 tests on Linux CPython 3.12.16, 3.13.18, 3.14.10 and 3.15.2 after a locked non-editable sync with `uv sync --locked --group test --no-editable` and offline pytest. No dependency, launcher, CI or source-cache setting changes were needed.
- SF-006 adds immutable standard progress tracks, whole-unit mark and removal arithmetic, and ordinary two-d10 progress rolls. The [rules coverage](RULES_COVERAGE.md) records the central design chat’s source verification. Full progress moves, Lose Momentum cost routing, legacy and advancement, asset exceptions, and persistence remain pending.
- SF-006 passed all 459 tests on Linux CPython 3.12.16, 3.13.18, 3.14.10 and 3.15.2 after `uv sync --locked --group test --no-editable` and offline pytest. The deterministic suite checks 20,500 cases across every tick total, ordered challenge pair and rank. The launcher, dependencies, source cache and CI configuration are unchanged.
- Full suffer, recovery and threshold moves, asset-specific impacts, shared supply, move eligibility, consequences and durable choice persistence remain pending. F2 details remain provisional. AI provider/model, scenario fixture and campaign database schema remain open.
- Proposed next bounded task after SF-006 acceptance is core oracle RNG and fate resolution foundations. Integrated character and turn state and the first executable moves would follow, subject to central design review and verified dependencies.

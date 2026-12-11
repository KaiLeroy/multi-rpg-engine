# Ironsworn: Starforged Digital — Project State

Date: 2026-12-11 | Phase: development initialization | Next task: SF-001 repository bootstrap.

## Established direction
- Persistent single-player text RPG with AI adjudication and official Starforged mechanics. Player agency, mechanical integrity, world persistence, minimal bookkeeping and complete playable increments are priorities.
- Central ChatGPT design conversation is the decision forum; GitHub is the intended durable source of truth for approved specifications, code and tests. Codex performs bounded implementation tasks.
- User reports GitHub repository created and Codex connected. Repository identity, contents and connection are not independently verified here. No implementation or remote commits verified.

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
- Foundation design complete for proceeding; F2 remaining details provisional. No complete rules audit or implementation/tests performed.
- SF-001: bootstrap minimal local app and test infrastructure. No live AI or game rules in this task. Documentation prepared locally, not yet in repository.
- Exact repo contents and execution environment unknown until Codex inspects them. Exact Python/dependency versions delegated to bootstrap within approved stack. AI provider/model, scenario fixture, database domain schema and full rule coverage remain open.
- Next after accepted SF-001: SF-002 import pinned reference data, build source ID index and verify first rules subset. Provide supplied archive to implementation environment if required; do not substitute a newer snapshot silently.

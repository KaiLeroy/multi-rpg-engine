# Starforged Digital — Roadmap

Implement one bounded task at a time. Each milestone is a gate, not a claim of completion.

## Roadmap and acceptance gates
0. Charter and setup: scope and technical stack approved; repository created and Codex connected per user report. Bootstrap docs, local web/API, test database and baseline tests. Gate: clean checkout launches with the Windows bootstrap or documented Unix uv commands, the Linux and Windows Python 3.12–3.15 matrix passes, the local health UI works, and the test database reloads without credentials.
1. Reference import: pin Datasworn, validate schema, index IDs, establish rule coverage matrix and official-rule reconciliation process. Gate: sample lookups and oracle table boundary tests pass.
2. Rules kernel: implement action/progress/oracle/no-roll handling, momentum, impacts, meters, progress and relevant effects. Gate: deterministic tests for ties, caps, negative momentum, burns, matches, progress and pending decisions.
3. Persistence and controller: character, entities, locations, facts, vows, progress, events, legal actions, pending state; atomic commits and save/load. Gate: interrupted and resumed turns preserve exact rolls and state.
4. First move slice: adventure moves (Face Danger, Secure an Advantage, Gather Information, Check Your Gear, Compel as needed), relevant suffer/recovery/fate moves and official threshold dependencies; one selected asset; vow initiation/milestone/resolution as scenario requires. Gate: complete fixed scenario with scripted GM/mock AI, all reachable branches implemented or clearly blocked in debug mode, no invented rules.
5. AI integration: intent classification, fiction adjudication, move/asset eligibility proposal, oracle interpretation, contextual price proposal, narration after commit. Gate: malformed responses, unsupported moves, duplicate requests and contradictions tested; no mechanical mutation from raw model text.
6. Playable interface: free-text actions, suggested actions, pending choices, character/vow panel, readable mechanical log, save/resume, debug inspection. Gate: player completes a short research-station investigation and data-recovery scenario without manually rolling, tracking stats or inventing consequences, including revisiting an entity after restart.
7. Regression/playtesting: long sessions, stale context, different tactics, repeated actions, AI cost/latency, save reliability. Gate: observed issues logged and corrected or explicitly accepted before adding scope.
8. Expand coverage in playable slices: campaign creation and truths, travel/exploration, combat, connections and bonds, legacy/advancement, remaining assets, moves, clocks and oracles. Exact order can change according to playtest needs; each increment needs official-rule tests and playable integration.
9. Packaging and polish: import/export, backups, migrations, privacy, error recovery, accessibility, attribution and distribution licensing. Gate: reliable install and resume, coverage/limitations documented.


Current task is [SF-019 — Setup fixes, durable local configuration and ZIP-compatible updater](tasks/SF-019.md). After review, install this milestone once from ZIP, import an existing campaign, verify remembered credentials across restart, and try the explicit OpenRouter probe. Then play The Silent Station and evaluate contextual plausibility, variety, unexpected interactions and enjoyment before expanding mechanics.

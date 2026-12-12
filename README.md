# multi-rpg-engine

An engine to play multiple RPGs with AI as a game master. The Starforged development skeleton serves a local health page and exercises SQLite in tests. Running it needs no API credentials.


## Open campaign alpha

Launch as usual and configure a live AI provider in **AI settings**. Enter a new save name and select **New campaign**. Review the suggested official truths, enter a character background and vows, assign the scores, and choose three paths. The provided setup is provisional where the pinned archive does not establish the full character-creation procedure. The initial save includes the Starship and a source-rolled launch situation. Use ordinary language to look around, approach a person or investigate a nearby place. **Resume** opens the same save by name. **Silent Station demo** opens the scripted regression scenario.

Try a first observation, an unexpected use of an object, a route to a new location, a vow based on the emerging fiction, and a fight if it fits. Close and reopen a campaign to check that choices and dice persist. **Browse rules** shows exact source IDs and scoped coverage. **Roll and checkpoint details** includes the recorded alpha roll, source and experimental flag. An unresolved branch remains visible. A provider failure can be retried from the saved input.

Open saves are under `saves/open-campaigns/` inside the configured data root. Older versions can continue their own fixture saves. They cannot open the new campaign format. The SF-022 updater includes open saves in activation backups. A stable launcher from an older ZIP still uses the older backup helper, which only covers legacy saves. Keep your regular independent data backup if you continue using that launcher.

This build supports selected branches. It has no complete force, vehicle, companion or asset rules, and some weak hits, misses or required costs remain outstanding. Its open campaigns require a live provider. Automated tests use a simulated provider. See the coverage inventory and draft review for verified behavior and limits.


## Windows quick start

1. Clone or extract the complete repository to a folder you can write to.
2. Double-click **Launch.bat**. Keep the launcher window open while using the app.

The first launch needs internet access. The launcher reuses uv 0.13.9 or newer if available. Otherwise it downloads the versioned installer from Astral's official GitHub release, verifies its SHA-256 checksum and installs uv under your user profile without changing PATH. uv finds a compatible CPython or downloads a managed copy, creates `.venv` and installs the locked runtime dependencies. This requires no administrator privileges, manual Python install or pip commands on a standard Windows setup. The launcher uses a process-scoped PowerShell execution policy and respects restrictions enforced by your organization.

Once the backend is healthy, the launcher opens <http://127.0.0.1:8765/> in your default browser. Subsequent launches reuse the environment and cache. Launching does not fetch application code, regenerate the lockfile or upgrade locked dependencies. The launcher writes only its environment, tools, cache and diagnostic logs. Keep saves and settings outside `.venv`, which uv manages.

## Unix shell and development

Install uv 0.13.9 or newer using the [official docs](https://docs.astral.sh/uv/getting-started/installation/), then run from the repository root:

```sh
uv sync --locked --no-default-groups
uv run --no-sync python scripts/fetch_reference_schema.py
uv run --no-sync uvicorn starforged.web:app --host 127.0.0.1 --port 8765
```

These commands also work in PowerShell with uv on PATH. Open <http://127.0.0.1:8765/> after Uvicorn reports startup. To test on a particular supported Python version, run:

```sh
uv sync --locked --python 3.15 --group test --no-editable --no-build-package pydantic-core
uv run --no-sync python scripts/fetch_reference_schema.py
uv run --no-sync pytest
```

CPython 3.12, 3.13, 3.14 and 3.15 are included in the Linux and Windows test matrix. A separate monthly and manually triggered workflow probes the latest stable Python. A passing probe for a new minor is evidence for a follow-up review of the supported range and committed lock.

## Verify, stop and troubleshoot

The page says **Starforged development skeleton** and should report **Backend is healthy.** The [health endpoint](http://127.0.0.1:8765/health) returns HTTP 200 with `{"status":"ok"}`. SQLite verification runs separately in pytest using temporary files.

Press **Ctrl+C** in the launcher or server terminal to stop the app. If port 8765 is occupied, stop the other instance if you started it. On Windows, open `%LOCALAPPDATA%\Starforged\logs` to find the matching launch, setup, sync and server logs by run ID. If the first setup fails, check access to GitHub and PyPI and confirm the checkout folder is writable. If the browser fails to open after a healthy launch, open the local URL manually. Run `Launch.bat --check` from a terminal to verify setup and backend health without opening a browser or leaving a server running.

## Keep data across installs and update a Windows ZIP

Campaigns and non-secret AI settings live in the per-user data root, independent of the ZIP folder. The defaults are `%LOCALAPPDATA%\Starforged` on Windows and `$XDG_DATA_HOME/starforged` or `~/.local/share/starforged` on Linux. The subpaths are `saves/` and `settings/ai.json`. Set `STARFORGED_DATA_ROOT` to an absolute path to override the root, or use `STARFORGED_SAVE_DIR` and `STARFORGED_AI_SETTINGS_FILE` for individual paths. Keep overrides consistent across versions. Use one server at a time per root.

To move from an older Windows ZIP, stop its server and manually extract this milestone to a new folder. Keep the old folder until you verify the import. Open **Update.bat**, choose **Import from a previous ZIP folder**, and enter the old folder path. The importer validates and copies compatible SQLite saves and AI settings. Existing files and source files are retained. An existing settings file takes precedence. On a campaign name collision, import again and enter a mapping such as `old-campaign=imported-campaign` at the rename prompt. Successfully imported source paths are tracked so retries do not duplicate them. On Linux, update the source manually and use `uv run --no-sync python -m starforged.updater --import-from "/absolute/path/to/old-folder"` from the new install after stopping the server.

Keep this milestone’s **Launch.bat** and **Update.bat** as the stable entry points. A ZIP without embedded provenance initially shows an unknown version and requires your confirmation for its first verified update. By default, the launcher checks for updates and asks before installing. Use **Update.bat** to check manually, turn launch checks off, or opt in to automatic installation after the first verified update. `UV_OFFLINE=1` skips online checks. A declined or failed candidate can be retried manually. `Launch.bat --check` checks local bootstrap and health without contacting the updater or accessing live campaign state.

The updater trusts the official GitHub repository, its main-branch maintainers and HTTPS transport. It checks the exact main commit against that commit’s successful **Tests** workflow on main, then downloads the commit-pinned archive from GitHub. The archive has no independent release signature. The candidate gets its own code folder and locked environment. It must pass an isolated launcher health check before activation. The previous code stays in place and activation keeps a local copy of compatible saves and non-secret settings under the candidate’s `before-activation/` directory. The encrypted key stays in the per-user data root, outside those copies.

For recovery, close the app and select **Roll back code** in **Update.bat**. This switches the code pointer and keeps the current campaigns. If the older code cannot read a newer save format, use a separate restore copy of a compatible backup. Keep the live campaign file and its newer progress intact. Failed updates keep the prior code active. Launcher logs are under `%LOCALAPPDATA%\Starforged\logs`, and candidate check logs are in the version directory. Update errors are recorded in `update-errors.log` in the user data root.

## Stack and boundaries

FastAPI and Pydantic provide the typed HTTP boundary. Uvicorn runs the local ASGI app. SQLite comes from Python's standard library. pytest and HTTPX2 cover the SQLite check and in-process HTTP tests. `uv.lock` records resolved dependency versions and artifact hashes. The build backend is pinned in `pyproject.toml`. Dependency updates require an explicit lockfile change and matrix validation.

The `web` module serves the API and a bundled vanilla HTML page. The `persistence` module only exercises SQLite initialization and reload with a caller-supplied scratch file. Future rules will resolve mechanics independently, world code will manage domain facts, the controller will orchestrate actions, persistence will own atomic commits, and the AI adapter will return validated proposals. See [Design](docs/DESIGN.md) for the approved boundaries.

## Pinned reference data

The Python reference interface loads the exact Datasworn 0.0.10 data from a local directory. The launcher and setup command automatically obtain the schema, verify its SHA-256 and cache it in the ignored `data/datasworn/datasworn.schema.json` path. They verify and reuse the cached copy on subsequent runs, including offline. The schema remains local pending the upstream MIT notice. The [provenance and licensing record](data/datasworn/PROVENANCE.md) describes both inputs.

The installed Python module accepts an explicit directory, so callers outside the checkout can pass its absolute path. Both inputs are hash-checked and validated offline with the locked Draft 7 `jsonschema` validator.

```python
from pathlib import Path

from starforged.rules.reference import ReferenceRepository

reference = ReferenceRepository(Path("data/datasworn"))
move = reference.get("starforged/moves/adventure/face_danger", expected_type="move")
row = reference.oracle_row("starforged/oracles/core/action", 1)
```

The interface returns immutable reference records. Explicit roll lookup supports only Action, Theme, Descriptor and Focus. The HTTP skeleton serves the same routes independently of reference lookup.

## Basic action-roll API

```python
from starforged.rules.action_roll import resolve_action_roll, roll_action

result = resolve_action_roll(
    action_die=4, challenge_die_1=3, challenge_die_2=6, base_value=2
)
fresh_roll = roll_action(base_value=2)
```

Both functions return an immutable result with the dice, base value, adds, uncapped total, capped score, ordered challenge comparisons, outcome and match flag. Callers supply an already-authorized base value and adds. `roll_action` draws one d6 and two d10s. Engine tests can pass a deterministic `dice_source(sides)`. The API covers ordinary calculation only. Momentum, asset effects, rerolls and move consequences are outside SF-003.

## Momentum API

```python
from starforged.rules.action_roll import resolve_action_roll
from starforged.rules.momentum import Momentum, evaluate_momentum, finalize_momentum_roll

state = Momentum(current=8, applicable_impacts=1)
ordinary = resolve_action_roll(
    action_die=4, challenge_die_1=5, challenge_die_2=7, base_value=2
)
pending = evaluate_momentum(ordinary, state)
# After the player's explicit choice, and only if pending.burn_preview is available:
final = finalize_momentum_roll(pending, burn=True)
```

The pending result preserves the original roll and reports the effective action die, capped and uncapped totals, outcome and burn preview. A cancelled die is observable through `action_die_cancelled`. Pass `burn=False` to decline and keep the meter. An accepted burn returns the reset meter before any subsequent gains. Callers supply the applicable impact count, including vehicle context, and handle any `unfulfilled_loss` returned by `Momentum.lose`. Changing the count clamps momentum to a reduced maximum as a state invariant. Asset effects, downstream costs and persistence remain separate.

The launcher and developer sync commands share uv cache keys for the local package's source and HTML. A source edit refreshes the local wheel at the same version. An unchanged checkout keeps its cached wheel and locked dependencies.

## Condition meters and standard impacts

```python
from dataclasses import replace

from starforged.rules.conditions import ConditionContext, Conditions, Meter
from starforged.rules.momentum import Momentum

context = ConditionContext(Conditions(supply=2), Momentum(current=10))
change = context.personal.sacrifice_resources(3, authorized=True)
context = replace(context, personal=change.state)
# Supply is 0, Unprepared is marked, and 1 point of loss remains unresolved.
# Momentum maximum is now 9, so current momentum is clamped to 9.
health_for_authorized_roll = context.personal.value(Meter.HEALTH)
```

`Conditions` is an immutable fixture with full meters by default. `gain` reports any blocking impact before a caller applies costs. `lose` returns the signed meter change and unapplied loss for health and spirit. Authorized supply loss uses `sacrifice_resources` and marks Unprepared when it reduces positive supply to zero. Initial excess supply loss remains unapplied. For later losses while Unprepared, `alternate_suffer_cost` identifies how much of `unapplied_loss` the caller must route to another suffer move. Neither operation resolves the cost downstream.

Use `mark` and `clear` with caller-supplied authorization. Recovery must clear the blocking impact before gaining its meter. Burdens also require a stable quest reference and a matching authorized resolution to clear. Permanent effects cannot be cleared through this API. These arguments represent authorization from a future handler.

A `VehicleCondition` records its own identity, authorized maximum integrity and troubles. Supply the vehicle fixtures and current occupied or piloted vehicle ID to `ConditionContext`. Replacing the personal state, vehicle fixtures or current vehicle recomputes momentum limits from the applicable standard impacts. Its count limit covers the ten named slots. Asset-specific impacts, shared supply and complete suffer, recovery and threshold moves are deferred.

## Standard progress tracks and rolls

```python
from starforged.rules.progress import ProgressTrack, Rank, resolve_progress_roll

track = ProgressTrack(Rank.EXTREME)
change = track.mark(3)
result = resolve_progress_roll(change.track, challenge_die_1=1, challenge_die_2=2)
# Six ticks fill one box and leave two partial ticks. The score of one ties the
# first die and loses to the second, so this is a miss.
```

`mark` and `clear` apply already-authorized rank units to an immutable track. Their result reports requested marks and ticks, signed actual tick change, and unapplied ticks at either bound. Rank selection, milestone eligibility, and clearing a unit as part of Lose Momentum belong to future move handlers. Reaching 40 ticks leaves the track available for a progress roll.

`resolve_progress_roll` preserves the track snapshot and ordered dice, and reports both comparisons, the outcome, and the match flag. Engine code can use `roll_progress(track)` to draw two d10s, with an injectable `dice_source(sides)` for tests. Ordinary progress rolls use the number of fully filled boxes as the sole score. Full progress moves, legacy tracks, asset exceptions, advancement, and persistence are deferred.

## Core oracle RNG and fate foundations

```python
from pathlib import Path

from starforged.rules.oracle import Odds, resolve_yes_no, roll_core_oracle, roll_percentile
from starforged.rules.reference import ReferenceRepository

# Choose odds before drawing.
odds = Odds.LIKELY
answer = resolve_yes_no(odds, roll_percentile())

reference = ReferenceRepository(Path("data/datasworn"))
action = roll_core_oracle(reference, "starforged/oracles/core/action")
theme = roll_core_oracle(reference, "starforged/oracles/core/theme")
```

Percentile results preserve ordered tens and units digits, the value (double zero means 100), and the raw match flag. Yes/no matches expose `follow_up == "consider_twist"` as an optional prompt and leave the answer unchanged. `resolve_pick_two` uses the Likely threshold of 75 to select the caller's likely or otherwise slot. The core tables return the original row and its metadata. A core match carries no twist prompt or automatic effect. Combined prompts use independent draws.

Tests can use `resolve_percentile(tens, units)` and `resolve_core_oracle(reference, table_id, roll)` for deterministic lookups or inject a `dice_source(sides)` at the engine boundary. Pay the Price remains available through `ReferenceRepository.get` as raw data. Dedicated execution of its optional random table is excluded, and contextual fate adjudication, consequence processing, and persistence remain deferred.

## Durable scripted research fixture

The Python-only SF-008 slice can exercise safe observation and one investigation at a research terminal in a caller-supplied SQLite database. The prebuilt character and scene are test fixtures. The controller accepts three typed operations:

- `StartAction` takes an `Observe` or `Investigate` proposal from scripted adjudication. Observation returns known facts. Gather Information rolls using stored wits and engine dice.
- `ChooseBurn` records the player's choice when the committed roll offers a burn. Otherwise the controller advances directly to the consequence stage.
- `ResolveConsequence` proposes fixture fact IDs that satisfy the recorded outcome. A supported discovery commits knowledge and any capped momentum gain. The supported miss records that the data moved to a sealed section and closes the terminal route. A required unsupported suffer move leaves the action pending and explicitly unsupported.

```python
from pathlib import Path
from tempfile import TemporaryDirectory

from starforged.campaign_store import CampaignStore
from starforged.controller import GameplayController
from starforged.turn import (
    GATHER_INFORMATION, Investigate, ResolveConsequence, StartAction, research_fixture,
)

with TemporaryDirectory() as folder:
    path = Path(folder) / "research.sqlite3"
    store = CampaignStore(path)
    store.initialize(research_fixture("research-test", "test-character"))
    dice = iter((6, 4, 5))
    controller = GameplayController(store, dice_source=lambda sides: next(dice))
    pending = controller.submit(StartAction(
        operation_id="roll", expected_revision=0, action_id="research",
        proposal=Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"),
    ))
    controller = GameplayController(CampaignStore(path))
    outcome = controller.submit(ResolveConsequence(
        operation_id="discovery", expected_revision=pending.revision,
        action_id=pending.action_id, fact_ids=("archive_index",),
    ))
```

Schema v4 stores the current typed snapshot and a journal entry per accepted operation in one transaction. Use stable action and operation IDs and the current revision for new work. Replaying the same request returns its original committed view, even after later checkpoints. Conflicting IDs and stale revisions are rejected. `view()` reads the latest committed player view. `CampaignStore.load()` and `history()` are internal inspection tools and may contain hidden facts or technical proposals.

The fixture supports one investigation of this terminal and subsequent observations of known facts. Contextual eligibility and narrative fit belong to adjudication. The engine validates IDs, stage and supported obligations, owns dice and mechanical effects, and returns facts for narration only after commit. Full Gather Information and Pay the Price coverage, oracle inspiration in this handler, arbitrary consequence routing, scenario canon, browser play, and general campaign persistence are outside this slice.

## Scripted access and contextual costs

Create the extended research fixture with `research_fixture("research-test", "test-character", with_access=True)`. It adds a jammed service hatch, known risk and precaution facts, and one pre-established ranked progress track. The original research-only fixture remains available through the same function.

Submit a `StartAction` with a `FaceDanger` proposal for `service_hatch`. Choose the contextual `approach` from `edge`, `heart`, `iron`, `shadow`, or `wits`, with `risk_fact_id="hatch_risk"` and any known precaution, such as `precaution_fact_ids=("safety_tether",)`. The engine uses the stored stat. Use the existing `ChooseBurn` operation if offered.

A Face Danger consequence proposal names the recorded `obligation`, `target_fact_id`, approved `effect` and fixture facts. Opening the route uses `effect="open_access"` and `fact_ids=("hatch_open",)`. The fixture's miss uses `effect="obstruct_access"` and `fact_ids=("hatch_obstructed",)`. A strong hit earns +1 momentum. A weak hit succeeds and requires `price="suffer"` with a `SufferCost` of exactly one point. A miss can record a fitting narrative setback or a supported suffer cost, with no automatic penalty. The dedicated Pay the Price random table remains excluded.

For Lose Momentum, the proposal can authorize a different `alternate_move_id`, the fixture's `progress_track_id="research_vow"`, or both. If payment reaches the floor with a remainder, the committed view exposes `investigation.outstanding_cost` and `legal_cost_options`. Submit `ContinueCost` with the recorded `step_id` and one offered `CostOption`. The engine transfers the exact remainder to the selected suffer move or clears one full unit at the track's rank. Resource depletion marks Unprepared and recalculates momentum limits. Initial supply overflow, later losses while Unprepared, and unsupported suffer moves remain pending with paid and unpaid amounts inspectable. An alternate or progress payment settles the same debt as the original remainder. The historical steps are retained for provenance.

SF-017 uses SQLite schema v10. Valid SF-010 v3 through SF-016 v9 fixtures open directly and upgrade on the first accepted write after journal validation. SF-008 v1 and SF-009 v2 fixtures stay intact and require their original checkout. General campaign migration remains future work.

## Durable Endure Harm and Endure Stress

An authorized `SufferCost(move_id=ENDURE_HARM, amount=1)` or `ENDURE_STRESS` starts a child of the pending scripted move. The controller saves applied condition loss before returning a choice. Initial overflow routes to Lose Momentum and its supported continuations before resistance. A positive meter offers resistance or accepting the loss. At zero the engine rolls automatically using post-loss health or iron for harm, and spirit or heart for stress, taking the greater value.

Submit `ChooseSuffer(operation_id=..., expected_revision=view.revision, action_id=view.action_id, child_id=view.investigation.suffer.child_id, choice=...)` with one of the committed `legal_choices`. Child dice and burn decisions are separate from the parent's. Weak-hit recovery occurs after its Lose Momentum cost is settled. At zero after a miss cost, choose an available impact or the move's own table. Both impacts already marked force that table. An extra miss meter loss chosen while already at zero remains outstanding.

To execute an authorized Endure table, construct `GameplayController(store, reference=ReferenceRepository(Path("data/datasworn")))` with the validated pinned data. The table draw retains both percentile digits, its canonical ID, row range, raw text and typed current-book follow-up. Only Still Standing or Persevere finishes this path immediately. Other rows remain pending with their recorded instructions. Dedicated Pay the Price table execution stays excluded.

## Durable Heal, Hearten and Resupply

Use `research_fixture(..., with_recovery=True)` to enable the aid station, quiet refuge and emergency supply locker. Submit a `StartAction` with a `Recover` proposal naming the move, its fixture target and an authorized approach. Heal supports `self_treat` or `receive_treatment`, Hearten supports `comfort`, and Resupply supports `barter`, `threaten`, `steal`, or `scavenge`. Existing burn choices resolve before recovery effects. Each opportunity has a single established use in this fixture.

- **Heal** clears Wounded when applicable and commits its health gain. On a weak hit, submit `ChooseRecovery` with `lose_momentum` or `sacrifice_resources` to pay the two-point cost.
- **Hearten** clears Shaken when applicable and commits its spirit gain. On a weak hit, propose the `refuge_alarm` complication through `ResolveConsequence` with a Lose Momentum cost of one.
- **Resupply** offers `readiness` and, when the proposal identifies the available `oxygen_regulator` as needed, `item`. On a weak hit, select the intended benefit, then resolve the `locker_interlock` obstacle. Diverting power turns off the service lights. A fitting mechanical alternative must settle before the benefit is awarded.

All choices use the current revision and stable operation and action IDs. Misses require contextual Pay the Price, with no recovery benefit. Pending suffer costs use the existing child and continuation operations. Check `outstanding_cost` for actual unpaid debt and the Endure table result for separate follow-up instructions. The pinned Pay the Price random table remains outside execution.


### Durable research vow

The quest uses the same Python controller and operation receipts as the research, access and recovery fixture. A dangerous original vow fits the number of available accomplishments. Enable `with_access=True` to retain a route through the sealed section if the terminal investigation misses.

1. Submit `StartAction` with `SwearVow(vow_id="research_vow", rank=Rank.DANGEROUS)`. This is a personal vow rolled with stored heart. Use `ChooseBurn` when the oath offers it. On a miss, submit `QuestInteraction` with `restore_reader` to clear the entry obstacle without a mark.
2. Investigate the terminal. If the data moved to the sealed section, open the hatch through the existing Face Danger handler. For a meaningful accomplishment, submit `ReachMilestone` with that vow ID and the committed `archive_index` or `hatch_open` achievement ID when relevant. The adjudicator can propose this operation from an accepted outcome. A successful roll alone earns no mark.
3. Submit `QuestInteraction` with `secure_data` to actually copy the research, and `ReachMilestone` with `secure_data` if authorized. Submit `FulfillVow` after the copy is secure. The controller uses two challenge d10s and accepts incomplete tracks. It rejects progress-roll burns.
4. Read `view.quest.choices` and submit `ChooseQuest` with the same action ID and current revision. A weak hit can lead to a separate troublesome `backup_vow` with its own heart roll, or pay the reduced reward if declined. For the backup, `verify_backup` and `recover_backup` provide separate achievements. On a miss, recommit with fresh dice or forsake. `reconcile_checksum` changes the fiction before one further completion attempt. If the fixture has no further remedy, the vow can still be forsaken.
5. `ForsakeVow` also starts an independent renunciation. A supported choice damages reputation with the lab crew. A selected Test Your Relationship follow-up stays pending. Check `view.vows`, `view.quests_legacy` and the committed views in `CampaignStore.history()` for vow status, ordered dice, decisions, rewards, and quests ticks and XP.

An explicit first oath replaces the standalone compatibility track used by older progress-cost fixtures. Afterward, Lose Momentum targets the authoritative track of a named active vow. The limited fixture has too few distinct accomplishments for every rank to produce a hit. A further follow-up oath beyond the backup and a recommit roll that would erase a partial final box remain explicit unresolved obligations. Endure Stress as a Forsake consequence is deferred.


### Thresholds and vow-linked burdens

The Endure Harm and Endure Stress tables retain their exact percentile draws. On 1–10, read `view.threshold` and submit `ChooseThreshold(choice="roll")` on the same root action. Endure Stress 11–25 instead exposes `eligible_vows`. Submit `ChooseThreshold(choice="select_vow", vow_id=...)`, then use `ChooseQuest` to select the consequence. The lab crew reputation setback completes the interruption. A required relationship test or the absence of a relevant open vow leaves the recorded obligation pending. If a v5 save already committed one of these table results, the same continuation command works without rolling the table again.

Direct threshold proposals use `StartAction` with `FaceThreshold(context=...)`. The test fixture must be initialized with the same `threshold_context`, one of `fatal_collapse`, `survivable_collapse` or `desolation_crisis`. The fatal collapse ends the character's story immediately. The other two use stored heart and offer `ChooseBurn` when eligible. Zero health or spirit alone does not establish a threshold.

On a weak hit, read the vision and choose `sacrifice` or `swear` through `ChooseThreshold`. The oath is an independent heart roll with its own burn choice. An oath miss leaves an entry obstacle, which `QuestInteraction(interaction="clear_threshold_entry", ...)` can clear without awarding progress. The resolved oath links Doomed or Tormented to its own extreme vow and updates momentum limits. An already marked burden or an unsupported oath modifier leaves the oath branch pending.

- **Doomed** uses `locate_relay`, `isolate_fault`, `obtain_relay_fuse` and `restore_relay` in order.
- **Tormented** uses `locate_warning`, `verify_warning`, `establish_channel` and `broadcast_warning` in order.

Use the linked vow ID for these scripted interactions and propose each meaningful accomplishment with `ReachMilestone`. Once its actual goal is established, `FulfillVow` clears that burden on a strong or weak hit, even while a weak-hit choice is pending. Forsaking, recommitting and unrelated fulfillment leave the burden in place.

`view.character_status` distinguishes active, dead and lost. At a terminal ending, `view.ending` records the reason and `view.investigation` retains any interrupted parent and costs. The controller preserves paid costs and already committed benefits. Benefits still withheld at the ending remain unearned. Read the save or replay an existing operation receipt to inspect it. Severe injury timing, fear or compulsion, recursive suffer chains and general campaign migration remain deferred.


### Preparation, persuasion and gear

Enable `with_adventure=True` on a new research fixture. Submit the following proposals through `StartAction`. Use the committed action ID and current revision for any `ChooseBurn`, `ChooseAdventure` or consequence operation.

- **Secure an Advantage** uses `SecureAdvantage` with `maintenance_console` or `relay_panel` and an authorized stat approach. Either hit commits the preparation. A strong hit awards +2 momentum and a next-roll add. A weak hit offers `momentum` or `next_roll_add`. Each preparation site can resolve once.
- **Compel** uses `Compel` with `station_keeper`, request `staff_entrance` and leverage `crew_credit`. The keeper can grant a usable key to the sealed-section route. Barter requires the diagnostic cable. Inciting the keeper is unavailable in this fixture. A weak hit commits +1 momentum with the counteroffer. Use `accept` or `decline`. Accepted terms may immediately transfer the cable or credit the crew. A required conduit inspection remains pending without granting access.
- **Check Your Gear** uses `CheckGear` with `gear_pouch` and `diagnostic_cable` while possession is uncertain. A hit establishes ownership. A strong hit grants +1 momentum. A weak hit requires `sacrifice_resources` for one supply or `lose_momentum` for two momentum with a delay. Ownership remains visible while paying. An unpaid remainder keeps the action pending. The saved roll retains its original supply after payment.
- **Misses** commit no reward. Submit `ResolveConsequence` with obligation `adventure_price`, the proposed target, and its matching setback (`console_setback`, `relay_setback`, `keeper_refusal` or `cable_absence`). Propose the narrative price or a fitting suffer cost. Dedicated Pay the Price table execution remains excluded.

`view.next_roll_add` identifies the action and revision that earned the +1. The consuming roll records that source and its own revision. In this fixture, observations, progress rolls, oracle draws and costs with no roll leave the add available. The next ordinary action roll uses it automatically, including a nested roll when it is next. An accepted keeper key can support an explicit `keeper_key` research milestone after the sealed transfer. These fixture records cover two preparation opportunities, one NPC request and one uncertain item. Inventory and NPC state are scoped to those fixture records.


### Tech starting ability

Use `research_fixture(..., with_tech=True)` to give the fixture character Tech with only `starforged/assets/path/tech/abilities/0` enabled. The option enables the adventure fixture and is available when initializing a new save. Inspect `view.assets` for ownership and the pinned reference index for the card and its separate ability IDs.

Submit `SecureAdvantage(target_fact_id="maintenance_console", approach="wits", electronic_method="configure")` through `StartAction`. Configuring the console qualifies for Tech’s mandatory +1 when owned. Passive assessment omits `electronic_method` and does not use Tech. The fixture rejects unsupported electronic methods or required modifiers before rolling.

On an initial unburned weak hit, `view.investigation.tech.legal_choices` offers `keep` and `press_luck`. Submit `ChooseTech` with the same action ID and current revision. Pressing luck rolls a fresh d6 and two d10s, uses Tech +2, and commits the replacement even if worse. Any preparation add already spent on the move carries over. The chosen throw may then offer the usual `ChooseBurn` decision. Without a legal burn, the choice and the normal outcome effects commit together. The journal preserves both throws, their modifier sources, and the selected result.

This timing uses the unburned momentum-adjusted result before Tech and checks burn only after the player chooses the throw. It is the bounded fixture interpretation. Abilities 1 and 2 remain locked. General asset acquisition, upgrades, new electronic contexts and advancement remain outside this slice.


## The Silent Station scripted developer API

SF-016 adds an opt-in research-station campaign with an authoritative world, a scripted text adapter, and automatic checkpoint saves. Its built-in provider recognizes a bounded set of phrases. The regular launcher and health page still work without developer mode.

Set `STARFORGED_SCRIPTED_CAMPAIGN` to the path of a new SQLite campaign before launching locally. From the repository root, the service resolves the pinned data in `data/datasworn` unless `STARFORGED_DATASWORN` is set.

- `GET /dev/scripted` returns the current revision, last-known observations, and any pending checkpoint. The service initializes a new campaign if the configured file does not exist.
- `POST /dev/scripted` accepts an input ID, the expected revision, and text. For example, send `{"input_id":"look-1","expected_revision":0,"text":"Look around"}`. A second input could be “I swear to recover the research”. Unrecognized text yields an explicit unsupported result.
- During a pause, use `Continue` for an engine or scripted adjudicator step, such as an oracle draw or consequence. Use the concrete player choice when one is offered, such as `Keep`, `Press luck`, or `Accept`. The mock does not select voluntary options. Exact input replay returns its original checkpoint without rerolling.
- A snapshot stores canonical entities and last-known observations separately. NPC testimony is recorded as testimony. Campaign backups contain the complete private state, so use the player projection for inspection during play.

### Backup and restore

With access to the campaign store in a developer shell, use `CampaignStore(Path("station.db")).backup(Path("station-backup.db"))`. To restore as a distinct campaign, use `CampaignStore.restore(Path("station-backup.db"), Path("station-restored.db"))` and point the developer endpoint at the restored file. Both commands require a new destination. The SQLite backup preserves the original files, all receipts and pending decisions. This is a file-level procedure. Named checkpoint UX and general campaign migration remain future work. Older fixture databases retain their original controller path and do not acquire a Silent Station world on migration.

### World experiment boundaries

Canonical entities use shared containment, access links, and compositional factual properties. Generation gets location purpose, occupants, history, technology and conditions, plus a bounded recent-observation summary and available core-oracle interpretations. It receives no current player intent. The scripted generator commits baseline facts before later actions and promotes an already described incidental object only when it first needs an identity in gameplay.

Automated transcripts cover distinct technical and negotiated routes. Paired save tests exercise different intentions against the same baseline, access affected by established properties, and a legitimate state change that enables a retry. These are deterministic checks of structural consistency and gameplay effect. Semantic plausibility, varied live generation, and unexpected player intents remain playtest questions. The developer API has no unrestricted language model, combat, generic NPC simulation, or browser gameplay. The world slice leaves unhandled follow-up objectives and unsupported severe outcomes explicit. Older fixtures retain their previously verified branches.


## Play The Silent Station

Double-click `Launch.bat` on Windows, or use the documented locked local startup on Linux and open `http://127.0.0.1:8765/play`. The launcher still waits for the backend health check. The health screen remains at `/`.

Use **Resume** with a campaign name. A different name creates a separate SQLite file in the user data root’s `saves/` directory. Set `STARFORGED_SAVE_DIR` to override just that directory. Return with the same name to resume. The journal, character, vows, known equipment and location are visible alongside the action box. Expand **Roll and checkpoint details** to inspect saved dice and changes. When a voluntary decision appears, select it. The session handles required consequences and oracle interpretation automatically.

**Offline scripted mode** is the default and requires no account or network call for play after setup. Try “Look around”, “I swear to recover the research”, or “Walk into the laboratory”. It recognizes a bounded phrase set. A failed interpretation can be rephrased.

**Live play through OpenRouter.** Open **AI settings** before starting or while playing. Select **OpenRouter**, enter your API key in the masked field, and use **Refresh models** to search by name or ID. Select the model you want, then use **Refresh providers** to see its available endpoint tags. Manual model and tag entry remain available when discovery is unavailable. Availability and parameter compatibility are unverified until tested.

- **Automatic routing** uses OpenRouter's provider selection for this model. Leave the route blank and leave fallback at its default to use service defaults.
- **Strict pin** uses the exact selected endpoint tag and disables provider fallbacks by default. If multiple listings share a tag, routing cannot select a unique listing.
- **Preference with fallbacks** tries the selected tag first and allows OpenRouter to use another compatible provider for the same model. The app never requests a model fallback. Structured-output settings require routing to endpoints that support the requested parameters.

Use **Save settings** to apply changes at the next action or explicit retry. An already-running action keeps its original configuration. The model catalogue sorts by display name and exact model ID before applying search. All returned models are accessible, and the selector shows matched and total counts. A selection outside the search remains active with its exact routing tag. The provider catalogue sorts by display name, endpoint name and tag.

**Use provider defaults** in AI settings clears the saved output-token, context-character and request-duration limits together. It keeps your model, route, response format and credential. Existing numeric limits, including earlier mandatory defaults, stay in effect until you clear or change them. New installations leave the fields blank. Explicit environment limits apply when starting or resetting without a saved override.

**Test saved connection** sends one request with the saved model, routing and response format and may consume paid credits. A blank output limit omits the completion budget from the request. The provider controls its generation and context capacity, including reasoning tokens. If the provider stops at its own output limit, the test reports that failure. A reachable provider can still return an invalid structured response. A passed probe verifies a minimal schema at that moment. Gameplay uses other schemas.

While an input runs, the campaign shows elapsed time and the current provider phase. You can reload and reopen the same campaign to check progress. Closing the browser leaves the server request running and may still incur provider costs. Wait for processing to finish before retrying or setting it aside. After an inference failure, use **Retry saved input** to resume the committed checkpoints. If only narration fails, use **Retry narration**. In-app cancellation is not implemented.

The transport uses a 15-second socket connection timeout for connection establishment, including TLS socket operations. Name resolution can also be affected by the operating system. Once connected, a blank duration allows an indefinite wait for headers and body, subject to provider, proxy and network behavior. An explicit duration constrains each completion request and interrupts a stalled connected socket. The 8 MiB raw response guard bounds memory before JSON validation and accommodates envelopes that include reasoning. Reasoning is never applied as adjudication or copied into the journal. Catalogue and updater requests keep their own bounded timeouts.

Keys entered in the browser stay in server memory by default. On Windows, select **Remember API key on this Windows account** to persist the key using CurrentUser DPAPI. The encrypted record is tied to this Windows account and the exact service and origin. Software running as the same Windows user can potentially access it. On Linux and other platforms, use memory or a scoped environment key. If unlocking fails, enter the key again. The input stays blank after saving. A runtime key takes precedence over a remembered key, followed by the matching environment key. Clearing removes the matching stored key and suppresses a scoped environment key until restart or reset. Unchecking remember for the current origin clears the stored record and retains the key for the running server. Reset clears the stored key and restores environment defaults.

Select **Custom OpenAI-compatible** to use an HTTPS or loopback HTTP API prefix. An origin change requires confirmation where applicable. Keys remain scoped to the original service and origin. Multiple browser tabs share settings and stale forms must be reloaded before saving.

**Optional environment setup** uses one server-side model. Set the following environment variables before starting the service if you prefer startup configuration or want to run the separate command-line evaluation harness.

| Setting | Meaning |
| --- | --- |
| `STARFORGED_AI_MODE=live` | Select the configured HTTP adapter |
| `STARFORGED_AI_BASE_URL` | Provider API prefix, for example a local OpenAI-compatible server ending in `/v1`. The adapter appends `/chat/completions`. |
| `STARFORGED_AI_MODEL` | Exact model ID from the selected provider |
| `STARFORGED_AI_TOKEN` | Optional server-side bearer token, required only by providers that need it |
| `STARFORGED_AI_TIMEOUT` | Optional request duration in seconds. Blank leaves it unset. |
| `STARFORGED_AI_OUTPUT_TOKENS` | Optional positive completion-token limit. Blank delegates to the provider. |
| `STARFORGED_AI_CONTEXT_CHARS` | Optional positive ceiling for the relevant context payload in characters. Blank leaves it unset. |
| `STARFORGED_AI_RESPONSE_FORMAT` | `json_object` by default. Use `json_schema` when the provider supports the supplied schema, or `none` to omit the wire option while retaining local validation. |

Configure these in the shell that launches the service. For environment-only startup, a Windows PowerShell user can set `$env:STARFORGED_AI_MODE = "live"` and the other variables the same way, then run `.\Launch.bat` from that shell. Keep tokens in local environment or secret management. Environment tokens stay server-side. A browser-entered key is sent in the local settings write request and is excluded from responses, saves and application logs. Only HTTPS or loopback HTTP is allowed, and redirect following is disabled. The browser’s configured label checks settings locally. Use the explicit connection test to check connectivity. The first action can make generation, adjudication and narration calls. Consequences and repair attempts can add calls. Provider usage and cost depend on the chosen service. Sanitized server logs record phase, latency and token totals when the provider reports them.

The adapter requires compatible `messages` and a complete chat completion choice. It sends `max_completion_tokens` only when you set an output limit. Providers differ in support for schema and token fields. Compatibility was exercised over loopback HTTP with a fake provider. API authentication, real-provider quality and pricing require separate user validation. The implementation uses the standard library HTTP client and keeps the existing dependency lock. [Chat Completions request fields](https://github.com/openai/openai-python/blob/main/src/openai/types/chat/completion_create_params.py)

The local settings API accepts only trusted loopback Host values. Writes, catalogue refresh and probes require the local origin and the application request header. Settings responses use no-store. Keep the game bound to loopback and run one local server process for a settings file.

### Recovery and API

- `GET /api/play/config` returns the selected mode and configuration readiness. `POST /api/play/{campaign}/start` opens or initializes a named campaign. `GET /api/play/{campaign}` shows the current player projection and recent journal.
- `POST /api/play/{campaign}/input` takes `input_id`, `expected_revision`, and `text`. The server reserves the input and records each generation, move, oracle and consequence checkpoint separately. Replay exposes the original committed result alongside the current view. Conflicting IDs and stale revisions are rejected.
- `POST /api/play/{campaign}/retry/{input_id}` resumes an interrupted input. The browser also offers **Set aside input** to release the input while preserving accepted checkpoints. **Retry narration** uses the committed player projection and leaves dice and mechanical state alone.
- Each provider response is locally validated. Schema/truncation failures get one repair request, and a rejected contextual consequence gets one bounded correction attempt at the same committed roll. There is no automatic mode or model fallback. The file backup and restore procedure above includes the browser journal.

### Playtest the experiment

For the first live playtest, open AI settings, choose your OpenRouter model and routing policy, and explicitly run the connection test. Continue the existing campaign or create a separate named playtest save.

To run optional live probes after selecting a provider and reviewing its charges, use `uv run --no-sync python scripts/evaluate_live.py --allow-provider-calls --output logs/sf017-live.json` with an existing local `logs/` directory. The harness samples equivalent and contrasting location contexts and tries fixed unseen intents. Review contextual plausibility, functional variety, and whether the resulting objects and properties change actual choices. Complete a human oath-to-ending run, retry an interrupted action, revisit a changed place, and inspect one unexpected action with the same rubric.

Scenario anchors preserve the supported routes. Optional model-generated details use constrained property vocabulary and are generated separately from the player's intent. Scope checks and exact-value redaction protect known boundaries, while model prose may still paraphrase secrets or make inaccurate claims. Prose has no authority over world state. Unsupported severe outcomes, broader recovery paths in the generalized world, semantic contradiction and novelty judgments, and advanced campaign management remain open. No real external model or live human playtest has been verified in this milestone.

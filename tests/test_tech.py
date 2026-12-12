import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from pydantic import ValidationError

from starforged.campaign_store import OperationConflict, StaleRevision
from starforged.controller import TurnRejected
from starforged.rules.progress import Rank
from starforged.rules.reference import ReferenceRepository
from starforged.rules.suffer_table import ENDURE_HARM
from starforged.rules.tech import TECH, TECH_START
from starforged.turn import (
    GATHER_INFORMATION, AssetOwnership, ChooseBurn, ChooseQuest, ChooseTech, FaceDanger, FaceThreshold,
    FulfillVow, Investigate, Observe, SecureAdvantage,
)
from test_adventure import Scene
from test_endure import consequence, decide
from test_quests import prepared


def configure(q, **changes):
    values = {"target_fact_id": "maintenance_console", "approach": "wits", "electronic_method": "configure"}
    return q.start(SecureAdvantage(**(values | changes)))


def choose(q, choice):
    return q.engine.submit(q.request(ChooseTech, choice=choice))


def test_reference_and_typed_ownership(tmp_path):
    reference = ReferenceRepository(Path(__file__).resolve().parents[1] / "data/datasworn")
    card = reference.get(TECH, expected_type="asset")
    assert [ability["enabled"] for ability in card["abilities"]] == [True, False, False]
    assert reference.get(TECH_START) is card["abilities"][0]
    asset = AssetOwnership(asset_id=TECH, enabled_abilities=(TECH_START,))
    q = Scene(tmp_path, tech=True)
    assert q.store.load().character.assets == (asset,)
    assert q.start(Observe(fact_ids=("terminal",))).assets == (asset,)
    for asset_id, abilities in (
        ("starforged/assets/path/other", (TECH_START,)),
        (TECH, (f"{TECH}/abilities/1",)), (TECH, (f"{TECH}/abilities/2",)), (TECH, ()),
    ):
        with pytest.raises(ValidationError):
            AssetOwnership(asset_id=asset_id, enabled_abilities=abilities)
    character = q.store.load().character
    with pytest.raises(ValidationError, match="unique"):
        type(character).model_validate(character.model_copy(update={"assets": (asset, asset)}))
    assert q.dice.calls == []


@pytest.mark.parametrize(("owned", "method"), [(True, None), (False, "configure")])
def test_ownership_and_passive_assessment_do_not_imply_eligibility(tmp_path, owned, method):
    q = Scene(tmp_path, 1, 2, 6, tech=owned)
    view = configure(q, electronic_method=method)
    assert view.investigation.roll.original.adds == 0
    assert view.investigation.tech is None and view.stage == "awaiting_adventure"


@pytest.mark.parametrize("proposal", [
    SecureAdvantage(target_fact_id="relay_panel", approach="wits", electronic_method="configure"),
    SecureAdvantage(target_fact_id="maintenance_console", approach="iron", electronic_method="configure"),
    SecureAdvantage(target_fact_id="maintenance_console", approach="wits", electronic_method="hack"),
    SecureAdvantage(target_fact_id="maintenance_console", approach="wits", required_modifier=TECH_START),
    SecureAdvantage(target_fact_id="maintenance_console", approach="wits", electronic_method="configure",
                    required_modifier=f"{TECH}/abilities/1"),
    Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal", required_modifier=TECH_START),
])
def test_invalid_context_or_unsupported_modifier_rejected_without_draw(tmp_path, proposal):
    q = Scene(tmp_path, tech=True)
    with pytest.raises(TurnRejected, match="Unsupported"):
        q.start(proposal)
    assert q.dice.calls == [] and q.store.load().revision == 0


def test_required_starting_ability_requires_ownership(tmp_path):
    q = Scene(tmp_path)
    with pytest.raises(TurnRejected, match="Unsupported"):
        configure(q, required_modifier=TECH_START)
    assert q.dice.calls == []


@pytest.mark.parametrize(("dice", "outcome"), [
    ((6, 2, 2), "strong_hit"), ((1, 2, 6), "weak_hit"), ((1, 8, 8), "miss"),
])
def test_tech_initial_outcomes_and_weak_only_prompt(tmp_path, dice, outcome):
    q = Scene(tmp_path, *dice, tech=True)
    view = configure(q, required_modifier=TECH_START)
    roll = view.investigation.roll
    assert roll.original.adds == 1 and roll.original.base_value == 3
    assert roll.tech_add.ability_id == TECH_START and roll.tech_add.method == "configure"
    assert roll.outcome == outcome
    assert roll.match == (dice[1] == dice[2])
    if outcome == "weak_hit":
        assert view.stage == "awaiting_tech" and view.investigation.tech.legal_choices == ("keep", "press_luck")
        assert view.investigation.final is None and view.investigation.legal_burn_choices == ()
        assert view.next_roll_add is None and view.adventure_site.preparation == "untried"
        assert view.momentum == 2 and not view.facts
    else:
        assert view.investigation.tech is None
        assert q.store.load().character.assets == view.assets
    assert q.dice.calls == [6, 10, 10]


@pytest.mark.parametrize(("dice", "outcome"), [
    ((6, 1, 1), "strong_hit"), ((1, 3, 9), "weak_hit"), ((1, 9, 9), "miss"),
])
def test_all_replacement_outcomes_and_final_effects(tmp_path, dice, outcome):
    q = Scene(tmp_path, 1, 2, 6, *dice, tech=True)
    pending = configure(q)
    assert q.engine.view() == pending
    op = q.request(ChooseTech, choice="press_luck")
    view = q.engine.submit(op)
    assert view == q.engine.submit(op)
    tech = view.investigation.tech
    assert tech.initial == pending.investigation.roll and tech.initial_revision == pending.revision
    assert tech.choice_revision == view.revision and tech.replacement == view.investigation.roll
    assert tech.replacement.original.action_die == dice[0]
    assert tech.replacement.original.challenge_dice == dice[1:]
    assert tech.replacement.original.adds == 2 and tech.replacement.tech_add.amount == 2
    assert tech.replacement.match == (dice[1] == dice[2]) and not tech.initial.match
    assert view.investigation.final.outcome == outcome and tech.legal_choices == ()
    with pytest.raises(TurnRejected, match="no outstanding Tech choice|No pending checkpoint"):
        choose(q, "press_luck")
    if outcome == "weak_hit":
        assert view.stage == "awaiting_adventure" and view.momentum == 2
        assert q.choose("momentum").momentum == 4
    if outcome == "miss":
        assert view.stage == "awaiting_consequence" and view.momentum == 2
        assert view.investigation.required_fate_move.endswith("/pay_the_price")
        resolved = q.setback("maintenance_console", "console_setback")
        assert resolved.adventure_site.preparation == "failed" and resolved.next_roll_add is None
        assert resolved.investigation.tech == tech and resolved.facts[0].fact_id == "console_setback"
    assert q.dice.calls == [6, 10, 10] * 2


@pytest.mark.parametrize("choice", ["keep", "press_luck"])
def test_burn_follows_committed_tech_choice_and_resets_before_reward(tmp_path, choice):
    q = Scene(tmp_path, 1, 2, 6, 1, 2, 7, tech=True, current=8)
    first = configure(q)
    assert first.investigation.roll.burn_preview is not None
    assert first.model_dump(mode="json")["investigation"]["tech"]["legal_choices"] == ["keep", "press_luck"]
    with pytest.raises(TurnRejected, match="burn choice"):
        q.engine.submit(q.request(ChooseBurn, burn=True))
    pending = choose(q, choice)
    assert pending.stage == "awaiting_burn" and q.engine.view() == pending
    assert pending.momentum == 8 and pending.adventure_site.preparation == "untried"
    assert pending.investigation.tech.choice == choice
    assert bool(pending.investigation.tech.replacement) == (choice == "press_luck")
    view = q.engine.submit(q.request(ChooseBurn, burn=True))
    assert view.investigation.final.burned and view.investigation.final.outcome == "strong_hit"
    assert view.investigation.final.momentum.current == 2 and view.momentum == 4
    assert view.next_roll_add is not None and view.investigation.tech == pending.investigation.tech
    assert q.dice.calls == [6, 10, 10] * (2 if choice == "press_luck" else 1)


@pytest.mark.parametrize(("first", "second", "initial_cancelled"), [(2, 1, True), (1, 2, False)])
def test_negative_momentum_checks_each_actual_action_die(tmp_path, first, second, initial_cancelled):
    q = Scene(tmp_path, first, 2, 8, second, 2, 9, current=-2, tech=True)
    first_view = configure(q)
    assert first_view.investigation.roll.action_die_cancelled == initial_cancelled
    second_view = choose(q, "press_luck")
    assert second_view.investigation.roll.action_die_cancelled != initial_cancelled
    assert second_view.investigation.roll.original.action_die == second


def test_preparation_stacks_with_each_throw_and_world_effect_commits_once(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 1, 2, 9, 6, 2, 2, 6, 1, 1, tech=True)
    source = q.prepare(target="relay_panel").next_roll_add
    pending = configure(q)
    first = pending.investigation.roll
    assert first.original.adds == 2 and first.add_source == source
    assert first.add_used_revision == pending.revision and not pending.next_roll_add
    op = q.request(ChooseTech, choice="press_luck")
    with ThreadPoolExecutor(max_workers=2) as pool:
        one, two = pool.map(lambda _: q.engine.submit(op), range(2))
    assert one == two and q.engine.view() == one
    assert one.investigation.roll.original.adds == 3
    assert one.investigation.roll.action_score == 10 and one.investigation.roll.original.uncapped_total == 12
    assert one.investigation.roll.add_source == source and one.investigation.roll.add_used_revision == pending.revision
    assert one.next_roll_add != source and one.adventure_site.preparation == "secured"
    persisted = q.start(Observe(fact_ids=("maintenance_console",)))
    assert persisted.adventure_site.preparation == "secured"
    gear = q.gear()
    assert gear.investigation.roll.add_source == one.next_roll_add and gear.investigation.roll.tech_add is None
    assert q.dice.calls == [6, 10, 10] * 4


def test_replacement_before_burn_preserves_spend_receipt_on_reload(tmp_path):
    q = Scene(tmp_path, 6, 1, 1, 1, 2, 9, 1, 2, 9, tech=True, current=8)
    source = q.prepare(target="relay_panel").next_roll_add
    first = configure(q)
    rolled = choose(q, "press_luck")
    assert rolled.stage == "awaiting_burn" and q.store.load().pending.tech == rolled.investigation.tech
    assert rolled.investigation.roll.add_source == source
    assert rolled.investigation.roll.add_used_revision == first.revision
    assert q.engine.submit(q.request(ChooseBurn, burn=True)).investigation.final.burned


def test_ineligible_ordinary_progress_and_resistance_do_not_apply_tech(tmp_path):
    q = Scene(tmp_path, 1, 10, 6, 1, 1, 4, 3, 10, 6, 1, 1, tech=True,
              vows=(prepared(Rank.DANGEROUS, 16),), threshold_context="desolation_crisis")
    assert q.start(Observe(fact_ids=("terminal",))).investigation is None
    fulfilled = q.start(FulfillVow(vow_id="research_vow"))
    assert fulfilled.quest.progress_roll.challenge_dice == (1, 10)
    q.engine.submit(q.request(ChooseQuest, choice="decline_follow_up"))
    threshold = q.start(FaceThreshold(context="desolation_crisis"))
    assert threshold.threshold.roll.original.adds == 0 and threshold.threshold.roll.tech_add is None
    danger = q.start(FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"))
    suffer = q.engine.submit(consequence(danger, ENDURE_HARM))
    resisted = q.engine.submit(decide(suffer, "resist"))
    assert resisted.investigation.suffer.roll.original.adds == 0
    assert resisted.investigation.suffer.roll.tech_add is None


@pytest.mark.parametrize("after_initial", [False, True])
def test_journal_rollback_and_operation_guards(tmp_path, after_initial):
    q = Scene(tmp_path, 1, 2, 6, 6, 1, 1, tech=True)
    if after_initial:
        pending = configure(q)
        op = q.request(ChooseTech, choice="press_luck")
        with pytest.raises(StaleRevision):
            q.engine.submit(op.model_copy(update={"expected_revision": 0}))
        with pytest.raises(OperationConflict):
            q.engine.submit(op.model_copy(update={"operation_id": q.store.history()[0].operation.operation_id}))
        assert q.dice.calls == [6, 10, 10]
    before = q.store.load()
    with sqlite3.connect(q.store.path) as db:
        db.execute("CREATE TRIGGER fail BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        q.engine.submit(op) if after_initial else configure(q)
    assert q.store.load() == before
    if after_initial:
        assert q.engine.view() == pending
    assert len(q.dice.calls) == (6 if after_initial else 3)


def test_malformed_loaded_tech_history_is_rejected(tmp_path):
    q = Scene(tmp_path, 1, 2, 6, 1, 2, 7, current=8, tech=True)
    configure(q)
    rolled = choose(q, "press_luck")
    assert rolled.stage == "awaiting_burn"
    with sqlite3.connect(q.store.path) as db:
        state = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        state["pending"]["tech"]["choice_revision"] += 1
        db.execute("UPDATE campaign SET state = ?", (json.dumps(state),))
    with pytest.raises(ValueError, match="choice chronology"):
        q.store.load()

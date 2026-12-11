import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest
from pydantic import ValidationError

from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.momentum import Momentum
from starforged.turn import (
    GATHER_INFORMATION,
    PAY_THE_PRICE,
    ChooseBurn,
    Investigate,
    Observe,
    ResolveConsequence,
    StartAction,
    research_fixture,
)


class FixedDice:
    def __init__(self, *faces):
        self.faces = iter(faces)
        self.calls = []

    def __call__(self, sides):
        self.calls.append(sides)
        return next(self.faces)


class ScriptedAdjudicator:
    """Supply contextual fixture judgments through the same typed boundary as a caller."""

    def observe(self, *fact_ids):
        return Observe(fact_ids=fact_ids)

    def investigate(self):
        return Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal")

    def discovery(self, view, operation_id="apply", **changes):
        obligation = view.investigation.obligation
        fact_ids, price = {
            "clue": (("archive_index",), "none"),
            "clue_and_complication": (("archive_index", "purge_warning"), "none"),
            "threat_and_price": (("sealed_transfer",), "narrative"),
        }[obligation]
        return ResolveConsequence.model_validate({
            "operation_id": operation_id,
            "expected_revision": view.revision,
            "action_id": view.action_id,
            "fact_ids": fact_ids,
            "price": price,
            **changes,
        })


SCRIPT = ScriptedAdjudicator()


def campaign(tmp_path, *, momentum=2, wits=3):
    path = tmp_path / "test campaign #1.sqlite3"
    store = CampaignStore(path)
    fixture = research_fixture("test-campaign", "test-character")
    assert sorted((fixture.character.edge, fixture.character.heart, fixture.character.iron,
                   fixture.character.shadow, fixture.character.wits)) == [1, 1, 2, 2, 3]
    assert fixture.character.momentum == Momentum(2)
    assert fixture.character.conditions.health == fixture.character.conditions.spirit == fixture.character.conditions.supply == 5
    store.initialize(fixture.model_copy(update={
        "character": fixture.character.model_copy(update={"momentum": Momentum(momentum), "wits": wits})
    }))
    return path, store


def start(*, revision=0, operation_id="roll", action_id="research", proposal=None):
    return StartAction(
        operation_id=operation_id, expected_revision=revision, action_id=action_id,
        proposal=SCRIPT.investigate() if proposal is None else proposal,
    )


def choice(view, burn, operation_id="choice"):
    return ChooseBurn(
        operation_id=operation_id, expected_revision=view.revision,
        action_id=view.action_id, burn=burn,
    )


def test_complete_interaction_reopens_at_each_checkpoint(tmp_path):
    path, store = campaign(tmp_path, momentum=9)
    dice = FixedDice(1, 6, 7)
    controller = GameplayController(store, dice_source=dice)
    observation = start(operation_id="see", action_id="observe", proposal=SCRIPT.observe("terminal"))
    observed = controller.submit(observation)
    assert observed.stage == "observed"
    assert observed.momentum == 9
    assert [fact.fact_id for fact in observed.facts] == ["terminal"]
    assert "sealed" not in observed.model_dump_json()
    assert dice.calls == []

    roll_request = start(revision=observed.revision)
    pending = controller.submit(roll_request)
    assert pending.stage == "awaiting_burn"
    assert pending.investigation.legal_burn_choices == (True, False)
    original = pending.investigation.roll.original
    assert (original.action_die, original.challenge_dice, original.base_value, original.adds) == (
        1, (6, 7), 3, 0
    )
    assert original.outcome == "miss"
    assert pending.investigation.roll.burn_preview.outcome == "strong_hit"
    assert pending.facts == ()
    assert dice.calls == [6, 10, 10]

    reopened = CampaignStore(path)
    controller = GameplayController(reopened, dice_source=FixedDice())
    assert controller.view() == pending
    assert reopened.load().pending == pending.investigation
    assert controller.submit(roll_request) == pending
    with pytest.raises(TurnRejected, match="pending"):
        controller.submit(start(revision=pending.revision, operation_id="extra", action_id="new"))
    burn_request = choice(pending, True)
    consequence = controller.submit(burn_request)
    assert consequence.stage == "awaiting_consequence"
    assert consequence.momentum == 2
    assert consequence.investigation.burn_choice is True
    assert consequence.investigation.final.outcome == "strong_hit"
    assert consequence.investigation.obligation == "clue"
    assert consequence.investigation.roll.original == original
    assert consequence.facts == ()

    reopened = CampaignStore(path)
    controller = GameplayController(reopened, dice_source=FixedDice())
    assert controller.view() == consequence
    assert controller.submit(burn_request) == consequence
    assert reopened.load().known_fact_ids == ("terminal",)
    discovery = SCRIPT.discovery(consequence)
    completed = controller.submit(discovery)
    assert completed.stage == "completed"
    assert completed.momentum == 4
    assert completed.investigation.burn_choice is True
    assert completed.investigation.roll.original == original
    assert [fact.fact_id for fact in completed.facts] == ["archive_index"]
    assert "purge_warning" not in completed.model_dump_json()

    reopened = CampaignStore(path)
    controller = GameplayController(reopened, dice_source=FixedDice())
    assert controller.view() == completed
    assert controller.submit(discovery) == completed
    assert reopened.load().pending is None
    assert reopened.load().character.momentum == Momentum(4)
    assert reopened.load().known_fact_ids == ("terminal", "archive_index")
    revisit = controller.submit(start(
        revision=completed.revision, operation_id="revisit", action_id="return",
        proposal=SCRIPT.observe("archive_index"),
    ))
    assert revisit.facts == completed.facts
    assert not revisit.investigation
    assert [event.previous_momentum for event in reopened.history()] == [9, 9, 9, 2, 4]
    assert [event.view.revision for event in reopened.history()] == [1, 2, 3, 4, 5]


@pytest.mark.parametrize(
    ("faces", "initial", "wits", "outcome", "cancelled", "match", "rewarded", "revealed"),
    [
        ((6, 4, 4), 9, 3, "strong_hit", False, True, 10, ("archive_index",)),
        ((1, 4, 9), 2, 4, "weak_hit", False, False, 3, ("archive_index", "purge_warning")),
        ((4, 4, 4), -4, 3, "miss", True, True, -4, ("sealed_transfer",)),
    ],
)
def test_all_outcomes_update_authoritative_state(
    tmp_path, faces, initial, wits, outcome, cancelled, match, rewarded, revealed,
):
    path, store = campaign(tmp_path, momentum=initial, wits=wits)
    dice = FixedDice(*faces)
    controller = GameplayController(store, dice_source=dice)
    pending = controller.submit(start())
    assert pending.stage == "awaiting_consequence"
    assert pending.investigation.legal_burn_choices == ()
    assert pending.investigation.final.outcome == outcome
    assert pending.investigation.roll.action_die_cancelled is cancelled
    assert pending.investigation.roll.match is match
    assert pending.investigation.roll.original.base_value == wits
    assert pending.investigation.roll.original.action_die == faces[0]
    assert pending.investigation.required_fate_move == (PAY_THE_PRICE if outcome == "miss" else None)
    assert pending.momentum == initial
    done = controller.submit(SCRIPT.discovery(pending))
    assert done.momentum == rewarded
    assert done.stage == "completed"
    assert tuple(fact.fact_id for fact in done.facts) == revealed
    assert done.research_access == ("sealed_section" if outcome == "miss" else "terminal")
    loaded = CampaignStore(path).load()
    assert loaded.research_access == done.research_access
    assert loaded.known_fact_ids == ("terminal", *revealed)
    assert loaded.pending is None
    assert loaded.character.conditions == research_fixture("fixture", "character").character.conditions
    assert len(store.history()) == 2
    assert dice.calls == [6, 10, 10]


def test_declined_burn_keeps_momentum_and_miss_obligation(tmp_path):
    path, store = campaign(tmp_path, momentum=9)
    pending = GameplayController(store, dice_source=FixedDice(1, 6, 7)).submit(start())
    controller = GameplayController(CampaignStore(path), dice_source=FixedDice())
    request = choice(pending, False)
    decided = controller.submit(request)
    assert controller.submit(request) == decided
    assert decided.momentum == 9
    assert decided.investigation.burn_choice is False
    assert decided.investigation.final.outcome == "miss"
    assert decided.investigation.required_fate_move == PAY_THE_PRICE
    done = controller.submit(SCRIPT.discovery(decided))
    assert done.momentum == 9
    assert done.research_access == "sealed_section"


def test_required_suffer_cost_remains_unresolved_without_substitution(tmp_path):
    path, store = campaign(tmp_path)
    controller = GameplayController(store, dice_source=FixedDice(1, 8, 9))
    pending = controller.submit(start())
    unsupported = SCRIPT.discovery(
        pending, price="suffer", required_suffer_move="starforged/moves/suffer/endure_harm"
    )
    view = controller.submit(unsupported)
    assert view.stage == "unsupported"
    assert view.investigation.required_fate_move == PAY_THE_PRICE
    assert view.investigation.required_suffer_move.endswith("/endure_harm")
    assert view.investigation.roll == pending.investigation.roll
    assert (view.facts, view.momentum, view.research_access) == ((), 2, "terminal")

    reopened = CampaignStore(path)
    controller = GameplayController(reopened, dice_source=FixedDice())
    assert controller.view() == view
    assert controller.submit(unsupported) == view
    assert reopened.load().known_fact_ids == ("terminal",)
    assert reopened.load().pending == view.investigation
    with pytest.raises(TurnRejected, match="current stage"):
        controller.submit(SCRIPT.discovery(view, operation_id="substitute"))
    with pytest.raises(TurnRejected, match="pending"):
        controller.submit(start(revision=view.revision, operation_id="new", action_id="new"))


def test_invalid_and_stale_proposals_do_not_mutate_or_draw(tmp_path):
    _, store = campaign(tmp_path, momentum=9)
    dice = FixedDice(1, 6, 7)
    controller = GameplayController(store, dice_source=dice)
    for proposal in (
        SCRIPT.observe("sealed_transfer"),
        SCRIPT.observe("missing"),
        Investigate(move_id="starforged/moves/adventure/face_danger", target_fact_id="terminal"),
        Investigate(move_id=GATHER_INFORMATION, target_fact_id="sealed_transfer"),
        Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal", required_modifier="tech"),
    ):
        with pytest.raises(TurnRejected):
            controller.submit(start(proposal=proposal))
    with pytest.raises(ValidationError):
        Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal", wits=5, adds=2, dice=(6, 1, 1))
    with pytest.raises(StaleRevision):
        controller.submit(start(revision=1))
    assert store.load().revision == 0
    assert store.history() == ()
    assert dice.calls == []

    pending = controller.submit(start())
    with pytest.raises(OperationConflict):
        controller.submit(start(proposal=SCRIPT.observe("terminal")))
    with pytest.raises(TurnRejected, match="current stage"):
        controller.submit(ResolveConsequence(
            operation_id="early", action_id="research", expected_revision=pending.revision,
            fact_ids=("archive_index",),
        ))
    decided = controller.submit(choice(pending, True))
    with pytest.raises(StaleRevision):
        controller.submit(SCRIPT.discovery(decided, expected_revision=pending.revision))
    with pytest.raises(OperationConflict):
        controller.submit(choice(pending, False))
    for ids in (("missing",), ("terminal",), ("purge_warning",), ("archive_index", "archive_index")):
        with pytest.raises(TurnRejected):
            controller.submit(SCRIPT.discovery(decided, fact_ids=ids))
    with pytest.raises(ValidationError):
        SCRIPT.discovery(decided, price="random_table")
    assert store.load().revision == decided.revision
    assert store.load().known_fact_ids == ("terminal",)
    assert store.load().character.momentum == Momentum(2)
    assert len(store.history()) == 2
    assert dice.calls == [6, 10, 10]

    completed = controller.submit(SCRIPT.discovery(decided))
    with pytest.raises(OperationConflict, match="Action ID"):
        controller.submit(start(revision=completed.revision, operation_id="restart"))


@pytest.mark.parametrize("failure_stage", ["roll", "consequence"])
def test_failed_journal_write_rolls_back_the_entire_checkpoint(tmp_path, failure_stage):
    path, store = campaign(tmp_path)
    dice = FixedDice(6, 3, 4, 6, 3, 4)
    controller = GameplayController(store, dice_source=dice)
    operation = start()
    if failure_stage == "consequence":
        operation = SCRIPT.discovery(controller.submit(operation))
    before = store.load()
    history = store.history()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER test_failure BEFORE INSERT ON turn_log "
            "BEGIN SELECT RAISE(ABORT, 'injected journal failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected journal failure"):
        controller.submit(operation)
    assert CampaignStore(path).load() == before
    assert store.history() == history
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TRIGGER test_failure")
    recovered = controller.submit(operation)
    assert len(store.history()) == len(history) + 1
    assert controller.submit(operation) == recovered
    assert len(dice.calls) == (6 if failure_stage == "roll" else 3)


def test_concurrent_replay_commits_one_roll(tmp_path):
    path, store = campaign(tmp_path)
    dice = FixedDice(6, 3, 4)
    operation = start()

    def submit(_):
        return GameplayController(CampaignStore(path), dice_source=dice).submit(operation)

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(submit, range(2))
    assert first == second
    assert len(store.history()) == 1
    assert dice.calls == [6, 10, 10]


def test_load_validates_schema_and_typed_snapshot(tmp_path):
    path, store = campaign(tmp_path)
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA user_version = 99")
    with pytest.raises(ValueError, match="schema version"):
        store.load()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA user_version = 2")
        connection.execute("UPDATE campaign SET state = ?", ('{"revision":true}',))
    with pytest.raises(ValidationError):
        store.load()

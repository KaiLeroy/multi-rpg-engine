import sqlite3
from contextlib import closing

import pytest
from pydantic import ValidationError

from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.conditions import Conditions, Impact
from starforged.rules.momentum import Momentum
from starforged.rules.progress import ProgressTrack, Rank
from starforged.turn import (
    GATHER_INFORMATION,
    LOSE_MOMENTUM,
    PAY_THE_PRICE,
    SACRIFICE_RESOURCES,
    ChooseBurn,
    ContinueCost,
    CostOption,
    FaceDanger,
    Investigate,
    Observe,
    ResolveConsequence,
    StartAction,
    SufferCost,
    research_fixture,
)

_UNSUPPORTED = "starforged/moves/suffer/withstand_damage"
_VOW = "research_vow"


class Dice:
    def __init__(self, *faces):
        self.faces = iter(faces)
        self.calls = []

    def __call__(self, sides):
        self.calls.append(sides)
        return next(self.faces)


def fixture(tmp_path, *, momentum=2, supply=5, unprepared=False, ticks=8, rank=Rank.FORMIDABLE):
    path = tmp_path / "access #1.sqlite3"
    initial = research_fixture("research-test", "test-character", with_access=True)
    conditions = Conditions(supply=supply)
    if unprepared:
        conditions = conditions.mark(Impact.UNPREPARED, authorized=True)
    character = initial.character.model_copy(update={
        "momentum": Momentum(momentum, len(conditions.impacts)), "conditions": conditions,
    })
    store = CampaignStore(path)
    store.initialize(initial.model_copy(update={
        "character": character,
        "active_track": initial.active_track.model_copy(update={"track": ProgressTrack(rank, ticks)}),
    }))
    return path, store


def attempt(revision=0, *, approach="iron", action="access", operation="roll", **changes):
    return StartAction(
        operation_id=operation, expected_revision=revision, action_id=action,
        proposal=FaceDanger.model_validate({
            "approach": approach, "target_fact_id": "service_hatch", "risk_fact_id": "hatch_risk",
            "precaution_fact_ids": ("safety_tether",), **changes,
        }),
    )


def consequence(view, *, operation="resolve", **changes):
    obligation = view.investigation.obligation
    missed = obligation == "access_setback_and_price"
    return ResolveConsequence.model_validate({
        "operation_id": operation, "expected_revision": view.revision, "action_id": view.action_id,
        "target_fact_id": "service_hatch", "obligation": obligation,
        "effect": "obstruct_access" if missed else "open_access",
        "fact_ids": ("hatch_obstructed",) if missed else ("hatch_open",),
        "price": "narrative" if missed else "none", **changes,
    })


def continue_with(view, kind, target_id, *, operation="continue", **changes):
    return ContinueCost.model_validate({
        "operation_id": operation, "expected_revision": view.revision, "action_id": view.action_id,
        "step_id": view.investigation.costs[-1].step_id,
        "option": CostOption(kind=kind, target_id=target_id),
        **changes,
    })


def test_investigate_then_open_and_revisit_after_reopening(tmp_path):
    path, store = fixture(tmp_path)
    dice = Dice(6, 1, 2, 4, 3, 9)
    engine = GameplayController(store, dice_source=dice)
    research = engine.submit(StartAction(
        operation_id="research-roll", expected_revision=0, action_id="research",
        proposal=Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal"),
    ))
    discovery = engine.submit(ResolveConsequence(
        operation_id="discover", expected_revision=research.revision,
        action_id=research.action_id, fact_ids=("archive_index",),
    ))
    assert discovery.momentum == 4
    assert discovery.hatch_access == "jammed"
    danger = engine.submit(attempt(discovery.revision))
    assert danger.investigation.final.outcome == "weak_hit"
    assert danger.investigation.obligation == "access_and_suffer"
    assert danger.investigation.approach.precaution_fact_ids == ("safety_tether",)
    assert not danger.facts
    with pytest.raises(TurnRejected, match="price"):
        engine.submit(consequence(danger, price="narrative"))
    with pytest.raises(TurnRejected, match="exactly one"):
        engine.submit(consequence(
            danger, price="suffer", cost=SufferCost(move_id=LOSE_MOMENTUM, amount=2),
        ))
    assert store.load().revision == danger.revision

    payment = consequence(danger, price="suffer", cost=SufferCost(move_id=LOSE_MOMENTUM, amount=1))
    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    opened = engine.submit(payment)
    assert (opened.stage, opened.hatch_access, opened.momentum) == ("completed", "open", 3)
    assert opened.investigation.costs[0].applied == 1
    assert engine.submit(payment) == opened
    assert [fact.fact_id for fact in opened.facts] == ["hatch_open"]
    assert opened.active_track.track.ticks == 8
    with pytest.raises(TurnRejected, match="resolved"):
        engine.submit(attempt(opened.revision, action="retry", operation="new-roll"))
    revisit = engine.submit(StartAction(
        operation_id="inspect", expected_revision=opened.revision, action_id="observe",
        proposal=Observe(fact_ids=("archive_index", "hatch_open")),
    ))
    assert [fact.fact_id for fact in revisit.facts] == ["archive_index", "hatch_open"]
    assert CampaignStore(path).load().hatch_access == "open"
    assert len(store.history()) == 5
    assert dice.calls == [6, 10, 10, 6, 10, 10]


@pytest.mark.parametrize(("stat", "expected"), [("edge", 2), ("heart", 2), ("iron", 1), ("shadow", 1), ("wits", 3)])
def test_all_approaches_use_stored_stats_and_strong_hit_caps(tmp_path, stat, expected):
    _, store = fixture(tmp_path, momentum=10)
    engine = GameplayController(store, dice_source=Dice(6, 2, 2))
    rolled = engine.submit(attempt(approach=stat))
    original = rolled.investigation.roll.original
    assert (original.base_value, original.adds) == (expected, 0)
    assert rolled.investigation.roll.match is True
    assert rolled.investigation.final.outcome == "strong_hit"
    opened = engine.submit(consequence(rolled))
    assert opened.momentum == 10
    assert opened.investigation.costs == ()


@pytest.mark.parametrize("burn", [True, False])
def test_burn_choice_resumes_and_resets_before_reward(tmp_path, burn):
    path, store = fixture(tmp_path, momentum=9)
    request = attempt()
    rolled = GameplayController(store, dice_source=Dice(1, 6, 7)).submit(request)
    assert rolled.investigation.roll.original.outcome == "miss"
    assert rolled.investigation.roll.burn_preview.outcome == "strong_hit"
    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    assert engine.submit(request) == rolled
    choice = ChooseBurn(
        operation_id="choice", expected_revision=rolled.revision, action_id=rolled.action_id, burn=burn
    )
    decided = engine.submit(choice)
    assert decided.momentum == (2 if burn else 9)
    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    assert engine.submit(choice) == decided
    assert decided.investigation.required_fate_move == (None if burn else PAY_THE_PRICE)
    done = engine.submit(consequence(decided))
    assert done.momentum == (3 if burn else 9)
    assert done.hatch_access == ("open" if burn else "obstructed")
    assert done.investigation.roll.original == rolled.investigation.roll.original
    assert done.investigation.costs == ()


def test_partial_momentum_payment_and_exact_alternate_supply_cost(tmp_path):
    path, store = fixture(tmp_path, momentum=-5, supply=2)
    dice = Dice(5, 9, 9)
    engine = GameplayController(store, dice_source=dice)
    rolled = engine.submit(attempt())
    assert rolled.investigation.roll.action_die_cancelled
    assert rolled.investigation.roll.match
    assert rolled.investigation.required_fate_move == PAY_THE_PRICE
    payment = consequence(rolled, price="suffer", cost=SufferCost(
        move_id=LOSE_MOMENTUM, amount=3, progress_track_id=_VOW, alternate_move_id=SACRIFICE_RESOURCES,
    ))
    pending = engine.submit(payment)
    first = pending.investigation.costs[0]
    assert (first.source_id, first.requested, first.applied, first.remainder) == (PAY_THE_PRICE, 3, 1, 2)
    assert pending.stage == "awaiting_cost"
    assert pending.investigation.outstanding_cost == first
    assert (pending.momentum, pending.supply, pending.hatch_access) == (-6, 2, "obstructed")
    assert pending.investigation.legal_cost_options == (
        CostOption(kind="alternate", target_id=SACRIFICE_RESOURCES),
        CostOption(kind="progress", target_id=_VOW),
    )

    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    assert engine.view() == pending
    assert engine.submit(payment) == pending
    with pytest.raises(TurnRejected, match="recorded continuation"):
        engine.submit(continue_with(pending, "progress", "another-vow"))
    with pytest.raises(TurnRejected, match="recorded continuation"):
        engine.submit(continue_with(pending, "alternate", SACRIFICE_RESOURCES, step_id="wrong"))
    with pytest.raises(ValidationError):
        continue_with(pending, "alternate", SACRIFICE_RESOURCES, amount=1)
    with pytest.raises(TurnRejected, match="pending"):
        engine.submit(attempt(pending.revision, action="new", operation="new"))
    with pytest.raises(TurnRejected, match="current stage"):
        engine.submit(consequence(pending, operation="substitute"))

    continuation = continue_with(pending, "alternate", SACRIFICE_RESOURCES)
    done = engine.submit(continuation)
    assert done.stage == "completed"
    alternate = done.investigation.costs[-1]
    assert (alternate.source_id, alternate.requested, alternate.applied, alternate.remainder) == (
        first.step_id, 2, 2, 0
    )
    assert alternate.marked_unprepared
    assert done.investigation.outstanding_cost is None
    loaded = CampaignStore(path)
    assert loaded.load().character.conditions.has_impact(Impact.UNPREPARED)
    assert loaded.load().character.momentum == Momentum(-6, 1)
    assert (loaded.load().character.momentum.maximum, loaded.load().character.momentum.reset) == (9, 1)
    assert loaded.load().active_track.track.ticks == 8
    engine = GameplayController(loaded, dice_source=Dice())
    assert engine.submit(continuation) == done
    with pytest.raises(OperationConflict):
        engine.submit(continue_with(pending, "progress", _VOW))
    with pytest.raises(StaleRevision):
        engine.submit(continue_with(pending, "alternate", SACRIFICE_RESOURCES, operation="stale"))
    assert dice.calls == [6, 10, 10]
    assert len(loaded.history()) == 3


@pytest.mark.parametrize(("rank", "size"), [(Rank.TROUBLESOME, 12), (Rank.EXTREME, 2)])
def test_floor_progress_choice_clears_one_rank_unit_not_one_unit_per_point(tmp_path, rank, size):
    path, store = fixture(tmp_path, momentum=-6, ticks=2 * size, rank=rank)
    engine = GameplayController(store, dice_source=Dice(4, 9, 10))
    rolled = engine.submit(attempt())
    pending = engine.submit(consequence(
        rolled, price="suffer", cost=SufferCost(move_id=LOSE_MOMENTUM, amount=3, progress_track_id=_VOW),
    ))
    assert pending.stage == "awaiting_cost"
    assert pending.investigation.costs[-1].remainder == 3
    operation = continue_with(pending, "progress", _VOW)
    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    done = engine.submit(operation)
    assert done.stage == "completed"
    assert done.investigation.progress_payment.requested_marks == 1
    assert done.investigation.progress_payment.actual_ticks_changed == -size
    assert done.active_track.track.ticks == size
    assert done.momentum == -6
    assert engine.submit(operation) == done
    assert store.load().active_track.track.ticks == size


@pytest.mark.parametrize("ticks", [0, 3])
def test_insufficient_progress_is_not_a_no_cost_escape(tmp_path, ticks):
    _, store = fixture(tmp_path, momentum=-6, ticks=ticks)
    engine = GameplayController(store, dice_source=Dice(4, 9, 10))
    rolled = engine.submit(attempt())
    with pytest.raises(TurnRejected, match="relevant fixture track"):
        engine.submit(consequence(rolled, price="suffer", cost=SufferCost(
            move_id=LOSE_MOMENTUM, amount=2, progress_track_id="unrelated",
        )))
    view = engine.submit(consequence(rolled, price="suffer", cost=SufferCost(
        move_id=LOSE_MOMENTUM, amount=2, progress_track_id=_VOW,
    )))
    assert view.stage == "unsupported"
    assert view.investigation.legal_cost_options == ()
    assert view.investigation.costs[-1].remainder == 2
    assert view.active_track.track.ticks == ticks


@pytest.mark.parametrize(
    ("supply", "unprepared", "applied", "reason"),
    [
        (1, False, 1, "initial_supply_overflow"),
        (0, True, 0, "unprepared_requires_other_suffer"),
        (3, False, 3, None),
        (4, False, 3, None),
    ],
)
def test_supply_price_preserves_paid_and_unsupported_remainder(
    tmp_path, supply, unprepared, applied, reason
):
    path, store = fixture(tmp_path, supply=supply, unprepared=unprepared)
    engine = GameplayController(store, dice_source=Dice(4, 9, 10))
    rolled = engine.submit(attempt())
    request = consequence(rolled, price="suffer", cost=SufferCost(move_id=SACRIFICE_RESOURCES, amount=3))
    view = engine.submit(request)
    step = view.investigation.costs[-1]
    assert (step.requested, step.applied, step.remainder) == (3, applied, 3 - applied)
    assert step.marked_unprepared is (supply > 0 and supply == applied)
    assert view.stage == ("unsupported" if reason else "completed")
    assert view.investigation.unsupported_reason == reason
    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    assert engine.submit(request) == view
    assert store.load().character.conditions.supply == supply - applied
    if reason:
        with pytest.raises(TurnRejected, match="current stage"):
            engine.submit(consequence(view, operation="override"))


def test_unsupported_alternate_retains_original_partial_payment_and_required_cost(tmp_path):
    path, store = fixture(tmp_path, momentum=-5)
    engine = GameplayController(store, dice_source=Dice(4, 9, 10))
    rolled = engine.submit(attempt())
    pending = engine.submit(consequence(rolled, price="suffer", cost=SufferCost(
        move_id=LOSE_MOMENTUM, amount=3, alternate_move_id=_UNSUPPORTED, progress_track_id=_VOW,
    )))
    request = continue_with(pending, "alternate", _UNSUPPORTED)
    unsupported = engine.submit(request)
    assert unsupported.stage == "unsupported"
    first, second = unsupported.investigation.costs
    assert (first.requested, first.applied) == (3, 1)
    assert (second.move_id, second.requested, second.applied, second.remainder) == (_UNSUPPORTED, 2, 0, 2)
    assert unsupported.investigation.required_suffer_move == _UNSUPPORTED
    engine = GameplayController(CampaignStore(path), dice_source=Dice())
    assert engine.submit(request) == unsupported
    with pytest.raises(TurnRejected, match="not awaiting"):
        engine.submit(continue_with(unsupported, "progress", _VOW, operation="replace"))
    assert store.load().character.momentum == Momentum(-6)


def test_rejected_references_costs_and_bad_approach_never_draw_or_charge(tmp_path):
    _, store = fixture(tmp_path)
    dice = Dice(4, 3, 9)
    engine = GameplayController(store, dice_source=dice)
    for request in (
        attempt(target_fact_id="terminal"),
        attempt(risk_fact_id="terminal"),
        attempt(precaution_fact_ids=("sealed_transfer",)),
        attempt(required_modifier="asset"),
    ):
        with pytest.raises(TurnRejected):
            engine.submit(request)
    with pytest.raises(ValidationError):
        attempt(approach="health")
    with pytest.raises(ValidationError):
        attempt(base_value=5)
    assert dice.calls == []
    rolled = engine.submit(attempt())
    cost = SufferCost(move_id=SACRIFICE_RESOURCES, amount=1)
    for reference in (
        {"obligation": "access"}, {"target_fact_id": "terminal"},
        {"effect": "obstruct_access"}, {"fact_ids": ("sealed_transfer",)},
    ):
        with pytest.raises(TurnRejected):
            engine.submit(consequence(rolled, price="suffer", cost=cost, **reference))
    for amount in (True, 0, -1):
        with pytest.raises(ValidationError):
            SufferCost(move_id=SACRIFICE_RESOURCES, amount=amount)
    with pytest.raises(ValidationError):
        SufferCost(move_id=LOSE_MOMENTUM, amount=1, alternate_move_id=LOSE_MOMENTUM)
    with pytest.raises(ValidationError):
        SufferCost(move_id="starforged/moves/suffer/unknown", amount=1)
    with pytest.raises(ValidationError):
        consequence(rolled, price="random_table")
    assert store.load().character.conditions.supply == 5
    assert store.load().known_fact_ids == ("terminal", "service_hatch", "hatch_risk", "safety_tether")
    assert dice.calls == [6, 10, 10]
    paid = engine.submit(consequence(rolled, price="suffer", cost=cost))
    assert (paid.supply, paid.momentum, paid.hatch_access) == (4, 2, "open")


def test_cost_and_fiction_roll_back_together_on_journal_failure(tmp_path):
    path, store = fixture(tmp_path)
    engine = GameplayController(store, dice_source=Dice(4, 3, 9))
    rolled = engine.submit(attempt())
    request = consequence(rolled, price="suffer", cost=SufferCost(move_id=SACRIFICE_RESOURCES, amount=1))
    before = store.load()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER test_failure BEFORE INSERT ON turn_log "
            "BEGIN SELECT RAISE(ABORT, 'injected cost failure'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected cost failure"):
        engine.submit(request)
    assert CampaignStore(path).load() == before
    assert len(store.history()) == 1
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("DROP TRIGGER test_failure")
    done = engine.submit(request)
    assert engine.submit(request) == done
    assert (done.supply, done.hatch_access) == (4, "open")


def test_v1_is_rejected_without_modifying_file(tmp_path):
    path = tmp_path / "sf008.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA user_version = 1")
        connection.execute("CREATE TABLE campaign (singleton INTEGER PRIMARY KEY, state TEXT)")
        connection.execute("INSERT INTO campaign VALUES (1, 'old pending checkpoint')")
    previous = path.read_bytes()
    store = CampaignStore(path)
    with pytest.raises(ValueError, match="use the SF-008 checkout"):
        store.load()
    with pytest.raises(ValueError, match="use the SF-008 checkout"):
        GameplayController(store, dice_source=Dice()).submit(attempt())
    with pytest.raises(ValueError, match="use the SF-008 checkout"):
        store.initialize(research_fixture("fixture", "character", with_access=True))
    assert path.read_bytes() == previous

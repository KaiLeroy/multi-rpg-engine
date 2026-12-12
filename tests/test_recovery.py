import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.conditions import Conditions, Impact
from starforged.rules.momentum import Momentum
from starforged.rules.reference import ReferenceRepository
from starforged.rules.suffer_table import ENDURE_HARM
from starforged.turn import (
    HEAL, HEARTEN, RESUPPLY, LOSE_MOMENTUM, SACRIFICE_RESOURCES,
    ChooseBurn, ChooseRecovery, ChooseSuffer, ContinueCost, CostOption, FaceDanger, Recover,
    ResolveConsequence, StartAction, SufferCost, research_fixture,
)

TARGETS = {HEAL: "aid_station", HEARTEN: "quiet_refuge", RESUPPLY: "supply_locker"}


class Dice:
    def __init__(self, *faces):
        self.faces = iter(faces)
        self.calls = []

    def __call__(self, sides):
        self.calls.append(sides)
        return next(self.faces)


def fixture(tmp_path, *, health=1, spirit=2, supply=2, momentum=2, impacts=(), **stats):
    store = CampaignStore(tmp_path / "recovery #1.sqlite3")
    state = research_fixture("recovery-test", "character", with_access=True, with_recovery=True)
    conditions = Conditions(health=health, spirit=spirit, supply=supply)
    for impact in impacts:
        conditions = conditions.mark(impact, authorized=True)
    character = state.character.model_copy(update={
        "conditions": conditions, "momentum": Momentum(momentum, len(impacts)), **stats,
    })
    store.initialize(state.model_copy(update={"character": character}))
    return store


def reopen(store, dice=None, **kwargs):
    return GameplayController(CampaignStore(store.path), dice_source=dice or Dice(), **kwargs)


def start(move, approach, *, revision=0, action="recovery", operation="roll", **proposal):
    return StartAction(
        operation_id=operation, expected_revision=revision, action_id=action,
        proposal=Recover.model_validate({
            "move_id": move, "approach": approach, "target_fact_id": TARGETS[move], **proposal,
        }),
    )


def choose(view, choice, **changes):
    return ChooseRecovery.model_validate({
        "operation_id": f"select-{view.revision}", "expected_revision": view.revision,
        "action_id": view.action_id, "choice": choice, **changes,
    })


def resolve(view, fact, *, price="narrative", cost=None, **changes):
    return ResolveConsequence.model_validate({
        "operation_id": f"resolve-{view.revision}", "expected_revision": view.revision,
        "action_id": view.action_id, "target_fact_id": TARGETS[view.investigation.move_id],
        "obligation": view.investigation.obligation, "fact_ids": (fact,),
        "price": price, "cost": cost, **changes,
    })


@pytest.mark.parametrize(("iron", "wits", "approach", "base"), [
    (1, 4, "self_treat", 1), (4, 2, "self_treat", 2), (3, 3, "self_treat", 3),
    (4, 2, "receive_treatment", 4),
])
def test_heal_uses_authoritative_approach_stat(tmp_path, iron, wits, approach, base):
    store = fixture(tmp_path, iron=iron, wits=wits)
    done = reopen(store, Dice(6, 1, 2)).submit(start(HEAL, approach))
    assert done.stage == "completed" and done.health == 4
    assert done.investigation.roll.original.base_value == base
    assert done.investigation.recovery.benefit.gained == 3


@pytest.mark.parametrize(("approach", "base"), [
    ("barter", 4), ("threaten", 1), ("steal", 2), ("scavenge", 3),
])
def test_resupply_uses_authoritative_stat(tmp_path, approach, base):
    store = fixture(tmp_path, heart=4, iron=1, shadow=2, wits=3)
    rolled = reopen(store, Dice(6, 1, 2)).submit(start(RESUPPLY, approach))
    assert rolled.investigation.roll.original.base_value == base
    assert rolled.investigation.recovery.legal_choices == ("readiness",)
    assert rolled.supply == 2
    done = reopen(store).submit(choose(rolled, "readiness"))
    assert (done.stage, done.supply) == ("completed", 4)


@pytest.mark.parametrize(("move", "approach", "meter", "impact", "permanent", "expected"), [
    (HEAL, "self_treat", "health", Impact.WOUNDED, Impact.PERMANENTLY_HARMED, 3),
    (HEARTEN, "comfort", "spirit", Impact.SHAKEN, Impact.TRAUMATIZED, 3),
    (RESUPPLY, "barter", "supply", Impact.UNPREPARED, Impact.TRAUMATIZED, 3),
])
def test_clear_before_gain_and_raise_limits_without_free_momentum(
    tmp_path, move, approach, meter, impact, permanent, expected,
):
    store = fixture(tmp_path, momentum=8, impacts=(impact, permanent), heart=4)
    rolled = reopen(store, Dice(6, 1, 2)).submit(start(move, approach))
    done = reopen(store).submit(choose(rolled, "readiness")) if move == RESUPPLY else rolled
    assert getattr(done, meter) == expected
    assert done.investigation.recovery.benefit.cleared == impact
    assert done.impacts == (permanent,)
    assert store.load().character.momentum == Momentum(8, 1)
    if move == HEARTEN:
        assert done.investigation.roll.original.base_value == 4


@pytest.mark.parametrize(("selection", "momentum", "supply"), [
    ("lose_momentum", 0, 2), ("sacrifice_resources", 2, 0),
])
def test_heal_weak_benefit_precedes_both_cost_choices(tmp_path, selection, momentum, supply):
    store = fixture(tmp_path, impacts=(Impact.WOUNDED,))
    request = start(HEAL, "self_treat")
    rolled = reopen(store, Dice(4, 3, 10)).submit(request)
    assert rolled.health == 3 and rolled.impacts == ()
    assert rolled.investigation.recovery.legal_choices == ("lose_momentum", "sacrifice_resources")
    assert reopen(store).submit(request) == rolled
    payment = choose(rolled, selection)
    done = reopen(store).submit(payment)
    assert (done.stage, done.health, done.momentum, done.supply) == ("completed", 3, momentum, supply)
    assert (Impact.UNPREPARED in done.impacts) == (selection == "sacrifice_resources")
    assert reopen(store).submit(payment) == done
    with pytest.raises(OperationConflict):
        reopen(store).submit(choose(rolled, "sacrifice_resources" if selection == "lose_momentum" else "lose_momentum"))
    with pytest.raises(StaleRevision):
        reopen(store).submit(choose(rolled, selection, operation_id="stale"))


def test_heal_keeps_applied_recovery_when_unprepared_cost_is_unsupported(tmp_path):
    store = fixture(tmp_path, supply=0, impacts=(Impact.UNPREPARED,))
    rolled = reopen(store, Dice(4, 3, 10)).submit(start(HEAL, "self_treat"))
    pending = reopen(store).submit(choose(rolled, "sacrifice_resources"))
    assert pending.stage == "unsupported"
    assert pending.health == 4
    assert pending.investigation.outstanding_cost.remainder == 2
    assert pending.investigation.unsupported_reason == "unprepared_requires_other_suffer"
    assert reopen(store).view() == pending


def test_hearten_weak_requires_context_and_fixed_cost_after_recovery(tmp_path):
    store = fixture(tmp_path, impacts=(Impact.SHAKEN,), momentum=-6)
    rolled = reopen(store, Dice(4, 3, 10)).submit(start(HEARTEN, "comfort"))
    assert rolled.spirit == 3 and rolled.impacts == ()
    with pytest.raises(TurnRejected, match="price"):
        reopen(store).submit(resolve(rolled, "refuge_alarm"))
    with pytest.raises(TurnRejected, match="Lose Momentum"):
        reopen(store).submit(resolve(rolled, "refuge_alarm", price="suffer",
                                      cost=SufferCost(move_id=LOSE_MOMENTUM, amount=2)))
    pending = reopen(store).submit(resolve(
        rolled, "refuge_alarm", price="suffer",
        cost=SufferCost(move_id=LOSE_MOMENTUM, amount=1, progress_track_id="research_vow"),
    ))
    assert pending.stage == "awaiting_cost" and pending.spirit == 3
    done = reopen(store).submit(ContinueCost(
        operation_id="progress", expected_revision=pending.revision, action_id=pending.action_id,
        step_id=pending.investigation.outstanding_cost.step_id,
        option=CostOption(kind="progress", target_id="research_vow"),
    ))
    assert (done.stage, done.spirit, done.active_track.track.ticks) == ("completed", 3, 4)


def test_resupply_item_keeps_unprepared_and_is_unique(tmp_path):
    store = fixture(tmp_path, momentum=8, supply=0, impacts=(Impact.UNPREPARED,))
    rolled = reopen(store, Dice(6, 1, 2)).submit(start(RESUPPLY, "scavenge", needed_item_id="oxygen_regulator"))
    assert rolled.investigation.recovery.legal_choices == ("readiness", "item")
    payment = choose(rolled, "item")
    done = reopen(store).submit(payment)
    assert done.owned_items == ("oxygen_regulator",)
    assert done.supply == 0 and done.impacts == (Impact.UNPREPARED,)
    assert done.momentum == 9
    assert not store.load().recovery_site.item_available
    assert reopen(store).submit(payment) == done
    with pytest.raises(TurnRejected, match="already resolved"):
        reopen(store).submit(start(
            RESUPPLY, "scavenge", revision=done.revision, action="again",
            operation="again", needed_item_id="oxygen_regulator",
        ))


@pytest.mark.parametrize("price", ["narrative", "suffer"])
def test_resupply_weak_withholds_item_until_obstacle_is_settled(tmp_path, price):
    store = fixture(tmp_path)
    rolled = reopen(store, Dice(4, 3, 10)).submit(start(RESUPPLY, "scavenge", needed_item_id="oxygen_regulator"))
    selection = choose(rolled, "item")
    selected = reopen(store).submit(selection)
    assert selected.stage == "awaiting_consequence"
    assert selected.owned_items == () and selected.supply == 2
    assert selected.investigation.recovery.benefit is None
    assert reopen(store).submit(selection) == selected
    request = resolve(selected, "locker_interlock", price=price, cost=(
        SufferCost(move_id=LOSE_MOMENTUM, amount=2) if price == "suffer" else None
    ))
    done = reopen(store).submit(request)
    assert done.stage == "completed" and done.owned_items == ("oxygen_regulator",)
    assert done.service_lights is (price == "suffer")
    assert done.momentum == (3 if price == "narrative" else 1)
    assert reopen(store).submit(request) == done


@pytest.mark.parametrize("complete", [False, True])
def test_resupply_does_not_award_while_child_pending(tmp_path, complete):
    store = fixture(tmp_path)
    rolled = reopen(store, Dice(4, 3, 10)).submit(start(RESUPPLY, "scavenge", needed_item_id="oxygen_regulator"))
    selected = reopen(store).submit(choose(rolled, "item"))
    pending = reopen(store, Dice(1, 9, 9)).submit(resolve(
        selected, "locker_interlock", price="suffer", cost=SufferCost(move_id=ENDURE_HARM, amount=1),
    ))
    assert pending.health == 0 and pending.owned_items == ()
    assert pending.investigation.suffer.stage == "miss_cost"
    assert pending.investigation.recovery.benefit is None
    choice = ChooseSuffer(
        operation_id="miss-cost", expected_revision=pending.revision, action_id=pending.action_id,
        child_id=pending.investigation.suffer.child_id, choice="lose_momentum" if complete else "lose_meter",
    )
    follow = reopen(store).submit(choice)
    if complete:
        assert follow.stage == "awaiting_suffer" and follow.owned_items == ()
        done = reopen(store).submit(ChooseSuffer(
            operation_id="mark", expected_revision=follow.revision, action_id=follow.action_id,
            child_id=follow.investigation.suffer.child_id, choice="mark_temporary",
        ))
        assert done.stage == "completed" and done.owned_items == ("oxygen_regulator",)
    else:
        assert follow.stage == "unsupported" and follow.owned_items == ()
        assert follow.investigation.outstanding_cost.remainder == 1


@pytest.mark.parametrize(("move", "approach", "fact"), [
    (HEAL, "self_treat", "aid_setback"), (HEARTEN, "comfort", "refuge_setback"),
    (RESUPPLY, "steal", "locker_setback"),
])
def test_miss_commits_contextual_price_without_benefit(tmp_path, move, approach, fact):
    store = fixture(tmp_path)
    rolled = reopen(store, Dice(1, 9, 10)).submit(start(move, approach))
    assert rolled.investigation.required_fate_move.endswith("/pay_the_price")
    with pytest.raises(TurnRejected):
        reopen(store).submit(resolve(rolled, "hatch_obstructed"))
    done = reopen(store).submit(resolve(rolled, fact))
    assert (done.health, done.spirit, done.supply, done.momentum) == (1, 2, 2, 2)
    assert done.investigation.recovery.benefit is None
    assert [visible.fact_id for visible in done.facts] == [fact]
    assert done.owned_items == ()


def test_recovery_burn_before_award_and_negative_momentum_keeps_original(tmp_path):
    store = fixture(tmp_path, health=4, momentum=9)
    pending = reopen(store, Dice(1, 6, 7)).submit(start(HEAL, "self_treat"))
    assert pending.stage == "awaiting_burn" and pending.health == 4
    assert pending.investigation.roll.original.outcome == "miss"
    done = reopen(store).submit(ChooseBurn(
        operation_id="burn", expected_revision=pending.revision, action_id=pending.action_id, burn=True
    ))
    assert (done.health, done.momentum) == (5, 2)
    assert done.investigation.recovery.benefit.gained == 1

    other = tmp_path / "other"
    other.mkdir()
    store = fixture(other, momentum=-4)
    roll = reopen(store, Dice(4, 1, 2)).submit(start(HEAL, "self_treat"))
    assert roll.investigation.roll.original.action_die == 4
    assert roll.investigation.roll.action_die_cancelled
    assert roll.investigation.final.outcome == "miss"


def test_invalid_trigger_approach_target_and_modifier_draw_nothing(tmp_path):
    store = fixture(tmp_path)
    dice = Dice()
    engine = reopen(store, dice)
    for op in (
        start(HEAL, "comfort"), start(HEAL, "self_treat", target_fact_id="quiet_refuge"),
        start(HEAL, "self_treat", required_modifier="asset"),
        start(RESUPPLY, "scavenge", needed_item_id="missing"),
    ):
        with pytest.raises(TurnRejected):
            engine.submit(op)
    with pytest.raises(ValidationError):
        start(HEAL, "companion_treatment")
    assert dice.calls == [] and store.history() == ()


def test_item_transfer_rolls_back_with_journal_failure(tmp_path):
    store = fixture(tmp_path)
    rolled = reopen(store, Dice(6, 1, 2)).submit(start(RESUPPLY, "barter", needed_item_id="oxygen_regulator"))
    request = choose(rolled, "item")
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute("CREATE TRIGGER fail_item BEFORE INSERT ON turn_log BEGIN SELECT RAISE(ABORT, 'injected'); END")
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        reopen(store).submit(request)
    assert reopen(store).view() == rolled
    assert store.load().recovery_site.item_available
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute("DROP TRIGGER fail_item")
    done = reopen(store).submit(request)
    assert done.owned_items == ("oxygen_regulator",)
    assert reopen(store).submit(request) == done


def test_suffer_then_recover_in_same_fixture(tmp_path):
    store = fixture(tmp_path, health=3)
    engine = reopen(store, Dice(4, 3, 10))
    rolled = engine.submit(StartAction(
        operation_id="hatch", expected_revision=0, action_id="access",
        proposal=FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"),
    ))
    cost = engine.submit(ResolveConsequence(
        operation_id="injury", expected_revision=rolled.revision, action_id=rolled.action_id,
        fact_ids=("hatch_open",), price="suffer", obligation="access_and_suffer",
        target_fact_id="service_hatch", effect="open_access", cost=SufferCost(move_id=ENDURE_HARM, amount=1),
    ))
    done = reopen(store).submit(ChooseSuffer(
        operation_id="accept", expected_revision=cost.revision, action_id=cost.action_id,
        child_id=cost.investigation.suffer.child_id, choice="accept_loss",
    ))
    assert done.health == 2
    healed = reopen(store, Dice(6, 1, 2)).submit(start(HEAL, "self_treat", revision=done.revision))
    assert healed.stage == "completed"
    assert healed.health == 5 and healed.hatch_access == "open"
    assert reopen(store).view() == healed


@pytest.mark.parametrize("progress", [False, True])
def test_table_followup_is_not_displayed_as_unpaid_cost(tmp_path, progress):
    store = fixture(tmp_path, health=1, momentum=-6 if progress else 2, impacts=(Impact.WOUNDED, Impact.PERMANENTLY_HARMED))
    source = Dice(4, 3, 10, 1, 9, 9, 1, 1)
    references = ReferenceRepository(Path(__file__).resolve().parents[1] / "data/datasworn")
    engine = reopen(store, source, reference=references)
    rolled = engine.submit(StartAction(
        operation_id="hatch", expected_revision=0, action_id="access",
        proposal=FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"),
    ))
    miss = engine.submit(ResolveConsequence(
        operation_id="injury", expected_revision=rolled.revision, action_id=rolled.action_id,
        fact_ids=("hatch_open",), price="suffer", obligation="access_and_suffer",
        target_fact_id="service_hatch", effect="open_access",
        cost=SufferCost(move_id=ENDURE_HARM, amount=1,
                        progress_track_id="research_vow" if progress else None),
    ))
    result = engine.submit(ChooseSuffer(
        operation_id="pay", expected_revision=miss.revision, action_id=miss.action_id,
        child_id=miss.investigation.suffer.child_id, choice="lose_momentum",
    ))
    if progress:
        assert result.investigation.outstanding_cost.remainder == 2
        result = engine.submit(ContinueCost(
            operation_id="progress", expected_revision=result.revision, action_id=result.action_id,
            step_id=result.investigation.outstanding_cost.step_id,
            option=CostOption(kind="progress", target_id="research_vow"),
        ))
        assert result.active_track.track.ticks == 4
    assert result.stage == "unsupported"
    assert result.investigation.suffer.table.follow_up == "heal_above_zero_or_face_death"
    assert [cost.applied for cost in result.investigation.costs] == [1, 0 if progress else 2]
    assert result.investigation.outstanding_cost is None
    assert reopen(store).view() == result


def test_additive_v3_pending_state_and_receipt_migrate_on_first_write(tmp_path):
    store = CampaignStore(tmp_path / "legacy.sqlite3")
    store.initialize(research_fixture("v3-fixture", "character", with_access=True))
    engine = reopen(store, Dice(4, 3, 10))
    operation = StartAction(
        operation_id="hatch", expected_revision=0, action_id="access",
        proposal=FaceDanger(approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk"),
    )
    roll = engine.submit(operation)
    with closing(sqlite3.connect(store.path)) as db, db:
        state = json.loads(db.execute("SELECT state FROM campaign").fetchone()[0])
        state.pop("recovery_site")
        state["pending"].pop("recovery")
        receipt = json.loads(db.execute("SELECT event FROM turn_log").fetchone()[0])
        for key in ("owned_items", "service_lights"):
            receipt["view"].pop(key)
        receipt["view"]["investigation"].pop("recovery")
        original_receipt = json.dumps(receipt)
        db.execute("UPDATE campaign SET state = ?", (json.dumps(state),))
        db.execute("UPDATE turn_log SET event = ?", (original_receipt,))
        db.execute("PRAGMA user_version = 3")
    assert reopen(store).submit(operation) == roll
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
    completed = reopen(store).submit(ResolveConsequence(
        operation_id="pay", expected_revision=roll.revision, action_id=roll.action_id,
        fact_ids=("hatch_open",), price="suffer", obligation="access_and_suffer",
        target_fact_id="service_hatch", effect="open_access", cost=SufferCost(move_id=LOSE_MOMENTUM, amount=1),
    ))
    assert completed.stage == "completed" and completed.momentum == 1
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 10
        assert db.execute("SELECT event FROM turn_log WHERE revision = 1").fetchone()[0] == original_receipt


def test_hearten_applied_benefit_survives_an_unresolved_suffer_child(tmp_path):
    store = fixture(tmp_path, health=1, momentum=-6)
    rolled = reopen(store, Dice(4, 3, 10)).submit(start(HEARTEN, "comfort"))
    assert rolled.spirit == 4
    price = resolve(rolled, "refuge_alarm", price="suffer", cost=SufferCost(
        move_id=LOSE_MOMENTUM, amount=1, alternate_move_id=ENDURE_HARM,
    ))
    pending = reopen(store).submit(price)
    assert pending.spirit == 4 and pending.stage == "awaiting_cost"
    child = reopen(store, Dice(1, 9, 9)).submit(ContinueCost(
        operation_id="alternate", expected_revision=pending.revision, action_id=pending.action_id,
        step_id=pending.investigation.outstanding_cost.step_id,
        option=CostOption(kind="alternate", target_id=ENDURE_HARM),
    ))
    blocked = reopen(store).submit(ChooseSuffer(
        operation_id="extra-harm", expected_revision=child.revision, action_id=child.action_id,
        child_id=child.investigation.suffer.child_id, choice="lose_meter",
    ))
    assert blocked.stage == "unsupported" and blocked.spirit == 4
    assert blocked.investigation.outstanding_cost.remainder == 1
    assert blocked.investigation.recovery.benefit.gained == 2
    assert reopen(store).submit(price) == pending
    assert reopen(store).view() == blocked

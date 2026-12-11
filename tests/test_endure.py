import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest
from pydantic import ValidationError

from starforged.campaign_store import CampaignStore, OperationConflict, StaleRevision
from starforged.controller import GameplayController, TurnRejected
from starforged.rules.conditions import Conditions, Impact
from starforged.rules.momentum import Momentum
from starforged.rules.reference import ReferenceRepository
from starforged.rules.suffer_table import ENDURE_HARM, ENDURE_STRESS, draw_suffer_table
from starforged.turn import (
    GATHER_INFORMATION,
    LOSE_MOMENTUM,
    SACRIFICE_RESOURCES,
    ChooseSuffer,
    ContinueCost,
    CostOption,
    FaceDanger,
    Investigate,
    ResolveConsequence,
    StartAction,
    SufferCost,
    research_fixture,
)

MOVES = [
    (ENDURE_HARM, "health", "iron", Impact.WOUNDED, Impact.PERMANENTLY_HARMED),
    (ENDURE_STRESS, "spirit", "heart", Impact.SHAKEN, Impact.TRAUMATIZED),
]


class Dice:
    def __init__(self, *faces):
        self.faces = iter(faces)
        self.calls = []

    def __call__(self, sides):
        self.calls.append(sides)
        return next(self.faces)


@pytest.fixture(scope="module")
def reference():
    return ReferenceRepository(Path(__file__).resolve().parents[1] / "data/datasworn")


def setup(tmp_path, *, health=5, spirit=5, current=2, impacts=(), **stats):
    store = CampaignStore(tmp_path / "endure #1.sqlite3")
    state = research_fixture("fixture", "character", with_access=True)
    conditions = Conditions(health=health, spirit=spirit)
    for impact in impacts:
        conditions = conditions.mark(impact, authorized=True)
    character = state.character.model_copy(update={
        "conditions": conditions, "momentum": Momentum(current, len(impacts)), **stats,
    })
    store.initialize(state.model_copy(update={"character": character}))
    return store


def parent(engine, *, gather=False):
    return engine.submit(StartAction(
        operation_id="parent", expected_revision=0, action_id="attempt",
        proposal=Investigate(move_id=GATHER_INFORMATION, target_fact_id="terminal")
        if gather else FaceDanger(
            approach="iron", target_fact_id="service_hatch", risk_fact_id="hatch_risk",
            precaution_fact_ids=("safety_tether",),
        ),
    ))


def consequence(view, move, amount=1, **routing):
    obligation = view.investigation.obligation
    facts = {
        "clue_and_complication": ("archive_index", "purge_warning"),
        "threat_and_price": ("sealed_transfer",),
        "access_and_suffer": ("hatch_open",),
        "access_setback_and_price": ("hatch_obstructed",),
    }
    face = obligation.startswith("access")
    return ResolveConsequence(
        operation_id="price", expected_revision=view.revision, action_id=view.action_id,
        price="suffer", obligation=obligation,
        target_fact_id="service_hatch" if face else "terminal",
        effect=("open_access" if obligation == "access_and_suffer" else "obstruct_access") if face else None,
        fact_ids=facts[obligation], cost=SufferCost(move_id=move, amount=amount, **routing),
    )


def decide(view, choice, **changes):
    return ChooseSuffer.model_validate({
        "operation_id": f"{choice}-{view.revision}", "expected_revision": view.revision,
        "action_id": view.action_id, "child_id": view.investigation.suffer.child_id,
        "choice": choice, **changes,
    })


def reopen(store, dice=None, **kwargs):
    return GameplayController(CampaignStore(store.path), dice_source=dice or Dice(), **kwargs)


@pytest.mark.parametrize(("move", "meter", "stat", "temporary", "permanent"), MOVES)
@pytest.mark.parametrize("gather", [False, True])
def test_accepting_positive_meter_loss_keeps_parent_and_uses_no_child_rng(
    tmp_path, move, meter, stat, temporary, permanent, gather
):
    store = setup(tmp_path)
    rng = Dice(4, 3, 10)
    engine = reopen(store, rng)
    rolled = parent(engine, gather=gather)
    price = consequence(rolled, move)
    pending = engine.submit(price)
    assert pending.investigation.roll == rolled.investigation.roll
    assert pending.investigation.suffer.parent_action_id == rolled.action_id
    assert pending.investigation.suffer.legal_choices == ("resist", "accept_loss")
    assert getattr(pending, meter) == 4
    step = pending.investigation.costs[0]
    assert (step.requested, step.applied, step.remainder) == (1, 1, 0)
    engine = reopen(store)
    assert engine.view() == pending
    assert engine.submit(price) == pending
    request = decide(pending, "accept_loss")
    done = engine.submit(request)
    assert done.investigation.suffer.stage == done.stage == "completed"
    assert done.investigation.suffer.decisions == ("accept_loss",)
    assert done.investigation.suffer.roll is None
    assert getattr(done, meter) == 4
    assert done.momentum == (3 if gather else 2)
    assert reopen(store).submit(request) == done
    assert store.load().pending is None
    assert len(store.history()) == 3
    assert rng.calls == [6, 10, 10]


@pytest.mark.parametrize(("move", "meter", "stat", "temporary", "permanent"), MOVES)
@pytest.mark.parametrize(("before", "stat_value", "base"), [(5, 2, 4), (2, 3, 3), (3, 2, 2)])
def test_resistance_uses_post_loss_maximum_and_strong_recovery(
    tmp_path, move, meter, stat, temporary, permanent, before, stat_value, base
):
    store = setup(tmp_path, **{meter: before, stat: stat_value, "edge": 2})
    rng = Dice(4, 3, 10, 6, 2, 2)
    engine = reopen(store, rng)
    rolled = engine.submit(StartAction(
        operation_id="parent", expected_revision=0, action_id="attempt",
        proposal=FaceDanger(approach="edge", target_fact_id="service_hatch", risk_fact_id="hatch_risk"),
    ))
    pending = engine.submit(consequence(rolled, move))
    request = decide(pending, "resist")
    hit = reopen(store, rng).submit(request)
    assert hit.investigation.suffer.roll.original.base_value == base
    assert hit.investigation.suffer.roll.match
    assert hit.investigation.suffer.legal_choices == ("recover", "gain_momentum")
    assert reopen(store).submit(request) == hit
    with pytest.raises(StaleRevision):
        reopen(store).submit(decide(pending, "accept_loss", operation_id="late"))
    with pytest.raises(OperationConflict):
        reopen(store).submit(decide(pending, "accept_loss", operation_id=request.operation_id))
    done = reopen(store).submit(decide(hit, "recover"))
    assert getattr(done, meter) == before
    assert done.investigation.suffer.final.outcome == "strong_hit"
    assert rng.calls == [6, 10, 10, 6, 10, 10]


@pytest.mark.parametrize("branch", ["progress", "alternate", "unsupported"])
def test_mandatory_roll_waits_for_overflow_payment(tmp_path, branch):
    store = setup(tmp_path, health=1, current=-5)
    rng = Dice(4, 8, 9, 6, 2, 3)
    engine = reopen(store, rng)
    rolled = parent(engine)
    routing = {
        "progress": {"progress_track_id": "research_vow"},
        "alternate": {"alternate_move_id": SACRIFICE_RESOURCES},
        "unsupported": {},
    }[branch]
    payment = consequence(rolled, ENDURE_HARM, amount=3, **routing)
    cost = engine.submit(payment)
    assert cost.health == 0
    assert cost.momentum == -6
    child = cost.investigation.suffer
    assert child.roll is None
    initial, overflow = cost.investigation.costs
    assert (initial.requested, initial.applied, initial.remainder) == (3, 1, 2)
    assert (overflow.source_id, overflow.requested, overflow.applied, overflow.remainder) == (
        initial.step_id, 2, 1, 1
    )
    assert rng.calls == [6, 10, 10]
    assert reopen(store).submit(payment) == cost
    if branch == "unsupported":
        assert cost.stage == "unsupported" and child.stage == "blocked"
        assert cost.investigation.outstanding_cost == overflow
        return

    assert cost.stage == "awaiting_cost"
    assert len(cost.investigation.legal_cost_options) == 1
    request = ContinueCost(
        operation_id="overflow", expected_revision=cost.revision, action_id=cost.action_id,
        step_id=overflow.step_id, option=cost.investigation.legal_cost_options[0],
    )
    resumed = reopen(store, rng).submit(request)
    assert resumed.investigation.suffer.roll.original.base_value == 1
    assert resumed.investigation.suffer.roll.action_die_cancelled
    assert resumed.investigation.suffer.stage == "miss_cost"
    assert resumed.investigation.suffer.decisions == ()
    assert reopen(store).submit(request) == resumed
    if branch == "progress":
        assert resumed.active_track.track.ticks == 4
        assert resumed.investigation.suffer.progress_payments[0].actual_ticks_changed == -4
    else:
        assert resumed.supply == 4
        assert resumed.investigation.costs[-1].applied == 1
    assert rng.calls == [6, 10, 10, 6, 10, 10]


def test_endure_can_be_the_equal_alternate_payment(tmp_path):
    store = setup(tmp_path, current=-5)
    rng = Dice(4, 8, 9)
    engine = reopen(store, rng)
    rolled = parent(engine)
    pending = engine.submit(consequence(
        rolled, LOSE_MOMENTUM, amount=3, alternate_move_id=ENDURE_STRESS
    ))
    initial = pending.investigation.outstanding_cost
    request = ContinueCost(
        operation_id="alternate", expected_revision=pending.revision, action_id=pending.action_id,
        step_id=initial.step_id, option=CostOption(kind="alternate", target_id=ENDURE_STRESS),
    )
    child = reopen(store).submit(request)
    actual = child.investigation.costs[-1]
    assert (actual.source_id, actual.requested, actual.applied) == (initial.step_id, 2, 2)
    assert child.spirit == 3
    assert reopen(store).submit(request) == child
    assert reopen(store).submit(decide(child, "accept_loss")).stage == "completed"
    assert rng.calls == [6, 10, 10]


@pytest.mark.parametrize("burn", [True, False])
def test_child_burn_is_independent_and_reset_precedes_reward(tmp_path, burn):
    store = setup(tmp_path, current=9, health=2)
    rng = Dice(4, 1, 10, 1, 5, 6)
    engine = reopen(store, rng)
    rolled = parent(engine, gather=True)
    assert rolled.investigation.final.outcome == "weak_hit"
    pending = engine.submit(consequence(rolled, ENDURE_HARM))
    prompt = reopen(store, rng).submit(decide(pending, "resist"))
    assert prompt.investigation.suffer.legal_choices == ("burn", "decline_burn")
    choice = decide(prompt, "burn" if burn else "decline_burn")
    chosen = reopen(store).submit(choice)
    assert reopen(store).submit(choice) == chosen
    assert chosen.investigation.roll == rolled.investigation.roll
    assert chosen.investigation.burn_choice is None
    assert chosen.momentum == (2 if burn else 9)
    assert chosen.investigation.suffer.final.outcome == ("strong_hit" if burn else "miss")
    if burn:
        done = reopen(store).submit(decide(chosen, "gain_momentum"))
        assert done.momentum == 4  # reset 2, child gain 1, Gather Information gain 1


@pytest.mark.parametrize("outcome", ["strong", "weak"])
@pytest.mark.parametrize(("move", "meter", "stat", "temporary", "permanent"), MOVES)
def test_temporary_impact_blocks_recovery_without_an_extra_choice(
    tmp_path, outcome, move, meter, stat, temporary, permanent
):
    store = setup(tmp_path, impacts=(temporary,))
    rng = Dice(4, 3, 10, 6, 3, 4 if outcome == "strong" else 10)
    engine = reopen(store, rng)
    pending = engine.submit(consequence(parent(engine), move))
    done = reopen(store, rng).submit(decide(pending, "resist"))
    assert done.stage == "completed"
    assert done.momentum == (3 if outcome == "strong" else 2)
    assert getattr(done, meter) == 4
    assert temporary in done.impacts
    assert done.investigation.suffer.legal_choices == ()


@pytest.mark.parametrize("trade", [True, False])
@pytest.mark.parametrize("floor", [True, False])
def test_weak_hit_trade_waits_for_payment(tmp_path, trade, floor):
    store = setup(tmp_path, current=-6 if floor else 2)
    rng = Dice(4, 3, 10, 5, 2, 10)
    engine = reopen(store, rng)
    pending = engine.submit(consequence(
        parent(engine), ENDURE_STRESS, progress_track_id="research_vow"
    ))
    weak = reopen(store, rng).submit(decide(pending, "resist"))
    assert weak.investigation.suffer.legal_choices == ("trade_momentum", "press_on")
    chosen = reopen(store).submit(decide(weak, "trade_momentum" if trade else "press_on"))
    if floor and trade:
        assert chosen.stage == "awaiting_cost"
        assert chosen.spirit == 4
        step = chosen.investigation.outstanding_cost
        assert (step.requested, step.applied) == (1, 0)
        chosen = reopen(store).submit(ContinueCost(
            operation_id="trade-progress", expected_revision=chosen.revision, action_id=chosen.action_id,
            step_id=step.step_id, option=CostOption(kind="progress", target_id="research_vow"),
        ))
        assert chosen.active_track.track.ticks == 4
    assert chosen.stage == "completed"
    assert chosen.spirit == (5 if trade else 4)
    assert chosen.momentum == (-6 if floor else 1 if trade else 2)


@pytest.mark.parametrize(("move", "meter", "stat", "temporary", "permanent"), MOVES)
@pytest.mark.parametrize("impact_choice", ["mark_temporary", "mark_permanent"])
def test_zero_after_extra_loss_offers_impact_and_updates_momentum_limits(
    tmp_path, move, meter, stat, temporary, permanent, impact_choice
):
    store = setup(tmp_path, current=10, **{meter: 2})
    rng = Dice(4, 3, 8, 1, 10, 10)
    engine = reopen(store, rng)
    rolled = parent(engine)
    assert rolled.stage == "awaiting_burn"
    from starforged.turn import ChooseBurn
    rolled = engine.submit(ChooseBurn(
        operation_id="no-parent-burn", expected_revision=rolled.revision,
        action_id=rolled.action_id, burn=False,
    ))
    pending = engine.submit(consequence(rolled, move))
    miss = reopen(store, rng).submit(decide(pending, "resist"))
    assert miss.investigation.suffer.final.outcome == "miss"
    cost = reopen(store).submit(decide(miss, "lose_meter"))
    assert getattr(cost, meter) == 0
    assert cost.investigation.suffer.legal_choices == ("mark_temporary", "mark_permanent", "roll_table")
    done = reopen(store).submit(decide(cost, impact_choice))
    assert done.stage == "completed"
    impact = temporary if impact_choice == "mark_temporary" else permanent
    assert done.investigation.suffer.impact == impact
    assert done.impacts == (impact,)
    assert store.load().character.momentum == Momentum(9, 1)


def test_extra_meter_loss_at_zero_remains_unresolved(tmp_path):
    store = setup(tmp_path, health=1)
    rng = Dice(4, 3, 10, 1, 9, 9)
    engine = reopen(store, rng)
    pending = engine.submit(consequence(parent(engine), ENDURE_HARM))
    assert pending.investigation.suffer.stage == "miss_cost"
    blocked = reopen(store).submit(decide(pending, "lose_meter"))
    assert blocked.stage == "unsupported"
    assert blocked.investigation.unsupported_reason == "extra_meter_loss_at_zero"
    assert blocked.investigation.outstanding_cost.remainder == 1
    assert blocked.investigation.suffer.roll == pending.investigation.suffer.roll
    assert blocked.momentum == 2 and blocked.impacts == ()


@pytest.mark.parametrize(("move", "meter", "stat", "temporary", "permanent"), MOVES)
@pytest.mark.parametrize("forced", [True, False])
@pytest.mark.parametrize("value", [11, 100])
def test_table_results_are_committed_and_followups_remain_pending(
    tmp_path, reference, move, meter, stat, temporary, permanent, forced, value
):
    store = setup(tmp_path, impacts=(temporary, permanent) if forced else (), **{meter: 1})
    rng = Dice(4, 3, 10, 1, 9, 9, *(int(digit) or 10 for digit in f"{value % 100:02d}"))
    engine = reopen(store, rng, reference=reference)
    pending = engine.submit(consequence(parent(engine), move))
    pay = decide(pending, "lose_momentum")
    paid = reopen(store, rng, reference=reference).submit(pay)
    if forced:
        request, result = pay, paid
    else:
        assert paid.investigation.suffer.legal_choices == ("mark_temporary", "mark_permanent", "roll_table")
        request = decide(paid, "roll_table")
        result = reopen(store, rng, reference=reference).submit(request)
    assert result.momentum == 0
    assert result.investigation.suffer.table.roll.value == value
    assert result.investigation.suffer.table.roll.match
    assert result.investigation.suffer.table.table_id.endswith(move.rsplit("/", 1)[1])
    assert result.investigation.suffer.table.follow_up == (
        None if value == 100 else "heal_above_zero_or_face_death" if move == ENDURE_HARM else "forsake_your_vow"
    )
    assert result.stage == ("completed" if value == 100 else "unsupported")
    assert reopen(store).submit(request) == result
    assert rng.calls == [6, 10, 10, 6, 10, 10, 10, 10]


@pytest.mark.parametrize(("move", "rows"), [
    (ENDURE_HARM, [(1, 10, "face_death"), (11, 20, "heal_above_zero_or_face_death"),
                  (21, 35, "unconscious_or_face_death"), (36, 50, "reroll_before_vigorous_activity"),
                  (51, 100, None)]),
    (ENDURE_STRESS, [(1, 10, "face_desolation"), (11, 25, "forsake_your_vow"),
                    (26, 50, "fear_or_compulsion"), (51, 100, None)]),
])
def test_every_endure_table_range_and_original_digits(reference, move, rows):
    for low, high, follow_up in rows:
        for value in range(low, high + 1):
            tens, units = map(int, f"{value % 100:02d}")
            dice = Dice(tens or 10, units or 10)
            result = draw_suffer_table(reference, move, dice_source=dice)
            assert (result.roll.tens, result.roll.units, result.roll.value) == (tens, units, value)
            assert (result.minimum, result.maximum, result.follow_up) == (low, high, follow_up)
            raw = next(row for row in reference.get(result.table_id)["rows"] if row["min"] == low)
            assert result.raw_text == raw["text"]
            assert dice.calls == [10, 10]
            if follow_up == "reroll_before_vigorous_activity":
                assert "minutes" not in result.instruction


def test_pay_the_price_remains_excluded(reference):
    with pytest.raises(ValidationError, match="different suffer move"):
        SufferCost(move_id=ENDURE_HARM, amount=1, alternate_move_id=LOSE_MOMENTUM)
    dice = Dice()
    with pytest.raises(ValueError, match="Unsupported Endure table"):
        draw_suffer_table(reference, "starforged/moves/fate/pay_the_price", dice_source=dice)
    with pytest.raises(ValueError, match="unsupported"):
        reference.oracle_row("starforged/oracles/moves/pay_the_price", 100)
    assert dice.calls == []


def test_concurrent_child_replay_and_atomic_rollback(tmp_path):
    store = setup(tmp_path)
    engine = reopen(store, Dice(4, 3, 10))
    pending = engine.submit(consequence(parent(engine), ENDURE_HARM))
    request = decide(pending, "resist")
    with pytest.raises(TurnRejected):
        reopen(store).submit(decide(pending, "recover"))
    with pytest.raises(TurnRejected):
        reopen(store).submit(decide(pending, "resist", child_id="wrong"))
    with pytest.raises(ValidationError):
        decide(pending, "resist", dice=(6, 1, 1))
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER fail_child BEFORE INSERT ON turn_log "
            "BEGIN SELECT RAISE(ABORT, 'injected'); END"
        )
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        reopen(store, Dice(6, 1, 1)).submit(request)
    assert reopen(store).view() == pending
    with closing(sqlite3.connect(store.path)) as connection, connection:
        connection.execute("DROP TRIGGER fail_child")
    dice = Dice(6, 1, 1)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = executor.map(lambda _: reopen(store, dice).submit(request), range(2))
    assert first == second
    assert dice.calls == [6, 10, 10]
    assert len(store.history()) == 3


def test_v2_file_is_left_intact(tmp_path):
    path = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("PRAGMA user_version = 2")
        connection.execute("CREATE TABLE campaign (data TEXT)")
        connection.execute("INSERT INTO campaign VALUES ('pending SF-009 action')")
    original = path.read_bytes()
    store = CampaignStore(path)
    with pytest.raises(ValueError, match="use the SF-009 checkout"):
        store.load()
    with pytest.raises(ValueError, match="use the SF-009 checkout"):
        store.initialize(research_fixture("new-fixture", "character"))
    assert path.read_bytes() == original

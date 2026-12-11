from dataclasses import FrozenInstanceError, replace

import pytest

from starforged.rules.action_roll import resolve_action_roll
from starforged.rules.conditions import (
    ConditionContext,
    Conditions,
    Impact,
    MarkedImpact,
    Meter,
    VehicleCondition,
    VehicleTrouble,
    VehicleType,
)
from starforged.rules.momentum import Momentum, evaluate_momentum, finalize_momentum_roll


@pytest.mark.parametrize("meter", list(Meter))
def test_condition_values_and_gain_cap(meter):
    assert Conditions().value(meter) == 5
    empty = Conditions(**{meter.value: 0})
    change = empty.gain(meter, 7)
    assert (change.requested_amount, change.actual_change, change.unapplied_loss) == (7, 5, 0)
    assert change.state.value(meter) == 5
    assert change.state.gain(meter, 1).actual_change == 0
    assert empty.value(meter) == 0
    result = resolve_action_roll(
        action_die=4, challenge_die_1=5, challenge_die_2=8, base_value=change.state.value(meter)
    )
    assert result.action_score == 9


@pytest.mark.parametrize("meter", [Meter.HEALTH, Meter.SPIRIT])
@pytest.mark.parametrize(("amount", "after", "unapplied"), [(1, 1, 0), (2, 0, 0), (4, 0, 2)])
def test_health_and_spirit_leave_overflow_without_marking_impacts(meter, amount, after, unapplied):
    before = Conditions(**{meter.value: 2})
    change = before.lose(meter, amount)
    assert change.state.value(meter) == after
    assert (change.requested_amount, change.actual_change, change.unapplied_loss) == (
        amount, after - 2, unapplied
    )
    assert change.alternate_suffer_cost == 0
    assert change.state.impacts == frozenset()


@pytest.mark.parametrize(
    ("meter", "impact"),
    [(Meter.HEALTH, Impact.WOUNDED), (Meter.SPIRIT, Impact.SHAKEN), (Meter.SUPPLY, Impact.UNPREPARED)],
)
def test_recovery_requires_authorized_clear_before_gain(meter, impact):
    before = Conditions(**{meter.value: 2}).mark(impact, authorized=True)
    blocked = before.gain(meter, 3)
    assert blocked.state is before
    assert (blocked.requested_amount, blocked.actual_change, blocked.blocked_by) == (3, 0, impact)
    assert before.gain(meter, 0).blocked_by is None
    with pytest.raises(ValueError, match="authorized"):
        before.clear(impact, authorized=False)
    with pytest.raises(ValueError, match="recovery authorization"):
        before.clear(impact, authorized=True, resolved_quest_id="vow")
    recovered = before.clear(impact, authorized=True).gain(meter, 3)
    assert recovered.state.value(meter) == 5
    assert recovered.actual_change == 3
    assert before.has_impact(impact)


@pytest.mark.parametrize(("amount", "remaining"), [(2, 0), (5, 3)])
def test_authorized_supply_depletion_and_later_cost_routing(amount, remaining):
    before = Conditions(supply=2)
    first = before.sacrifice_resources(amount, authorized=True)
    assert first.state.supply == 0
    assert first.marked_impact == Impact.UNPREPARED
    assert first.state.has_impact(Impact.UNPREPARED)
    assert (first.requested_amount, first.actual_change, first.unapplied_loss) == (
        amount, -2, remaining
    )
    assert first.alternate_suffer_cost == 0

    later = first.state.sacrifice_resources(3, authorized=True)
    assert later.state is first.state
    assert (later.requested_amount, later.actual_change, later.unapplied_loss) == (3, 0, 3)
    assert later.alternate_suffer_cost == 3
    assert later.marked_impact is None
    context = ConditionContext(before, Momentum(4))
    updated = replace(context, personal=later.state)
    assert updated.momentum == Momentum(4, 1)


def test_supply_partial_loss_and_authorization():
    before = Conditions(supply=3)
    with pytest.raises(ValueError, match="sacrifice_resources"):
        before.lose(Meter.SUPPLY, 2)
    with pytest.raises(ValueError, match="authorized"):
        before.sacrifice_resources(3, authorized=False)
    partial = before.sacrifice_resources(2, authorized=True)
    assert partial.state.supply == 1
    assert partial.state.impacts == frozenset()
    assert partial.unapplied_loss == 0
    assert before.sacrifice_resources(0, authorized=True).marked_impact is None
    at_zero = Conditions(supply=0).sacrifice_resources(2, authorized=True)
    assert at_zero.state.impacts == frozenset()
    assert at_zero.unapplied_loss == 2


@pytest.mark.parametrize("value", [True, 2.0, "2", None])
def test_invalid_integer_types(value):
    for meter in Meter:
        with pytest.raises(TypeError, match=meter.value):
            Conditions(**{meter.value: value})
    state = Conditions()
    for change in (
        lambda: state.gain(Meter.SPIRIT, value),
        lambda: state.lose(Meter.HEALTH, value),
        lambda: state.sacrifice_resources(value, authorized=True),
        lambda: VehicleCondition("c", VehicleType.COMMAND, 0, 7).gain_integrity(value),
    ):
        with pytest.raises(TypeError, match="integer"):
            change()


@pytest.mark.parametrize("value", [-1, 6])
def test_meter_bounds(value):
    for meter in Meter:
        with pytest.raises(ValueError, match=meter.value):
            Conditions(**{meter.value: value})


def test_invalid_amounts_and_fixture_bounds():
    state = Conditions()
    for change in (
        lambda: state.gain(Meter.SPIRIT, -1),
        lambda: state.lose(Meter.HEALTH, -1),
        lambda: state.sacrifice_resources(-1, authorized=True),
        lambda: VehicleCondition("s", VehicleType.SUPPORT, 3, 2),
        lambda: VehicleCondition("s", VehicleType.SUPPORT, 0, -1),
    ):
        with pytest.raises(ValueError):
            change()
    with pytest.raises(TypeError):
        VehicleCondition("s", VehicleType.SUPPORT, False, 2)


def test_standard_impact_identities_and_duplicate_selection():
    assert {impact.value for impact in Impact} == {
        "wounded", "shaken", "unprepared", "permanently_harmed", "traumatized",
        "doomed", "tormented", "indebted",
    }
    assert {trouble.value for trouble in VehicleTrouble} == {"battered", "cursed"}
    burdens = {Impact.DOOMED, Impact.TORMENTED, Impact.INDEBTED}
    state = Conditions()
    for impact in Impact:
        quest_id = "quest" if impact in burdens else None
        state = state.mark(impact.value, authorized=True, quest_id=quest_id)
        assert state.has_impact(impact)
        with pytest.raises(ValueError, match="already marked"):
            state.mark(impact, authorized=True, quest_id=quest_id)
    assert len(state.impacts) == 8
    with pytest.raises(ValueError, match="only be marked once"):
        Conditions(impacts=frozenset({
            MarkedImpact(Impact.DOOMED, "quest"), MarkedImpact(Impact.DOOMED, "other")
        }))


@pytest.mark.parametrize("impact", [Impact.DOOMED, Impact.TORMENTED, Impact.INDEBTED])
def test_burdens_require_matching_authorized_quest(impact):
    with pytest.raises(TypeError, match="quest_id"):
        Conditions().mark(impact, authorized=True)
    with pytest.raises(ValueError, match="nonempty"):
        Conditions().mark(impact, authorized=True, quest_id=" ")
    state = Conditions().mark(impact, authorized=True, quest_id="vow-a")
    for quest_id in (None, "vow-b"):
        with pytest.raises(ValueError, match="associated quest"):
            state.clear(impact, authorized=True, resolved_quest_id=quest_id)
    with pytest.raises(ValueError, match="authorized"):
        state.clear(impact, authorized=False, resolved_quest_id="vow-a")
    assert not state.clear(
        impact, authorized=True, resolved_quest_id="vow-a"
    ).has_impact(impact)


@pytest.mark.parametrize("permanent", [Impact.PERMANENTLY_HARMED, Impact.TRAUMATIZED])
def test_permanent_impacts_cannot_clear(permanent):
    state = Conditions().mark(permanent, authorized=True)
    with pytest.raises(ValueError, match="permanent"):
        state.clear(permanent, authorized=True)


def test_invalid_impact_operations():
    state = Conditions()
    with pytest.raises(ValueError, match="not marked"):
        state.clear(Impact.WOUNDED, authorized=True)
    with pytest.raises(ValueError):
        state.mark("unknown", authorized=True)
    with pytest.raises(ValueError, match="authorized"):
        state.mark(Impact.WOUNDED, authorized=False)
    with pytest.raises(TypeError, match="boolean"):
        state.mark(Impact.WOUNDED, authorized=1)
    with pytest.raises(ValueError, match="Only burdens"):
        state.mark(Impact.WOUNDED, authorized=True, quest_id="quest")


def test_vehicle_troubles_and_battered_recovery():
    support = VehicleCondition("s", VehicleType.SUPPORT, 2, 7)
    command = VehicleCondition("c", VehicleType.COMMAND, 0, 3)
    with pytest.raises(ValueError, match="Only a command"):
        support.mark(VehicleTrouble.CURSED, authorized=True)
    with pytest.raises(ValueError, match="permanent"):
        command.mark(VehicleTrouble.CURSED, authorized=True).clear(
            VehicleTrouble.CURSED, authorized=True
        )
    with pytest.raises(ValueError, match="not marked"):
        support.clear(VehicleTrouble.BATTERED, authorized=True)
    with pytest.raises(ValueError, match="authorized"):
        support.mark(VehicleTrouble.BATTERED, authorized=False)
    battered = support.mark(VehicleTrouble.BATTERED, authorized=True)
    with pytest.raises(ValueError, match="already marked"):
        battered.mark(VehicleTrouble.BATTERED, authorized=True)
    blocked = battered.gain_integrity(8)
    assert blocked.state is battered
    assert (blocked.requested_amount, blocked.actual_change) == (8, 0)
    assert blocked.blocked_by == VehicleTrouble.BATTERED
    with pytest.raises(ValueError, match="authorized"):
        battered.clear(VehicleTrouble.BATTERED, authorized=False)
    restored = battered.clear(VehicleTrouble.BATTERED, authorized=True).gain_integrity(8)
    assert (restored.state.integrity, restored.actual_change) == (7, 5)
    assert command.gain_integrity(8).state.integrity == 3


def test_vehicle_switching_clamps_momentum_and_never_awards_it():
    personal = Conditions().mark(Impact.SHAKEN, authorized=True)
    first = VehicleCondition("a", VehicleType.COMMAND, 0, 3)
    for trouble in VehicleTrouble:
        first = first.mark(trouble, authorized=True)
    second = VehicleCondition("b", VehicleType.SUPPORT, 2, 7)
    second = second.mark(VehicleTrouble.BATTERED, authorized=True)

    offboard = ConditionContext(personal, Momentum(10), (first, second))
    assert offboard.current_vehicle is None
    assert offboard.momentum == Momentum(9, 1)

    aboard = replace(offboard, current_vehicle_id="a")
    assert aboard.current_vehicle is first
    assert (aboard.momentum.current, aboard.momentum.maximum, aboard.momentum.reset) == (7, 7, 0)

    switched = replace(aboard, current_vehicle_id="b")
    assert switched.current_vehicle is second
    assert switched.momentum == Momentum(7, 2)
    assert switched.momentum.maximum == 8

    departed = replace(switched, current_vehicle_id=None)
    cleared = replace(departed, personal=personal.clear(Impact.SHAKEN, authorized=True))
    assert cleared.momentum == Momentum(7)
    assert (cleared.momentum.maximum, cleared.momentum.reset) == (10, 2)
    assert cleared.vehicles == (first, second)

    roll = resolve_action_roll(
        action_die=4, challenge_die_1=6, challenge_die_2=6, base_value=2
    )
    burn = finalize_momentum_roll(evaluate_momentum(roll, aboard.momentum), burn=True)
    assert burn.momentum == Momentum(0, 3)


def test_context_validates_vehicle_identity_and_standard_maximum_count():
    vehicle = VehicleCondition(
        "a", VehicleType.COMMAND, 0, 1, frozenset(VehicleTrouble)
    )
    with pytest.raises(ValueError, match="unique"):
        ConditionContext(Conditions(), Momentum(0), (vehicle, vehicle), "a")
    with pytest.raises(ValueError, match="not in"):
        ConditionContext(Conditions(), Momentum(0), (vehicle,), "missing")
    marks = frozenset(
        MarkedImpact(
            impact, "vow" if impact in {Impact.DOOMED, Impact.TORMENTED, Impact.INDEBTED}
            else None
        )
        for impact in Impact
    )
    full = ConditionContext(Conditions(impacts=marks), Momentum(10), (vehicle,), "a")
    assert full.momentum == Momentum(0, 10)


def test_state_and_transitions_are_immutable():
    state = Conditions()
    vehicle = VehicleCondition("a", VehicleType.COMMAND, 1, 2)
    mark = MarkedImpact(Impact.WOUNDED)
    context = ConditionContext(state, Momentum(3), (vehicle,), "a")
    for object_, field in (
        (state, "health"),
        (state.gain(Meter.HEALTH, 1), "actual_change"),
        (mark, "impact"),
        (vehicle, "troubles"),
        (context, "current_vehicle_id"),
    ):
        with pytest.raises(FrozenInstanceError):
            setattr(object_, field, None)

"""Pure single-player condition meters and standard impact transitions."""

from dataclasses import dataclass, replace
from enum import StrEnum

from .action_roll import _validate_integer
from .momentum import Momentum


class Meter(StrEnum):
    HEALTH = "health"
    SPIRIT = "spirit"
    SUPPLY = "supply"


class Impact(StrEnum):
    WOUNDED = "wounded"
    SHAKEN = "shaken"
    UNPREPARED = "unprepared"
    PERMANENTLY_HARMED = "permanently_harmed"
    TRAUMATIZED = "traumatized"
    DOOMED = "doomed"
    TORMENTED = "tormented"
    INDEBTED = "indebted"


class VehicleTrouble(StrEnum):
    BATTERED = "battered"
    CURSED = "cursed"


class VehicleType(StrEnum):
    COMMAND = "command"
    SUPPORT = "support"


_RECOVERY_BLOCKERS = {
    Meter.HEALTH: Impact.WOUNDED,
    Meter.SPIRIT: Impact.SHAKEN,
    Meter.SUPPLY: Impact.UNPREPARED,
}
_PERMANENT = frozenset({Impact.PERMANENTLY_HARMED, Impact.TRAUMATIZED})
_BURDENS = frozenset({Impact.DOOMED, Impact.TORMENTED, Impact.INDEBTED})


def _require_authorization(authorized: bool) -> None:
    if type(authorized) is not bool:
        raise TypeError("authorized must be a boolean")
    if not authorized:
        raise ValueError("An authorized impact transition is required")


def _require_reference(name: str, value: str) -> None:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    if not value.strip():
        raise ValueError(f"{name} must be nonempty")


@dataclass(frozen=True, slots=True)
class MarkedImpact:
    impact: Impact
    quest_id: str | None = None

    def __post_init__(self) -> None:
        impact = Impact(self.impact)
        object.__setattr__(self, "impact", impact)
        if impact in _BURDENS:
            _require_reference("quest_id", self.quest_id)
        elif self.quest_id is not None:
            raise ValueError("Only burdens may reference a quest")


@dataclass(frozen=True, slots=True)
class MeterChange[State]:
    state: State
    requested_amount: int
    actual_change: int
    blocked_by: Impact | VehicleTrouble | None = None
    unapplied_loss: int = 0
    # This is the portion of unapplied_loss already known to need alternate routing.
    alternate_suffer_cost: int = 0
    marked_impact: Impact | None = None


@dataclass(frozen=True, slots=True)
class Conditions:
    health: int = 5
    spirit: int = 5
    supply: int = 5
    impacts: frozenset[MarkedImpact] = frozenset()

    def __post_init__(self) -> None:
        for meter in Meter:
            _validate_integer(meter.value, getattr(self, meter.value), 0, 5)
        if not isinstance(self.impacts, frozenset) or any(
            not isinstance(mark, MarkedImpact) for mark in self.impacts
        ):
            raise TypeError("impacts must be a frozenset of MarkedImpact")
        if len({mark.impact for mark in self.impacts}) != len(self.impacts):
            raise ValueError("An impact can only be marked once")

    def value(self, meter: Meter) -> int:
        """Read the current value for an already-authorized condition roll."""
        return getattr(self, Meter(meter).value)

    def has_impact(self, impact: Impact) -> bool:
        impact = Impact(impact)
        return any(mark.impact == impact for mark in self.impacts)

    def mark(
        self, impact: Impact, *, authorized: bool, quest_id: str | None = None
    ) -> "Conditions":
        _require_authorization(authorized)
        mark = MarkedImpact(impact, quest_id)
        if self.has_impact(mark.impact):
            raise ValueError(f"{mark.impact} is already marked")
        return replace(self, impacts=self.impacts | {mark})

    def clear(
        self, impact: Impact, *, authorized: bool, resolved_quest_id: str | None = None
    ) -> "Conditions":
        """Clear by an authorized recovery or a matching authorized quest resolution."""
        _require_authorization(authorized)
        impact = Impact(impact)
        mark = next((mark for mark in self.impacts if mark.impact == impact), None)
        if mark is None:
            raise ValueError(f"{impact} is not marked")
        if impact in _PERMANENT:
            raise ValueError(f"{impact} is permanent")
        if impact in _BURDENS and (
            not isinstance(resolved_quest_id, str) or resolved_quest_id != mark.quest_id
        ):
            raise ValueError(f"{impact} requires resolution of its associated quest")
        if impact not in _BURDENS and resolved_quest_id is not None:
            raise ValueError(f"{impact} requires recovery authorization")
        return replace(self, impacts=self.impacts - {mark})

    def gain(self, meter: Meter, amount: int) -> MeterChange["Conditions"]:
        meter = Meter(meter)
        _validate_integer("amount", amount, 0)
        blocker = _RECOVERY_BLOCKERS[meter]
        if amount and self.has_impact(blocker):
            return MeterChange(self, amount, 0, blocked_by=blocker)
        before = self.value(meter)
        after = min(5, before + amount)
        return MeterChange(replace(self, **{meter.value: after}), amount, after - before)

    def _lose(self, meter: Meter, amount: int) -> MeterChange["Conditions"]:
        before = self.value(meter)
        paid = min(before, amount)
        return MeterChange(
            replace(self, **{meter.value: before - paid}),
            amount,
            -paid,
            unapplied_loss=amount - paid,
        )

    def lose(self, meter: Meter, amount: int) -> MeterChange["Conditions"]:
        meter = Meter(meter)
        _validate_integer("amount", amount, 0)
        if meter == Meter.SUPPLY:
            raise ValueError("Use the authorized sacrifice_resources transition for supply loss")
        return self._lose(meter, amount)

    def sacrifice_resources(self, amount: int, *, authorized: bool) -> MeterChange["Conditions"]:
        """Apply the authorized supply depletion step and report outstanding costs."""
        _require_authorization(authorized)
        _validate_integer("amount", amount, 0)
        if self.has_impact(Impact.UNPREPARED):
            return MeterChange(
                self, amount, 0, unapplied_loss=amount, alternate_suffer_cost=amount
            )
        result = self._lose(Meter.SUPPLY, amount)
        if self.supply > 0 and result.state.supply == 0:
            return replace(
                result,
                state=result.state.mark(Impact.UNPREPARED, authorized=authorized),
                marked_impact=Impact.UNPREPARED,
            )
        return result


@dataclass(frozen=True, slots=True)
class VehicleCondition:
    vehicle_id: str
    vehicle_type: VehicleType
    integrity: int
    max_integrity: int
    troubles: frozenset[VehicleTrouble] = frozenset()

    def __post_init__(self) -> None:
        _require_reference("vehicle_id", self.vehicle_id)
        object.__setattr__(self, "vehicle_type", VehicleType(self.vehicle_type))
        _validate_integer("max_integrity", self.max_integrity, 0)
        _validate_integer("integrity", self.integrity, 0, self.max_integrity)
        if not isinstance(self.troubles, frozenset):
            raise TypeError("troubles must be a frozenset of VehicleTrouble")
        troubles = frozenset(VehicleTrouble(trouble) for trouble in self.troubles)
        if VehicleTrouble.CURSED in troubles and self.vehicle_type != VehicleType.COMMAND:
            raise ValueError("Only a command vehicle may be cursed")
        object.__setattr__(self, "troubles", troubles)

    def mark(self, trouble: VehicleTrouble, *, authorized: bool) -> "VehicleCondition":
        _require_authorization(authorized)
        trouble = VehicleTrouble(trouble)
        if trouble in self.troubles:
            raise ValueError(f"{trouble} is already marked")
        return replace(self, troubles=self.troubles | {trouble})

    def clear(self, trouble: VehicleTrouble, *, authorized: bool) -> "VehicleCondition":
        _require_authorization(authorized)
        trouble = VehicleTrouble(trouble)
        if trouble not in self.troubles:
            raise ValueError(f"{trouble} is not marked")
        if trouble == VehicleTrouble.CURSED:
            raise ValueError("cursed is permanent")
        return replace(self, troubles=self.troubles - {trouble})

    def gain_integrity(self, amount: int) -> MeterChange["VehicleCondition"]:
        _validate_integer("amount", amount, 0)
        if amount and VehicleTrouble.BATTERED in self.troubles:
            # Official p. 51 governs despite the empty Datasworn recovery list.
            return MeterChange(self, amount, 0, blocked_by=VehicleTrouble.BATTERED)
        after = min(self.max_integrity, self.integrity + amount)
        return MeterChange(replace(self, integrity=after), amount, after - self.integrity)


@dataclass(frozen=True, slots=True)
class ConditionContext:
    """Immutable fixture tying standard impacts to the current momentum limits."""

    personal: Conditions
    momentum: Momentum
    vehicles: tuple[VehicleCondition, ...] = ()
    current_vehicle_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.personal, Conditions) or not isinstance(self.momentum, Momentum):
            raise TypeError("Expected Conditions and Momentum")
        if not isinstance(self.vehicles, tuple) or any(
            not isinstance(vehicle, VehicleCondition) for vehicle in self.vehicles
        ):
            raise TypeError("vehicles must be a tuple of VehicleCondition")
        if len({vehicle.vehicle_id for vehicle in self.vehicles}) != len(self.vehicles):
            raise ValueError("Vehicle IDs must be unique")
        if self.current_vehicle_id is not None:
            _require_reference("current_vehicle_id", self.current_vehicle_id)
        vehicle = self.current_vehicle
        if self.current_vehicle_id is not None and vehicle is None:
            raise ValueError("Current vehicle is not in the condition context")
        count = len(self.personal.impacts) + (len(vehicle.troubles) if vehicle else 0)
        object.__setattr__(self, "momentum", self.momentum.with_applicable_impacts(count))

    @property
    def current_vehicle(self) -> VehicleCondition | None:
        return next(
            (vehicle for vehicle in self.vehicles if vehicle.vehicle_id == self.current_vehicle_id),
            None,
        )

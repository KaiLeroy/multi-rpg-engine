"""Additive state for open campaigns and their source-linked checkpoints."""

from typing import Annotated, Literal

from pydantic import Field

from .rules.conditions import VehicleCondition
from .rules.momentum import MomentumRoll, FinalizedMomentumRoll
from .rules.oracle import PercentileRoll
from .rules.progress import ProgressRollResult, ProgressTrack
from .world import AlphaAction, EntityId, Text, WorldRecord


class OracleSeed(WorldRecord):
    table_id: EntityId
    roll: PercentileRoll
    text: str
    second: str | None = None
    related: tuple[str, ...] = ()


class AlphaTrack(WorldRecord):
    target_id: EntityId
    title: Text
    track: ProgressTrack
    status: Literal["active", "completed", "failed"] = "active"
    evidence: tuple[EntityId, ...] = ()
    bond_choice: str | None = None
    second_role: Text | None = None


class AlphaCheckpoint(WorldRecord):
    action_id: EntityId
    proposal: AlphaAction
    roll: MomentumRoll | None = None
    accepted: FinalizedMomentumRoll | None = None
    progress_roll: ProgressRollResult | None = None
    outcome: str | None = None
    choices: tuple[str, ...] = ()
    unresolved: str | None = None
    experimental: bool = False
    applied_abilities: tuple[EntityId, ...] = ()


class AlphaState(WorldRecord):
    name: Text
    background: Text
    truths: tuple[tuple[EntityId, Text], ...]
    sector: Text
    situation: Text
    vehicle: VehicleCondition = VehicleCondition("command_ship", "command", 5, 5)
    seeds: tuple[tuple[EntityId, tuple[OracleSeed, ...]], ...] = ()
    expedition: AlphaTrack | None = None
    combat: AlphaTrack | None = None
    in_control: bool = False
    connections: tuple[AlphaTrack, ...] = ()
    discoveries_ticks: Annotated[int, Field(ge=0)] = 0
    bonds_ticks: Annotated[int, Field(ge=0)] = 0
    inspirations: tuple[EntityId, ...] = ()
    spent_experience: Annotated[int, Field(ge=0)] = 0
    latest: AlphaCheckpoint | None = None

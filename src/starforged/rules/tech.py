"""Canonical IDs and roll provenance for Tech's starting ability."""

from dataclasses import dataclass
from typing import Literal

TECH = "starforged/assets/path/tech"
TECH_START = "starforged/assets/path/tech/abilities/0"


@dataclass(frozen=True, slots=True)
class TechAdd:
    ability_id: Literal["starforged/assets/path/tech/abilities/0"]
    target_id: str
    method: Literal["configure", "optimize", "hack", "disrupt"]
    amount: Literal[1, 2]

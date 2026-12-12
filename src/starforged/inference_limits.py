"""Optional player restrictions, with numeric bounds for safe representation."""

import math
from os import environ
from threading import TIMEOUT_MAX
from typing import Annotated

from pydantic import Field


MAX_SAFE_INTEGER = 2**53 - 1
PositiveLimit = Annotated[int, Field(strict=True, gt=0, le=MAX_SAFE_INTEGER)]
Duration = Annotated[float, Field(strict=True, gt=0, le=TIMEOUT_MAX, allow_inf_nan=False)]
LIMIT_NAMES = ("timeout", "output_tokens", "context_chars")


def valid_limits(timeout, output_tokens, context_chars) -> bool:
    return (
        (timeout is None or (type(timeout) in (float, int) and 0 < timeout <= TIMEOUT_MAX
                             and math.isfinite(timeout)))
        and all(value is None or (type(value) is int and 0 < value <= MAX_SAFE_INTEGER)
                for value in (output_tokens, context_chars))
    )


def environment_limits() -> dict:
    values = {}
    for name, parse in zip(LIMIT_NAMES, (float, int, int), strict=True):
        raw = environ.get(f"STARFORGED_AI_{name.upper()}", "").strip()
        values[name] = parse(raw) if raw else None
    return values

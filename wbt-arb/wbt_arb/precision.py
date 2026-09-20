from __future__ import annotations

from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_HALF_UP, Decimal


def to_decimal(value: object) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if value is None:
        raise ValueError("cannot convert None to Decimal")
    return Decimal(str(value))


def _step_or_none(step: Decimal | None) -> Decimal | None:
    if step is None:
        return None
    if step <= 0:
        return None
    return step


def floor_to_step(value: Decimal, step: Decimal | None) -> Decimal:
    step = _step_or_none(step)
    if step is None:
        return value
    ticks = (value / step).to_integral_value(rounding=ROUND_DOWN)
    return ticks * step


def ceil_to_step(value: Decimal, step: Decimal | None) -> Decimal:
    step = _step_or_none(step)
    if step is None:
        return value
    ticks = (value / step).to_integral_value(rounding=ROUND_CEILING)
    return ticks * step


def round_to_step(value: Decimal, step: Decimal | None) -> Decimal:
    step = _step_or_none(step)
    if step is None:
        return value
    ticks = (value / step).to_integral_value(rounding=ROUND_HALF_UP)
    return ticks * step


def format_decimal(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def infer_step_from_precision(precision: int) -> Decimal:
    if precision < 0:
        raise ValueError("precision must be >= 0")
    return Decimal("1").scaleb(-precision)

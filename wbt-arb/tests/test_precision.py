from decimal import Decimal

from wbt_arb.precision import ceil_to_step, floor_to_step, format_decimal, infer_step_from_precision


def test_floor_and_ceil_to_step():
    assert floor_to_step(Decimal("1.239"), Decimal("0.01")) == Decimal("1.23")
    assert ceil_to_step(Decimal("1.231"), Decimal("0.01")) == Decimal("1.24")
    assert floor_to_step(Decimal("1.2"), Decimal("0")) == Decimal("1.2")


def test_format_strips_trailing_zeros():
    assert format_decimal(Decimal("1.2300")) == "1.23"
    assert format_decimal(Decimal("10")) == "10"


def test_infer_step():
    assert infer_step_from_precision(3) == Decimal("0.001")
    assert infer_step_from_precision(0) == Decimal("1")

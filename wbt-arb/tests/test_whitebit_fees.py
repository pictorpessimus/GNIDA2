from decimal import Decimal

from wbt_arb.exchanges.whitebit import _percent_to_ratio


def test_whitebit_percent_fees_become_ratios():
    assert _percent_to_ratio(Decimal("0.1")) == Decimal("0.001")
    assert _percent_to_ratio(Decimal("0.03")) == Decimal("0.0003")

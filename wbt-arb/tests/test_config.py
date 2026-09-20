from decimal import Decimal
from pathlib import Path

from wbt_arb.config import AppConfig, Secrets, VenueLimits, build_config, parse_pair


def test_parse_pair_symbols():
    pair, base, wb, mexc = parse_pair("WBT/USDT")
    assert pair == "WBT/USDT"
    assert base == "WBT"
    assert wb == "WBT_USDT"
    assert mexc == "WBTUSDT"
    assert parse_pair("wbt-usdt")[2] == "WBT_USDT"


def test_min_spread_bps_and_defaults():
    cfg = build_config({"min_spread_bps": 15, "pair": "WBT/USDT"}, secrets=Secrets())
    assert cfg.min_spread_pct == Decimal("0.15")
    assert cfg.dry_run is True
    assert cfg.trade_size_usdt == Decimal("50")
    assert cfg.whitebit_symbol == "WBT_USDT"
    assert cfg.mexc_symbol == "WBTUSDT"


def test_fee_overrides_and_caps():
    cfg = build_config(
        {
            "whitebit": {"max_usdt": 10, "max_wbt": 1, "taker_fee": 0.002},
            "mexc": {"max_usdt": 11, "max_wbt": 2, "taker_fee": 0.0004},
        }
    )
    assert cfg.whitebit.max_usdt == Decimal("10")
    assert cfg.mexc.max_wbt == Decimal("2")
    assert cfg.whitebit.taker_fee == Decimal("0.002")
    assert cfg.mexc.taker_fee == Decimal("0.0004")


def test_example_config_loads(tmp_path: Path):
    example = Path(__file__).resolve().parent.parent / "config.example.yaml"
    from wbt_arb.config import load_yaml

    data = load_yaml(example)
    cfg = build_config(data)
    assert isinstance(cfg, AppConfig)
    assert isinstance(cfg.whitebit, VenueLimits)
    assert cfg.dry_run is True
    assert cfg.pair == "WBT/USDT"

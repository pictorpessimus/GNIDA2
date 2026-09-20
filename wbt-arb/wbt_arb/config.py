from __future__ import annotations

import argparse
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import yaml
from dotenv import load_dotenv

from wbt_arb.precision import to_decimal


DEFAULT_PAIR = "WBT/USDT"
DEFAULT_MIN_SPREAD_PCT = Decimal("0.10")
DEFAULT_TRADE_SIZE_USDT = Decimal("50")
DEFAULT_POLL = Decimal("2")
DEFAULT_MAX_USDT = Decimal("200")
DEFAULT_MAX_WBT = Decimal("5")


@dataclass
class VenueLimits:
    max_usdt: Decimal
    max_wbt: Decimal
    maker_fee: Optional[Decimal] = None
    taker_fee: Optional[Decimal] = None


@dataclass
class Secrets:
    whitebit_api_key: str = ""
    whitebit_api_secret: str = ""
    mexc_api_key: str = ""
    mexc_api_secret: str = ""

    def whitebit_ready(self) -> bool:
        return bool(self.whitebit_api_key and self.whitebit_api_secret)

    def mexc_ready(self) -> bool:
        return bool(self.mexc_api_key and self.mexc_api_secret)

    def both_ready(self) -> bool:
        return self.whitebit_ready() and self.mexc_ready()


@dataclass
class AppConfig:
    pair: str
    base: str
    quote: str
    whitebit_symbol: str
    mexc_symbol: str
    min_spread_pct: Decimal
    trade_size_usdt: Optional[Decimal]
    trade_size_wbt: Optional[Decimal]
    poll_interval_sec: float
    dry_run: bool
    book_limit: int
    order_style: str
    max_book_age_sec: float
    balance_cache_sec: float
    request_timeout_sec: float
    log_book_levels: int
    whitebit: VenueLimits
    mexc: VenueLimits
    secrets: Secrets
    config_path: Optional[Path] = None

    def venue_limits(self, venue: str) -> VenueLimits:
        if venue == "whitebit":
            return self.whitebit
        if venue == "mexc":
            return self.mexc
        raise KeyError(venue)


def _as_bool(value: object, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on"}:
        return True
    if text in {"0", "false", "no", "off"}:
        return False
    return default


def _opt_decimal(data: dict[str, Any], key: str) -> Optional[Decimal]:
    if key not in data or data[key] is None or data[key] == "":
        return None
    return to_decimal(data[key])


def parse_pair(pair: str) -> tuple[str, str, str, str]:
    raw = pair.strip().upper().replace("-", "/")
    if "/" in raw:
        base, quote = raw.split("/", 1)
    elif raw.endswith("USDT"):
        base, quote = raw[:-4], "USDT"
    else:
        raise ValueError(f"unsupported pair format: {pair!r} (expected WBT/USDT)")
    base = base.strip()
    quote = quote.strip()
    if not base or not quote:
        raise ValueError(f"unsupported pair format: {pair!r}")
    return f"{base}/{quote}", base, f"{base}_{quote}", f"{base}{quote}"


def _venue_limits(raw: object, defaults: VenueLimits) -> VenueLimits:
    data = raw if isinstance(raw, dict) else {}
    return VenueLimits(
        max_usdt=to_decimal(data.get("max_usdt", defaults.max_usdt)),
        max_wbt=to_decimal(data.get("max_wbt", defaults.max_wbt)),
        maker_fee=_opt_decimal(data, "maker_fee"),
        taker_fee=_opt_decimal(data, "taker_fee"),
    )


def load_yaml(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        loaded = yaml.safe_load(handle) or {}
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return loaded


def load_secrets(env_file: Optional[Path] = None) -> Secrets:
    if env_file is not None:
        load_dotenv(env_file)
    else:
        load_dotenv()
        cwd_env = Path.cwd() / ".env"
        if cwd_env.exists():
            load_dotenv(cwd_env, override=False)
    return Secrets(
        whitebit_api_key=os.getenv("WHITEBIT_API_KEY", "").strip(),
        whitebit_api_secret=os.getenv("WHITEBIT_API_SECRET", "").strip(),
        mexc_api_key=os.getenv("MEXC_API_KEY", "").strip(),
        mexc_api_secret=os.getenv("MEXC_API_SECRET", "").strip(),
    )


def _min_spread_from_data(data: dict[str, Any]) -> Decimal:
    if data.get("min_spread_pct") not in (None, ""):
        return to_decimal(data["min_spread_pct"])
    if data.get("min_spread_bps") not in (None, ""):
        return to_decimal(data["min_spread_bps"]) / Decimal("100")
    return DEFAULT_MIN_SPREAD_PCT


def build_config(
    data: dict[str, Any],
    *,
    secrets: Optional[Secrets] = None,
    config_path: Optional[Path] = None,
) -> AppConfig:
    pair, base, wb_symbol, mexc_symbol = parse_pair(str(data.get("pair", DEFAULT_PAIR)))
    quote = pair.split("/", 1)[1]
    default_limits = VenueLimits(max_usdt=DEFAULT_MAX_USDT, max_wbt=DEFAULT_MAX_WBT)
    order_style = str(data.get("order_style", "market")).strip().lower()
    if order_style not in {"market", "ioc_limit"}:
        raise ValueError("order_style must be 'market' or 'ioc_limit'")
    trade_size_wbt = _opt_decimal(data, "trade_size_wbt")
    trade_size_usdt = _opt_decimal(data, "trade_size_usdt")
    if trade_size_wbt is None and trade_size_usdt is None:
        trade_size_usdt = DEFAULT_TRADE_SIZE_USDT
    return AppConfig(
        pair=pair,
        base=base,
        quote=quote,
        whitebit_symbol=str(data.get("whitebit_symbol") or wb_symbol),
        mexc_symbol=str(data.get("mexc_symbol") or mexc_symbol),
        min_spread_pct=_min_spread_from_data(data),
        trade_size_usdt=trade_size_usdt,
        trade_size_wbt=trade_size_wbt,
        poll_interval_sec=float(data.get("poll_interval_sec", DEFAULT_POLL)),
        dry_run=_as_bool(data.get("dry_run"), True),
        book_limit=int(data.get("book_limit", 100)),
        order_style=order_style,
        max_book_age_sec=float(data.get("max_book_age_sec", 5)),
        balance_cache_sec=float(data.get("balance_cache_sec", 5)),
        request_timeout_sec=float(data.get("request_timeout_sec", 10)),
        log_book_levels=int(data.get("log_book_levels", 3)),
        whitebit=_venue_limits(data.get("whitebit"), default_limits),
        mexc=_venue_limits(data.get("mexc"), default_limits),
        secrets=secrets or Secrets(),
        config_path=config_path,
    )


def find_default_config(start: Optional[Path] = None) -> Optional[Path]:
    here = start or Path.cwd()
    for candidate in (
        here / "config.yaml",
        here / "config.yml",
        here / "config.example.yaml",
        Path(__file__).resolve().parent.parent / "config.yaml",
        Path(__file__).resolve().parent.parent / "config.example.yaml",
    ):
        if candidate.exists():
            return candidate
    return None


def add_cli_overrides(parser: argparse.ArgumentParser) -> argparse.ArgumentParser:
    parser.add_argument("--config", type=Path, help="Path to config.yaml")
    parser.add_argument("--env-file", type=Path, help="Path to .env")
    parser.add_argument(
        "--min-spread-pct",
        type=str,
        help="Override minimum net spread after fees, in percent (e.g. 0.10)",
    )
    parser.add_argument(
        "--min-spread-bps",
        type=str,
        help="Override minimum net spread after fees, in basis points (e.g. 10)",
    )
    parser.add_argument("--trade-size-usdt", type=str, help="Override quote trade size")
    parser.add_argument("--trade-size-wbt", type=str, help="Override base trade size")
    parser.add_argument("--poll-interval", type=float, help="Seconds between book polls")
    parser.add_argument(
        "--dry-run",
        dest="dry_run",
        action="store_true",
        default=None,
        help="Force dry-run (no live orders)",
    )
    parser.add_argument(
        "--live",
        dest="dry_run",
        action="store_false",
        help="Allow live orders (requires keys; still respects config dry_run=false)",
    )
    parser.add_argument("--once", action="store_true", help="Poll once and exit")
    parser.add_argument(
        "--log-level",
        default="INFO",
        help="DEBUG, INFO, WARNING, ERROR",
    )
    return parser


def apply_cli_overrides(cfg: AppConfig, args: argparse.Namespace) -> AppConfig:
    if getattr(args, "min_spread_pct", None):
        cfg.min_spread_pct = to_decimal(args.min_spread_pct)
    elif getattr(args, "min_spread_bps", None):
        cfg.min_spread_pct = to_decimal(args.min_spread_bps) / Decimal("100")
    if getattr(args, "trade_size_usdt", None):
        cfg.trade_size_usdt = to_decimal(args.trade_size_usdt)
    if getattr(args, "trade_size_wbt", None):
        cfg.trade_size_wbt = to_decimal(args.trade_size_wbt)
    if getattr(args, "poll_interval", None) is not None:
        cfg.poll_interval_sec = float(args.poll_interval)
    if getattr(args, "dry_run", None) is not None:
        cfg.dry_run = bool(args.dry_run)
    return cfg


def load_app_config(args: argparse.Namespace) -> AppConfig:
    path = args.config or find_default_config()
    data: dict[str, Any] = {}
    if path is not None:
        data = load_yaml(path)
    secrets = load_secrets(getattr(args, "env_file", None))
    cfg = build_config(data, secrets=secrets, config_path=path)
    return apply_cli_overrides(cfg, args)

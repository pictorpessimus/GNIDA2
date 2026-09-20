from __future__ import annotations

import argparse
import logging
import sys
from typing import Optional, Sequence

from wbt_arb.config import add_cli_overrides, load_app_config
from wbt_arb.engine import ArbEngine
from wbt_arb.exchanges.mexc import MexcClient
from wbt_arb.exchanges.whitebit import WhitebitClient


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wbt-arb",
        description=(
            "Poll WhiteBIT and MEXC WBT/USDT order books and, when the "
            "fee-adjusted spread exceeds the configured threshold, buy cheap "
            "and sell expensive using funds already on both venues."
        ),
    )
    add_cli_overrides(parser)
    return parser


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def build_engine_from_args(args: argparse.Namespace) -> ArbEngine:
    cfg = load_app_config(args)
    clients = {
        "whitebit": WhitebitClient(
            api_key=cfg.secrets.whitebit_api_key,
            api_secret=cfg.secrets.whitebit_api_secret,
            timeout=cfg.request_timeout_sec,
        ),
        "mexc": MexcClient(
            api_key=cfg.secrets.mexc_api_key,
            api_secret=cfg.secrets.mexc_api_secret,
            timeout=cfg.request_timeout_sec,
        ),
    }
    return ArbEngine(cfg, clients)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    setup_logging(args.log_level)
    try:
        engine = build_engine_from_args(args)
        engine.run(once=bool(args.once))
    except KeyboardInterrupt:
        logging.getLogger("wbt_arb").info("Interrupted — shutting down cleanly")
        return 0
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("wbt_arb").error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

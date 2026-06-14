"""HAA live paper-trading status — human-readable performance summary.

SAFETY NOTICE: Read-only. Loads the local virtual-portfolio JSON state written
by ``haa_papertrade`` and prints a summary. Never connects to a broker, never
places orders, never fetches data.

Usage:
    python -m trading_sim.haa_status
    python -m trading_sim.haa_status --config configs/haa_balanced_growth_lev.yaml
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Dict

import pandas as pd

from trading_sim.config import load_yaml_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _resolve_state_path(config: Dict[str, Any]) -> Path:
    raw = config.get("state_path", "examples/haa_papertrade_state.json")
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def _max_drawdown(equities: list) -> float:
    peak = float("-inf")
    mdd = 0.0
    for e in equities:
        peak = max(peak, e)
        if peak > 0:
            mdd = min(mdd, e / peak - 1.0)
    return mdd


def print_status(state: Dict[str, Any]) -> None:
    portfolio = state["portfolio"]
    curve = portfolio.get("equity_curve", [])

    print("=" * 60)
    print("HAA LIVE PAPER-TRADING STATUS  (simulation-only, no real orders)")
    print("=" * 60)

    if not curve:
        print("No bars processed yet — run `python -m trading_sim.haa_papertrade --once`.")
        return

    equities = [float(p["equity"]) for p in curve]
    start_eq = float(state.get("initial_cash", equities[0]))
    latest = curve[-1]
    cur_eq = float(latest["equity"])
    cur_cash = float(latest["cash"])

    total_ret = (cur_eq / start_eq - 1.0) * 100.0 if start_eq else 0.0
    mdd = _max_drawdown(equities) * 100.0

    # Current drawdown from running peak.
    peak = max(equities)
    cur_dd = (cur_eq / peak - 1.0) * 100.0 if peak > 0 else 0.0

    n_trades = len(portfolio.get("trade_history", []))
    n_bars = len(curve)

    print(f"  Leverage              : {float(state.get('leverage', 1.0)):.2f}")
    print(f"  Current equity        : {cur_eq:,.2f}")
    print(f"  Cash                  : {cur_cash:,.2f}")
    print(f"  Starting capital      : {start_eq:,.2f}")
    print(f"  Total return (incept.): {total_ret:+.2f}%")
    print(f"  Max drawdown          : {mdd:.2f}%")
    print(f"  Current drawdown      : {cur_dd:.2f}%")
    print(f"  Regime (last)         : {state.get('current_regime', 'n/a')}")
    print(f"  Last rebalance month  : {state.get('last_rebalance_month', 'n/a')}")
    print(f"  Trades executed       : {n_trades}")
    print(f"  Bars processed        : {n_bars}")
    print(f"  Last update           : {latest['timestamp']}")

    print("\n  Current holdings:")
    held = False
    for sym, data in latest.get("symbol_data", {}).items():
        qty = float(data.get("quantity", 0.0))
        if abs(qty) < 1e-9:
            continue
        held = True
        w = float(data.get("weight", 0.0))
        mv = float(data.get("market_value", 0.0))
        print(f"    {sym:<6} qty={qty:>12.4f}  mkt_val={mv:>14,.2f}  weight={w:>7.1%}")
    if not held:
        print("    (all cash)")
    print("=" * 60)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Show HAA live paper-trading status (read-only).")
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "haa_balanced_growth_lev.yaml",
    )
    parser.add_argument(
        "--state",
        type=Path,
        default=None,
        help="Explicit state JSON path (overrides config state_path).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.state is not None:
        state_path = args.state
    else:
        config = load_yaml_config(args.config)
        state_path = _resolve_state_path(config)
    if not state_path.exists():
        print(f"No state file at {state_path}. Run haa_papertrade first.")
        return
    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    print_status(state)


if __name__ == "__main__":
    main()

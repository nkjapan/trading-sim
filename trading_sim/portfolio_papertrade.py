"""Multi-asset paper-trading CLI using MultiAssetEngine.

SAFETY NOTICE: This command never places real orders. It polls yfinance prices
for multiple symbols, feeds aligned bars into the local multi-asset simulator,
and persists virtual cash/positions/trades only to a local JSON file.

No real orders, no broker connections, no API keys.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd

from trading_sim.config import load_yaml_config
from trading_sim.panel import build_aligned_panel
from trading_sim.portfolio import (
    MultiAssetEngine,
    load_portfolio_state,
    save_portfolio_state,
)
from trading_sim.strategy import create_strategy

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _load_config(path: Path) -> Dict[str, Any]:
    return load_yaml_config(path)


def _make_engine(config: Dict[str, Any], state_path: Path) -> MultiAssetEngine:
    """Restore from state file or create a fresh engine."""

    if state_path.exists():
        print(f"Restoring state from {state_path}")
        return load_portfolio_state(state_path)

    symbols: list = config["symbols"]
    weights_raw = config.get("weights", {})
    # YAML flow mapping {SPY: 0.4, ...} already parsed to dict by PyYAML
    if isinstance(weights_raw, dict):
        target_weights = {str(k): float(v) for k, v in weights_raw.items()}
    else:
        # Fallback: equal weight if not provided properly
        n = len(symbols)
        target_weights = {sym: 1.0 / n for sym in symbols}

    return MultiAssetEngine(
        initial_cash=float(config.get("initial_cash", 100_000.0)),
        target_weights=target_weights,
        commission_bps=float(config.get("commission_bps", 1.0)),
        slippage_bps=float(config.get("slippage_bps", 2.0)),
        rebalance=str(config.get("rebalance", "monthly")),
        rebalance_threshold_pct=float(config.get("rebalance_threshold_pct", 0.0)),
    )


def _build_signals(
    config: Dict[str, Any],
    panel: Dict[str, pd.DataFrame],
    symbols: list,
) -> Dict[str, pd.Series]:
    """Generate per-symbol signals using the configured strategy (or per-symbol override)."""

    default_strategy_name = str(config.get("strategy", "buy_and_hold"))
    default_params = config.get("strategy_params") or {}
    per_symbol = config.get("per_symbol_strategy") or {}

    signals: Dict[str, pd.Series] = {}
    for sym in symbols:
        strategy_name = per_symbol.get(sym, default_strategy_name)
        strategy = create_strategy(strategy_name, default_params)
        df = panel[sym]
        signals[sym] = strategy.generate_signals(df)
    return signals


def _print_status(engine: MultiAssetEngine, last_t: Optional[pd.Timestamp]) -> None:
    """Print a brief equity/position snapshot to stdout."""

    if not engine.portfolio.equity_curve:
        print("  (no bars processed yet)")
        return
    latest = engine.portfolio.equity_curve[-1]
    ts = latest.timestamp
    equity = latest.equity
    cash = latest.cash
    print(f"  {ts}  equity={equity:,.2f}  cash={cash:,.2f}")
    for sym, data in latest.symbol_data.items():
        w = data.get("weight", 0.0)
        qty = data.get("quantity", 0.0)
        mv = data.get("market_value", 0.0)
        print(f"    {sym}: qty={qty:.4f}  mkt_val={mv:,.2f}  weight={w:.1%}")


def run_portfolio_papertrade(
    config: Dict[str, Any],
    interval_seconds: int,
    once: bool = False,
) -> None:
    """Main loop: fetch bars, advance engine, save state, display status."""

    state_path_raw = config.get("state_path", "examples/portfolio_papertrade_state.json")
    state_path = Path(state_path_raw)
    if not state_path.is_absolute():
        state_path = PROJECT_ROOT / state_path

    symbols: list = [str(s) for s in config["symbols"]]
    interval = str(config.get("interval", "1d"))
    lookback_days = int(config.get("lookback_days", 400))
    data_source = str(config.get("data_source", "yfinance")).lower()
    fallback = bool(config.get("fallback_to_synthetic", True))

    engine = _make_engine(config, state_path)

    # Determine last processed timestamp from equity curve
    last_processed: Optional[pd.Timestamp] = None
    if engine.portfolio.equity_curve:
        last_processed = pd.Timestamp(engine.portfolio.equity_curve[-1].timestamp)

    print("Simulation-only multi-asset paper trading started. No real orders will be sent.")
    print(f"Symbols: {symbols}")
    print(f"State file: {state_path}")

    if data_source == "synthetic" and not once:
        print(
            "WARNING: data_source=synthetic produces fixed historical data each run. "
            "Use --once for smoke testing; continuous polling will not generate new bars."
        )

    def _do_iteration() -> None:
        nonlocal last_processed
        try:
            end = pd.Timestamp.utcnow().date() + pd.Timedelta(days=1)
            start = end - pd.Timedelta(days=lookback_days)

            panel, common_index = build_aligned_panel(
                symbols,
                str(start),
                str(end),
                interval,
                data_source=data_source,
                fallback_to_synthetic=fallback,
            )

            signals = _build_signals(config, panel, symbols)

            # Exclude the most recent (potentially incomplete) bar for daily data.
            # Strategy: if the last bar's date is today (UTC), drop it so we don't
            # double-process a partial bar next iteration.
            today_naive = pd.Timestamp.utcnow().normalize().tz_localize(None)
            cutoff_index = common_index
            if len(common_index) > 0:
                last_bar_ts = pd.Timestamp(common_index[-1])
                # Normalize to tz-naive date for comparison
                last_bar_naive = last_bar_ts.tz_localize(None) if last_bar_ts.tzinfo is None else last_bar_ts.tz_convert("UTC").tz_localize(None)
                last_bar_naive = last_bar_naive.normalize()
                if last_bar_naive >= today_naive:
                    cutoff_index = common_index[:-1]

            # Rebuild a trimmed panel/signals view
            if len(cutoff_index) < len(common_index):
                trimmed_panel = {sym: df.loc[df.index.isin(cutoff_index)] for sym, df in panel.items()}
                trimmed_signals = {sym: s.loc[s.index.isin(cutoff_index)] for sym, s in signals.items()}
            else:
                trimmed_panel = panel
                trimmed_signals = signals

            last_t = engine.advance(trimmed_panel, trimmed_signals, since=last_processed)

            if last_t is not None:
                last_processed = last_t
                print(f"Processed bars up to {last_t}")
            else:
                print("No new confirmed bars to process.")

            save_portfolio_state(engine, state_path)
            print(f"State saved to {state_path}")
            _print_status(engine, last_t)

        except Exception as exc:  # noqa: BLE001
            print(f"Iteration error; state preserved and will retry: {exc}")
            try:
                save_portfolio_state(engine, state_path)
            except Exception:  # noqa: BLE001
                pass

    try:
        if once:
            _do_iteration()
            print("--once flag set; exiting after one iteration. No real orders were sent.")
        else:
            while True:
                _do_iteration()
                time.sleep(interval_seconds)
    except KeyboardInterrupt:
        try:
            save_portfolio_state(engine, state_path)
        except Exception:  # noqa: BLE001
            pass
        print("\nStopped safely by Ctrl-C. Virtual state saved; no real orders were sent.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run simulation-only multi-asset paper trading."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "portfolio_papertrade.yaml",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=None,
        help="Override polling interval seconds.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process one iteration only, then exit (useful for smoke testing).",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = _load_config(args.config)
    interval_seconds = int(args.interval_seconds or config.get("interval_seconds", 3600))
    run_portfolio_papertrade(config, interval_seconds, once=args.once)


if __name__ == "__main__":
    main()

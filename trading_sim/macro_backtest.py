"""Macro-regime backtest CLI.

Runs two parallel backtests on SPY (or any ticker in the config):
  1. macro_regime strategy  — long only when risk-on conditions hold
  2. buy_and_hold benchmark — always long (SPY buy & hold)

Compares CAGR / MaxDD / Sharpe and reports BEATS / LOSES honestly.

SAFETY NOTICE: Simulation only. No real orders. No broker API.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import pandas as pd
from trading_sim.config import load_yaml_config
from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv
from trading_sim.engine import SimulationEngine, equity_to_frame, trades_to_frame
from trading_sim.metrics import calculate_metrics
from trading_sim.strategy import create_strategy

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _run_one(
    bars: pd.DataFrame,
    strategy_name: str,
    strategy_params: Dict[str, Any],
    initial_cash: float,
    commission_bps: float,
    slippage_bps: float,
) -> Dict[str, float]:
    strategy = create_strategy(strategy_name, strategy_params)
    signals = strategy.generate_signals(bars)
    engine = SimulationEngine(
        initial_cash=initial_cash,
        allocation_pct=1.0,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
    )
    portfolio = engine.run(bars, signals)
    equity_df = equity_to_frame(portfolio.equity_curve)
    trades_df = trades_to_frame(portfolio.trade_history)
    return calculate_metrics(equity_df, trades_df, periods_per_year=252)


def _fmt(v: float, decimals: int = 2) -> str:
    return f"{v:+.{decimals}f}"


def main() -> None:
    parser = argparse.ArgumentParser(
        description=(
            "Macro-regime vs buy-and-hold comparison. "
            "Simulation only — no real orders."
        )
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "macro_regime.yaml",
    )
    args = parser.parse_args()

    config: Dict[str, Any] = load_yaml_config(args.config)

    ticker = str(config.get("ticker", "SPY"))
    start = str(config.get("start", "2010-01-01"))
    end = config.get("end")
    interval = str(config.get("interval", "1d"))
    initial_cash = float(config.get("initial_cash", 100_000.0))
    commission_bps = float(config.get("commission_bps", 1.0))
    slippage_bps = float(config.get("slippage_bps", 2.0))
    data_source = str(config.get("data_source", "yfinance")).lower()
    fallback = bool(config.get("fallback_to_synthetic", False))
    macro_start = str(config.get("macro_start", start))

    # --- Fetch price data ---
    print(f"\n=== Macro Regime Backtest ===")
    print(f"Ticker: {ticker}  Period: {start} → {end or 'latest'}  Interval: {interval}")
    print(f"Macro data window: {macro_start} → {end or 'latest'}")
    print()

    if data_source == "synthetic":
        bars = generate_synthetic_ohlcv(ticker, start, end, interval)
        print("Using SYNTHETIC data (no network required)")
    else:
        try:
            bars = get_ohlcv(ticker, start, end, interval)
            print(f"Fetched {len(bars)} bars from yfinance")
        except DataDownloadError:
            if not fallback:
                raise
            bars = generate_synthetic_ohlcv(ticker, start, end, interval)
            print("yfinance failed; using SYNTHETIC data fallback")

    # --- Run macro_regime strategy ---
    print(f"\nRunning macro_regime strategy...")
    macro_params = {
        "start": macro_start,
        "end": end,
        "use_fred": bool(config.get("use_fred", True)),
    }
    macro_metrics = _run_one(bars, "macro_regime", macro_params, initial_cash, commission_bps, slippage_bps)

    # --- Run buy_and_hold benchmark ---
    print("Running buy_and_hold benchmark...")
    bah_metrics = _run_one(bars, "buy_and_hold", {}, initial_cash, commission_bps, slippage_bps)

    # --- Print comparison table ---
    print("\n" + "=" * 60)
    print(f"{'Metric':<22} {'macro_regime':>14} {'buy_and_hold':>14} {'Delta':>10}")
    print("-" * 60)

    metric_labels = {
        "cagr_pct":          "CAGR (%)",
        "max_drawdown_pct":  "Max Drawdown (%)",
        "sharpe":            "Sharpe (ann.)",
        "total_return_pct":  "Total Return (%)",
        "trade_count":       "Trade Count",
    }

    for key, label in metric_labels.items():
        m = macro_metrics.get(key, 0.0)
        b = bah_metrics.get(key, 0.0)
        delta = m - b
        if key == "trade_count":
            print(f"  {label:<20} {int(m):>14} {int(b):>14} {int(delta):>+10}")
        else:
            print(f"  {label:<20} {m:>14.2f} {b:>14.2f} {delta:>+10.2f}")

    print("=" * 60)

    # --- Verdict: honest comparison on CAGR ---
    macro_cagr = macro_metrics.get("cagr_pct", 0.0)
    bah_cagr = bah_metrics.get("cagr_pct", 0.0)
    macro_dd = macro_metrics.get("max_drawdown_pct", 0.0)
    bah_dd = bah_metrics.get("max_drawdown_pct", 0.0)

    print()
    if macro_cagr > bah_cagr:
        verdict = "BEATS buy-and-hold on CAGR"
    else:
        verdict = "LOSES to buy-and-hold on CAGR"
    print(f"Verdict (CAGR): macro_regime {verdict}")
    print(f"  macro_regime CAGR: {macro_cagr:+.2f}%   MaxDD: {macro_dd:.2f}%")
    print(f"  buy_and_hold CAGR: {bah_cagr:+.2f}%   MaxDD: {bah_dd:.2f}%")

    # MaxDD values are negative; macro_dd closer to 0 = less loss = better.
    # dd_delta > 0 means macro_dd is less negative (better DD) than bah_dd.
    dd_delta = macro_dd - bah_dd  # positive = macro has better (less negative) DD
    if dd_delta > 1:
        print(f"  Drawdown: macro_regime has {abs(dd_delta):.1f}pp LOWER max drawdown (defensive benefit)")
    elif dd_delta < -1:
        print(f"  Drawdown: macro_regime has {abs(dd_delta):.1f}pp HIGHER max drawdown")
    else:
        print("  Drawdown: roughly equal")

    print()
    print("DISCLAIMER: Simulation only. Past performance does not predict future results.")
    print("  No real orders were placed. This is not investment advice.")


if __name__ == "__main__":
    main()

"""Backtest CLI for the simulation-only trading tool.

SAFETY NOTICE: This command never places real orders. It runs a local historical
simulation using yfinance data or explicitly requested synthetic data.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import matplotlib.pyplot as plt
import pandas as pd
from trading_sim.config import load_yaml_config
from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv
from trading_sim.engine import SimulationEngine, equity_to_frame, trades_to_frame
from trading_sim.metrics import calculate_metrics, metrics_table
from trading_sim.strategy import create_strategy

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_config(path: Path) -> Dict[str, Any]:
    """Load YAML config into a plain dictionary."""

    return load_yaml_config(path)


def run_backtest(config: Dict[str, Any]) -> tuple[pd.DataFrame, pd.DataFrame, Dict[str, float]]:
    """Run a complete backtest and return equity, trades, metrics."""

    ticker = str(config["ticker"])
    start = str(config["start"])
    end = config.get("end")
    interval = str(config.get("interval", "1d"))

    data_source = str(config.get("data_source", "yfinance")).lower()
    fallback_to_synthetic = bool(config.get("fallback_to_synthetic", False))
    if data_source == "synthetic":
        bars = generate_synthetic_ohlcv(ticker, start, end, interval)
    else:
        try:
            bars = get_ohlcv(ticker, start, end, interval)
        except DataDownloadError:
            if not fallback_to_synthetic:
                raise
            bars = generate_synthetic_ohlcv(ticker, start, end, interval)

    strategy = create_strategy(str(config["strategy"]), config.get("strategy_params", {}))
    signals = strategy.generate_signals(bars)

    engine = SimulationEngine(
        initial_cash=float(config.get("initial_cash", 100_000.0)),
        allocation_pct=float(config.get("allocation_pct", 1.0)),
        commission_bps=float(config.get("commission_bps", 0.0)),
        slippage_bps=float(config.get("slippage_bps", 0.0)),
    )
    portfolio = engine.run(bars, signals)
    equity_df = equity_to_frame(portfolio.equity_curve)
    trades_df = trades_to_frame(portfolio.trade_history)
    periods_per_year = _periods_per_year(interval)
    metrics = calculate_metrics(equity_df, trades_df, periods_per_year=periods_per_year)
    return equity_df, trades_df, metrics


def save_outputs(equity_df: pd.DataFrame, trades_df: pd.DataFrame, metrics: Dict[str, float], output_dir: Path) -> None:
    """Save equity curve CSV/PNG, trades CSV, and metrics CSV."""

    output_dir.mkdir(parents=True, exist_ok=True)
    equity_csv = output_dir / "equity_curve.csv"
    trades_csv = output_dir / "trades.csv"
    metrics_csv = output_dir / "metrics.csv"
    equity_png = output_dir / "equity_curve.png"

    equity_df.to_csv(equity_csv, index=False)
    trades_df.to_csv(trades_csv, index=False)
    pd.DataFrame([metrics]).to_csv(metrics_csv, index=False)

    if not equity_df.empty:
        plt.figure(figsize=(10, 5))
        plt.plot(pd.to_datetime(equity_df["timestamp"]), equity_df["equity"], label="Equity")
        plt.title("Equity Curve")
        plt.xlabel("Date")
        plt.ylabel("Equity ($)")
        plt.grid(True, alpha=0.3)
        plt.legend()
        plt.tight_layout()
        plt.savefig(equity_png)
        plt.close()


def _periods_per_year(interval: str) -> int:
    if interval.endswith("m"):
        minutes = int(interval[:-1])
        return max(int(252 * 390 / minutes), 1)
    if interval.endswith("h"):
        hours = int(interval[:-1])
        return max(int(252 * 6.5 / hours), 1)
    if interval in {"1wk", "1w"}:
        return 52
    if interval in {"1mo", "1m"}:
        return 12
    return 252


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run simulation-only US stock/ETF backtest.")
    parser.add_argument("--config", type=Path, default=PROJECT_ROOT / "configs" / "backtest.yaml")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(args.config)
    equity_df, trades_df, metrics = run_backtest(config)
    output_dir = Path(config.get("output_dir", PROJECT_ROOT / "examples"))
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir
    save_outputs(equity_df, trades_df, metrics, output_dir)
    print(metrics_table(metrics))
    print(f"\nSaved outputs to: {output_dir}")


if __name__ == "__main__":
    main()

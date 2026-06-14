"""Portfolio backtest CLI for simulation-only multi-asset backtesting.

SAFETY NOTICE: This command never places real orders. It runs a local historical
simulation using yfinance data or explicitly requested synthetic data.
No broker/exchange API is imported, connected to, or called.
All fills are synthetic next-bar-open fills. Account state is local data only.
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
from trading_sim.metrics import calculate_metrics, metrics_table
from trading_sim.panel import build_aligned_panel
from trading_sim.portfolio import (
    MultiAssetEngine,
    portfolio_equity_to_frame,
    portfolio_trades_to_frame,
)
from trading_sim.strategy import create_strategy

PROJECT_ROOT = Path(__file__).resolve().parents[1]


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


def run_portfolio_backtest(
    config: Dict[str, Any],
) -> tuple[pd.DataFrame, pd.DataFrame, Dict[str, float]]:
    """Run a complete multi-asset portfolio backtest and return equity, trades, metrics."""

    symbols: list[str] = [str(s) for s in config["symbols"]]
    weights_raw: Dict[str, float] = {str(k): float(v) for k, v in config["weights"].items()}
    start: str = str(config["start"])
    end = config.get("end")
    interval: str = str(config.get("interval", "1d"))
    data_source: str = str(config.get("data_source", "yfinance")).lower()
    fallback_to_synthetic: bool = bool(config.get("fallback_to_synthetic", False))
    initial_cash: float = float(config.get("initial_cash", 100_000.0))
    commission_bps: float = float(config.get("commission_bps", 1.0))
    slippage_bps: float = float(config.get("slippage_bps", 2.0))
    rebalance: str = str(config.get("rebalance", "monthly"))
    rebalance_threshold_pct: float = float(config.get("rebalance_threshold_pct", 0.0))

    # Build aligned panel
    panel, _common_index = build_aligned_panel(
        symbols,
        start,
        end,
        interval,
        data_source=data_source,
        fallback_to_synthetic=fallback_to_synthetic,
    )

    # Generate signals per symbol
    per_symbol_strategy: Dict[str, Any] = config.get("per_symbol_strategy") or {}
    default_strategy_name: str = str(config.get("strategy", "buy_and_hold"))
    default_strategy_params: Dict[str, Any] = config.get("strategy_params") or {}

    signals: Dict[str, pd.Series] = {}
    for sym in symbols:
        if sym in per_symbol_strategy:
            strat_name = str(per_symbol_strategy[sym])
            strategy = create_strategy(strat_name, {})
        else:
            strategy = create_strategy(default_strategy_name, default_strategy_params)
        signals[sym] = strategy.generate_signals(panel[sym])

    # Build and run the engine
    engine = MultiAssetEngine(
        initial_cash=initial_cash,
        target_weights=weights_raw,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        rebalance=rebalance,
        rebalance_threshold_pct=rebalance_threshold_pct,
    )
    portfolio = engine.run(panel, signals)

    equity_df = portfolio_equity_to_frame(portfolio.equity_curve)
    trades_df = portfolio_trades_to_frame(portfolio.trade_history)

    periods_per_year = _periods_per_year(interval)
    metrics = calculate_metrics(equity_df, trades_df, periods_per_year=periods_per_year)

    return equity_df, trades_df, metrics


def save_outputs(
    equity_df: pd.DataFrame,
    trades_df: pd.DataFrame,
    metrics: Dict[str, float],
    output_dir: Path,
) -> None:
    """Save equity curve CSV/PNG, trades CSV, and metrics CSV."""

    output_dir.mkdir(parents=True, exist_ok=True)
    equity_csv = output_dir / "portfolio_equity.csv"
    trades_csv = output_dir / "portfolio_trades.csv"
    metrics_csv = output_dir / "portfolio_metrics.csv"
    equity_png = output_dir / "portfolio_equity.png"

    equity_df.to_csv(equity_csv, index=False)
    trades_df.to_csv(trades_csv, index=False)
    pd.DataFrame([metrics]).to_csv(metrics_csv, index=False)

    if not equity_df.empty and "equity" in equity_df.columns:
        plt.figure(figsize=(10, 5))
        plt.plot(pd.to_datetime(equity_df["timestamp"]), equity_df["equity"], label="Portfolio Equity")
        plt.title("Portfolio Equity Curve")
        plt.xlabel("Date")
        plt.ylabel("Equity ($)")
        plt.grid(True, alpha=0.3)
        plt.legend()
        plt.tight_layout()
        plt.savefig(equity_png)
        plt.close()

    print(f"  {equity_csv.resolve()}")
    print(f"  {trades_csv.resolve()}")
    print(f"  {metrics_csv.resolve()}")
    print(f"  {equity_png.resolve()}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run simulation-only multi-asset portfolio backtest."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "portfolio.yaml",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_yaml_config(args.config)

    equity_df, trades_df, metrics = run_portfolio_backtest(config)

    output_dir = Path(config.get("output_dir", PROJECT_ROOT / "examples" / "portfolio"))
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    print("\nSaved outputs:")
    save_outputs(equity_df, trades_df, metrics, output_dir)

    print()
    print(metrics_table(metrics))
    print(f"\nOutput directory: {output_dir.resolve()}")


if __name__ == "__main__":
    main()

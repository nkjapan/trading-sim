"""Performance metrics for simulated trading results."""

from __future__ import annotations

import math
from typing import Dict

import numpy as np
import pandas as pd


def calculate_metrics(equity_curve: pd.DataFrame, trades: pd.DataFrame, *, periods_per_year: int = 252) -> Dict[str, float]:
    """Calculate standard performance metrics from equity and trade history."""

    if equity_curve.empty or "equity" not in equity_curve:
        return {
            "total_return_pct": 0.0,
            "cagr_pct": 0.0,
            "win_rate_pct": 0.0,
            "avg_pnl": 0.0,
            "max_drawdown_pct": 0.0,
            "sharpe": 0.0,
            "trade_count": 0.0,
        }

    equity = pd.to_numeric(equity_curve["equity"], errors="coerce").dropna()
    start_equity = float(equity.iloc[0])
    end_equity = float(equity.iloc[-1])
    total_return = (end_equity / start_equity - 1.0) if start_equity else 0.0

    if "timestamp" in equity_curve.columns:
        timestamps = pd.to_datetime(equity_curve["timestamp"])
        days = max((timestamps.iloc[-1] - timestamps.iloc[0]).days, 1)
        years = days / 365.25
    else:
        years = max(len(equity) / periods_per_year, 1 / periods_per_year)
    cagr = (end_equity / start_equity) ** (1 / years) - 1 if start_equity > 0 and years > 0 else 0.0

    running_max = equity.cummax()
    drawdowns = equity / running_max - 1.0
    max_drawdown = float(drawdowns.min()) if not drawdowns.empty else 0.0

    returns = equity.pct_change().dropna()
    if len(returns) > 1 and float(returns.std(ddof=1)) != 0.0:
        sharpe = float(np.sqrt(periods_per_year) * returns.mean() / returns.std(ddof=1))
    else:
        sharpe = 0.0

    sell_trades = trades[trades["side"] == "SELL"] if not trades.empty and "side" in trades else pd.DataFrame()
    trade_count = int(len(sell_trades))
    if trade_count > 0 and "realized_pnl" in sell_trades:
        pnl = pd.to_numeric(sell_trades["realized_pnl"], errors="coerce").fillna(0.0)
        win_rate = float((pnl > 0).mean())
        avg_pnl = float(pnl.mean())
    else:
        win_rate = 0.0
        avg_pnl = 0.0

    metrics = {
        "total_return_pct": total_return * 100,
        "cagr_pct": cagr * 100 if math.isfinite(cagr) else 0.0,
        "win_rate_pct": win_rate * 100,
        "avg_pnl": avg_pnl,
        "max_drawdown_pct": max_drawdown * 100,
        "sharpe": sharpe,
        "trade_count": float(trade_count),
    }
    return metrics


def metrics_table(metrics: Dict[str, float]) -> str:
    """Format metrics as a simple console table without extra dependencies."""

    labels = {
        "total_return_pct": "Total Return (%)",
        "cagr_pct": "CAGR (%)",
        "win_rate_pct": "Win Rate (%)",
        "avg_pnl": "Average PnL ($)",
        "max_drawdown_pct": "Max Drawdown (%)",
        "sharpe": "Sharpe (ann.)",
        "trade_count": "Trade Count",
    }
    rows = [(labels.get(key, key), value) for key, value in metrics.items()]
    width = max(len(name) for name, _ in rows)
    lines = [f"{'Metric':<{width}} | Value", f"{'-' * width}-+-{'-' * 12}"]
    for name, value in rows:
        if name == "Trade Count":
            rendered = f"{int(value)}"
        else:
            rendered = f"{value:,.2f}"
        lines.append(f"{name:<{width}} | {rendered}")
    return "\n".join(lines)

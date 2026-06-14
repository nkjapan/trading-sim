"""Out-of-sample validation and walk-forward analysis for backtest strategies.

SAFETY NOTICE: This module never submits real orders. It only calls the local
simulation engine (run_backtest) with historical or synthetic OHLCV data.
"""

from __future__ import annotations

import itertools
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from trading_sim.backtest import _periods_per_year, run_backtest


def _to_python(value: Any) -> Any:
    """Convert numpy scalar types to native Python types so strategy __init__ accepts them.

    Floats that are whole numbers (e.g. 20.0) are returned as int because pandas
    upcasts integer param columns to float64 when a DataFrame mixes int and float
    columns. Strategy dataclass fields typed as int would otherwise receive a float
    and raise an error from pandas Rolling.
    """
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        f = float(value)
        if f.is_integer():
            return int(f)
        return f
    if isinstance(value, (np.bool_,)):
        return bool(value)
    # Also handle plain Python float that is a whole number
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _build_config(
    ticker: str,
    start: str,
    end: str,
    interval: str,
    strategy_name: str,
    strategy_params: Dict[str, Any],
    *,
    data_source: str,
    fallback_to_synthetic: bool,
    initial_cash: float,
    commission_bps: float,
    slippage_bps: float,
) -> Dict[str, Any]:
    return {
        "ticker": ticker,
        "start": start,
        "end": end,
        "interval": interval,
        "data_source": data_source,
        "fallback_to_synthetic": fallback_to_synthetic,
        "strategy": strategy_name,
        "strategy_params": strategy_params,
        "initial_cash": initial_cash,
        "commission_bps": commission_bps,
        "slippage_bps": slippage_bps,
    }


def run_param_sweep(
    ticker: str,
    start: str,
    end: str,
    interval: str,
    strategy_name: str,
    param_grid: Dict[str, List[Any]],
    *,
    data_source: str = "yfinance",
    fallback_to_synthetic: bool = False,
    initial_cash: float = 100_000.0,
    commission_bps: float = 1.0,
    slippage_bps: float = 2.0,
    objective: str = "sharpe",
) -> pd.DataFrame:
    """Exhaustive parameter sweep over param_grid.

    Args:
        ticker: Ticker symbol.
        start: Start date string, e.g. "2015-01-01".
        end: End date string.
        interval: Bar interval, e.g. "1d".
        strategy_name: Registered strategy name.
        param_grid: Mapping of param name → list of values to try.
        data_source: "yfinance" or "synthetic".
        fallback_to_synthetic: Fall back to synthetic if yfinance fails.
        initial_cash: Starting capital in USD.
        commission_bps: One-way commission in basis points.
        slippage_bps: Slippage in basis points.
        objective: Metric column to sort by (descending).

    Returns:
        DataFrame with one row per parameter combination, columns = params + metrics,
        sorted by objective descending.
    """
    if not param_grid:
        # Single run with no params
        config = _build_config(
            ticker, start, end, interval, strategy_name, {},
            data_source=data_source, fallback_to_synthetic=fallback_to_synthetic,
            initial_cash=initial_cash, commission_bps=commission_bps, slippage_bps=slippage_bps,
        )
        _, _, metrics = run_backtest(config)
        return pd.DataFrame([metrics]).sort_values(objective, ascending=False).reset_index(drop=True)

    keys = list(param_grid.keys())
    values = list(param_grid.values())
    rows: List[Dict[str, Any]] = []

    for combo in itertools.product(*values):
        params = dict(zip(keys, combo))
        config = _build_config(
            ticker, start, end, interval, strategy_name, params,
            data_source=data_source, fallback_to_synthetic=fallback_to_synthetic,
            initial_cash=initial_cash, commission_bps=commission_bps, slippage_bps=slippage_bps,
        )
        try:
            _, _, metrics = run_backtest(config)
        except Exception as exc:  # noqa: BLE001
            # Record failed combos with NaN metrics so they sort to bottom.
            metrics = {k: float("nan") for k in [
                "total_return_pct", "cagr_pct", "win_rate_pct",
                "avg_pnl", "max_drawdown_pct", "sharpe", "trade_count",
            ]}
            metrics["_error"] = str(exc)
        row = {**params, **metrics}
        rows.append(row)

    df = pd.DataFrame(rows)
    if objective in df.columns:
        df = df.sort_values(objective, ascending=False).reset_index(drop=True)
    return df


def train_test_split_eval(
    ticker: str,
    start: str,
    end: str,
    interval: str,
    strategy_name: str,
    param_grid: Dict[str, List[Any]],
    split_date: str,
    *,
    data_source: str = "yfinance",
    fallback_to_synthetic: bool = False,
    initial_cash: float = 100_000.0,
    commission_bps: float = 1.0,
    slippage_bps: float = 2.0,
    objective: str = "sharpe",
) -> Dict[str, Any]:
    """In-sample parameter sweep + out-of-sample evaluation.

    1. Sweeps param_grid over [start, split_date) to find the best parameters.
    2. Evaluates those parameters on [split_date, end).
    3. Returns a verdict on whether the strategy appears robust.

    Verdict thresholds (ratio = OOS_objective / IS_objective):
        >= 0.80  → "ROBUST"
        >= 0.50  → "DEGRADED"
        <  0.50  → "LIKELY OVERFIT"
        IS <= 0  → "IS_NON_POSITIVE (cannot assess degradation)"
    """
    # In-sample sweep
    is_sweep = run_param_sweep(
        ticker, start, split_date, interval, strategy_name, param_grid,
        data_source=data_source, fallback_to_synthetic=fallback_to_synthetic,
        initial_cash=initial_cash, commission_bps=commission_bps, slippage_bps=slippage_bps,
        objective=objective,
    )

    param_keys = list(param_grid.keys())
    best_row = is_sweep.iloc[0]
    best_params = {k: _to_python(best_row[k]) for k in param_keys if k in best_row}
    is_metrics = {k: best_row[k] for k in best_row.index if k not in param_keys and not k.startswith("_")}

    # Out-of-sample evaluation with best params
    oos_config = _build_config(
        ticker, split_date, end, interval, strategy_name, best_params,
        data_source=data_source, fallback_to_synthetic=fallback_to_synthetic,
        initial_cash=initial_cash, commission_bps=commission_bps, slippage_bps=slippage_bps,
    )
    _, _, oos_metrics = run_backtest(oos_config)

    is_val = float(is_metrics.get(objective, 0.0))
    oos_val = float(oos_metrics.get(objective, 0.0))

    if is_val <= 0:
        verdict = "IS_NON_POSITIVE (cannot assess degradation)"
    else:
        ratio = oos_val / is_val
        if ratio >= 0.80:
            verdict = f"ROBUST (OOS/IS={ratio:.2f})"
        elif ratio >= 0.50:
            verdict = f"DEGRADED (OOS/IS={ratio:.2f})"
        else:
            verdict = f"LIKELY OVERFIT (OOS/IS={ratio:.2f})"

    return {
        "best_params": best_params,
        "in_sample_metrics": dict(is_metrics),
        "out_of_sample_metrics": oos_metrics,
        "verdict": verdict,
    }


def walk_forward(
    ticker: str,
    start: str,
    end: str,
    interval: str,
    strategy_name: str,
    param_grid: Dict[str, List[Any]],
    train_years: float,
    test_years: float,
    *,
    data_source: str = "yfinance",
    fallback_to_synthetic: bool = False,
    initial_cash: float = 100_000.0,
    commission_bps: float = 1.0,
    slippage_bps: float = 2.0,
    objective: str = "sharpe",
) -> Dict[str, Any]:
    """Walk-forward analysis: rolling train→sweep→test windows.

    Splits [start, end) into non-overlapping test windows, each preceded by a
    training window of train_years. The best params from each train window are
    applied to the subsequent test window.

    The OOS equity curve is assembled by compounding each window's total_return.

    Returns:
        {
          "steps": list of per-window dicts,
          "combined_oos_metrics": metrics computed on the concatenated OOS equity,
          "oos_equity": DataFrame with columns [timestamp, equity],
        }
    """
    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end)
    train_delta = pd.DateOffset(days=int(train_years * 365.25))
    test_delta = pd.DateOffset(days=int(test_years * 365.25))

    steps: List[Dict[str, Any]] = []
    all_equity_frames: List[pd.DataFrame] = []
    running_equity = initial_cash

    window_start = start_ts
    while True:
        train_end = window_start + train_delta
        test_end = train_end + test_delta

        if train_end >= end_ts:
            break  # Not enough data for even one full training window
        if test_end > end_ts:
            test_end = end_ts

        train_start_str = window_start.strftime("%Y-%m-%d")
        train_end_str = train_end.strftime("%Y-%m-%d")
        test_end_str = test_end.strftime("%Y-%m-%d")

        # Sweep train window
        try:
            train_sweep = run_param_sweep(
                ticker, train_start_str, train_end_str, interval, strategy_name, param_grid,
                data_source=data_source, fallback_to_synthetic=fallback_to_synthetic,
                initial_cash=initial_cash, commission_bps=commission_bps, slippage_bps=slippage_bps,
                objective=objective,
            )
            param_keys = list(param_grid.keys())
            best_row = train_sweep.iloc[0]
            best_params = {k: _to_python(best_row[k]) for k in param_keys if k in best_row}
            train_metrics = {k: best_row[k] for k in best_row.index if k not in param_keys and not k.startswith("_")}
        except Exception as exc:  # noqa: BLE001
            steps.append({
                "train_start": train_start_str,
                "train_end": train_end_str,
                "test_start": train_end_str,
                "test_end": test_end_str,
                "best_params": {},
                "train_metrics": {},
                "test_metrics": {},
                "error": str(exc),
            })
            window_start = train_end
            continue

        # Evaluate test window with best params, using running equity as initial cash
        try:
            test_config = _build_config(
                ticker, train_end_str, test_end_str, interval, strategy_name, best_params,
                data_source=data_source, fallback_to_synthetic=fallback_to_synthetic,
                initial_cash=running_equity, commission_bps=commission_bps, slippage_bps=slippage_bps,
            )
            test_equity_df, _, test_metrics = run_backtest(test_config)

            # Append equity frame (already scaled to running_equity)
            if not test_equity_df.empty:
                all_equity_frames.append(test_equity_df.copy())
                # Update running equity for next window
                running_equity = float(test_equity_df["equity"].iloc[-1])
        except Exception as exc:  # noqa: BLE001
            test_metrics = {}
            test_equity_df = pd.DataFrame()

        steps.append({
            "train_start": train_start_str,
            "train_end": train_end_str,
            "test_start": train_end_str,
            "test_end": test_end_str,
            "best_params": best_params,
            "train_metrics": dict(train_metrics),
            "test_metrics": test_metrics,
        })

        # Advance by one test window (non-overlapping)
        window_start = train_end

        if test_end >= end_ts:
            break

    # Assemble combined OOS equity curve
    if all_equity_frames:
        oos_equity = pd.concat(all_equity_frames, ignore_index=True)
    else:
        oos_equity = pd.DataFrame(columns=["timestamp", "equity"])

    # Compute combined OOS metrics
    if not oos_equity.empty and "equity" in oos_equity.columns:
        from trading_sim.metrics import calculate_metrics
        periods_per_year = _periods_per_year(interval)
        # Create a minimal trades df (empty) for metrics calculation
        trades_placeholder = pd.DataFrame(columns=["side", "realized_pnl"])
        combined_oos_metrics = calculate_metrics(oos_equity, trades_placeholder, periods_per_year=periods_per_year)
    else:
        combined_oos_metrics = {
            "total_return_pct": 0.0,
            "cagr_pct": 0.0,
            "win_rate_pct": 0.0,
            "avg_pnl": 0.0,
            "max_drawdown_pct": 0.0,
            "sharpe": 0.0,
            "trade_count": 0.0,
        }

    return {
        "steps": steps,
        "combined_oos_metrics": combined_oos_metrics,
        "oos_equity": oos_equity,
    }

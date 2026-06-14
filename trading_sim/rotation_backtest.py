"""Rotation backtest CLI for momentum rotation strategies.

SAFETY NOTICE: This command never places real orders. It runs a local historical
simulation using yfinance data or explicitly requested synthetic data. No broker
API, no external order submission.

Usage:
    python -m trading_sim.rotation_backtest [--config PATH] [--walkforward]

The --walkforward flag sweeps lookback_days in {126,189,252,378} over an in-sample
period and evaluates the best on the out-of-sample period (2nd half of the date
range). Reports whether the OOS strategy beats SPY buy-and-hold.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import matplotlib.pyplot as plt
import pandas as pd
import yaml

from trading_sim.backtest import _periods_per_year
from trading_sim.data import get_ohlcv, generate_synthetic_ohlcv, DataDownloadError
from trading_sim.metrics import calculate_metrics, metrics_table
from trading_sim.panel import build_aligned_panel
from trading_sim.portfolio import portfolio_equity_to_frame, portfolio_trades_to_frame
from trading_sim.rotation import RotationEngine

PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Config loading
# ---------------------------------------------------------------------------


def load_config(path: Path) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


# ---------------------------------------------------------------------------
# SPY buy-and-hold benchmark
# ---------------------------------------------------------------------------


def spy_buyhold_cagr(
    start: str,
    end: Optional[str],
    interval: str,
    data_source: str,
    fallback_to_synthetic: bool,
) -> Tuple[float, float, float]:
    """Return (cagr_pct, max_drawdown_pct, sharpe) for SPY buy-and-hold over the period."""
    try:
        spy = get_ohlcv("SPY", start, end, interval)
    except DataDownloadError:
        if fallback_to_synthetic:
            spy = generate_synthetic_ohlcv("SPY", start, end, interval)
        else:
            raise

    close = spy["close"].dropna()
    if close.empty or len(close) < 2:
        return 0.0, 0.0, 0.0

    equity = close / close.iloc[0] * 100_000.0
    equity_df = pd.DataFrame({
        "timestamp": spy.index[spy.index.isin(close.index)],
        "equity": equity.values,
    })
    trades_placeholder = pd.DataFrame(columns=["side", "realized_pnl"])
    periods = _periods_per_year(interval)
    m = calculate_metrics(equity_df, trades_placeholder, periods_per_year=periods)
    return float(m["cagr_pct"]), float(m["max_drawdown_pct"]), float(m["sharpe"])


# ---------------------------------------------------------------------------
# Run single rotation backtest
# ---------------------------------------------------------------------------


def run_rotation(
    config: Dict[str, Any],
    *,
    start_override: Optional[str] = None,
    end_override: Optional[str] = None,
    lookback_override: Optional[int] = None,
    initial_cash_override: Optional[float] = None,
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, float]]:
    """Build panel, run RotationEngine, return (equity_df, trades_df, metrics)."""

    risk_assets: List[str] = [str(s) for s in config["risk_assets"]]
    safe_asset: str = str(config["safe_asset"])
    risk_free_symbol: Optional[str] = config.get("risk_free_symbol") or None
    lookback_days: int = int(lookback_override or config.get("lookback_days", 252))
    top_n: int = int(config.get("top_n", 1))
    abs_momentum: bool = bool(config.get("abs_momentum", True))
    rebalance: str = str(config.get("rebalance", "monthly"))
    interval: str = str(config.get("interval", "1d"))
    data_source: str = str(config.get("data_source", "yfinance")).lower()
    fallback: bool = bool(config.get("fallback_to_synthetic", False))
    initial_cash: float = float(initial_cash_override or config.get("initial_cash", 100_000.0))
    commission_bps: float = float(config.get("commission_bps", 1.0))
    slippage_bps: float = float(config.get("slippage_bps", 2.0))
    threshold_pct: float = float(config.get("rebalance_threshold_pct", 0.0))

    start: str = start_override or str(config["start"])
    end: Optional[str] = end_override or config.get("end")

    # Compute warmup start: need lookback_days of history before 'start'
    start_ts = pd.Timestamp(start)
    warmup_start_ts = start_ts - pd.Timedelta(days=int(lookback_days * 1.5))
    warmup_start: str = warmup_start_ts.strftime("%Y-%m-%d")

    # All symbols needed for panel
    panel_symbols = list(dict.fromkeys(risk_assets + [safe_asset]))
    if risk_free_symbol and risk_free_symbol not in panel_symbols:
        panel_symbols = panel_symbols + [risk_free_symbol]

    panel, common_index = build_aligned_panel(
        panel_symbols,
        warmup_start,
        end,
        interval,
        data_source=data_source,
        fallback_to_synthetic=fallback,
    )

    engine = RotationEngine(
        risk_assets=risk_assets,
        safe_asset=safe_asset,
        lookback_days=lookback_days,
        top_n=top_n,
        abs_momentum=abs_momentum,
        risk_free_symbol=risk_free_symbol,
        rebalance=rebalance,
        initial_cash=initial_cash,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        rebalance_threshold_pct=threshold_pct,
    )

    engine.run(panel)

    equity_df = portfolio_equity_to_frame(engine.portfolio.equity_curve)
    trades_df = portfolio_trades_to_frame(engine.portfolio.trade_history)

    # Trim equity_df to [start, end) to exclude warmup period from metrics
    if not equity_df.empty:
        equity_df["timestamp"] = pd.to_datetime(equity_df["timestamp"])
        mask = equity_df["timestamp"] >= pd.Timestamp(start)
        if end:
            mask = mask & (equity_df["timestamp"] <= pd.Timestamp(end))
        equity_df = equity_df[mask].copy()
        # Normalize equity to initial_cash at start of trimmed period
        if not equity_df.empty:
            first_equity = float(equity_df["equity"].iloc[0])
            if first_equity > 0:
                equity_df = equity_df.copy()
                equity_df["equity"] = equity_df["equity"] * (initial_cash / first_equity)

    periods = _periods_per_year(interval)
    m = calculate_metrics(equity_df, trades_df, periods_per_year=periods)
    return equity_df, trades_df, m


# ---------------------------------------------------------------------------
# Save outputs
# ---------------------------------------------------------------------------


def save_outputs(
    equity_df: pd.DataFrame,
    trades_df: pd.DataFrame,
    metrics: Dict[str, float],
    output_dir: Path,
    spy_cagr: Optional[float] = None,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    equity_df.to_csv(output_dir / "equity_curve.csv", index=False)
    trades_df.to_csv(output_dir / "trades.csv", index=False)
    pd.DataFrame([metrics]).to_csv(output_dir / "metrics.csv", index=False)

    if not equity_df.empty:
        plt.figure(figsize=(12, 5))
        plt.plot(pd.to_datetime(equity_df["timestamp"]), equity_df["equity"], label="GEM Strategy", linewidth=1.5)
        plt.title("Momentum Rotation — Equity Curve")
        plt.xlabel("Date")
        plt.ylabel("Equity ($)")
        plt.grid(True, alpha=0.3)
        plt.legend()
        plt.tight_layout()
        plt.savefig(output_dir / "equity_curve.png", dpi=150)
        plt.close()


# ---------------------------------------------------------------------------
# Walk-forward OOS validation
# ---------------------------------------------------------------------------


def run_walkforward(config: Dict[str, Any]) -> None:
    """Walk-forward: sweep lookback_days in IS, evaluate best in OOS, compare to SPY."""

    full_start: str = str(config["start"])
    full_end: str = str(config.get("end", pd.Timestamp.today().strftime("%Y-%m-%d")))
    interval: str = str(config.get("interval", "1d"))
    data_source: str = str(config.get("data_source", "yfinance")).lower()
    fallback: bool = bool(config.get("fallback_to_synthetic", False))
    initial_cash: float = float(config.get("initial_cash", 100_000.0))

    # Split full period in half: first half = IS, second half = OOS
    start_ts = pd.Timestamp(full_start)
    end_ts = pd.Timestamp(full_end)
    mid_ts = start_ts + (end_ts - start_ts) / 2
    is_end = mid_ts.strftime("%Y-%m-%d")
    oos_start = mid_ts.strftime("%Y-%m-%d")

    lookback_candidates = [126, 189, 252, 378]

    print("\n" + "=" * 60)
    print("WALK-FORWARD / SPLIT OOS VALIDATION")
    print(f"  IS period:  {full_start} → {is_end}")
    print(f"  OOS period: {oos_start} → {full_end}")
    print(f"  Lookback sweep: {lookback_candidates}")
    print("=" * 60)

    # In-sample: find best lookback_days by CAGR
    print("\n[IN-SAMPLE sweep]")
    is_results: List[Dict[str, Any]] = []
    for lb in lookback_candidates:
        try:
            _, _, m = run_rotation(
                config,
                start_override=full_start,
                end_override=is_end,
                lookback_override=lb,
            )
            print(f"  lookback={lb:4d}  IS CAGR={m['cagr_pct']:+6.2f}%  Sharpe={m['sharpe']:+5.2f}  MaxDD={m['max_drawdown_pct']:+6.2f}%")
            is_results.append({"lookback_days": lb, **m})
        except Exception as exc:
            print(f"  lookback={lb:4d}  ERROR: {exc}")

    if not is_results:
        print("ERROR: No IS results obtained. Aborting walk-forward.")
        return

    best_is = max(is_results, key=lambda r: r["cagr_pct"])
    best_lb = best_is["lookback_days"]
    print(f"\n  >> Best IS lookback: {best_lb} days (CAGR={best_is['cagr_pct']:+.2f}%)")

    # Out-of-sample: evaluate best lookback
    print("\n[OUT-OF-SAMPLE evaluation]")
    try:
        oos_eq, oos_tr, oos_m = run_rotation(
            config,
            start_override=oos_start,
            end_override=full_end,
            lookback_override=best_lb,
        )
    except Exception as exc:
        print(f"ERROR running OOS: {exc}")
        return

    # SPY benchmark for OOS period
    spy_cagr_oos, spy_dd_oos, spy_sharpe_oos = spy_buyhold_cagr(
        oos_start, full_end, interval, data_source, fallback
    )

    strategy_cagr_oos = float(oos_m["cagr_pct"])
    beats_oos = strategy_cagr_oos > spy_cagr_oos

    print(f"\n  OOS Strategy CAGR : {strategy_cagr_oos:+.2f}%")
    print(f"  OOS SPY B&H CAGR  : {spy_cagr_oos:+.2f}%")
    print(f"  OOS MaxDD         : {oos_m['max_drawdown_pct']:+.2f}%  (SPY: {spy_dd_oos:+.2f}%)")
    print(f"  OOS Sharpe        : {oos_m['sharpe']:.2f}  (SPY: {spy_sharpe_oos:.2f})")
    print(f"  OOS Trade Count   : {int(oos_m['trade_count'])}")
    print(f"\n  OOS VERDICT: {'BEATS SPY' if beats_oos else 'LOSES TO SPY'} "
          f"({'BEATS' if beats_oos else 'LOSES'})")

    print("\n[FULL OOS METRICS TABLE]")
    print(metrics_table(oos_m))

    print("\n" + "=" * 60)
    print("WALK-FORWARD SUMMARY")
    print(f"  Best IS lookback : {best_lb} days")
    print(f"  IS CAGR          : {best_is['cagr_pct']:+.2f}%")
    print(f"  OOS CAGR         : {strategy_cagr_oos:+.2f}%")
    print(f"  SPY OOS CAGR     : {spy_cagr_oos:+.2f}%")
    print(f"  OOS vs SPY       : {'BEATS' if beats_oos else 'LOSES'}")
    print("=" * 60)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Simulation-only momentum rotation backtest."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "dual_momentum.yaml",
        help="Path to YAML config file.",
    )
    parser.add_argument(
        "--walkforward",
        action="store_true",
        help="Run walk-forward OOS validation (lookback sweep in IS, OOS eval).",
    )
    args = parser.parse_args()

    config = load_config(args.config)

    if args.walkforward:
        run_walkforward(config)
        return

    # Standard full-period backtest
    print("Running rotation backtest...")
    equity_df, trades_df, m = run_rotation(config)

    # SPY benchmark
    interval: str = str(config.get("interval", "1d"))
    data_source: str = str(config.get("data_source", "yfinance")).lower()
    fallback: bool = bool(config.get("fallback_to_synthetic", False))
    start: str = str(config["start"])
    end: Optional[str] = config.get("end")

    spy_cagr, spy_dd, spy_sharpe = spy_buyhold_cagr(start, end, interval, data_source, fallback)
    strategy_cagr = float(m["cagr_pct"])
    beats = strategy_cagr > spy_cagr

    output_dir = Path(config.get("output_dir", PROJECT_ROOT / "examples" / "rotation"))
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir

    save_outputs(equity_df, trades_df, m, output_dir, spy_cagr=spy_cagr)

    print("\n" + "=" * 60)
    print("MOMENTUM ROTATION — RESULTS")
    print("=" * 60)
    print(metrics_table(m))
    print(f"\n{'SPY Buy-and-Hold':20s} | CAGR: {spy_cagr:+.2f}%  MaxDD: {spy_dd:+.2f}%  Sharpe: {spy_sharpe:.2f}")
    print(f"{'Strategy':20s} | CAGR: {strategy_cagr:+.2f}%  MaxDD: {m['max_drawdown_pct']:+.2f}%  Sharpe: {m['sharpe']:.2f}")
    print(f"\nStrategy CAGR vs SPY CAGR: {strategy_cagr:+.2f}% vs {spy_cagr:+.2f}% -> {'BEATS SPY' if beats else 'LOSES TO SPY'}")
    print(f"\nSaved outputs to: {output_dir}")


if __name__ == "__main__":
    main()

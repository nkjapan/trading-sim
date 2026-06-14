"""Leveraged backtest CLI with 3-way comparison and walk-forward OOS validation.

SAFETY NOTICE: Simulation-only. No real orders, no broker API, no network
connections other than yfinance data download.

Usage:
  # Single run with 3-way comparison (leveraged / unlevered / SPY buy-and-hold)
  python -m trading_sim.leverage_backtest --config configs/leverage.yaml

  # Walk-forward OOS validation
  python -m trading_sim.leverage_backtest --config configs/leverage.yaml --walkforward
"""

from __future__ import annotations

import argparse
import itertools
import os
from pathlib import Path
from typing import Any, Dict, List, Tuple

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import matplotlib.pyplot as plt
import pandas as pd

from trading_sim.backtest import _periods_per_year
from trading_sim.config import load_yaml_config
from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv
from trading_sim.leverage import run_leveraged_backtest, run_leveraged_from_config
from trading_sim.metrics import calculate_metrics
from trading_sim.strategy import create_strategy

PROJECT_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def _load_bars(config: Dict[str, Any]) -> pd.DataFrame:
    ticker = str(config["ticker"])
    start = str(config["start"])
    end = config.get("end")
    interval = str(config.get("interval", "1d"))
    data_source = str(config.get("data_source", "yfinance")).lower()
    fallback = bool(config.get("fallback_to_synthetic", False))

    if data_source == "synthetic":
        return generate_synthetic_ohlcv(ticker, start, end, interval)
    try:
        return get_ohlcv(ticker, start, end, interval)
    except DataDownloadError:
        if not fallback:
            raise
        return generate_synthetic_ohlcv(ticker, start, end, interval)


def _spy_buyhold_metrics(
    bars: pd.DataFrame,
    *,
    initial_cash: float,
    commission_bps: float,
    slippage_bps: float,
    periods_per_year: int,
) -> Tuple[pd.DataFrame, pd.DataFrame, Dict[str, Any]]:
    """Compute SPY buy-and-hold baseline using run_leveraged_backtest at leverage=1.0,
    signal=always-1 (buy and hold).
    """
    from trading_sim.strategy import create_strategy
    bah_strategy = create_strategy("buy_and_hold")
    signals = bah_strategy.generate_signals(bars)
    return run_leveraged_backtest(
        bars,
        signals,
        leverage=1.0,
        borrow_rate_annual=0.0,   # no borrowing for pure buy-and-hold
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        initial_cash=initial_cash,
        periods_per_year=periods_per_year,
    )


# ---------------------------------------------------------------------------
# 3-way comparison
# ---------------------------------------------------------------------------

def run_three_way_comparison(config: Dict[str, Any]) -> Dict[str, Any]:
    """Run and return results for:
      1. Leveraged strategy
      2. Same strategy, leverage=1.0
      3. SPY buy-and-hold (baseline)
    """
    ticker = str(config["ticker"])
    start = str(config["start"])
    end = config.get("end")
    interval = str(config.get("interval", "1d"))
    leverage = float(config.get("leverage", 2.0))
    borrow_rate = float(config.get("borrow_rate_annual", 0.05))
    commission_bps = float(config.get("commission_bps", 1.0))
    slippage_bps = float(config.get("slippage_bps", 2.0))
    initial_cash = float(config.get("initial_cash", 100_000.0))
    ppy = _periods_per_year(interval)
    strategy_name = str(config.get("strategy", "ma_regime"))
    strategy_params = config.get("strategy_params") or {}

    bars = _load_bars(config)
    strategy = create_strategy(strategy_name, strategy_params)
    signals = strategy.generate_signals(bars)

    # 1. Leveraged
    lev_eq, lev_tr, lev_met = run_leveraged_backtest(
        bars, signals,
        leverage=leverage,
        borrow_rate_annual=borrow_rate,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        initial_cash=initial_cash,
        periods_per_year=ppy,
    )

    # 2. Same strategy, leverage=1.0
    ul_eq, ul_tr, ul_met = run_leveraged_backtest(
        bars, signals,
        leverage=1.0,
        borrow_rate_annual=0.0,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        initial_cash=initial_cash,
        periods_per_year=ppy,
    )

    # 3. SPY buy-and-hold (benchmark) — same ticker bars
    bah_eq, bah_tr, bah_met = _spy_buyhold_metrics(
        bars,
        initial_cash=initial_cash,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        periods_per_year=ppy,
    )

    return {
        "bars": bars,
        "signals": signals,
        "leverage": leverage,
        "strategy_name": strategy_name,
        "strategy_params": strategy_params,
        "leveraged": {"equity": lev_eq, "trades": lev_tr, "metrics": lev_met},
        "unlevered": {"equity": ul_eq, "trades": ul_tr, "metrics": ul_met},
        "buyhold": {"equity": bah_eq, "trades": bah_tr, "metrics": bah_met},
    }


def print_comparison(result: Dict[str, Any]) -> None:
    """Print a side-by-side 3-way metric table and SPY beat verdict."""
    leverage = result["leverage"]
    strat = result["strategy_name"]
    params = result.get("strategy_params", {})

    lev_m = result["leveraged"]["metrics"]
    ul_m = result["unlevered"]["metrics"]
    bah_m = result["buyhold"]["metrics"]

    col_width = 28
    label_width = 22

    def fmt(val: Any, is_bool: bool = False) -> str:
        if is_bool:
            return str(val)
        try:
            return f"{float(val):,.2f}"
        except (TypeError, ValueError):
            return str(val)

    header1 = f"{'Metric':<{label_width}}"
    header2 = f"{f'{strat}×{leverage:.1f} (Lev)':<{col_width}}"
    header3 = f"{f'{strat}×1.0 (Unlev)':<{col_width}}"
    header4 = f"{'SPY Buy&Hold':<{col_width}}"
    sep = "-" * (label_width + col_width * 3 + 6)

    print(sep)
    print(f"3-WAY COMPARISON   ticker={result.get('bars', pd.DataFrame()).attrs.get('ticker', 'SPY')}  "
          f"strategy={strat}  params={params}  leverage={leverage:.1f}x")
    print(sep)
    print(f"{header1} | {header2} | {header3} | {header4}")
    print(sep)

    metrics_to_show = [
        ("CAGR (%)", "cagr_pct", False),
        ("Total Return (%)", "total_return_pct", False),
        ("Max Drawdown (%)", "max_drawdown_pct", False),
        ("Sharpe (ann.)", "sharpe", False),
        ("Trade Count", "trade_count", False),
        ("Wiped Out", "wiped_out", True),
    ]
    for label, key, is_bool in metrics_to_show:
        lv = lev_m.get(key, "N/A")
        uv = ul_m.get(key, "N/A")
        bv = bah_m.get(key, "N/A")
        print(f"{label:<{label_width}} | {fmt(lv, is_bool):<{col_width}} | {fmt(uv, is_bool):<{col_width}} | {fmt(bv, is_bool):<{col_width}}")

    print(sep)

    # Beat verdict
    lev_cagr = float(lev_m.get("cagr_pct", 0.0))
    bah_cagr = float(bah_m.get("cagr_pct", 0.0))
    ul_cagr = float(ul_m.get("cagr_pct", 0.0))
    wiped = lev_m.get("wiped_out", False)
    lev_dd = float(lev_m.get("max_drawdown_pct", 0.0))
    bah_dd = float(bah_m.get("max_drawdown_pct", 0.0))

    verdict_lev = "BEATS" if lev_cagr > bah_cagr and not wiped else "LOSES"
    verdict_ul = "BEATS" if ul_cagr > bah_cagr else "LOSES"

    print(f"\n>>> VERDICT: Leveraged Strategy CAGR {lev_cagr:.2f}% vs SPY CAGR {bah_cagr:.2f}% → {verdict_lev}")
    print(f">>> VERDICT: Unlevered  Strategy CAGR {ul_cagr:.2f}% vs SPY CAGR {bah_cagr:.2f}% → {verdict_ul}")
    print(f"\n>>> Max Drawdown comparison: Lev={lev_dd:.2f}%  Unlev={float(ul_m.get('max_drawdown_pct',0.0)):.2f}%  SPY={bah_dd:.2f}%")
    if wiped:
        print("!!! MARGIN CALL / WIPEOUT OCCURRED — leveraged strategy was wiped out.")
    print(sep)


def save_three_way_outputs(result: Dict[str, Any], output_dir: Path) -> None:
    """Save CSVs and a 3-panel equity chart."""
    output_dir.mkdir(parents=True, exist_ok=True)

    leverage = result["leverage"]
    strat = result["strategy_name"]

    # Save each run
    for key, label in [("leveraged", f"lev{leverage:.1f}"), ("unlevered", "unlev"), ("buyhold", "buyhold")]:
        r = result[key]
        r["equity"].to_csv(output_dir / f"equity_{label}.csv", index=False)
        r["trades"].to_csv(output_dir / f"trades_{label}.csv", index=False)
        pd.DataFrame([r["metrics"]]).to_csv(output_dir / f"metrics_{label}.csv", index=False)

    # Equity curve chart
    fig, ax = plt.subplots(figsize=(14, 6))
    for key, label, color in [
        ("leveraged", f"{strat}×{leverage:.1f}", "steelblue"),
        ("unlevered", f"{strat}×1.0", "darkorange"),
        ("buyhold", "SPY Buy&Hold", "seagreen"),
    ]:
        eq = result[key]["equity"]
        if not eq.empty and "timestamp" in eq.columns and "equity" in eq.columns:
            ax.plot(pd.to_datetime(eq["timestamp"]), eq["equity"], label=label, color=color)

    ax.set_title("3-Way Equity Comparison (Leverage vs Unlevered vs SPY Buy&Hold)")
    ax.set_xlabel("Date")
    ax.set_ylabel("Equity ($)")
    ax.grid(True, alpha=0.3)
    ax.legend()
    fig.tight_layout()
    fig.savefig(output_dir / "equity_comparison.png", dpi=150)
    plt.close(fig)

    print(f"Saved outputs to: {output_dir}")


# ---------------------------------------------------------------------------
# Walk-forward OOS validation with leverage grid
# ---------------------------------------------------------------------------

def run_leverage_walkforward(
    config: Dict[str, Any],
    leverage_grid: List[float],
    ma_window_grid: List[int],
    train_years: float = 5.0,
    test_years: float = 2.0,
) -> Dict[str, Any]:
    """Walk-forward OOS: sweep leverage × ma_window on IS, evaluate on OOS.

    Objective: maximize IS CAGR.
    Returns OOS CAGR vs SPY OOS CAGR with a BEATS/LOSES verdict.
    """
    ticker = str(config["ticker"])
    start = str(config["start"])
    end = config.get("end")
    interval = str(config.get("interval", "1d"))
    commission_bps = float(config.get("commission_bps", 1.0))
    slippage_bps = float(config.get("slippage_bps", 2.0))
    initial_cash = float(config.get("initial_cash", 100_000.0))
    data_source = str(config.get("data_source", "yfinance")).lower()
    fallback = bool(config.get("fallback_to_synthetic", False))
    borrow_rate = float(config.get("borrow_rate_annual", 0.05))
    ppy = _periods_per_year(interval)
    strategy_name = str(config.get("strategy", "ma_regime"))

    start_ts = pd.Timestamp(start)
    end_ts = pd.Timestamp(end) if end else pd.Timestamp.now().normalize()
    train_delta = pd.DateOffset(days=int(train_years * 365.25))
    test_delta = pd.DateOffset(days=int(test_years * 365.25))

    steps = []
    oos_equity_frames = []
    spy_oos_equity_frames = []
    running_equity = initial_cash
    spy_running_equity = initial_cash

    window_start = start_ts
    while True:
        train_end = window_start + train_delta
        test_end = train_end + test_delta

        if train_end >= end_ts:
            break
        if test_end > end_ts:
            test_end = end_ts

        train_start_str = window_start.strftime("%Y-%m-%d")
        train_end_str = train_end.strftime("%Y-%m-%d")
        test_end_str = test_end.strftime("%Y-%m-%d")

        print(f"  [WF] Train {train_start_str}→{train_end_str}  Test {train_end_str}→{test_end_str}")

        # --- IS: Load bars ---
        try:
            if data_source == "synthetic":
                is_bars = generate_synthetic_ohlcv(ticker, train_start_str, train_end_str, interval)
            else:
                try:
                    is_bars = get_ohlcv(ticker, train_start_str, train_end_str, interval)
                except DataDownloadError:
                    if not fallback:
                        raise
                    is_bars = generate_synthetic_ohlcv(ticker, train_start_str, train_end_str, interval)
        except Exception as exc:
            print(f"    [WF] IS data error: {exc}, skipping window")
            window_start = train_end
            continue

        # --- IS: Grid search ---
        best_is_cagr = float("-inf")
        best_combo = (leverage_grid[0], ma_window_grid[0])

        for lev, ma_win in itertools.product(leverage_grid, ma_window_grid):
            try:
                strategy = create_strategy(strategy_name, {"ma_window": ma_win})
                is_signals = strategy.generate_signals(is_bars)
                _, _, is_met = run_leveraged_backtest(
                    is_bars, is_signals,
                    leverage=lev,
                    borrow_rate_annual=borrow_rate,
                    commission_bps=commission_bps,
                    slippage_bps=slippage_bps,
                    initial_cash=initial_cash,
                    periods_per_year=ppy,
                )
                is_cagr = float(is_met.get("cagr_pct", float("-inf")))
                if is_cagr > best_is_cagr:
                    best_is_cagr = is_cagr
                    best_combo = (lev, ma_win)
            except Exception as exc:
                print(f"    [WF] IS combo lev={lev} ma={ma_win} error: {exc}")

        best_lev, best_ma = best_combo
        print(f"    [WF] Best IS params: leverage={best_lev}, ma_window={best_ma}, IS CAGR={best_is_cagr:.2f}%")

        # --- OOS: Evaluate with best params ---
        try:
            if data_source == "synthetic":
                oos_bars = generate_synthetic_ohlcv(ticker, train_end_str, test_end_str, interval)
            else:
                try:
                    oos_bars = get_ohlcv(ticker, train_end_str, test_end_str, interval)
                except DataDownloadError:
                    if not fallback:
                        raise
                    oos_bars = generate_synthetic_ohlcv(ticker, train_end_str, test_end_str, interval)

            strategy = create_strategy(strategy_name, {"ma_window": best_ma})
            oos_signals = strategy.generate_signals(oos_bars)
            oos_eq, _, oos_met = run_leveraged_backtest(
                oos_bars, oos_signals,
                leverage=best_lev,
                borrow_rate_annual=borrow_rate,
                commission_bps=commission_bps,
                slippage_bps=slippage_bps,
                initial_cash=running_equity,
                periods_per_year=ppy,
            )

            # SPY buy-and-hold on same OOS window
            bah_strategy = create_strategy("buy_and_hold")
            bah_signals = bah_strategy.generate_signals(oos_bars)
            spy_eq, _, spy_met = run_leveraged_backtest(
                oos_bars, bah_signals,
                leverage=1.0,
                borrow_rate_annual=0.0,
                commission_bps=commission_bps,
                slippage_bps=slippage_bps,
                initial_cash=spy_running_equity,
                periods_per_year=ppy,
            )

            oos_cagr = float(oos_met.get("cagr_pct", 0.0))
            spy_cagr = float(spy_met.get("cagr_pct", 0.0))
            oos_wiped = bool(oos_met.get("wiped_out", False))
            print(f"    [WF] OOS Strategy CAGR={oos_cagr:.2f}%  SPY CAGR={spy_cagr:.2f}%  "
                  f"wiped_out={oos_wiped}")

            steps.append({
                "train_start": train_start_str,
                "train_end": train_end_str,
                "test_start": train_end_str,
                "test_end": test_end_str,
                "best_leverage": best_lev,
                "best_ma_window": best_ma,
                "is_cagr": best_is_cagr,
                "oos_strategy_cagr": oos_cagr,
                "oos_spy_cagr": spy_cagr,
                "oos_wiped_out": oos_wiped,
            })

            if not oos_eq.empty:
                oos_equity_frames.append(oos_eq.copy())
                running_equity = float(oos_eq["equity"].iloc[-1])
            if not spy_eq.empty:
                spy_oos_equity_frames.append(spy_eq.copy())
                spy_running_equity = float(spy_eq["equity"].iloc[-1])

        except Exception as exc:
            print(f"    [WF] OOS error: {exc}")
            steps.append({
                "train_start": train_start_str,
                "train_end": train_end_str,
                "test_start": train_end_str,
                "test_end": test_end_str,
                "error": str(exc),
            })

        window_start = train_end
        if test_end >= end_ts:
            break

    # Aggregate OOS metrics
    if oos_equity_frames:
        combined_oos_eq = pd.concat(oos_equity_frames, ignore_index=True)
        empty_trades = pd.DataFrame(columns=["side", "realized_pnl"])
        combined_oos_met = calculate_metrics(combined_oos_eq, empty_trades, periods_per_year=ppy)
    else:
        combined_oos_eq = pd.DataFrame(columns=["timestamp", "equity"])
        combined_oos_met = {"cagr_pct": 0.0, "max_drawdown_pct": 0.0, "sharpe": 0.0, "total_return_pct": 0.0}

    if spy_oos_equity_frames:
        combined_spy_eq = pd.concat(spy_oos_equity_frames, ignore_index=True)
        empty_trades = pd.DataFrame(columns=["side", "realized_pnl"])
        combined_spy_met = calculate_metrics(combined_spy_eq, empty_trades, periods_per_year=ppy)
    else:
        combined_spy_eq = pd.DataFrame(columns=["timestamp", "equity"])
        combined_spy_met = {"cagr_pct": 0.0, "max_drawdown_pct": 0.0, "sharpe": 0.0, "total_return_pct": 0.0}

    return {
        "steps": steps,
        "combined_oos_strategy_metrics": combined_oos_met,
        "combined_oos_spy_metrics": combined_spy_met,
        "combined_oos_equity": combined_oos_eq,
        "combined_spy_equity": combined_spy_eq,
    }


def print_walkforward_results(wf: Dict[str, Any]) -> None:
    """Print per-window and aggregate OOS verdict."""
    steps = wf["steps"]
    oos_met = wf["combined_oos_strategy_metrics"]
    spy_met = wf["combined_oos_spy_metrics"]

    sep = "=" * 80
    print(sep)
    print("WALK-FORWARD OOS RESULTS")
    print(sep)
    print(f"{'Window':<25} {'BestLev':>8} {'BestMA':>8} {'IS CAGR':>10} {'OOS Strat':>10} {'OOS SPY':>10} {'Result':>10}")
    print("-" * 80)
    for s in steps:
        if "error" in s:
            print(f"{s['train_end']}→{s['test_end']:<20} ERROR: {s['error']}")
            continue
        window_label = f"{s['test_start']}→{s['test_end']}"
        oos_win = "BEATS" if s["oos_strategy_cagr"] > s["oos_spy_cagr"] and not s.get("oos_wiped_out") else "LOSES"
        print(
            f"{window_label:<25} {s['best_leverage']:>8.1f} {s['best_ma_window']:>8} "
            f"{s.get('is_cagr', 0.0):>10.2f}% {s['oos_strategy_cagr']:>10.2f}% "
            f"{s['oos_spy_cagr']:>10.2f}% {oos_win:>10}"
        )

    print(sep)
    oos_cagr = float(oos_met.get("cagr_pct", 0.0))
    spy_cagr = float(spy_met.get("cagr_pct", 0.0))
    oos_dd = float(oos_met.get("max_drawdown_pct", 0.0))
    spy_dd = float(spy_met.get("max_drawdown_pct", 0.0))

    overall = "BEATS" if oos_cagr > spy_cagr else "LOSES"
    print(f"\nAGGREGATE OOS Strategy CAGR : {oos_cagr:.2f}%")
    print(f"AGGREGATE OOS SPY B&H CAGR  : {spy_cagr:.2f}%")
    print(f"AGGREGATE OOS Max Drawdown  : Strategy={oos_dd:.2f}%  SPY={spy_dd:.2f}%")
    print(f"\n>>> OOS VERDICT: Strategy CAGR {oos_cagr:.2f}% vs SPY CAGR {spy_cagr:.2f}% → {overall}")
    print(sep)


def save_walkforward_outputs(wf: Dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    # Per-step table
    steps_df = pd.DataFrame([s for s in wf["steps"] if "error" not in s])
    if not steps_df.empty:
        steps_df.to_csv(output_dir / "walkforward_steps.csv", index=False)

    # Combined OOS equity
    oos_eq = wf["combined_oos_equity"]
    if not oos_eq.empty:
        oos_eq.to_csv(output_dir / "walkforward_oos_equity.csv", index=False)

    spy_eq = wf["combined_spy_equity"]
    if not spy_eq.empty:
        spy_eq.to_csv(output_dir / "walkforward_spy_equity.csv", index=False)

    # Combined metrics
    pd.DataFrame([wf["combined_oos_strategy_metrics"]]).to_csv(
        output_dir / "walkforward_oos_strategy_metrics.csv", index=False)
    pd.DataFrame([wf["combined_oos_spy_metrics"]]).to_csv(
        output_dir / "walkforward_oos_spy_metrics.csv", index=False)

    # Chart
    if not oos_eq.empty or not spy_eq.empty:
        fig, ax = plt.subplots(figsize=(14, 6))
        if not oos_eq.empty and "timestamp" in oos_eq.columns:
            ax.plot(pd.to_datetime(oos_eq["timestamp"]), oos_eq["equity"],
                    label="OOS Strategy (best params)", color="steelblue")
        if not spy_eq.empty and "timestamp" in spy_eq.columns:
            ax.plot(pd.to_datetime(spy_eq["timestamp"]), spy_eq["equity"],
                    label="OOS SPY Buy&Hold", color="seagreen")
        ax.set_title("Walk-Forward OOS: Strategy vs SPY Buy&Hold")
        ax.set_xlabel("Date")
        ax.set_ylabel("Equity ($)")
        ax.grid(True, alpha=0.3)
        ax.legend()
        fig.tight_layout()
        fig.savefig(output_dir / "walkforward_oos_comparison.png", dpi=150)
        plt.close(fig)

    print(f"Walk-forward outputs saved to: {output_dir}")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Leveraged backtest CLI — simulation only, no real orders."
    )
    parser.add_argument("--config", type=Path, default=PROJECT_ROOT / "configs" / "leverage.yaml")
    parser.add_argument(
        "--walkforward", action="store_true",
        help="Run walk-forward OOS validation (grid: leverage×ma_window)."
    )
    parser.add_argument("--train-years", type=float, default=5.0)
    parser.add_argument("--test-years", type=float, default=2.0)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_yaml_config(args.config)

    output_dir = Path(config.get("output_dir", PROJECT_ROOT / "examples" / "leverage"))
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir

    if args.walkforward:
        print("\nRunning Walk-Forward OOS Validation...")
        leverage_grid = [1.5, 2.0, 3.0]
        ma_window_grid = [100, 200]
        wf = run_leverage_walkforward(
            config,
            leverage_grid=leverage_grid,
            ma_window_grid=ma_window_grid,
            train_years=args.train_years,
            test_years=args.test_years,
        )
        print_walkforward_results(wf)
        save_walkforward_outputs(wf, output_dir / "walkforward")
    else:
        print("\nRunning 3-Way Comparison (Leveraged / Unlevered / SPY Buy&Hold)...")
        result = run_three_way_comparison(config)
        print_comparison(result)
        save_three_way_outputs(result, output_dir)


if __name__ == "__main__":
    main()

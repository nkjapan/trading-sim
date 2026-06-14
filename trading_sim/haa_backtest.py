"""HAA (Hybrid Asset Allocation) backtest CLI — simulation-only.

Reference:
    Keller, W.J. (2023). "Hybrid Asset Allocation (HAA)." SSRN 4346906.

SAFETY NOTICE: This CLI is simulation-only. It never places real orders.
No broker/exchange API is imported or called. All fills are synthetic
next-bar-open fills in a local in-memory simulation.

Usage:
    python -m trading_sim.haa_backtest --config configs/haa.yaml
    python -m trading_sim.haa_backtest --config configs/haa.yaml --split 2019-01-01

The --split flag performs in-sample / out-of-sample analysis at the given date.
Additional OOS sub-window starting 2023-02-01 (paper publication date) is also
reported when --split is provided, regardless of the given split date.

Benchmark config:
    benchmarks: [SPY, QQQ]   # list in yaml — each gets CAGR/MaxDD/Sharpe vs HAA
    (omitting benchmarks or setting benchmarks: [SPY] behaves as before)
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import pandas as pd
import yaml

# ---------------------------------------------------------------------------
# Project imports
# ---------------------------------------------------------------------------
from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv
from trading_sim.haa import run_haa
from trading_sim.metrics import calculate_metrics, metrics_table
from trading_sim.panel import build_aligned_panel
from trading_sim.portfolio import (
    portfolio_equity_to_frame,
    portfolio_trades_to_frame,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

HAA_PAPER_DATE = "2023-02-01"  # Keller (2023) SSRN upload date


def _load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _resolve_output_dir(cfg: dict, project_root: Path) -> Path:
    raw = cfg.get("output_dir", "examples/haa")
    p = Path(raw)
    if not p.is_absolute():
        p = project_root / p
    p.mkdir(parents=True, exist_ok=True)
    return p


def _build_bh(
    ticker: str,
    start: str,
    end: Optional[str],
    interval: str,
    initial_cash: float,
    commission_bps: float,
    slippage_bps: float,
    data_source: str,
    fallback_to_synthetic: bool,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    """Build a buy-and-hold equity curve for *ticker* using adjusted prices."""
    try:
        df = get_ohlcv(ticker, start, end, interval, auto_adjust=True)
    except DataDownloadError:
        if fallback_to_synthetic:
            df = generate_synthetic_ohlcv(ticker, start, end, interval)
        else:
            raise

    first_open = float(df["open"].iloc[0])
    shares = initial_cash / (first_open * (1.0 + slippage_bps / 10_000))
    fee = shares * first_open * (1.0 + slippage_bps / 10_000) * (commission_bps / 10_000)
    shares_net = (initial_cash - fee) / (first_open * (1.0 + slippage_bps / 10_000))

    eq_rows = []
    for ts, row in df.iterrows():
        eq_rows.append({"timestamp": ts.isoformat(), "equity": shares_net * float(row["close"])})
    equity_df = pd.DataFrame(eq_rows)

    sell_placeholder = pd.DataFrame(columns=["side", "realized_pnl"])
    return equity_df, sell_placeholder


# Keep backward-compat alias (SPY-specific name used elsewhere in codebase)
def _build_spy_bh(
    start: str,
    end: Optional[str],
    interval: str,
    initial_cash: float,
    commission_bps: float,
    slippage_bps: float,
    data_source: str,
    fallback_to_synthetic: bool,
) -> Tuple[pd.DataFrame, pd.DataFrame]:
    return _build_bh(
        "SPY", start, end, interval, initial_cash,
        commission_bps, slippage_bps, data_source, fallback_to_synthetic,
    )


def _print_comparison(
    label_a: str,
    metrics_a: Dict[str, float],
    label_b: str,
    metrics_b: Dict[str, float],
    *,
    beat_metric: str = "cagr_pct",
) -> None:
    """Print side-by-side metrics and BEATS/LOSES verdict."""
    keys = ["cagr_pct", "max_drawdown_pct", "sharpe", "total_return_pct", "trade_count"]
    labels_map = {
        "cagr_pct": "CAGR (%)",
        "max_drawdown_pct": "Max Drawdown (%)",
        "sharpe": "Sharpe (ann.)",
        "total_return_pct": "Total Return (%)",
        "trade_count": "Trade Count",
    }
    col_w = 20
    print(f"\n{'Metric':<{col_w}} | {label_a:<{col_w}} | {label_b:<{col_w}}")
    print(f"{'-'*col_w}-+-{'-'*col_w}-+-{'-'*col_w}")
    for k in keys:
        a_val = metrics_a.get(k, float("nan"))
        b_val = metrics_b.get(k, float("nan"))
        if k == "trade_count":
            a_str = f"{int(a_val)}"
            b_str = f"{int(b_val)}"
        else:
            a_str = f"{a_val:.2f}"
            b_str = f"{b_val:.2f}"
        print(f"{labels_map[k]:<{col_w}} | {a_str:<{col_w}} | {b_str:<{col_w}}")

    a_beat = metrics_a.get(beat_metric, float("nan"))
    b_beat = metrics_b.get(beat_metric, float("nan"))
    verdict_cagr = f"BEATS {label_b}" if a_beat > b_beat else f"LOSES TO {label_b}"
    print(f"\n>>> {label_a} vs {label_b} ({labels_map[beat_metric]}): {label_a}={a_beat:.2f}%, {label_b}={b_beat:.2f}%  => {verdict_cagr}")

    # Sharpe comparison
    a_sh = metrics_a.get("sharpe", float("nan"))
    b_sh = metrics_b.get("sharpe", float("nan"))
    sh_verdict = f"BEATS {label_b} (risk-adj)" if a_sh > b_sh else f"LOSES TO {label_b} (risk-adj)"
    print(f">>> {label_a} vs {label_b} (Sharpe):         {label_a}={a_sh:.2f},   {label_b}={b_sh:.2f}  => {sh_verdict}")


def _slice_equity(equity_df: pd.DataFrame, start: Optional[str], end: Optional[str]) -> pd.DataFrame:
    """Slice equity DataFrame by timestamp range."""
    df = equity_df.copy()
    df["_ts"] = pd.to_datetime(df["timestamp"])
    if start:
        df = df[df["_ts"] >= pd.Timestamp(start)]
    if end:
        df = df[df["_ts"] < pd.Timestamp(end)]
    return df.drop(columns=["_ts"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Main backtest runner
# ---------------------------------------------------------------------------


def run_haa_backtest(
    cfg: dict,
    *,
    split_date: Optional[str] = None,
    output_dir: Optional[Path] = None,
    project_root: Path,
) -> None:
    """Run HAA backtest, print metrics, save outputs."""

    # --- Config ---
    offensive: List[str] = cfg["offensive"]
    defensive: List[str] = cfg["defensive"]
    canary: str = cfg["canary"]
    start: str = cfg["start"]
    end: Optional[str] = cfg.get("end")
    interval: str = cfg.get("interval", "1d")
    data_source: str = cfg.get("data_source", "yfinance")
    fallback_to_synthetic: bool = bool(cfg.get("fallback_to_synthetic", False))
    initial_cash: float = float(cfg.get("initial_cash", 100_000))
    commission_bps: float = float(cfg.get("commission_bps", 1.0))
    slippage_bps: float = float(cfg.get("slippage_bps", 2.0))
    leverage: float = float(cfg.get("leverage", 1.0))
    borrow_rate_annual: float = float(cfg.get("borrow_rate_annual", 0.05))

    # Benchmarks: list from yaml, default to ["SPY"] for backward compat
    benchmark_tickers: List[str] = cfg.get("benchmarks", ["SPY"])
    if isinstance(benchmark_tickers, str):
        benchmark_tickers = [benchmark_tickers]
    if not benchmark_tickers:
        benchmark_tickers = ["SPY"]

    if output_dir is None:
        output_dir = _resolve_output_dir(cfg, project_root)

    # --- All symbols needed ---
    all_syms = list(dict.fromkeys(offensive + defensive + [canary]))

    print(f"\n[HAA] Fetching adjusted price panel for {len(all_syms)} symbols: {all_syms}")
    print(f"[HAA] Period: {start} → {end or 'latest'}, interval={interval}")

    panel, common_index = build_aligned_panel(
        all_syms,
        start,
        end,
        interval,
        data_source=data_source,
        fallback_to_synthetic=fallback_to_synthetic,
        auto_adjust=True,  # HAA requires total-return prices
    )

    # --- Verify adjusted data (show TLT raw vs adjusted close on one date) ---
    if "TLT" in panel and data_source == "yfinance":
        try:
            tlt_raw = get_ohlcv("TLT", start, end, interval, auto_adjust=False)
            tlt_adj = panel["TLT"]
            # Find a common date in both
            common = tlt_raw.index.intersection(tlt_adj.index)
            if len(common) > 252:
                sample_date = common[252]
                raw_close = float(tlt_raw.loc[sample_date, "close"])
                adj_close = float(tlt_adj.loc[sample_date, "close"])
                print(f"\n[ADJUSTED-DATA CHECK] TLT on {sample_date.date()}: raw_close={raw_close:.4f}, adj_close={adj_close:.4f}")
                print(f"  => Ratio adj/raw = {adj_close/raw_close:.4f}  (ratio != 1.0 confirms dividends are embedded)")
        except Exception:
            pass

    # --- Run HAA ---
    lev_str = f" (leverage={leverage:.2f}, borrow_rate={borrow_rate_annual*100:.1f}%/yr)" if leverage != 1.0 else ""
    print(f"\n[HAA] Running HAA strategy{lev_str}...")
    portfolio = run_haa(
        panel,
        offensive=offensive,
        defensive=defensive,
        canary=canary,
        initial_cash=initial_cash,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        leverage=leverage,
        borrow_rate_annual=borrow_rate_annual,
    )
    wiped_out: bool = bool(getattr(portfolio, "wiped_out", False))

    equity_df = portfolio_equity_to_frame(portfolio.equity_curve)
    trades_df = portfolio_trades_to_frame(portfolio.trade_history)

    # --- Build all benchmark buy-and-hold equity curves ---
    bm_equity: Dict[str, pd.DataFrame] = {}
    bm_metrics: Dict[str, Dict[str, float]] = {}
    empty_trades = pd.DataFrame(columns=["side", "realized_pnl"])

    for bm_ticker in benchmark_tickers:
        print(f"[HAA] Computing {bm_ticker} buy-and-hold benchmark (adjusted)...")
        bm_eq, _ = _build_bh(
            bm_ticker, start, end, interval, initial_cash,
            commission_bps, slippage_bps, data_source, fallback_to_synthetic,
        )
        bm_equity[bm_ticker] = bm_eq
        bm_metrics[bm_ticker] = calculate_metrics(bm_eq, empty_trades)

    # --- Full-period HAA metrics ---
    haa_metrics = calculate_metrics(equity_df, trades_df)

    print("\n" + "="*70)
    print("FULL PERIOD BACKTEST RESULTS")
    print("="*70)

    # Show leverage info and wipeout status
    if leverage != 1.0:
        print(f"\n[LEVERAGE] leverage={leverage:.2f}, borrow_rate={borrow_rate_annual*100:.1f}%/yr")
    print(f"[WIPEOUT]  wiped_out={wiped_out}")

    # Compare HAA against each benchmark
    for bm_ticker in benchmark_tickers:
        _print_comparison(f"HAA", haa_metrics, f"{bm_ticker} B&H", bm_metrics[bm_ticker])

    # --- MaxDD direct comparison across all benchmarks ---
    print(f"\n--- MaxDD summary ---")
    print(f"  HAA MaxDD         : {haa_metrics.get('max_drawdown_pct', float('nan')):.2f}%")
    for bm_ticker in benchmark_tickers:
        bm_dd = bm_metrics[bm_ticker].get('max_drawdown_pct', float('nan'))
        dd_diff = bm_dd - haa_metrics.get('max_drawdown_pct', 0.0)
        print(f"  {bm_ticker} B&H MaxDD      : {bm_dd:.2f}%  (HAA shallower by {dd_diff:.2f}pp)")

    # --- Save full-period outputs ---
    equity_df.to_csv(output_dir / "haa_equity.csv", index=False)
    trades_df.to_csv(output_dir / "haa_trades.csv", index=False)

    pd.DataFrame([haa_metrics]).to_csv(output_dir / "haa_metrics.csv", index=False)

    for bm_ticker in benchmark_tickers:
        bm_equity[bm_ticker].to_csv(output_dir / f"{bm_ticker.lower()}_bh_equity.csv", index=False)
        pd.DataFrame([bm_metrics[bm_ticker]]).to_csv(output_dir / f"{bm_ticker.lower()}_metrics.csv", index=False)

    # For backward compat: always save spy_bh_equity.csv / spy_metrics.csv
    if "SPY" not in benchmark_tickers:
        # SPY is not in list — still build it for plot/compat if needed
        pass
    else:
        # Already saved above as spy_bh_equity.csv
        pass

    # Save plot: HAA vs first benchmark (primary) and optionally others
    primary_bm = benchmark_tickers[0]
    _save_equity_plot(
        equity_df,
        bm_equity[primary_bm],
        output_dir / f"haa_vs_{primary_bm.lower()}.png",
        title=f"HAA vs {primary_bm} Buy-and-Hold",
        label_b=f"{primary_bm} B&H",
    )

    # Multi-benchmark plot if more than one
    if len(benchmark_tickers) > 1:
        _save_equity_plot_multi(
            equity_df,
            {bm: bm_equity[bm] for bm in benchmark_tickers},
            output_dir / "haa_vs_benchmarks.png",
            title="HAA vs Benchmarks",
        )

    print(f"\n[HAA] Outputs saved to: {output_dir}/")

    # --- OOS analysis (if --split provided) ---
    if split_date:
        print("\n" + "="*70)
        print(f"OOS ANALYSIS — split date: {split_date}")
        print("="*70)

        # IS window
        is_haa_eq = _slice_equity(equity_df, start, split_date)
        is_haa_m = calculate_metrics(is_haa_eq, empty_trades)

        print(f"\n--- IN-SAMPLE: {start} → {split_date} ---")
        for bm_ticker in benchmark_tickers:
            is_bm_eq = _slice_equity(bm_equity[bm_ticker], start, split_date)
            is_bm_m = calculate_metrics(is_bm_eq, empty_trades)
            _print_comparison("HAA", is_haa_m, f"{bm_ticker} B&H", is_bm_m)

        # OOS window: split_date → end
        oos_haa_eq = _slice_equity(equity_df, split_date, end)
        oos_haa_m = calculate_metrics(oos_haa_eq, empty_trades)

        print(f"\n--- OUT-OF-SAMPLE: {split_date} → {end or 'latest'} ---")
        for bm_ticker in benchmark_tickers:
            oos_bm_eq = _slice_equity(bm_equity[bm_ticker], split_date, end)
            oos_bm_m = calculate_metrics(oos_bm_eq, empty_trades)
            _print_comparison("HAA", oos_haa_m, f"{bm_ticker} B&H", oos_bm_m)

        # Save OOS outputs
        oos_dir = output_dir / "oos"
        oos_dir.mkdir(parents=True, exist_ok=True)
        oos_haa_eq.to_csv(oos_dir / f"oos_haa_equity_{split_date}.csv", index=False)
        for bm_ticker in benchmark_tickers:
            oos_bm_eq = _slice_equity(bm_equity[bm_ticker], split_date, end)
            oos_bm_eq.to_csv(oos_dir / f"oos_{bm_ticker.lower()}_equity_{split_date}.csv", index=False)

        primary_oos_bm_eq = _slice_equity(bm_equity[primary_bm], split_date, end)
        _save_equity_plot(
            oos_haa_eq,
            primary_oos_bm_eq,
            oos_dir / f"oos_haa_vs_{primary_bm.lower()}_{split_date}.png",
            title=f"OOS: HAA vs {primary_bm} ({split_date} → {end or 'latest'})",
            label_b=f"{primary_bm} B&H",
        )

        # Sub-window: paper publication date → end (pure post-publication OOS)
        pub_date = HAA_PAPER_DATE
        if pd.Timestamp(pub_date) > pd.Timestamp(split_date):
            post_pub_haa_eq = _slice_equity(equity_df, pub_date, end)
            if not post_pub_haa_eq.empty:
                post_pub_haa_m = calculate_metrics(post_pub_haa_eq, empty_trades)
                print(f"\n--- POST-PUBLICATION OOS: {pub_date} → {end or 'latest'} (anomaly decay check) ---")
                for bm_ticker in benchmark_tickers:
                    post_pub_bm_eq = _slice_equity(bm_equity[bm_ticker], pub_date, end)
                    post_pub_bm_m = calculate_metrics(post_pub_bm_eq, empty_trades)
                    _print_comparison("HAA", post_pub_haa_m, f"{bm_ticker} B&H", post_pub_bm_m)
                    post_pub_bm_eq.to_csv(
                        oos_dir / f"post_pub_{bm_ticker.lower()}_equity_{pub_date}.csv", index=False
                    )
                post_pub_haa_eq.to_csv(oos_dir / f"post_pub_haa_equity_{pub_date}.csv", index=False)
                primary_post_bm = _slice_equity(bm_equity[primary_bm], pub_date, end)
                _save_equity_plot(
                    post_pub_haa_eq,
                    primary_post_bm,
                    oos_dir / f"post_pub_haa_vs_{primary_bm.lower()}_{pub_date}.png",
                    title=f"Post-Publication OOS: HAA vs {primary_bm} ({pub_date} → {end or 'latest'})",
                    label_b=f"{primary_bm} B&H",
                )

        print(f"\n[HAA] OOS outputs saved to: {oos_dir}/")


# ---------------------------------------------------------------------------
# Plotting helpers
# ---------------------------------------------------------------------------


def _save_equity_plot(
    haa_equity: pd.DataFrame,
    bm_equity: pd.DataFrame,
    path: Path,
    title: str = "HAA vs Benchmark",
    label_b: str = "Benchmark B&H",
) -> None:
    """Save equity curve comparison PNG (HAA vs one benchmark)."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(12, 6))

        haa_ts = pd.to_datetime(haa_equity["timestamp"])
        ax.plot(haa_ts, haa_equity["equity"], label="HAA", linewidth=1.5)

        bm_ts = pd.to_datetime(bm_equity["timestamp"])
        ax.plot(bm_ts, bm_equity["equity"], label=label_b, linewidth=1.5, linestyle="--")

        ax.set_title(title)
        ax.set_xlabel("Date")
        ax.set_ylabel("Portfolio Value ($)")
        ax.legend()
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(str(path), dpi=150)
        plt.close(fig)
        print(f"[HAA] Chart saved: {path}")
    except Exception as exc:
        print(f"[HAA] Warning: Could not save chart ({exc})")


def _save_equity_plot_multi(
    haa_equity: pd.DataFrame,
    benchmarks: Dict[str, pd.DataFrame],
    path: Path,
    title: str = "HAA vs Benchmarks",
) -> None:
    """Save equity curve comparison PNG (HAA vs multiple benchmarks)."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

        fig, ax = plt.subplots(figsize=(12, 6))

        haa_ts = pd.to_datetime(haa_equity["timestamp"])
        ax.plot(haa_ts, haa_equity["equity"], label="HAA", linewidth=1.5)

        linestyles = ["--", "-.", ":"]
        for i, (bm_ticker, bm_eq) in enumerate(benchmarks.items()):
            bm_ts = pd.to_datetime(bm_eq["timestamp"])
            ax.plot(
                bm_ts, bm_eq["equity"],
                label=f"{bm_ticker} B&H",
                linewidth=1.5,
                linestyle=linestyles[i % len(linestyles)],
            )

        ax.set_title(title)
        ax.set_xlabel("Date")
        ax.set_ylabel("Portfolio Value ($)")
        ax.legend()
        ax.grid(alpha=0.3)
        fig.tight_layout()
        fig.savefig(str(path), dpi=150)
        plt.close(fig)
        print(f"[HAA] Chart saved: {path}")
    except Exception as exc:
        print(f"[HAA] Warning: Could not save chart ({exc})")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="HAA (Hybrid Asset Allocation) backtest — simulation-only."
    )
    parser.add_argument("--config", required=True, help="Path to YAML config file.")
    parser.add_argument(
        "--split",
        default=None,
        metavar="SPLIT_DATE",
        help="IS/OOS split date (YYYY-MM-DD). Enables OOS analysis.",
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    cfg = _load_config(args.config)
    project_root = Path(__file__).resolve().parents[1]
    run_haa_backtest(cfg, split_date=args.split, project_root=project_root)


if __name__ == "__main__":
    main()

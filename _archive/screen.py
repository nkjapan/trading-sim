"""Fundamental screening CLI for trading-sim.

SAFETY NOTICE: This tool is for simulation/screening purposes ONLY.
No real orders are placed. No broker/exchange API is imported or called.

IMPORTANT DATA LIMITATION:
    All fundamental data is a CURRENT POINT-IN-TIME SNAPSHOT from yfinance.
    This is NOT a historical backtest of fundamental signals.
    Look-ahead bias and point-in-time bias are inherent in this data.
    Use the output (selected_portfolio.yaml) to drive TECHNICAL backtests only.
    The screening result reflects TODAY's fundamentals, not historical ones.

Usage:
    python -m trading_sim.screen --config configs/screen.yaml
    python -m trading_sim.screen --config configs/screen.yaml --then-backtest
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from trading_sim.config import load_yaml_config
from trading_sim.fundamentals import (
    fetch_fundamentals,
    graham_score,
    magic_formula,
    piotroski_f_score,
    value_quality_composite,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SNAPSHOT_WARNING = (
    "*** SNAPSHOT SCREENING NOTICE ***\n"
    "Fundamental data is a current point-in-time snapshot from yfinance.\n"
    "This is NOT a historical backtest. Look-ahead bias applies.\n"
    "Use selected_portfolio.yaml for technical backtesting only.\n"
    + "*" * 40
)


def run_screening(config: Dict[str, Any]) -> pd.DataFrame:
    """Fetch fundamentals for all tickers and rank by method."""
    universe: List[str] = [str(s) for s in config["universe"]]
    method: str = str(config.get("method", "value_quality")).lower()
    top_n: int = int(config.get("top_n", 5))
    min_score: float = float(config.get("min_score", 0.0))
    output_dir = Path(config.get("output_dir", PROJECT_ROOT / "examples" / "screen"))
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    print(SNAPSHOT_WARNING)
    print(f"\nMethod: {method.upper()} | Universe: {universe} | Top-N: {top_n}")
    print(f"Fetching fundamentals for {len(universe)} tickers...\n")

    rows = []
    piotroski_cache: Dict[str, Dict] = {}

    for ticker in universe:
        print(f"  Fetching {ticker}...", end=" ", flush=True)
        f = fetch_fundamentals(ticker)
        if f.get("error"):
            print(f"ERROR: {f.get('error_msg')}")
        else:
            print("OK")

        row: Dict[str, Any] = {
            "ticker": ticker,
            "price": f.get("price", np.nan),
            "market_cap_B": f.get("market_cap", np.nan) / 1e9 if not pd.isna(f.get("market_cap", np.nan)) else np.nan,
            "pe": f.get("pe", np.nan),
            "pb": f.get("pb", np.nan),
            "roe": f.get("roe", np.nan),
            "roa": f.get("roa", np.nan),
            "debt_to_equity": f.get("debt_to_equity", np.nan),
            "current_ratio": f.get("current_ratio", np.nan),
            "profit_margin": f.get("profit_margin", np.nan),
            "revenue_growth": f.get("revenue_growth", np.nan),
            "ev_ebitda": f.get("ev_ebitda", np.nan),
            "peg": f.get("peg", np.nan),
            "eps": f.get("eps", np.nan),
            "book_value": f.get("book_value", np.nan),
            "fetch_error": f.get("error", False),
        }

        # Compute scores
        if method == "graham":
            gs = graham_score(f)
            row["score"] = gs["score"]
            row["graham_number"] = gs["graham_number"]
            row["margin_of_safety_pct"] = gs["margin_of_safety_pct"]
            row["criteria_passed"] = gs["criteria_passed"]
            row["criteria_possible"] = gs["criteria_possible"]

        elif method == "magic_formula":
            mf = magic_formula(f)
            row["earnings_yield"] = mf["earnings_yield"]
            row["roic"] = mf["roic"]
            row["ey_method"] = mf["earnings_yield_method"]
            row["roic_method"] = mf["roic_method"]
            # Score placeholder; actual rank computed after all tickers collected
            row["score"] = np.nan

        elif method == "piotroski":
            print(f"    Running Piotroski for {ticker}...", end=" ", flush=True)
            pf = piotroski_f_score(ticker)
            piotroski_cache[ticker] = pf
            row["score"] = pf["f_score"] if not pd.isna(pf.get("f_score", np.nan)) else np.nan
            row["f_score"] = pf["f_score"]
            row["criteria_computed"] = pf["criteria_computed"]
            print(f"F={row['f_score']}")

        elif method == "value_quality":
            vq = value_quality_composite(f)
            row["value_score"] = vq["value_score"]
            row["quality_score"] = vq["quality_score"]
            row["score"] = vq["composite_score"]

        rows.append(row)

    df = pd.DataFrame(rows)

    # Magic Formula: compute combined rank after all tickers
    if method == "magic_formula":
        df = _compute_magic_formula_rank(df)

    # Sort by score descending (for magic_formula, lower combined_rank = better)
    if method == "magic_formula":
        df_sorted = df.sort_values("combined_rank", ascending=True)
        df_sorted["score"] = df_sorted["combined_rank"].max() - df_sorted["combined_rank"] + 1
        df_sorted["score"] = df_sorted["score"] / df_sorted["score"].max()
    else:
        df_sorted = df.sort_values("score", ascending=False)

    # Filter by min_score (apply to normalized score)
    if min_score > 0.0:
        df_sorted = df_sorted[df_sorted["score"] >= min_score]

    # Select top_n
    selected = df_sorted.head(top_n)

    return df_sorted, selected, output_dir


def _compute_magic_formula_rank(df: pd.DataFrame) -> pd.DataFrame:
    """Assign Greenblatt combined rank: lower = better."""
    df = df.copy()

    # Rank by earnings_yield (higher = better → ascending=False → rank 1 = highest)
    ey_valid = df["earnings_yield"].notna() & (df["earnings_yield"] > 0)
    df["ey_rank"] = np.nan
    if ey_valid.any():
        df.loc[ey_valid, "ey_rank"] = df.loc[ey_valid, "earnings_yield"].rank(ascending=False)

    # Rank by roic (higher = better)
    roic_valid = df["roic"].notna() & (df["roic"] > 0)
    df["roic_rank"] = np.nan
    if roic_valid.any():
        df.loc[roic_valid, "roic_rank"] = df.loc[roic_valid, "roic"].rank(ascending=False)

    # Combined rank (lower = better); if either is missing, use the other
    def _combined(row: pd.Series) -> float:
        ey = row["ey_rank"]
        ro = row["roic_rank"]
        if pd.isna(ey) and pd.isna(ro):
            return np.nan
        vals = [v for v in [ey, ro] if not pd.isna(v)]
        return float(np.mean(vals))

    df["combined_rank"] = df.apply(_combined, axis=1)
    return df


def print_ranking_table(df_sorted: pd.DataFrame, method: str) -> None:
    """Print a human-readable ranking table to stdout."""
    print("\n" + "=" * 70)
    print(f"FUNDAMENTAL SCREENING RESULTS — METHOD: {method.upper()}")
    print("=" * 70)

    display_cols = ["ticker", "score"]
    extra_cols = {
        "graham": ["pe", "pb", "current_ratio", "eps", "graham_number", "margin_of_safety_pct"],
        "magic_formula": ["earnings_yield", "roic", "ey_rank", "roic_rank", "combined_rank"],
        "piotroski": ["f_score", "criteria_computed", "pe", "pb", "roe"],
        "value_quality": ["value_score", "quality_score", "pe", "pb", "roe", "roa", "profit_margin"],
    }
    cols = display_cols + [c for c in extra_cols.get(method, []) if c in df_sorted.columns]
    # Also add price and market_cap_B
    for c in ["price", "market_cap_B"]:
        if c in df_sorted.columns and c not in cols:
            cols.append(c)

    pd.set_option("display.max_columns", 20)
    pd.set_option("display.width", 200)
    pd.set_option("display.float_format", "{:.4f}".format)

    print(df_sorted[cols].to_string(index=False))
    print()


def save_outputs(
    df_sorted: pd.DataFrame,
    selected: pd.DataFrame,
    method: str,
    output_dir: Path,
    config: Dict[str, Any],
) -> None:
    """Save CSV, selected_universe.txt, and selected_portfolio.yaml."""

    # Full ranking CSV
    screen_csv = output_dir / f"screen_{method}.csv"
    df_sorted.to_csv(screen_csv, index=False)
    print(f"  Saved: {screen_csv}")

    # Selected universe text file
    tickers = selected["ticker"].tolist()
    universe_txt = output_dir / "selected_universe.txt"
    universe_txt.write_text("\n".join(tickers) + "\n")
    print(f"  Saved: {universe_txt}")

    # Selected portfolio YAML (portfolio_backtest.py compatible)
    n = len(tickers)
    equal_weight = round(1.0 / n, 6) if n > 0 else 0.0

    weights_lines = "\n".join(f"  {t}: {equal_weight}" for t in tickers)
    symbols_lines = "\n".join(f"  - {t}" for t in tickers)

    portfolio_yaml_content = f"""\
# Auto-generated by trading_sim.screen — DO NOT EDIT MANUALLY
# Method: {method} | Date: {pd.Timestamp.utcnow().strftime('%Y-%m-%d')}
#
# *** SNAPSHOT NOTICE ***
# Symbols selected based on CURRENT fundamental snapshot (not historical backtest).
# Look-ahead bias applies. Use for technical simulation only.
# **********************

symbols:
{symbols_lines}

weights:
{weights_lines}

strategy: buy_and_hold

start: "2022-01-01"
end: null

interval: 1d
data_source: yfinance
fallback_to_synthetic: true

initial_cash: 100000
commission_bps: 1.0
slippage_bps: 2.0

rebalance: monthly
rebalance_threshold_pct: 0.0

output_dir: examples/screen_backtest
"""

    portfolio_yaml = output_dir / "selected_portfolio.yaml"
    portfolio_yaml.write_text(portfolio_yaml_content)
    print(f"  Saved: {portfolio_yaml}")
    print(f"\n  Selected tickers ({n}): {tickers}")
    print(f"\n  To run technical backtest on this selection:")
    print(f"    .venv/bin/python -m trading_sim.portfolio_backtest --config {portfolio_yaml}")


def run_backtest_on_selection(portfolio_yaml: Path) -> None:
    """Invoke portfolio_backtest.py on the selected portfolio."""
    print("\n" + "=" * 70)
    print("Running technical backtest on selected universe...")
    print("=" * 70)
    cmd = [sys.executable, "-m", "trading_sim.portfolio_backtest", "--config", str(portfolio_yaml)]
    result = subprocess.run(cmd, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        print(f"portfolio_backtest exited with code {result.returncode}")
    else:
        print("portfolio_backtest completed successfully.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Fundamental screening CLI. Screens a universe of stocks and outputs "
            "a selected_portfolio.yaml for technical backtesting.\n\n"
            "NOTICE: Results are current-snapshot only, NOT a historical backtest."
        )
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "screen.yaml",
    )
    parser.add_argument(
        "--then-backtest",
        action="store_true",
        help="After screening, immediately run portfolio_backtest on selected tickers.",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_yaml_config(args.config)

    df_sorted, selected, output_dir = run_screening(config)

    method = str(config.get("method", "value_quality")).lower()
    print_ranking_table(df_sorted, method)

    print("\nSaved outputs:")
    save_outputs(df_sorted, selected, method, output_dir, config)

    portfolio_yaml = output_dir / "selected_portfolio.yaml"

    if args.then_backtest:
        run_backtest_on_selection(portfolio_yaml)


if __name__ == "__main__":
    main()

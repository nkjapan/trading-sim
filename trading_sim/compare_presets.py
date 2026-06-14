"""Compare all preset portfolio strategies and produce a consolidated metrics table.

SAFETY NOTICE: This module only runs local simulation via portfolio_backtest.
It never places real orders, connects to any broker, or imports order APIs.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

import pandas as pd
from trading_sim.config import load_yaml_config
from trading_sim.portfolio_backtest import run_portfolio_backtest, save_outputs

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PRESETS_DIR = PROJECT_ROOT / "configs" / "presets"
COMPARISON_OUTPUT = PROJECT_ROOT / "examples" / "presets" / "comparison.csv"

COMPARISON_COLS = [
    "preset",
    "total_return_pct",
    "cagr_pct",
    "max_drawdown_pct",
    "sharpe",
    "trade_count",
]


def _fmt(value: float, name: str) -> str:
    if name == "trade_count":
        return f"{int(value):>10}"
    return f"{value:>12.2f}"


def main() -> None:
    preset_files = sorted(PRESETS_DIR.glob("*.yaml"))
    if not preset_files:
        print(f"No preset YAML files found in {PRESETS_DIR}", file=sys.stderr)
        sys.exit(1)

    rows = []
    for yaml_path in preset_files:
        preset_name = yaml_path.stem
        print(f"\n{'='*60}")
        print(f"Running preset: {preset_name}")
        print(f"{'='*60}")

        try:
            config = load_yaml_config(yaml_path)

            # Resolve output_dir relative to project root if not absolute
            output_dir_raw = config.get("output_dir", f"examples/presets/{preset_name}")
            output_dir = Path(output_dir_raw)
            if not output_dir.is_absolute():
                output_dir = PROJECT_ROOT / output_dir
            config["output_dir"] = str(output_dir)

            equity_df, trades_df, metrics = run_portfolio_backtest(config)

            print("\nSaved outputs:")
            save_outputs(equity_df, trades_df, metrics, output_dir)

            row = {
                "preset": preset_name,
                "total_return_pct": metrics.get("total_return_pct", float("nan")),
                "cagr_pct": metrics.get("cagr_pct", float("nan")),
                "max_drawdown_pct": metrics.get("max_drawdown_pct", float("nan")),
                "sharpe": metrics.get("sharpe", float("nan")),
                "trade_count": metrics.get("trade_count", float("nan")),
            }
            rows.append(row)
            print(f"\n  total_return={row['total_return_pct']:.2f}%  "
                  f"cagr={row['cagr_pct']:.2f}%  "
                  f"max_dd={row['max_drawdown_pct']:.2f}%  "
                  f"sharpe={row['sharpe']:.3f}  "
                  f"trades={int(row['trade_count'])}")

        except Exception as exc:
            print(f"  ERROR running {preset_name}: {exc}", file=sys.stderr)
            rows.append({
                "preset": preset_name,
                "total_return_pct": float("nan"),
                "cagr_pct": float("nan"),
                "max_drawdown_pct": float("nan"),
                "sharpe": float("nan"),
                "trade_count": float("nan"),
            })

    # Build comparison DataFrame
    comparison_df = pd.DataFrame(rows, columns=COMPARISON_COLS)

    # Save comparison CSV
    COMPARISON_OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    comparison_df.to_csv(COMPARISON_OUTPUT, index=False)
    print(f"\nComparison CSV saved: {COMPARISON_OUTPUT.resolve()}")

    # Print comparison table
    col_widths = {
        "preset": max(len("preset"), *(len(r["preset"]) for r in rows)),
        "total_return_pct": 16,
        "cagr_pct": 10,
        "max_drawdown_pct": 16,
        "sharpe": 10,
        "trade_count": 12,
    }
    headers = {
        "preset": "Preset",
        "total_return_pct": "TotalReturn%",
        "cagr_pct": "CAGR%",
        "max_drawdown_pct": "MaxDrawdown%",
        "sharpe": "Sharpe",
        "trade_count": "Trades",
    }

    header_line = "  ".join(
        f"{headers[c]:<{col_widths[c]}}" for c in COMPARISON_COLS
    )
    sep_line = "  ".join("-" * col_widths[c] for c in COMPARISON_COLS)

    print("\n" + "=" * 70)
    print("PRESET COMPARISON TABLE")
    print("=" * 70)
    print(header_line)
    print(sep_line)
    for row in rows:
        parts = []
        for c in COMPARISON_COLS:
            v = row[c]
            if c == "preset":
                parts.append(f"{v:<{col_widths[c]}}")
            elif c == "trade_count":
                parts.append(f"{int(v) if not pd.isna(v) else 'N/A':>{col_widths[c]}}")
            else:
                if pd.isna(v):
                    parts.append(f"{'N/A':>{col_widths[c]}}")
                else:
                    parts.append(f"{v:>{col_widths[c]}.2f}")
        print("  ".join(parts))
    print("=" * 70)


if __name__ == "__main__":
    main()

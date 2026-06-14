"""Validation CLI: parameter sweep, train/test split, and walk-forward analysis.

SAFETY NOTICE: This command never places real orders. It runs local historical
simulations using yfinance data or explicitly requested synthetic data.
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
from trading_sim.validation import run_param_sweep, train_test_split_eval, walk_forward

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_config(path: Path) -> Dict[str, Any]:
    return load_yaml_config(path)


def _parse_param_grid(raw: Any) -> Dict[str, list]:
    """Coerce YAML-loaded param_grid to Dict[str, list]."""
    if not isinstance(raw, dict):
        return {}
    result = {}
    for k, v in raw.items():
        if isinstance(v, list):
            result[str(k)] = v
        else:
            result[str(k)] = [v]
    return result


def _print_sweep(df: pd.DataFrame, objective: str) -> None:
    print(f"\n{'='*60}")
    print(f"PARAMETER SWEEP — sorted by {objective} (descending)")
    print(f"{'='*60}")
    print(df.to_string(index=False))


def _print_split(result: Dict[str, Any], objective: str) -> None:
    print(f"\n{'='*60}")
    print("TRAIN/TEST SPLIT EVALUATION")
    print(f"{'='*60}")
    print(f"Best params (in-sample):  {result['best_params']}")
    print(f"\nIn-sample metrics:")
    for k, v in result["in_sample_metrics"].items():
        print(f"  {k:<25} {v:.4f}" if isinstance(v, float) else f"  {k:<25} {v}")
    print(f"\nOut-of-sample metrics:")
    for k, v in result["out_of_sample_metrics"].items():
        print(f"  {k:<25} {v:.4f}" if isinstance(v, float) else f"  {k:<25} {v}")
    print(f"\nVerdict: {result['verdict']}")


def _print_walkforward(result: Dict[str, Any]) -> None:
    print(f"\n{'='*60}")
    print("WALK-FORWARD ANALYSIS")
    print(f"{'='*60}")
    print(f"\n--- Per-window summary ---")
    for i, step in enumerate(result["steps"], 1):
        print(f"  Window {i}: train {step['train_start']} → {step['train_end']}, "
              f"test {step['test_start']} → {step['test_end']}")
        print(f"    Best params: {step.get('best_params', {})}")
        tm = step.get("test_metrics", {})
        sharpe = tm.get("sharpe", float("nan"))
        ret = tm.get("total_return_pct", float("nan"))
        print(f"    Test  sharpe={sharpe:.3f}  total_return={ret:.2f}%")
        if "error" in step:
            print(f"    ERROR: {step['error']}")
    print(f"\n--- Combined OOS metrics ---")
    for k, v in result["combined_oos_metrics"].items():
        print(f"  {k:<25} {v:.4f}" if isinstance(v, float) else f"  {k:<25} {v}")


def _save_sweep(df: pd.DataFrame, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / "sweep_results.csv"
    df.to_csv(path, index=False)
    print(f"\nSaved sweep results: {path}")


def _save_split(result: Dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    rows = [
        {"section": "best_params", **{k: str(v) for k, v in result["best_params"].items()}},
        {"section": "in_sample", **result["in_sample_metrics"]},
        {"section": "out_of_sample", **result["out_of_sample_metrics"]},
        {"section": "verdict", "verdict": result["verdict"]},
    ]
    path = output_dir / "split_results.csv"
    pd.DataFrame(rows).to_csv(path, index=False)
    print(f"\nSaved split results: {path}")


def _save_walkforward(result: Dict[str, Any], output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    # Flatten steps to DataFrame
    step_rows = []
    for step in result["steps"]:
        row: Dict[str, Any] = {
            "train_start": step.get("train_start"),
            "train_end": step.get("train_end"),
            "test_start": step.get("test_start"),
            "test_end": step.get("test_end"),
        }
        for k, v in step.get("best_params", {}).items():
            row[f"param_{k}"] = v
        for k, v in step.get("test_metrics", {}).items():
            row[f"test_{k}"] = v
        step_rows.append(row)

    steps_path = output_dir / "walkforward_steps.csv"
    pd.DataFrame(step_rows).to_csv(steps_path, index=False)
    print(f"Saved walk-forward steps: {steps_path}")

    # OOS equity CSV
    oos_equity = result.get("oos_equity", pd.DataFrame())
    equity_path = output_dir / "oos_equity.csv"
    oos_equity.to_csv(equity_path, index=False)
    print(f"Saved OOS equity: {equity_path}")

    # OOS equity PNG
    if not oos_equity.empty and "equity" in oos_equity.columns and "timestamp" in oos_equity.columns:
        png_path = output_dir / "oos_equity.png"
        plt.figure(figsize=(10, 5))
        plt.plot(pd.to_datetime(oos_equity["timestamp"]), oos_equity["equity"], label="OOS Equity")
        plt.title("Walk-Forward OOS Equity Curve")
        plt.xlabel("Date")
        plt.ylabel("Equity ($)")
        plt.grid(True, alpha=0.3)
        plt.legend()
        plt.tight_layout()
        plt.savefig(png_path)
        plt.close()
        print(f"Saved OOS equity chart: {png_path}")

    # Combined OOS metrics CSV
    metrics_path = output_dir / "oos_metrics.csv"
    pd.DataFrame([result["combined_oos_metrics"]]).to_csv(metrics_path, index=False)
    print(f"Saved combined OOS metrics: {metrics_path}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validation CLI: parameter sweep, train/test split, walk-forward (simulation only)."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "validate.yaml",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_config(args.config)

    mode = str(cfg.get("mode", "sweep")).lower()
    ticker = str(cfg["ticker"])
    start = str(cfg["start"])
    end = str(cfg["end"])
    interval = str(cfg.get("interval", "1d"))
    data_source = str(cfg.get("data_source", "yfinance")).lower()
    fallback_to_synthetic = bool(cfg.get("fallback_to_synthetic", False))
    strategy_name = str(cfg["strategy"])
    param_grid = _parse_param_grid(cfg.get("param_grid", {}))
    objective = str(cfg.get("objective", "sharpe"))
    initial_cash = float(cfg.get("initial_cash", 100_000.0))
    commission_bps = float(cfg.get("commission_bps", 1.0))
    slippage_bps = float(cfg.get("slippage_bps", 2.0))
    output_dir_raw = cfg.get("output_dir", "examples/validation")
    output_dir = Path(str(output_dir_raw))
    if not output_dir.is_absolute():
        output_dir = PROJECT_ROOT / output_dir

    common_kwargs = dict(
        data_source=data_source,
        fallback_to_synthetic=fallback_to_synthetic,
        initial_cash=initial_cash,
        commission_bps=commission_bps,
        slippage_bps=slippage_bps,
        objective=objective,
    )

    if mode == "sweep":
        result_df = run_param_sweep(
            ticker, start, end, interval, strategy_name, param_grid, **common_kwargs
        )
        _print_sweep(result_df, objective)
        _save_sweep(result_df, output_dir)

    elif mode == "split":
        split_date = str(cfg["split_date"])
        result = train_test_split_eval(
            ticker, start, end, interval, strategy_name, param_grid, split_date, **common_kwargs
        )
        _print_split(result, objective)
        _save_split(result, output_dir)

    elif mode == "walkforward":
        train_years = float(cfg.get("train_years", 3.0))
        test_years = float(cfg.get("test_years", 1.0))
        result = walk_forward(
            ticker, start, end, interval, strategy_name, param_grid,
            train_years, test_years, **common_kwargs
        )
        _print_walkforward(result)
        _save_walkforward(result, output_dir)

    else:
        raise ValueError(f"Unknown mode '{mode}'. Choose from: sweep, split, walkforward.")

    print(f"\nOutputs saved to: {output_dir}")


if __name__ == "__main__":
    main()

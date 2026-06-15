"""HAA dashboard data builder — simulation-only, read-only.

SAFETY NOTICE: This module is strictly read-only with respect to trading. It
loads the local virtual-portfolio JSON written by ``haa_papertrade`` and the
backtest output CSVs written by ``haa_backtest``, then assembles a compact JSON
payload for the web dashboard. It NEVER connects to a broker, never places
orders, never reads or writes account credentials.

Public API:
    build_dashboard_data(config_path) -> dict

The returned dict is JSON-serialisable and intentionally small (equity curves
are downsampled to <=400 points per series) so it can be served on every
request without bloating the response.
"""

from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from trading_sim.config import load_yaml_config
from trading_sim.haa_slack_report import build_summary

PROJECT_ROOT = Path(__file__).resolve().parents[1]

# Maximum number of points kept per equity series after downsampling.
_MAX_POINTS = 400


def _resolve_state_path(config: Dict[str, Any]) -> Path:
    raw = config.get("state_path", "examples/haa_papertrade_state.json")
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def _resolve_output_dir(config: Dict[str, Any]) -> Path:
    raw = config.get("output_dir", "examples/haa")
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def _normalise_date(raw: str) -> str:
    """Return a YYYY-MM-DD date key from a timestamp string.

    Equity CSVs use either ``2008-01-02`` (HAA) or ``2008-01-02T00:00:00``
    (benchmarks). We key on the date portion so the three series align.
    """
    return str(raw)[:10]


def _read_equity_csv(path: Path) -> Dict[str, float]:
    """Read an equity CSV into an ordered {date: equity} mapping.

    Works for both the HAA equity CSV (many columns) and the benchmark
    buy-and-hold CSVs (timestamp,equity). The ``timestamp`` and ``equity``
    columns are located by name so column order does not matter.
    """
    out: Dict[str, float] = {}
    if not path.exists():
        return out
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ts = row.get("timestamp")
            eq = row.get("equity")
            if ts is None or eq is None:
                continue
            try:
                out[_normalise_date(ts)] = float(eq)
            except (TypeError, ValueError):
                continue
    return out


def _read_metrics_csv(path: Path) -> Optional[Dict[str, float]]:
    """Read a single-row *_metrics.csv into {cagr, maxdd, sharpe}."""
    if not path.exists():
        return None
    with path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
    if not rows:
        return None
    row = rows[0]

    def _f(key: str) -> Optional[float]:
        v = row.get(key)
        try:
            return float(v) if v not in (None, "") else None
        except (TypeError, ValueError):
            return None

    return {
        "cagr": _f("cagr_pct"),
        "maxdd": _f("max_drawdown_pct"),
        "sharpe": _f("sharpe"),
    }


def _downsample(dates: List[str], values: List[float], max_points: int) -> tuple:
    """Evenly thin parallel date/value lists to at most ``max_points`` points.

    Always keeps the first and last point so the curve's endpoints are exact.
    """
    n = len(dates)
    if n <= max_points:
        return dates, values
    step = (n - 1) / (max_points - 1)
    idx = sorted({int(round(i * step)) for i in range(max_points)})
    idx = [i for i in idx if 0 <= i < n]
    if idx[-1] != n - 1:
        idx.append(n - 1)
    return [dates[i] for i in idx], [values[i] for i in idx]


def _normalise_to_100(values: List[float]) -> List[float]:
    """Rebase a series so its first value is 100."""
    if not values:
        return values
    base = values[0]
    if base == 0:
        return values
    return [round(v / base * 100.0, 4) for v in values]


def _build_backtest(output_dir: Path) -> Optional[Dict[str, Any]]:
    """Assemble metrics + aligned, normalised, downsampled equity curves."""
    haa_eq = _read_equity_csv(output_dir / "haa_equity.csv")
    spy_eq = _read_equity_csv(output_dir / "spy_bh_equity.csv")
    qqq_eq = _read_equity_csv(output_dir / "qqq_bh_equity.csv")

    metrics = {
        "HAA": _read_metrics_csv(output_dir / "haa_metrics.csv"),
        "SPY": _read_metrics_csv(output_dir / "spy_metrics.csv"),
        "QQQ": _read_metrics_csv(output_dir / "qqq_metrics.csv"),
    }
    metrics = {k: v for k, v in metrics.items() if v is not None}

    if not haa_eq and not spy_eq and not qqq_eq:
        if not metrics:
            return None
        return {"metrics": metrics, "equity_curves": None}

    # Common dates present in every available series (intersection), in order.
    series = [s for s in (haa_eq, spy_eq, qqq_eq) if s]
    common = set(series[0].keys())
    for s in series[1:]:
        common &= set(s.keys())
    dates = sorted(common)

    if not dates:
        return {"metrics": metrics, "equity_curves": None}

    haa_vals = [haa_eq[d] for d in dates] if haa_eq else []
    spy_vals = [spy_eq[d] for d in dates] if spy_eq else []
    qqq_vals = [qqq_eq[d] for d in dates] if qqq_eq else []

    # Downsample on the common date axis (same index set for all series).
    ds_dates, haa_ds = _downsample(dates, haa_vals or [0.0] * len(dates), _MAX_POINTS)
    # Re-derive other series at the same downsample indices by re-running the
    # downsampler with the identical date axis (deterministic index choice).
    _, spy_ds = _downsample(dates, spy_vals or [0.0] * len(dates), _MAX_POINTS)
    _, qqq_ds = _downsample(dates, qqq_vals or [0.0] * len(dates), _MAX_POINTS)

    curves: Dict[str, Any] = {"dates": ds_dates}
    curves["HAA"] = _normalise_to_100(haa_ds) if haa_eq else None
    curves["SPY"] = _normalise_to_100(spy_ds) if spy_eq else None
    curves["QQQ"] = _normalise_to_100(qqq_ds) if qqq_eq else None

    return {"metrics": metrics, "equity_curves": curves}


def _build_live(state: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    summary = build_summary(state)
    if summary.get("empty"):
        return None
    return {
        "as_of": summary.get("as_of"),
        "regime": summary.get("regime"),
        "leverage": summary.get("leverage"),
        "equity": summary.get("equity"),
        "day_return_pct": summary.get("day_return_pct"),
        "live_return_pct": summary.get("live_return_pct"),
        "live_since": summary.get("live_since"),
        "current_dd_pct": summary.get("current_dd_pct"),
        "_holdings": summary.get("holdings", []),
    }


def _build_holdings(live: Optional[Dict[str, Any]]) -> List[Dict[str, Any]]:
    if not live:
        return []
    out = []
    for sym, weight, mv in live.get("_holdings", []):
        out.append({"symbol": sym, "weight": weight, "market_value": mv})
    return out


def _build_recent_trades(state: Optional[Dict[str, Any]], n: int = 10) -> List[Dict[str, Any]]:
    if not state:
        return []
    history = state.get("portfolio", {}).get("trade_history", [])
    recent = history[-n:][::-1]  # most recent first
    out = []
    for t in recent:
        out.append(
            {
                "timestamp": t.get("timestamp"),
                "symbol": t.get("symbol"),
                "side": t.get("side"),
                "quantity": t.get("quantity"),
                "price": t.get("price"),
            }
        )
    return out


def build_dashboard_data(config_path) -> Dict[str, Any]:
    """Assemble the dashboard payload from local live state + backtest CSVs.

    Read-only. Tolerates missing files: live becomes null if no state file,
    backtest becomes null if no CSVs. Never raises on missing data.
    """
    config = load_yaml_config(Path(config_path))

    # --- Live (paper) portfolio --------------------------------------------
    state: Optional[Dict[str, Any]] = None
    state_path = _resolve_state_path(config)
    if state_path.exists():
        try:
            import json

            state = json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            state = None

    live = _build_live(state) if state else None

    # --- Backtest ----------------------------------------------------------
    output_dir = _resolve_output_dir(config)
    backtest = _build_backtest(output_dir)

    # --- Top-level summary fields ------------------------------------------
    if live:
        regime = live.get("regime")
        leverage = live.get("leverage")
        as_of = live.get("as_of")
    else:
        regime = state.get("current_regime") if state else None
        leverage = state.get("leverage") if state else config.get("leverage")
        as_of = None

    live_public = None
    if live:
        live_public = {
            "equity": live.get("equity"),
            "day_return_pct": live.get("day_return_pct"),
            "live_return_pct": live.get("live_return_pct"),
            "live_since": live.get("live_since"),
            "current_dd_pct": live.get("current_dd_pct"),
        }

    return {
        "as_of": as_of,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "regime": regime,
        "leverage": leverage,
        "live": live_public,
        "backtest": backtest,
        "holdings": _build_holdings(live),
        "recent_trades": _build_recent_trades(state),
    }


if __name__ == "__main__":
    import json
    import sys

    cfg = sys.argv[1] if len(sys.argv) > 1 else str(
        PROJECT_ROOT / "configs" / "haa_balanced_growth_lev.yaml"
    )
    print(json.dumps(build_dashboard_data(cfg), indent=2, ensure_ascii=False))

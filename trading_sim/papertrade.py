"""Paper-trading CLI using the shared simulation engine.

SAFETY NOTICE: This command never places real orders. It polls yfinance prices,
feeds bars into the local simulator, and persists virtual cash/positions/trades
only to a local JSON file.
"""

from __future__ import annotations

import argparse
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pandas as pd
from trading_sim.config import load_yaml_config
from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv
from trading_sim.engine import SimulationEngine, load_state, save_state
from trading_sim.strategy import create_strategy

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def load_config(path: Path) -> Dict[str, Any]:
    return load_yaml_config(path)


def make_engine(config: Dict[str, Any], state_path: Path) -> SimulationEngine:
    """Create or restore the shared simulation engine for paper trading."""

    if state_path.exists():
        return load_state(state_path)
    return SimulationEngine(
        initial_cash=float(config.get("initial_cash", 100_000.0)),
        allocation_pct=float(config.get("allocation_pct", 1.0)),
        commission_bps=float(config.get("commission_bps", 0.0)),
        slippage_bps=float(config.get("slippage_bps", 0.0)),
    )


def fetch_recent_bars(config: Dict[str, Any]) -> pd.DataFrame:
    """Fetch enough recent bars for indicator warm-up."""

    ticker = str(config["ticker"])
    interval = str(config.get("interval", "1d"))
    lookback_days = int(config.get("lookback_days", 250))
    end = pd.Timestamp.utcnow().date() + pd.Timedelta(days=1)
    start = end - pd.Timedelta(days=lookback_days)
    data_source = str(config.get("data_source", "yfinance")).lower()
    if data_source == "synthetic":
        return generate_synthetic_ohlcv(ticker, str(start), str(end), interval, seed=int(time.time()) % 1_000_000)
    return get_ohlcv(ticker, str(start), str(end), interval, use_cache=False)


def run_papertrade(config: Dict[str, Any], interval_seconds: int) -> None:
    """Poll latest completed bars and process new bars through the engine."""

    state_path = Path(config.get("state_path", PROJECT_ROOT / "examples" / "papertrade_state.json"))
    if not state_path.is_absolute():
        state_path = PROJECT_ROOT / state_path

    engine = make_engine(config, state_path)
    strategy = create_strategy(str(config["strategy"]), config.get("strategy_params", {}))
    last_processed: Optional[pd.Timestamp] = None
    if engine.portfolio.equity_curve:
        last_processed = pd.Timestamp(engine.portfolio.equity_curve[-1].timestamp)

    print("Simulation-only paper trading started. No real orders will be sent.")
    print(f"State file: {state_path}")

    try:
        while True:
            try:
                bars = fetch_recent_bars(config)
                signals = strategy.generate_signals(bars)
                new_bars = bars if last_processed is None else bars[bars.index > last_processed]
                for timestamp, bar in new_bars.iterrows():
                    point = engine.step(timestamp, bar, int(signals.loc[timestamp]))
                    last_processed = pd.Timestamp(timestamp)
                    print(
                        f"{point.timestamp} equity={point.equity:,.2f} "
                        f"cash={point.cash:,.2f} position={point.position} signal={point.signal}"
                    )
                save_state(engine, state_path)
            except DataDownloadError as exc:
                print(f"Data fetch failed; will retry: {exc}")
            except Exception as exc:  # noqa: BLE001
                print(f"Loop error; state preserved and will retry: {exc}")
            time.sleep(interval_seconds)
    except KeyboardInterrupt:
        save_state(engine, state_path)
        print("\nStopped safely by Ctrl-C. Virtual state saved; no real orders were sent.")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run simulation-only paper trading.")
    parser.add_argument("--config", type=Path, default=PROJECT_ROOT / "configs" / "papertrade.yaml")
    parser.add_argument("--interval-seconds", type=int, default=None, help="Override polling interval seconds.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(args.config)
    interval_seconds = int(args.interval_seconds or config.get("interval_seconds", 60))
    run_papertrade(config, interval_seconds)


if __name__ == "__main__":
    main()

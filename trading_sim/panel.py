"""Aligned panel builder for multi-asset backtests.

SAFETY NOTICE: This module is simulation-only. It downloads and aligns price
data for local historical simulation. It never submits orders or connects to
any broker/exchange API.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import pandas as pd

from trading_sim.data import DataDownloadError, generate_synthetic_ohlcv, get_ohlcv


def build_aligned_panel(
    symbols: List[str],
    start: str,
    end: Optional[str],
    interval: str = "1d",
    *,
    data_source: str = "yfinance",
    fallback_to_synthetic: bool = False,
    auto_adjust: bool = False,
) -> Tuple[Dict[str, pd.DataFrame], pd.DatetimeIndex]:
    """Fetch and align OHLCV for multiple symbols on a common date union.

    Each symbol DataFrame gains a ``has_bar`` boolean column that is True only
    for dates where the symbol had a real (non-filled) bar. The common index is
    the union of all symbol indices.

    For symbols not yet listed at the start of the common index, the rows before
    their first real bar have ``has_bar=False`` and OHLC values are NaN (no
    forward-fill across a gap where the symbol did not exist).

    Useful for mixing asset classes (e.g. equity ETFs traded on weekdays only
    with crypto trading every day). Crypto will have has_bar=True on weekends;
    equities will have has_bar=False on weekends (filled from Friday close via
    ffill, but excluded from order execution by the engine).

    Args:
        symbols: List of ticker symbols.
        start: Inclusive start date string, e.g. ``"2021-01-01"``.
        end: Exclusive end date string or None for latest.
        interval: yfinance interval, e.g. ``"1d"``.
        data_source: ``"yfinance"`` or ``"synthetic"``.
        fallback_to_synthetic: If True, use synthetic data when yfinance fails.
        auto_adjust: If True, download dividend/split-adjusted OHLCV (total-return
            prices). Passed through to ``get_ohlcv``. Required for momentum
            strategies like HAA that use total-return momentum. Default False
            preserves existing behaviour.

    Returns:
        Tuple of (panel dict, common DatetimeIndex).

    Raises:
        DataDownloadError: If data cannot be obtained for any symbol and
            fallback is disabled.
    """

    raw: Dict[str, pd.DataFrame] = {}
    for sym in symbols:
        df = _fetch(sym, start, end, interval, data_source=data_source, fallback_to_synthetic=fallback_to_synthetic, auto_adjust=auto_adjust)
        raw[sym] = df

    # Build union index from all symbols
    all_indices = [df.index for df in raw.values()]
    common_index: pd.DatetimeIndex = all_indices[0]
    for idx in all_indices[1:]:
        common_index = common_index.union(idx)
    common_index = common_index.sort_values()

    panel: Dict[str, pd.DataFrame] = {}
    for sym, df in raw.items():
        original_index = df.index
        # Reindex to common union index
        aligned = df.reindex(common_index)
        # Mark which rows had real bars
        has_bar = common_index.isin(original_index)
        # Forward-fill OHLCV only from first real bar onward
        first_real = original_index.min()
        aligned.loc[aligned.index < first_real, ["open", "high", "low", "close", "volume"]] = float("nan")
        aligned[["open", "high", "low", "close"]] = aligned[["open", "high", "low", "close"]].ffill()
        aligned["volume"] = aligned["volume"].fillna(0.0)
        # Rows before first real bar remain NaN and has_bar is already False
        aligned["has_bar"] = has_bar
        # Ensure rows before first bar are also marked False
        aligned.loc[aligned.index < first_real, "has_bar"] = False
        panel[sym] = aligned

    return panel, common_index


def _fetch(
    sym: str,
    start: str,
    end: Optional[str],
    interval: str,
    *,
    data_source: str,
    fallback_to_synthetic: bool,
    auto_adjust: bool = False,
) -> pd.DataFrame:
    """Fetch OHLCV for a single symbol using the configured data source."""

    if data_source == "synthetic":
        return generate_synthetic_ohlcv(sym, start, end, interval)

    try:
        return get_ohlcv(sym, start, end, interval, auto_adjust=auto_adjust)
    except DataDownloadError:
        if fallback_to_synthetic:
            return generate_synthetic_ohlcv(sym, start, end, interval)
        raise

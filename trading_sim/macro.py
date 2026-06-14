"""Macro-economic regime module for the simulation-only trading tool.

Fetches publicly available macro series (yfinance market indicators + FRED
economic data) and computes a simple, explainable risk-on/risk-off regime score.

SAFETY NOTICE: This module is simulation-only. It never places real orders.
All data is fetched via yfinance and pandas_datareader (FRED public endpoint).
No broker/exchange APIs are used.

Regime methodology
------------------
Three binary conditions are evaluated each day:
  1. Yield-curve slope: T10Y2Y (FRED) >= 0  →  risk-on.
     Inverted yield curve (< 0) historically precedes recessions = risk-off.
     Fallback when FRED unavailable: (^TNX daily close) - (^IRX daily close) >= 0.
  2. Volatility: VIX below its 200-day moving average  →  risk-on.
     Elevated VIX = market stress = risk-off. 200-day MA avoids reacting to
     short-term VIX spikes; uses only past data (no look-ahead).
  3. Trend (optional, requires spy_close): SPY close > 200-day SMA  →  risk-on.
     Price above long-term trend = broad equity bullishness.
     Uses only past 200 days (no look-ahead).

Risk-on score = (conditions met) / (conditions evaluated).
regime = 1 if score >= 0.5 else 0.

All moving averages / lags are computed using only past observations
(rolling(...).mean() on the series up to and including each date).
No future data is used.
"""

from __future__ import annotations

import logging
from typing import Optional

import pandas as pd

logger = logging.getLogger(__name__)

# yfinance tickers for market-traded macro proxies
# These have full historical daily OHLCV and can be back-tested.
_YFINANCE_MACRO_TICKERS = {
    "VIX": "^VIX",
    "TNX": "^TNX",   # 10-year Treasury yield (%)
    "IRX": "^IRX",   # 13-week T-bill yield (%)
    "TYX": "^TYX",   # 30-year Treasury yield (%)
    "DXY": "DX-Y.NYB",  # US Dollar Index
    "OIL": "CL=F",   # Crude oil futures
}

# FRED series (requires pandas_datareader; no API key needed for FRED public data)
_FRED_SERIES = {
    "T10Y2Y": "T10Y2Y",       # 10-year minus 2-year Treasury spread
    "UNRATE": "UNRATE",        # Unemployment rate (monthly)
    "CPIAUCSL": "CPIAUCSL",    # CPI All Urban Consumers (monthly)
    "FEDFUNDS": "FEDFUNDS",    # Federal Funds Effective Rate (monthly)
}


def fetch_macro_series(
    start: str,
    end: Optional[str] = None,
    interval: str = "1d",
    *,
    use_fred: bool = True,
) -> dict[str, pd.Series]:
    """Fetch macro indicator series for back-testing.

    Returns a dict of {label: pd.Series} indexed by date (DatetimeIndex,
    timezone-naive). Skips individual tickers/series on error and logs a
    warning; never raises if at least one series succeeds.

    Args:
        start: Inclusive start date string, e.g. "2010-01-01".
        end: Exclusive end date string. None = latest available.
        interval: yfinance interval (e.g. "1d"). FRED data is always daily-ffilled.
        use_fred: If True and pandas_datareader is available, also fetch FRED series.

    Returns:
        dict mapping short label (e.g. "VIX", "T10Y2Y") to a pd.Series of
        daily (or intraday) values, forward-filled to a common daily index.
    """
    result: dict[str, pd.Series] = {}

    # --- yfinance market-traded series ---
    try:
        import yfinance as yf  # noqa: PLC0415
    except ImportError:
        logger.warning("yfinance not installed; skipping market macro series")
        yf = None  # type: ignore[assignment]

    if yf is not None:
        for label, ticker in _YFINANCE_MACRO_TICKERS.items():
            try:
                raw = yf.download(
                    ticker,
                    start=start,
                    end=end,
                    interval=interval,
                    progress=False,
                    auto_adjust=False,
                    threads=False,
                )
                if raw is None or raw.empty:
                    logger.warning("No data returned for %s (%s) — skipping", label, ticker)
                    continue

                # Flatten MultiIndex columns if present
                if isinstance(raw.columns, pd.MultiIndex):
                    # Try to extract the 'Close' level
                    close_candidates = [c for c in raw.columns if str(c).lower() in ("close",)]
                    if close_candidates:
                        series = raw[close_candidates[0]].squeeze()
                    else:
                        # Take the last level that looks like close
                        flat = raw.copy()
                        flat.columns = [str(c[-1]).lower() if isinstance(c, tuple) else str(c).lower() for c in flat.columns]
                        series = flat.get("close", flat.iloc[:, 0]).squeeze()
                else:
                    cols_lower = {str(c).lower(): c for c in raw.columns}
                    close_col = cols_lower.get("close") or list(raw.columns)[0]
                    series = raw[close_col].squeeze()

                series = pd.to_numeric(series, errors="coerce").dropna()
                series.index = pd.to_datetime(series.index)
                if getattr(series.index, "tz", None) is not None:
                    series.index = series.index.tz_convert(None)
                series = series.sort_index()
                if series.empty:
                    logger.warning("After cleaning, %s (%s) is empty — skipping", label, ticker)
                    continue
                result[label] = series
                logger.info("Fetched %s (%s): %d rows, %s to %s", label, ticker, len(series), series.index[0].date(), series.index[-1].date())
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to fetch %s (%s): %s — skipping", label, ticker, exc)

    # --- FRED economic series ---
    if use_fred:
        try:
            import pandas_datareader.data as web  # noqa: PLC0415
        except ImportError:
            logger.warning("pandas_datareader not installed; skipping FRED series")
            web = None  # type: ignore[assignment]

        if web is not None:
            fred_end = end or pd.Timestamp.utcnow().strftime("%Y-%m-%d")
            for label, series_id in _FRED_SERIES.items():
                try:
                    raw = web.DataReader(series_id, "fred", start, fred_end)
                    if raw is None or raw.empty:
                        logger.warning("FRED: No data for %s — skipping", series_id)
                        continue
                    series = raw.iloc[:, 0].copy()
                    series = pd.to_numeric(series, errors="coerce")
                    series.index = pd.to_datetime(series.index)
                    if getattr(series.index, "tz", None) is not None:
                        series.index = series.index.tz_convert(None)
                    series = series.sort_index().dropna()
                    if series.empty:
                        logger.warning("FRED: %s empty after cleaning — skipping", series_id)
                        continue
                    # Resample to daily, forward-fill (FRED monthly → daily)
                    daily_idx = pd.date_range(series.index[0], series.index[-1], freq="D")
                    series = series.reindex(daily_idx).ffill()
                    series = series.dropna()
                    result[label] = series
                    logger.info("Fetched FRED %s: %d rows, %s to %s", series_id, len(series), series.index[0].date(), series.index[-1].date())
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Failed to fetch FRED %s: %s — skipping", series_id, exc)

    return result


def compute_regime(
    macro: dict[str, pd.Series],
    spy_close: Optional[pd.Series] = None,
) -> pd.DataFrame:
    """Compute daily risk-on/risk-off regime from macro series.

    Evaluates up to three conditions per day.  Each condition uses only data
    available through that date (rolling means, not future-peeking).

    Conditions
    ----------
    1. Yield curve: T10Y2Y (preferred) or TNX - IRX >= 0  →  1 (risk-on).
       Rationale: positive slope = normal curve = expansion; negative = inversion
       historically signals upcoming recession (risk-off).
    2. Volatility: VIX < VIX.rolling(200).mean()  →  1 (risk-on).
       Rationale: VIX above its long-term mean = elevated fear = risk-off.
       200-day MA is computed using only past observations; min_periods=50
       to avoid NaN during the first 200 bars.
    3. Trend (if spy_close given): spy_close > spy_close.rolling(200).mean()  →  1.
       Rationale: price above long-term SMA = broad equity uptrend = risk-on.
       min_periods=50 to match condition 2.

    risk_on_score = (conditions met) / (conditions evaluated on that day).
    regime = 1 if risk_on_score >= 0.5 else 0.

    Args:
        macro: dict returned by fetch_macro_series().
        spy_close: Optional daily SPY close series to add trend condition.

    Returns:
        pd.DataFrame with columns:
            date               - DatetimeIndex
            yield_curve        - 1/0/NaN (NaN = no data for this day)
            vix_regime         - 1/0/NaN
            trend_regime       - 1/0/NaN (if spy_close supplied)
            risk_on_score      - 0.0–1.0
            regime             - 1 (risk-on) or 0 (risk-off)
    """
    records: list[dict] = []

    # Build a common daily date range covering all available macro series
    all_indices = [s.index for s in macro.values() if not s.empty]
    if spy_close is not None and not spy_close.empty:
        all_indices.append(spy_close.index)

    if not all_indices:
        logger.warning("compute_regime: no macro data; returning empty DataFrame")
        return pd.DataFrame(columns=["date", "yield_curve", "vix_regime", "trend_regime", "risk_on_score", "regime"])

    min_date = min(idx.min() for idx in all_indices)
    max_date = max(idx.max() for idx in all_indices)
    daily_index = pd.date_range(min_date, max_date, freq="D")

    # --- Condition 1: Yield curve slope ---
    # Prefer T10Y2Y (FRED) > fallback to TNX - IRX
    if "T10Y2Y" in macro and not macro["T10Y2Y"].empty:
        spread_raw = macro["T10Y2Y"].reindex(daily_index).ffill()
        yield_curve_cond = (spread_raw >= 0).astype(float)
        yield_curve_cond[spread_raw.isna()] = float("nan")
    elif "TNX" in macro and "IRX" in macro and not macro["TNX"].empty and not macro["IRX"].empty:
        tnx = macro["TNX"].reindex(daily_index).ffill()
        irx = macro["IRX"].reindex(daily_index).ffill()
        spread_raw = tnx - irx
        yield_curve_cond = (spread_raw >= 0).astype(float)
        yield_curve_cond[spread_raw.isna()] = float("nan")
        logger.info("Yield curve using TNX - IRX fallback")
    else:
        logger.warning("No yield curve data; condition 1 will be skipped")
        yield_curve_cond = pd.Series(float("nan"), index=daily_index)

    # --- Condition 2: VIX vs. its 200-day MA ---
    # No look-ahead: rolling mean only includes data up to each date.
    if "VIX" in macro and not macro["VIX"].empty:
        vix = macro["VIX"].reindex(daily_index).ffill()
        # min_periods=50 to have a regime signal earlier than bar 200
        vix_ma = vix.rolling(200, min_periods=50).mean()
        vix_cond = (vix < vix_ma).astype(float)
        vix_cond[vix.isna() | vix_ma.isna()] = float("nan")
    else:
        logger.warning("VIX series unavailable; condition 2 will be skipped")
        vix_cond = pd.Series(float("nan"), index=daily_index)

    # --- Condition 3: SPY trend (optional) ---
    if spy_close is not None and not spy_close.empty:
        spy = spy_close.reindex(daily_index).ffill()
        spy_ma = spy.rolling(200, min_periods=50).mean()
        trend_cond = (spy > spy_ma).astype(float)
        trend_cond[spy.isna() | spy_ma.isna()] = float("nan")
        has_trend = True
    else:
        trend_cond = pd.Series(float("nan"), index=daily_index)
        has_trend = False

    # --- Aggregate ---
    for date in daily_index:
        yc = yield_curve_cond.get(date, float("nan"))
        vc = vix_cond.get(date, float("nan"))
        tc = trend_cond.get(date, float("nan"))

        conditions = []
        if not pd.isna(yc):
            conditions.append(yc)
        if not pd.isna(vc):
            conditions.append(vc)
        if has_trend and not pd.isna(tc):
            conditions.append(tc)

        if conditions:
            score = sum(conditions) / len(conditions)
        else:
            score = 0.5  # neutral when no data

        regime = 1 if score >= 0.5 else 0
        records.append({
            "date": date,
            "yield_curve": yc,
            "vix_regime": vc,
            "trend_regime": tc if has_trend else float("nan"),
            "risk_on_score": score,
            "regime": regime,
        })

    df = pd.DataFrame(records).set_index("date")
    return df

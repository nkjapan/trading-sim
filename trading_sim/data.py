"""OHLCV data access through yfinance with local CSV caching.

SAFETY NOTICE: This tool never places real orders. It only downloads market
price data and stores local cache files for simulation/backtesting purposes.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd


class DataDownloadError(RuntimeError):
    """Raised when OHLCV data cannot be obtained or normalized."""


@dataclass(frozen=True)
class DataRequest:
    """Cache-key-friendly representation of a market data request."""

    ticker: str
    start: str
    end: Optional[str]
    interval: str
    auto_adjust: bool = False

    def cache_key(self) -> str:
        adj_tag = "adj" if self.auto_adjust else "raw"
        raw = f"{self.ticker.upper()}|{self.start}|{self.end or 'latest'}|{self.interval}|{adj_tag}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        safe_ticker = "".join(ch if ch.isalnum() else "_" for ch in self.ticker.upper())
        return f"{safe_ticker}_{self.interval}_{adj_tag}_{digest}.csv"


def default_cache_dir() -> Path:
    """Return the default project-local cache directory."""

    return Path(__file__).resolve().parents[1] / "cache"


def get_ohlcv(
    ticker: str,
    start: str,
    end: Optional[str],
    interval: str = "1d",
    *,
    cache_dir: Optional[Path] = None,
    use_cache: bool = True,
    auto_adjust: bool = False,
) -> pd.DataFrame:
    """Fetch OHLCV data via yfinance, using a project-local CSV cache.

    Args:
        ticker: US stock/ETF symbol, e.g. ``"AAPL"`` or ``"SPY"``.
        start: Inclusive start date accepted by yfinance, e.g. ``"2021-01-01"``.
        end: Exclusive end date accepted by yfinance. ``None`` means latest.
        interval: yfinance interval such as ``"1d"``, ``"1h"``, ``"15m"``.
        cache_dir: Optional cache directory. Defaults to ``trading-sim/cache``.
        use_cache: If true, read/write cached CSV for identical parameters.
        auto_adjust: If True, return dividend/split-adjusted OHLCV (total-return
            prices). Required for HAA and other total-return momentum strategies.
            Defaults to False to preserve existing behaviour.

    Returns:
        DataFrame indexed by ``DatetimeIndex`` with lowercase columns:
        ``open/high/low/close/volume``.

    Raises:
        DataDownloadError: On download failure, empty data, or malformed output.
    """

    request = DataRequest(ticker=ticker, start=start, end=end, interval=interval, auto_adjust=auto_adjust)
    cache_root = cache_dir or default_cache_dir()
    cache_path = cache_root / request.cache_key()

    if use_cache and cache_path.exists():
        try:
            return _read_cached_csv(cache_path)
        except Exception as exc:  # noqa: BLE001 - wrap in clear domain error
            raise DataDownloadError(f"Failed to read cache {cache_path}: {exc}") from exc

    try:
        import yfinance as yf
    except Exception as exc:  # noqa: BLE001
        raise DataDownloadError("yfinance is not installed. Run: pip install -r requirements.txt") from exc

    try:
        raw = yf.download(
            ticker,
            start=start,
            end=end,
            interval=interval,
            progress=False,
            auto_adjust=auto_adjust,
            threads=False,
        )
    except Exception as exc:  # noqa: BLE001
        raise DataDownloadError(f"yfinance download failed for {ticker}: {exc}") from exc

    df = _normalize_yfinance_frame(raw, ticker)
    if df.empty:
        raise DataDownloadError(
            f"No OHLCV rows returned for ticker={ticker}, start={start}, end={end}, interval={interval}"
        )

    if use_cache:
        cache_root.mkdir(parents=True, exist_ok=True)
        df.to_csv(cache_path, index_label="datetime")

    return df


def _read_cached_csv(path: Path) -> pd.DataFrame:
    df = pd.read_csv(path, parse_dates=["datetime"], index_col="datetime")
    return _validate_ohlcv(df)


def _normalize_yfinance_frame(raw: pd.DataFrame, ticker: str) -> pd.DataFrame:
    if raw is None or raw.empty:
        raise DataDownloadError(f"yfinance returned empty data for {ticker}")

    df = raw.copy()
    if isinstance(df.columns, pd.MultiIndex):
        # yfinance may return either (Price, Ticker) or (Ticker, Price).
        ticker_upper = ticker.upper()
        levels_as_strings = [[str(v).upper() for v in df.columns.get_level_values(i)] for i in range(df.columns.nlevels)]
        if ticker_upper in levels_as_strings[0]:
            df = df.xs(ticker, axis=1, level=0, drop_level=True)
        elif ticker_upper in levels_as_strings[1]:
            df = df.xs(ticker, axis=1, level=1, drop_level=True)
        else:
            df.columns = [str(col[-1] if str(col[-1]).lower() in {"open", "high", "low", "close", "volume"} else col[0]) for col in df.columns]

    rename_map = {str(col).strip().lower().replace(" ", "_"): col for col in df.columns}
    required_source = {
        "open": rename_map.get("open"),
        "high": rename_map.get("high"),
        "low": rename_map.get("low"),
        "close": rename_map.get("close"),
        "volume": rename_map.get("volume"),
    }
    missing = [name for name, source in required_source.items() if source is None]
    if missing:
        raise DataDownloadError(f"Downloaded data missing required columns: {missing}")

    normalized = pd.DataFrame({name: df[source] for name, source in required_source.items()})
    return _validate_ohlcv(normalized)


def _validate_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    required = ["open", "high", "low", "close", "volume"]
    missing = [col for col in required if col not in df.columns]
    if missing:
        raise DataDownloadError(f"OHLCV data missing columns: {missing}")

    clean = df.loc[:, required].copy()
    clean.index = pd.to_datetime(clean.index)
    if getattr(clean.index, "tz", None) is not None:
        clean.index = clean.index.tz_convert(None)
    clean = clean.sort_index()
    for col in required:
        clean[col] = pd.to_numeric(clean[col], errors="coerce")
    clean = clean.dropna(subset=["open", "high", "low", "close"])
    clean["volume"] = clean["volume"].fillna(0)
    clean = clean[~clean.index.duplicated(keep="last")]
    return clean


def generate_synthetic_ohlcv(
    ticker: str = "SYNTH",
    start: str = "2021-01-01",
    end: Optional[str] = None,
    interval: str = "1d",
    *,
    periods: Optional[int] = None,
    seed: int = 42,
) -> pd.DataFrame:
    """Generate deterministic synthetic OHLCV for offline smoke tests.

    This function is intentionally separate from ``get_ohlcv`` so production
    data failures remain explicit. CLIs may opt into it with ``data_source:
    synthetic`` or with their fallback option for network-restricted tests.
    """

    rng = np.random.default_rng(seed)
    freq = _interval_to_pandas_freq(interval)
    if periods is None:
        if end:
            index = pd.date_range(start=start, end=end, freq=freq, inclusive="left")
        else:
            index = pd.date_range(end=pd.Timestamp.utcnow().tz_localize(None), periods=252, freq=freq)
    else:
        index = pd.date_range(start=start, periods=periods, freq=freq)

    if interval.endswith("d") or interval.endswith("wk") or interval.endswith("mo"):
        # Keep synthetic daily bars on business days for stock-like behavior.
        index = pd.bdate_range(start=index.min(), periods=len(index)) if len(index) else index

    if len(index) < 2:
        raise DataDownloadError("Synthetic OHLCV requires at least two bars")

    returns = rng.normal(loc=0.00035, scale=0.015, size=len(index))
    close = 100.0 * np.exp(np.cumsum(returns))
    open_ = np.r_[close[0] * (1.0 + rng.normal(0, 0.002)), close[:-1] * (1.0 + rng.normal(0, 0.003, len(index) - 1))]
    high = np.maximum(open_, close) * (1.0 + rng.uniform(0.001, 0.018, len(index)))
    low = np.minimum(open_, close) * (1.0 - rng.uniform(0.001, 0.018, len(index)))
    volume = rng.integers(500_000, 5_000_000, size=len(index))

    df = pd.DataFrame(
        {"open": open_, "high": high, "low": low, "close": close, "volume": volume},
        index=pd.DatetimeIndex(index, name="datetime"),
    )
    df.attrs["ticker"] = ticker
    return _validate_ohlcv(df)


def _interval_to_pandas_freq(interval: str) -> str:
    mapping = {
        "1d": "B",
        "5d": "5B",
        "1wk": "W-FRI",
        "1mo": "MS",
        "1h": "h",
        "60m": "60min",
        "30m": "30min",
        "15m": "15min",
        "5m": "5min",
        "2m": "2min",
        "1m": "1min",
    }
    return mapping.get(interval, "B")

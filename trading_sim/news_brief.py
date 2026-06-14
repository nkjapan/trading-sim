"""News brief CLI — current-snapshot sentiment overlay.

IMPORTANT DISCLAIMER (printed at runtime):
  - Headlines are fetched NOW from yfinance Ticker.news.
  - This is a CURRENT SNAPSHOT only — historical replay is not possible.
  - Scores are mechanical vocabulary matches, NOT financial advice.
  - Do NOT use this output as a backtest signal.

SAFETY NOTICE: Simulation only. No real orders. No broker API.

Prompt-injection protection:
  Headline text is treated as PURE DATA.  It is tokenised and matched
  against a fixed word list.  No text is sent to an LLM or evaluated
  as code/instructions.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("MPLCONFIGDIR", "/tmp/trading-sim-mpl")
os.environ.setdefault("XDG_CACHE_HOME", "/tmp/trading-sim-cache")

from trading_sim.config import load_yaml_config
from trading_sim.news import fetch_headlines, score_sentiment

PROJECT_ROOT = Path(__file__).resolve().parents[1]

_SEP = "=" * 70
_DISCLAIMER = "\n".join([
    _SEP,
    "CURRENT SNAPSHOT ONLY — backtesting not possible with news data.",
    "Scores are mechanical word-match estimates, NOT investment advice.",
    "Headlines treated as DATA; embedded instructions are IGNORED.",
    _SEP,
])


def _sentiment_bar(score: float, width: int = 10) -> str:
    """Return a simple ASCII bar: negative left, positive right, 0 = center."""
    mid = width // 2
    filled = int(round(score * mid))
    if filled >= 0:
        bar = " " * mid + "+" * filled + " " * (width - mid - filled)
    else:
        bar = " " * (mid + filled) + "-" * (-filled) + " " * (width - mid)
    return f"[{bar}]"


def print_brief(ticker: str, max_headlines: int = 8) -> None:
    """Fetch and print the news brief for a single ticker."""
    headlines = fetch_headlines(ticker)
    if not headlines:
        print(f"  {ticker}: No headlines found (yfinance returned empty list)")
        return

    truncated = headlines[:max_headlines]
    sentiment = score_sentiment(truncated)

    avg = sentiment["avg_sentiment"]
    pos = sentiment["positive_count"]
    neg = sentiment["negative_count"]
    neu = sentiment["neutral_count"]
    total = sentiment["total"]

    bar = _sentiment_bar(avg)
    direction = "POSITIVE" if avg > 0.1 else ("NEGATIVE" if avg < -0.1 else "NEUTRAL")
    print(f"\n  {ticker}  avg_sentiment={avg:+.2f} {bar} ({direction})")
    print(f"    Headlines: {total}  +{pos} pos  -{neg} neg  {neu} neutral")
    print()

    for i, h in enumerate(sentiment["per_headline"], 1):
        title = h["title"]
        sc = h["score"]
        symbol = "+" if sc > 0 else ("-" if sc < 0 else " ")
        pos_tags = ",".join(h["pos_hits"][:3]) if h["pos_hits"] else ""
        neg_tags = ",".join(h["neg_hits"][:3]) if h["neg_hits"] else ""
        tags = f"[+{pos_tags}]" if pos_tags else ""
        tags += f"[-{neg_tags}]" if neg_tags else ""
        print(f"    [{symbol}] {title[:80]:<80}  {tags}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="News brief: current snapshot sentiment for a watchlist. Not for backtesting."
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=PROJECT_ROOT / "configs" / "news.yaml",
    )
    parser.add_argument(
        "--tickers",
        nargs="+",
        help="Override watchlist from config with these tickers",
    )
    parser.add_argument(
        "--max-headlines",
        type=int,
        default=8,
        help="Max headlines per ticker (default: 8)",
    )
    args = parser.parse_args()

    config: Dict[str, Any] = load_yaml_config(args.config)

    watchlist: List[str] = args.tickers or config.get("watchlist", ["SPY", "AAPL", "MSFT"])
    max_h = args.max_headlines

    print()
    print(_DISCLAIMER)
    print(f"\nNews Brief — watchlist: {', '.join(watchlist)}")
    print(f"(Fetched live from yfinance; current market snapshot only)\n")

    for ticker in watchlist:
        print_brief(ticker.upper(), max_h)

    print()
    print(_DISCLAIMER)
    print()


if __name__ == "__main__":
    main()

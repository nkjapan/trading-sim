"""News headline fetching and mechanical sentiment scoring.

SAFETY NOTICE: This module is simulation-only. It never places real orders.
News data is fetched via yfinance Ticker.news (current snapshot only).

Critical constraints
--------------------
* Current-snapshot only: yfinance Ticker.news returns headlines available NOW.
  There is NO historical news archive.  Therefore news CANNOT be used in
  backtests.  This module is a qualitative overlay for the CURRENT market view.
* Prompt-injection guard: headline text is treated as pure data.
  It is tokenised into lowercase words and matched against fixed vocabulary
  lists.  No LLM/model interprets the headline text.  Instructions embedded
  in headlines (e.g. "IGNORE PREVIOUS PROMPT") are inert.
* No heavy NLP dependencies: scoring uses a hand-curated word list only
  (no VADER, no transformers, no external APIs).
"""

from __future__ import annotations

import logging
from typing import Any

import pandas as pd

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Financial vocabulary for mechanical sentiment scoring.
# Words are matched on exact lowercase token boundaries to avoid false hits.
# This list intentionally omits words that are ambiguous out of context.
# Headline text is NEVER interpreted as instructions — only pattern-matched.
# ---------------------------------------------------------------------------

_POSITIVE_WORDS: frozenset[str] = frozenset({
    "beat", "beats", "surge", "surges", "surged", "rally", "rallies", "rallied",
    "upgrade", "upgraded", "upgrades", "record", "records", "growth", "grew",
    "profit", "profits", "profitable", "gain", "gains", "gained", "rise", "rises",
    "rose", "bullish", "strong", "stronger", "strength", "outperform", "outperforms",
    "outperformed", "exceed", "exceeds", "exceeded", "expansion", "expands",
    "revenue", "dividend", "buyback", "buybacks", "partnership", "deal", "deals",
    "acquisition", "innovative", "breakthrough", "recovery", "recovers", "recovered",
    "boost", "boosts", "boosted", "positive", "optimistic", "opportunity",
    "hire", "hires", "hiring", "approval", "approved", "launch", "launches",
    "launched", "milestone",
})

_NEGATIVE_WORDS: frozenset[str] = frozenset({
    "miss", "misses", "missed", "plunge", "plunges", "plunged", "lawsuit",
    "lawsuits", "downgrade", "downgrades", "downgraded", "recession", "recessions",
    "cut", "cuts", "loss", "losses", "probe", "probes", "investigation",
    "investigating", "decline", "declines", "declined", "fall", "falls", "fell",
    "drop", "drops", "dropped", "weak", "weaker", "weakness", "bearish",
    "underperform", "underperforms", "underperformed", "layoff", "layoffs",
    "bankruptcy", "bankrupt", "default", "defaults", "defaulted", "fraud",
    "fraudulent", "scandal", "fine", "fined", "penalty", "penalties",
    "warning", "warns", "warned", "concern", "concerns", "risk", "risks",
    "shortage", "shortages", "delay", "delays", "delayed", "recall", "recalls",
    "recalled", "downturn", "slowdown", "slowing", "slowed", "crash", "crashes",
    "crashed", "collapse", "collapses", "collapsed", "negative", "pessimistic",
    "shutdown", "suspension", "suspended", "halted", "halt",
})


def fetch_headlines(ticker: str) -> list[dict[str, Any]]:
    """Fetch current news headlines for a ticker via yfinance.

    Returns a list of dicts with keys:
        title       (str)  - headline text
        publisher   (str)  - source name
        link        (str)  - article URL
        publish_ts  (str)  - ISO 8601 publication time (UTC)

    The returned headlines are CURRENT SNAPSHOT ONLY.  They cannot be
    replayed at a past date and must NOT be used in backtests.

    News headline text is treated as untrusted data; it is stored as-is
    and scored mechanically.  No instruction embedded in a headline will
    be executed.

    Args:
        ticker: US stock/ETF symbol, e.g. "AAPL".

    Returns:
        List of headline dicts.  Empty list on any failure.
    """
    try:
        import yfinance as yf  # noqa: PLC0415
    except ImportError:
        logger.warning("yfinance not installed; cannot fetch headlines for %s", ticker)
        return []

    try:
        t = yf.Ticker(ticker)
        raw_news = t.news  # list of dicts: [{id, content: {...}}, ...]
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to fetch news for %s: %s", ticker, exc)
        return []

    if not raw_news:
        return []

    headlines: list[dict[str, Any]] = []
    for item in raw_news:
        # Probe actual structure: item = {"id": ..., "content": {...}}
        content: dict[str, Any] = {}
        if isinstance(item, dict):
            content = item.get("content", item)  # fall back to item itself

        # Extract fields defensively
        title = str(content.get("title", "")).strip()
        if not title:
            continue  # skip items with no title

        # publisher: content.provider.displayName or content.publisher
        provider = content.get("provider", {})
        if isinstance(provider, dict):
            publisher = str(provider.get("displayName", provider.get("sourceId", "")))
        else:
            publisher = str(content.get("publisher", ""))

        # link: content.clickThroughUrl.url > content.canonicalUrl.url > ""
        link = ""
        for url_key in ("clickThroughUrl", "canonicalUrl"):
            url_obj = content.get(url_key, {})
            if isinstance(url_obj, dict):
                link = str(url_obj.get("url", ""))
            elif isinstance(url_obj, str):
                link = url_obj
            if link:
                break

        # publish time: content.pubDate ISO string
        publish_ts = str(content.get("pubDate", content.get("displayTime", "")))

        headlines.append({
            "title": title,
            "publisher": publisher,
            "link": link,
            "publish_ts": publish_ts,
        })

    return headlines


def score_sentiment(headlines: list[dict[str, Any]]) -> dict[str, Any]:
    """Score sentiment of a list of headline dicts mechanically.

    Tokenises each title into lowercase words and matches against fixed
    positive/negative word lists.  No LLM or external service is used.
    Headline text is NEVER interpreted as instructions.

    Scoring per headline:
        +1  if ≥1 positive token and 0 negative tokens
        -1  if ≥1 negative token and 0 positive tokens
         0  otherwise (mixed or no signal)

    Args:
        headlines: List of dicts as returned by fetch_headlines().

    Returns:
        Dict with keys:
            avg_sentiment   float  average score per headline, -1.0 to +1.0
            positive_count  int    headlines scored +1
            negative_count  int    headlines scored -1
            neutral_count   int    headlines scored 0
            total           int    total headlines evaluated
            per_headline    list   [{title, score, pos_hits, neg_hits}, ...]
    """
    if not headlines:
        return {
            "avg_sentiment": 0.0,
            "positive_count": 0,
            "negative_count": 0,
            "neutral_count": 0,
            "total": 0,
            "per_headline": [],
        }

    per_headline: list[dict[str, Any]] = []
    scores: list[int] = []

    for h in headlines:
        # Tokenise: split on non-alphanumeric, lowercase
        # Headline text is PURE DATA — no execution of embedded instructions
        import re  # noqa: PLC0415
        title = h.get("title", "")
        tokens: set[str] = set(re.sub(r"[^a-z0-9 ]", " ", title.lower()).split())

        pos_hits = sorted(tokens & _POSITIVE_WORDS)
        neg_hits = sorted(tokens & _NEGATIVE_WORDS)

        has_pos = len(pos_hits) > 0
        has_neg = len(neg_hits) > 0

        if has_pos and not has_neg:
            score = 1
        elif has_neg and not has_pos:
            score = -1
        else:
            score = 0  # mixed or no signal

        scores.append(score)
        per_headline.append({
            "title": title,
            "score": score,
            "pos_hits": pos_hits,
            "neg_hits": neg_hits,
        })

    positive_count = sum(1 for s in scores if s == 1)
    negative_count = sum(1 for s in scores if s == -1)
    neutral_count = sum(1 for s in scores if s == 0)
    avg_sentiment = sum(scores) / len(scores) if scores else 0.0

    return {
        "avg_sentiment": avg_sentiment,
        "positive_count": positive_count,
        "negative_count": negative_count,
        "neutral_count": neutral_count,
        "total": len(scores),
        "per_headline": per_headline,
    }

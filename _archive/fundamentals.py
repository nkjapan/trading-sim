"""Fundamental analysis module for trading-sim.

SAFETY NOTICE: This module is for simulation/screening purposes ONLY.
It fetches current market data snapshots via yfinance and never places real orders.
No broker/exchange API is imported, connected to, or called.

IMPORTANT DATA LIMITATION:
    yfinance Ticker.info returns CURRENT SNAPSHOT data only (today's PE, PB, etc.).
    Ticker.financials / .balance_sheet / .cashflow provide ~5 annual years.
    Historical point-in-time data is NOT available from free sources.
    Therefore:
        - Fundamental SCREENING reflects today's snapshot, NOT a historical backtest.
        - Look-ahead bias / point-in-time bias cannot be avoided with this data.
        - This module is suitable for CURRENT STOCK SCREENING only.
        - Do not interpret screening results as backtested trading signals.
"""

from __future__ import annotations

import math
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd


# ---------------------------------------------------------------------------
# Public fetch function
# ---------------------------------------------------------------------------

def fetch_fundamentals(ticker: str) -> Dict[str, Any]:
    """Fetch fundamental data for a single ticker via yfinance Ticker.info.

    Returns a normalized dict. Missing/unavailable fields are np.nan.
    Network failures return a partial dict with ``error`` set.

    Real field names confirmed via probe on 2026-06-14:
        trailingPE, forwardPE, priceToBook, returnOnEquity, returnOnAssets,
        debtToEquity, revenueGrowth, earningsGrowth, freeCashflow,
        dividendYield, marketCap, profitMargins, currentRatio, pegRatio,
        enterpriseToEbitda, trailingEps, bookValue, currentPrice, sharesOutstanding

    Args:
        ticker: US stock/ETF symbol, e.g. "AAPL".

    Returns:
        Dict with keys: ticker, pe, forward_pe, pb, roe, roa, debt_to_equity,
        revenue_growth, earnings_growth, fcf, dividend_yield, market_cap,
        profit_margin, current_ratio, peg, ev_ebitda, eps, book_value,
        price, shares_outstanding, error (bool), error_msg (str or None).
    """
    result: Dict[str, Any] = {
        "ticker": ticker,
        "pe": np.nan,
        "forward_pe": np.nan,
        "pb": np.nan,
        "roe": np.nan,
        "roa": np.nan,
        "debt_to_equity": np.nan,
        "revenue_growth": np.nan,
        "earnings_growth": np.nan,
        "fcf": np.nan,
        "dividend_yield": np.nan,
        "market_cap": np.nan,
        "profit_margin": np.nan,
        "current_ratio": np.nan,
        "peg": np.nan,
        "ev_ebitda": np.nan,
        "eps": np.nan,
        "book_value": np.nan,
        "price": np.nan,
        "shares_outstanding": np.nan,
        "error": False,
        "error_msg": None,
    }

    try:
        import yfinance as yf
    except ImportError as exc:
        result["error"] = True
        result["error_msg"] = f"yfinance not installed: {exc}"
        return result

    try:
        t = yf.Ticker(ticker)
        info = t.info or {}
    except Exception as exc:  # noqa: BLE001
        result["error"] = True
        result["error_msg"] = f"yfinance fetch failed for {ticker}: {exc}"
        return result

    if not info or info.get("quoteType") is None:
        result["error"] = True
        result["error_msg"] = f"Empty or invalid info for {ticker}"
        return result

    def _get(key: str) -> float:
        v = info.get(key)
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return np.nan
        try:
            return float(v)
        except (TypeError, ValueError):
            return np.nan

    result["pe"] = _get("trailingPE")
    result["forward_pe"] = _get("forwardPE")
    result["pb"] = _get("priceToBook")
    result["roe"] = _get("returnOnEquity")
    result["roa"] = _get("returnOnAssets")
    result["debt_to_equity"] = _get("debtToEquity")
    result["revenue_growth"] = _get("revenueGrowth")
    result["earnings_growth"] = _get("earningsGrowth")
    result["fcf"] = _get("freeCashflow")
    result["dividend_yield"] = _get("dividendYield")
    result["market_cap"] = _get("marketCap")
    result["profit_margin"] = _get("profitMargins")
    result["current_ratio"] = _get("currentRatio")
    result["peg"] = _get("pegRatio")
    result["ev_ebitda"] = _get("enterpriseToEbitda")
    result["eps"] = _get("trailingEps")
    result["book_value"] = _get("bookValue")
    result["price"] = _get("currentPrice") or _get("regularMarketPrice") or _get("previousClose")
    result["shares_outstanding"] = _get("sharesOutstanding") or _get("impliedSharesOutstanding")

    return result


# ---------------------------------------------------------------------------
# Graham score
# ---------------------------------------------------------------------------

def graham_score(f: Dict[str, Any]) -> Dict[str, Any]:
    """Benjamin Graham defensive investor criteria (simplified).

    Criteria checked (each worth 1 point if passed):
        1. PE < 15
        2. PB < 1.5
        3. PE * PB < 22.5
        4. D/E <= 1  (debtToEquity in yfinance is in %, so /100 to get ratio)
        5. current_ratio >= 1.5
        6. Positive EPS (no losses)
        7. Graham Number > current price (price < sqrt(22.5 * EPS * BookValue))

    Graham Number = sqrt(22.5 * EPS * BookValue)
    Margin of safety: price <= graham_number

    NOTE: yfinance debtToEquity is reported as a percentage (e.g. 79.5 means 79.5%
    = 0.795 ratio). This function divides by 100 for the D/E <= 1 check.

    Returns:
        Dict with: score (float 0–1), criteria_passed (int), criteria_possible (int),
        graham_number, margin_of_safety_pct, criteria_detail (dict of each check).
    """
    pe = f.get("pe", np.nan)
    pb = f.get("pb", np.nan)
    # yfinance debtToEquity is in percent (e.g., 79.5 = 79.5%), divide by 100
    de_raw = f.get("debt_to_equity", np.nan)
    de = de_raw / 100.0 if not _isnan(de_raw) else np.nan
    cr = f.get("current_ratio", np.nan)
    eps = f.get("eps", np.nan)
    bv = f.get("book_value", np.nan)
    price = f.get("price", np.nan)

    criteria: Dict[str, Optional[bool]] = {}
    possible = 0
    passed = 0

    def _check(name: str, condition: Optional[bool]) -> None:
        nonlocal possible, passed
        criteria[name] = condition
        if condition is not None:
            possible += 1
            if condition:
                passed += 1

    _check("pe_lt_15", (not _isnan(pe)) and (pe > 0) and (pe < 15))
    _check("pb_lt_1_5", (not _isnan(pb)) and (pb > 0) and (pb < 1.5))
    _check(
        "pe_times_pb_lt_22_5",
        (not _isnan(pe)) and (not _isnan(pb)) and (pe > 0) and (pb > 0) and (pe * pb < 22.5),
    )
    _check("de_le_1", (not _isnan(de)) and (de <= 1.0))
    _check("current_ratio_ge_1_5", (not _isnan(cr)) and (cr >= 1.5))
    _check("positive_eps", (not _isnan(eps)) and (eps > 0))

    # Graham Number
    graham_number = np.nan
    margin_of_safety = np.nan
    if not _isnan(eps) and not _isnan(bv) and eps > 0 and bv > 0:
        graham_number = math.sqrt(22.5 * eps * bv)
        if not _isnan(price) and price > 0:
            margin_of_safety = (graham_number - price) / price * 100.0
            _check("price_below_graham_number", price <= graham_number)
        else:
            _check("price_below_graham_number", None)
    else:
        _check("price_below_graham_number", None)

    score = passed / possible if possible > 0 else np.nan

    return {
        "score": score,
        "criteria_passed": passed,
        "criteria_possible": possible,
        "graham_number": graham_number,
        "margin_of_safety_pct": margin_of_safety,
        "criteria_detail": criteria,
    }


# ---------------------------------------------------------------------------
# Magic Formula (Greenblatt)
# ---------------------------------------------------------------------------

def magic_formula(f: Dict[str, Any]) -> Dict[str, Any]:
    """Joel Greenblatt's Magic Formula raw values for cross-sectional ranking.

    Returns earnings_yield and roic (or proxies) for use in universe-wide ranking.
    Ranking across the universe is done in screen.py.

    Earnings Yield = EBIT / Enterprise Value
        → If EBIT/EV unavailable, falls back to 1/PE (earnings yield from trailing PE).
    ROIC = EBIT / (Net Working Capital + Net Fixed Assets)
        → Since yfinance.info doesn't give net working capital directly,
           we fall back to ROA or ROE as a proxy.

    Returns:
        Dict with: earnings_yield, roic, earnings_yield_proxy (bool), roic_proxy (bool),
        earnings_yield_method (str), roic_method (str).

    NOTE: Ranking should be done across all tickers in screen.py, not here.
          Lower combined rank = better Magic Formula stock.
    """
    ev_ebitda = f.get("ev_ebitda", np.nan)
    pe = f.get("pe", np.nan)
    roa = f.get("roa", np.nan)
    roe = f.get("roe", np.nan)

    # Earnings Yield: prefer 1/ev_ebitda as proxy for EBIT/EV
    # (True EBIT/EV not directly in .info; enterpriseToEbitda ≈ EV/EBITDA)
    earnings_yield = np.nan
    ey_method = "unavailable"
    ey_proxy = False

    if not _isnan(ev_ebitda) and ev_ebitda > 0:
        earnings_yield = 1.0 / ev_ebitda  # EV/EBITDA inverse ≈ EBITDA/EV
        ey_method = "1/ev_ebitda (EBITDA/EV proxy)"
        ey_proxy = True
    elif not _isnan(pe) and pe > 0:
        earnings_yield = 1.0 / pe
        ey_method = "1/pe (trailing earnings yield proxy)"
        ey_proxy = True

    # ROIC proxy
    roic = np.nan
    roic_method = "unavailable"
    roic_proxy = False

    if not _isnan(roa) and roa > 0:
        roic = roa
        roic_method = "roa (proxy)"
        roic_proxy = True
    elif not _isnan(roe) and roe > 0:
        roic = roe
        roic_method = "roe (proxy)"
        roic_proxy = True

    return {
        "earnings_yield": earnings_yield,
        "roic": roic,
        "earnings_yield_proxy": ey_proxy,
        "roic_proxy": roic_proxy,
        "earnings_yield_method": ey_method,
        "roic_method": roic_method,
    }


# ---------------------------------------------------------------------------
# Piotroski F-Score
# ---------------------------------------------------------------------------

def piotroski_f_score(ticker: str) -> Dict[str, Any]:
    """Joseph Piotroski's 9-point F-Score.

    Profitability (4 points):
        F1: ROA > 0  (Net Income / Total Assets, most recent year)
        F2: OCF > 0  (Operating Cash Flow, most recent year)
        F3: ROA improved YoY
        F4: OCF > Net Income  (accruals quality; OCF > Net Income)

    Leverage/Liquidity (3 points):
        F5: Long-term debt ratio decreased YoY  (LT Debt / Total Assets)
        F6: Current ratio improved YoY
        F7: No new shares issued YoY  (Share Issued did not increase)

    Operating Efficiency (2 points):
        F8: Gross margin improved YoY  (Gross Profit / Total Revenue)
        F9: Asset turnover improved YoY  (Total Revenue / Total Assets)

    Real field names (confirmed via probe):
        financials: 'Net Income', 'Gross Profit', 'Total Revenue', 'Operating Income'
        balance_sheet: 'Total Assets', 'Long Term Debt', 'Current Assets',
                       'Current Liabilities', 'Share Issued'
        cashflow: 'Operating Cash Flow'

    Returns:
        Dict with: f_score (int), criteria_detail (dict), criteria_computed (int),
        error (bool), error_msg (str or None).
    """
    result: Dict[str, Any] = {
        "f_score": np.nan,
        "criteria_detail": {},
        "criteria_computed": 0,
        "error": False,
        "error_msg": None,
    }

    try:
        import yfinance as yf
    except ImportError as exc:
        result["error"] = True
        result["error_msg"] = str(exc)
        return result

    try:
        t = yf.Ticker(ticker)
        fin = t.financials
        bs = t.balance_sheet
        cf = t.cashflow
    except Exception as exc:  # noqa: BLE001
        result["error"] = True
        result["error_msg"] = f"yfinance fetch failed: {exc}"
        return result

    criteria: Dict[str, Optional[bool]] = {}
    f_score = 0
    computed = 0

    def _row(df: pd.DataFrame, name: str) -> pd.Series:
        if df is None or df.empty or name not in df.index:
            return pd.Series(dtype=float)
        return df.loc[name].dropna().sort_index(ascending=False)

    def _add(name: str, value: Optional[bool]) -> None:
        nonlocal f_score, computed
        criteria[name] = value
        if value is not None:
            computed += 1
            if value:
                f_score += 1

    # --- Data extraction ---
    net_income = _row(fin, "Net Income")
    total_assets = _row(bs, "Total Assets")
    ocf = _row(cf, "Operating Cash Flow")
    lt_debt = _row(bs, "Long Term Debt")
    current_assets = _row(bs, "Current Assets")
    current_liabilities = _row(bs, "Current Liabilities")
    shares_issued = _row(bs, "Share Issued")
    gross_profit = _row(fin, "Gross Profit")
    total_revenue = _row(fin, "Total Revenue")

    # Helper: get value at year 0 (most recent) and year 1 (prior year)
    def _y(s: pd.Series, year: int) -> float:
        if len(s) > year:
            v = s.iloc[year]
            return float(v) if not pd.isna(v) else np.nan
        return np.nan

    ta0 = _y(total_assets, 0)
    ta1 = _y(total_assets, 1)
    ni0 = _y(net_income, 0)
    ocf0 = _y(ocf, 0)
    ltd0 = _y(lt_debt, 0)
    ltd1 = _y(lt_debt, 1)
    ca0 = _y(current_assets, 0)
    ca1 = _y(current_assets, 1)
    cl0 = _y(current_liabilities, 0)
    cl1 = _y(current_liabilities, 1)
    sh0 = _y(shares_issued, 0)
    sh1 = _y(shares_issued, 1)
    gp0 = _y(gross_profit, 0)
    gp1 = _y(gross_profit, 1)
    rev0 = _y(total_revenue, 0)
    rev1 = _y(total_revenue, 1)
    ni1 = _y(net_income, 1)

    # F1: ROA > 0
    roa0 = ni0 / ta0 if not _isnan(ni0) and not _isnan(ta0) and ta0 != 0 else np.nan
    _add("F1_roa_positive", _gt(roa0, 0))

    # F2: OCF > 0
    _add("F2_ocf_positive", _gt(ocf0, 0))

    # F3: ROA improved
    roa1 = ni1 / ta1 if not _isnan(ni1) and not _isnan(ta1) and ta1 != 0 else np.nan
    if not _isnan(roa0) and not _isnan(roa1):
        _add("F3_roa_improving", roa0 > roa1)
    else:
        _add("F3_roa_improving", None)

    # F4: OCF > Net Income (accrual quality)
    if not _isnan(ocf0) and not _isnan(ni0):
        _add("F4_ocf_gt_net_income", ocf0 > ni0)
    else:
        _add("F4_ocf_gt_net_income", None)

    # F5: LT debt ratio decreased
    ltdr0 = ltd0 / ta0 if not _isnan(ltd0) and not _isnan(ta0) and ta0 != 0 else np.nan
    ltdr1 = ltd1 / ta1 if not _isnan(ltd1) and not _isnan(ta1) and ta1 != 0 else np.nan
    if not _isnan(ltdr0) and not _isnan(ltdr1):
        _add("F5_lt_debt_ratio_decreased", ltdr0 < ltdr1)
    else:
        _add("F5_lt_debt_ratio_decreased", None)

    # F6: Current ratio improved
    cr0 = ca0 / cl0 if not _isnan(ca0) and not _isnan(cl0) and cl0 != 0 else np.nan
    cr1 = ca1 / cl1 if not _isnan(ca1) and not _isnan(cl1) and cl1 != 0 else np.nan
    if not _isnan(cr0) and not _isnan(cr1):
        _add("F6_current_ratio_improved", cr0 > cr1)
    else:
        _add("F6_current_ratio_improved", None)

    # F7: No new shares issued (Share Issued should not have increased)
    if not _isnan(sh0) and not _isnan(sh1):
        _add("F7_no_dilution", sh0 <= sh1)  # sh0 is more recent; non-increasing = good
    else:
        _add("F7_no_dilution", None)

    # F8: Gross margin improved
    gm0 = gp0 / rev0 if not _isnan(gp0) and not _isnan(rev0) and rev0 != 0 else np.nan
    gm1 = gp1 / rev1 if not _isnan(gp1) and not _isnan(rev1) and rev1 != 0 else np.nan
    if not _isnan(gm0) and not _isnan(gm1):
        _add("F8_gross_margin_improved", gm0 > gm1)
    else:
        _add("F8_gross_margin_improved", None)

    # F9: Asset turnover improved
    at0 = rev0 / ta0 if not _isnan(rev0) and not _isnan(ta0) and ta0 != 0 else np.nan
    at1 = rev1 / ta1 if not _isnan(rev1) and not _isnan(ta1) and ta1 != 0 else np.nan
    if not _isnan(at0) and not _isnan(at1):
        _add("F9_asset_turnover_improved", at0 > at1)
    else:
        _add("F9_asset_turnover_improved", None)

    result["f_score"] = f_score
    result["criteria_detail"] = criteria
    result["criteria_computed"] = computed
    return result


# ---------------------------------------------------------------------------
# Value-Quality Composite
# ---------------------------------------------------------------------------

def value_quality_composite(f: Dict[str, Any]) -> Dict[str, Any]:
    """Simple value + quality composite score (0.0–1.0 each).

    Value score (lower PE/PB/PEG = more value, scaled 0–1):
        Derived from PE, PB, FCF yield, PEG. Lower multiples → higher score.
        Each metric is capped/clamped to a reasonable range then inverted.

    Quality score (higher ROE/ROA/profit_margin/current_ratio = higher quality):
        Simple average of normalized sub-scores.

    Returns:
        Dict with: value_score, quality_score, composite_score,
        value_inputs, quality_inputs.
    """
    pe = f.get("pe", np.nan)
    pb = f.get("pb", np.nan)
    peg = f.get("peg", np.nan)
    roe = f.get("roe", np.nan)
    roa = f.get("roa", np.nan)
    pm = f.get("profit_margin", np.nan)
    cr = f.get("current_ratio", np.nan)
    fcf = f.get("fcf", np.nan)
    mc = f.get("market_cap", np.nan)

    # FCF yield = FCF / market_cap
    fcf_yield = np.nan
    if not _isnan(fcf) and not _isnan(mc) and mc > 0:
        fcf_yield = fcf / mc

    # Value sub-scores (higher = cheaper)
    def _invert_cap(v: float, low: float, high: float) -> float:
        """Invert and normalize to [0,1]: v<=low→1.0, v>=high→0.0."""
        if _isnan(v) or v <= 0:
            return np.nan
        clamped = max(low, min(high, v))
        return 1.0 - (clamped - low) / (high - low)

    vs_pe = _invert_cap(pe, 5.0, 40.0) if not _isnan(pe) and pe > 0 else np.nan
    vs_pb = _invert_cap(pb, 0.5, 5.0) if not _isnan(pb) and pb > 0 else np.nan
    vs_peg = _invert_cap(peg, 0.5, 3.0) if not _isnan(peg) and peg > 0 else np.nan
    vs_fcf = min(max(fcf_yield, 0.0), 0.15) / 0.15 if not _isnan(fcf_yield) and fcf_yield > 0 else np.nan

    value_inputs = {"pe_score": vs_pe, "pb_score": vs_pb, "peg_score": vs_peg, "fcf_yield_score": vs_fcf}
    value_score = _nanmean([vs_pe, vs_pb, vs_peg, vs_fcf])

    # Quality sub-scores
    qs_roe = min(max(roe, 0.0), 0.5) / 0.5 if not _isnan(roe) else np.nan
    qs_roa = min(max(roa, 0.0), 0.3) / 0.3 if not _isnan(roa) else np.nan
    qs_pm = min(max(pm, 0.0), 0.4) / 0.4 if not _isnan(pm) else np.nan
    qs_cr = min(max(cr - 1.0, 0.0), 2.0) / 2.0 if not _isnan(cr) else np.nan

    quality_inputs = {"roe_score": qs_roe, "roa_score": qs_roa, "pm_score": qs_pm, "cr_score": qs_cr}
    quality_score = _nanmean([qs_roe, qs_roa, qs_pm, qs_cr])

    composite = _nanmean([value_score, quality_score])

    return {
        "value_score": value_score,
        "quality_score": quality_score,
        "composite_score": composite,
        "value_inputs": value_inputs,
        "quality_inputs": quality_inputs,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _isnan(v: Any) -> bool:
    try:
        return math.isnan(float(v))
    except (TypeError, ValueError):
        return True


def _gt(v: Any, threshold: float) -> Optional[bool]:
    if _isnan(v):
        return None
    return float(v) > threshold


def _nanmean(vals: list) -> float:
    clean = [v for v in vals if not _isnan(v)]
    return float(np.mean(clean)) if clean else np.nan

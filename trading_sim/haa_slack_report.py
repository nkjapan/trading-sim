"""HAA live paper-trading — daily Slack performance report.

SAFETY NOTICE: Read-only with respect to trading. Loads the local virtual
portfolio JSON written by ``haa_papertrade``, formats a summary, and POSTs it to
a Slack Incoming Webhook. Never connects to a broker, never places orders.

The webhook URL is a secret and is NEVER read from the git repo. It is taken
from (in priority order):
  1. ``--webhook`` CLI argument
  2. ``HAA_SLACK_WEBHOOK`` environment variable
  3. a local file (default ``~/.config/haa/slack_webhook.txt``, perms 600)

Usage (on the VM, via cron):
    python -m trading_sim.haa_slack_report
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

from trading_sim.config import load_yaml_config

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WEBHOOK_FILE = Path.home() / ".config" / "haa" / "slack_webhook.txt"
DEFAULT_BASELINE_FILE = Path.home() / ".config" / "haa" / "live_baseline.json"


def _load_baseline() -> Optional[Dict[str, Any]]:
    """Read the go-live baseline {equity, timestamp} recorded at deployment.

    This separates genuine live paper-trading performance (since go-live) from
    the warmup backfill (a backtest over historical data) that the engine
    reconstructs on first run. Without it we must NOT present the backfilled
    inception figure as live performance.
    """
    for path in (DEFAULT_BASELINE_FILE, PROJECT_ROOT / "configs" / "live_baseline.json"):
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
    return None


def _resolve_state_path(config: Dict[str, Any]) -> Path:
    raw = config.get("state_path", "examples/haa_papertrade_state.json")
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def _resolve_webhook(arg_webhook: Optional[str]) -> Optional[str]:
    if arg_webhook:
        return arg_webhook.strip()
    env = os.environ.get("HAA_SLACK_WEBHOOK")
    if env:
        return env.strip()
    if DEFAULT_WEBHOOK_FILE.exists():
        return DEFAULT_WEBHOOK_FILE.read_text(encoding="utf-8").strip()
    return None


def _max_drawdown(equities: list) -> float:
    peak = float("-inf")
    mdd = 0.0
    for e in equities:
        peak = max(peak, e)
        if peak > 0:
            mdd = min(mdd, e / peak - 1.0)
    return mdd


def build_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    """Compute the performance summary fields from the saved state."""
    portfolio = state["portfolio"]
    curve = portfolio.get("equity_curve", [])
    if not curve:
        return {"empty": True}

    equities = [float(p["equity"]) for p in curve]
    start_eq = float(state.get("initial_cash", equities[0]))
    latest = curve[-1]
    cur_eq = float(latest["equity"])

    total_ret = (cur_eq / start_eq - 1.0) * 100.0 if start_eq else 0.0
    day_ret = (
        (equities[-1] / equities[-2] - 1.0) * 100.0
        if len(equities) >= 2 and equities[-2]
        else 0.0
    )
    mdd = _max_drawdown(equities) * 100.0
    peak = max(equities)
    cur_dd = (cur_eq / peak - 1.0) * 100.0 if peak > 0 else 0.0

    holdings = []
    for sym, data in latest.get("symbol_data", {}).items():
        qty = float(data.get("quantity", 0.0))
        if abs(qty) < 1e-9:
            continue
        holdings.append((sym, float(data.get("weight", 0.0)), float(data.get("market_value", 0.0))))
    holdings.sort(key=lambda x: -x[1])

    # Honest live-vs-backtest separation. The inception figure includes the
    # warmup backfill (a backtest), so it is NOT live performance. If a go-live
    # baseline exists, report the genuine since-go-live return separately.
    baseline = _load_baseline()
    live_return_pct: Optional[float] = None
    live_since: Optional[str] = None
    if baseline and float(baseline.get("equity", 0)) > 0:
        live_return_pct = (cur_eq / float(baseline["equity"]) - 1.0) * 100.0
        live_since = str(baseline.get("timestamp", ""))[:10]

    return {
        "empty": False,
        "equity": cur_eq,
        "cash": float(latest["cash"]),
        "leverage": float(state.get("leverage", 1.0)),
        "day_return_pct": day_ret,
        "backtest_return_pct": total_ret,  # warmup backfill = backtest, NOT live
        "live_return_pct": live_return_pct,
        "live_since": live_since,
        "max_dd_pct": mdd,
        "current_dd_pct": cur_dd,
        "regime": state.get("current_regime", "n/a"),
        "last_rebalance_month": state.get("last_rebalance_month", "n/a"),
        "trades": len(portfolio.get("trade_history", [])),
        "as_of": latest["timestamp"],
        "holdings": holdings,
    }


def format_slack_message(s: Dict[str, Any]) -> Dict[str, Any]:
    """Build a Slack message payload (mrkdwn)."""
    if s.get("empty"):
        return {"text": "⚠️ HAA live: まだバー未処理（state空）。"}

    arrow = "🟢" if s["day_return_pct"] >= 0 else "🔴"
    regime_emoji = "🟢" if str(s["regime"]).upper() == "RISK-ON" else "🛡️"
    holdings_lines = " / ".join(f"{sym} {w*100:.0f}%" for sym, w, _ in s["holdings"]) or "全て現金"

    # Live performance line — only present if a go-live baseline exists.
    if s.get("live_return_pct") is not None:
        live_line = f"・ライブ稼働来（{s['live_since']}〜）: {s['live_return_pct']:+.2f}%\n"
    else:
        live_line = "・ライブ稼働来: 計測開始直後（ベースライン記録待ち）\n"

    text = (
        f"*📈 HAA ペーパー運用レポート（{s['as_of'][:10]}）*\n"
        f"_シミュレーション・実発注なし／実資金ではありません_\n"
        f"{arrow} *本日: {s['day_return_pct']:+.2f}%*\n"
        f"{live_line}"
        f"・レジーム: {regime_emoji} {s['regime']}  / 直近リバランス: {s['last_rebalance_month']}\n"
        f"・現在の配分（{len(s['holdings'])}銘柄）: {holdings_lines}\n"
        f"・仮想評価額: ${s['equity']:,.0f}（レバ{s['leverage']:.1f}x）\n"
        f"_※参考: 戦略のバックテスト実績（warmup期間含む・ライブ実績ではない） {s['backtest_return_pct']:+.1f}% / 最大DD {s['max_dd_pct']:.1f}%_"
    )
    return {"text": text}


def post_to_slack(webhook: str, payload: Dict[str, Any]) -> int:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Post HAA daily performance to Slack (read-only).")
    parser.add_argument("--config", type=Path, default=PROJECT_ROOT / "configs" / "haa_balanced_growth_lev.yaml")
    parser.add_argument("--state", type=Path, default=None, help="Explicit state JSON path.")
    parser.add_argument("--webhook", type=str, default=None, help="Slack webhook URL (else env/file).")
    parser.add_argument("--dry-run", action="store_true", help="Print the message instead of posting.")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.state is not None:
        state_path = args.state
    else:
        config = load_yaml_config(args.config)
        state_path = _resolve_state_path(config)
    if not state_path.exists():
        print(f"No state file at {state_path}. Run haa_papertrade first.")
        return

    state = json.loads(Path(state_path).read_text(encoding="utf-8"))
    summary = build_summary(state)
    payload = format_slack_message(summary)

    if args.dry_run:
        print(payload["text"])
        return

    webhook = _resolve_webhook(args.webhook)
    if not webhook:
        print(
            "No Slack webhook configured. Set HAA_SLACK_WEBHOOK env, pass --webhook, "
            f"or write the URL to {DEFAULT_WEBHOOK_FILE}."
        )
        return
    status = post_to_slack(webhook, payload)
    print(f"Posted to Slack (HTTP {status}).")


if __name__ == "__main__":
    main()

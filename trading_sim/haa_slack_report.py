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

    return {
        "empty": False,
        "equity": cur_eq,
        "cash": float(latest["cash"]),
        "leverage": float(state.get("leverage", 1.0)),
        "day_return_pct": day_ret,
        "total_return_pct": total_ret,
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
    holdings_lines = "\n".join(
        f"   • {sym}  {w*100:.0f}%" for sym, w, _ in s["holdings"]
    ) or "   • (全て現金)"

    text = (
        f"*📈 HAA 運用レポート（{s['as_of'][:10]}）*  _シミュレーション／実発注なし_\n"
        f"{arrow} *当日リターン: {s['day_return_pct']:+.2f}%*\n"
        f"・評価額: ${s['equity']:,.0f}（レバ{s['leverage']:.1f}x）\n"
        f"・インセプション来: {s['total_return_pct']:+.1f}%\n"
        f"・最大DD: {s['max_dd_pct']:.1f}%  / 現在DD: {s['current_dd_pct']:.1f}%\n"
        f"・レジーム: {regime_emoji} {s['regime']}  / 直近リバランス: {s['last_rebalance_month']}\n"
        f"・保有（{len(s['holdings'])}銘柄）:\n{holdings_lines}"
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

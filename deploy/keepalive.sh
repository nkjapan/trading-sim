#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# keepalive.sh — Oracle Cloud VM アイドル回収対策（任意）
#
# 【用途】
#   Oracle Always Free VMは7日間のCPU使用率(95%ile)が20%未満だと
#   「遊休」と判定され、最悪回収される場合があります。
#   portfolio_papertrade は低負荷なので、このスクリプトで定期的に
#   軽い計算を走らせてCPU使用率を底上げします。
#
# 【設計方針】
#   - 1時間に1回、約10秒だけCPU計算を実行する
#   - openssl speed（組み込みコマンド、追加インストール不要）を使用
#   - 月間CPU時間を大幅に消費しない（1時間×10秒 ≒ 0.28%稼働率）
#
# 【使い方（任意）】
#   まず keepalive なしで運用 → 回収されるようなら有効化する。
#   有効化方法:
#     chmod +x ~/trading-sim/deploy/keepalive.sh
#     crontab -e
#     # 以下の行を追加（毎時0分に起動）:
#     0 * * * * /home/ubuntu/trading-sim/deploy/keepalive.sh >> /home/ubuntu/trading-sim/keepalive.log 2>&1
#
# 【注意】
#   - Always Free の月間CPU時間上限を意識してください（通常3,000 OCPU時間/月）
#   - このスクリプトは追加料金を発生させません（無料枠内の計算のみ）
# ---------------------------------------------------------------------------

DURATION_SECS=10  # 1回あたりの計算時間（秒）

echo "[$(date '+%Y-%m-%d %H:%M:%S')] keepalive: ${DURATION_SECS}秒間の軽量CPU計算を実行します"

# openssl speed は組み込みSSLコマンドで確実に存在する
# -seconds で実行時間を制限
openssl speed -seconds "$DURATION_SECS" aes-256-cbc 2>/dev/null | tail -1 || true

echo "[$(date '+%Y-%m-%d %H:%M:%S')] keepalive: 完了"

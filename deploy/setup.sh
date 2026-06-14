#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# setup.sh — Oracle Cloud Always Free VM セットアップスクリプト
# Ubuntu 24.04 (ARM / python3.12 同梱) 前提
# 冪等設計: 再実行しても既存の venv・設定を壊さない
# ---------------------------------------------------------------------------

REPO_DIR="$HOME/trading-sim"
SERVICE_NAME="trading-sim-papertrade"
SERVICE_FILE="trading-sim-papertrade.service"
SYSTEMD_DIR="/etc/systemd/system"

echo "=== [1/7] apt update & パッケージインストール ==="
sudo apt-get update -q
sudo apt-get install -y python3.12 python3.12-venv git

echo "=== [2/7] リポジトリ確認 ==="
if [ ! -d "$REPO_DIR" ]; then
  echo "ERROR: $REPO_DIR が存在しません。"
  echo "先にリポジトリをVMに配置してください（git clone または scp）。"
  echo "詳細は deploy/oracle-setup.md の「3. repoをVMに載せる」を参照。"
  exit 1
fi

if [ ! -f "$REPO_DIR/requirements.txt" ]; then
  echo "ERROR: $REPO_DIR/requirements.txt が見つかりません。"
  echo "リポジトリが正しく配置されているか確認してください。"
  exit 1
fi

echo "=== [3/7] venv 作成（既存ならスキップ）==="
if [ ! -d "$REPO_DIR/.venv" ]; then
  python3.12 -m venv "$REPO_DIR/.venv"
  echo "venv を作成しました: $REPO_DIR/.venv"
else
  echo "venv は既に存在します。スキップ。"
fi

echo "=== [4/7] pip アップグレード & 依存インストール ==="
"$REPO_DIR/.venv/bin/pip" install --upgrade pip -q
"$REPO_DIR/.venv/bin/pip" install -r "$REPO_DIR/requirements.txt" -q
echo "依存パッケージのインストール完了。"

echo "=== [5/7] systemd ユニットのコピー ==="
UNIT_SRC="$REPO_DIR/deploy/$SERVICE_FILE"
if [ ! -f "$UNIT_SRC" ]; then
  echo "ERROR: $UNIT_SRC が見つかりません。"
  exit 1
fi
sudo cp "$UNIT_SRC" "$SYSTEMD_DIR/$SERVICE_FILE"
echo "ユニットをコピーしました: $SYSTEMD_DIR/$SERVICE_FILE"

echo "=== [6/7] systemd daemon-reload & enable --now ==="
sudo systemctl daemon-reload
sudo systemctl enable --now "$SERVICE_NAME"
echo "サービスを有効化・起動しました。"

echo "=== [7/7] ステータス確認 ==="
sudo systemctl status "$SERVICE_NAME" --no-pager || true

echo ""
echo "==================================================================="
echo "セットアップ完了。"
echo "ログ確認: tail -f $REPO_DIR/papertrade.log"
echo "サービス再起動: sudo systemctl restart $SERVICE_NAME"
echo "サービス停止: sudo systemctl stop $SERVICE_NAME"
echo "==================================================================="

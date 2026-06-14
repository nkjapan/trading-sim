# Oracle Cloud Always Free — 24時間 papertrade 常駐手順書

## 概要と正直な注意

このガイドは `portfolio_papertrade.py` を Oracle Cloud Always Free VM で24時間常駐させるための手順です。

**土管として機能するだけです。** 今 `configs/portfolio_papertrade.yaml` に設定されている戦略は `buy_and_hold`（4資産プレースホルダ）です。これは「勝てる戦略」ではなく、「常に動き続けるインフラ」を先に用意するためのものです。勝てる戦略が見つかったら YAMLを差し替えるだけで切り替わります（手順は「6. 戦略の差し替え方」参照）。

**実発注は一切ありません。** yfinance でデータを取得し、仮想売買結果をローカル JSON に保存するだけです。外部ブローカーへの接続コードは存在しません。

---

## 0. 事前準備

### Oracle Cloud アカウント作成

1. [https://www.oracle.com/jp/cloud/free/](https://www.oracle.com/jp/cloud/free/) にアクセス
2. 「無料で始める」からアカウント登録
3. **クレジットカードの本人確認が必要**（課金は発生しない設定で進める）
4. ホームリージョンを選択（一度設定したら変更不可。Japan East（東京）または Japan West（大阪）推奨）

> **重要:** リソース作成時は必ず **"Always Free eligible"** タグ（緑色）が付いているものだけを選んでください。「Free Trial」クレジット（$300分）を使うリソースは期限後に課金されます。Always Free リソースは期限なし・無課金です。

---

## 1. VM（仮想マシン）作成

1. Oracle Cloud コンソール → 左上ハンバーガーメニュー → **「コンピュート」→「インスタンス」**
2. **「インスタンスの作成」** をクリック
3. 設定内容:

   | 項目 | 設定値 |
   |------|--------|
   | 名前 | `trading-sim-papertrade`（任意） |
   | 可用性ドメイン | デフォルト（AD-1） |
   | **シェイプ** | `VM.Standard.A1.Flex`（ARM Ampere、Always Free対象） |
   | OCPUs | 2（Always Free は最大4 OCPU/インスタンス） |
   | メモリ | 12 GB（Always Free は最大24 GB） |
   | **イメージ** | Canonical Ubuntu 24.04 |
   | ブート・ボリューム | 50 GB（Always Free は合計200 GBまで） |

4. **SSH公開鍵の登録:**

   ローカルマシン（Mac）でSSH鍵を生成:
   ```bash
   ssh-keygen -t ed25519 -C "oracle-trading-sim" -f ~/.ssh/oracle_trading_sim
   # パスフレーズは任意（設定推奨）
   ```

   公開鍵を確認してコピー:
   ```bash
   cat ~/.ssh/oracle_trading_sim.pub
   ```

   Oracle コンソールの「SSHキーの追加」で「SSHキーの貼り付け」を選び、上記の内容を貼り付ける。

5. 「作成」ボタンをクリック → プロビジョニング完了まで1〜3分待つ。

### A1在庫切れ（"Out of capacity"）エラーの回避

A1シェイプは人気のため、在庫切れになる場合があります。対処法:

- **時間帯を変える**: 早朝（日本時間5〜7時）に再試行
- **可用性ドメインを変える**: AD-1 → AD-2 → AD-3 と順番に試す
- **リージョンを変える**: 東京と大阪の両方で試す（ホームリージョン変更は不可だが、サブスクライブは可能）
- **OCPUを1に減らす**: 2→1 OCPUで試行し、作成後に変更する
- 最終手段: `VM.Standard.E2.1.Micro`（x86, 1 OCPU/1 GB, Always Free対象）を使う（ただしパフォーマンスは大幅に低下）

---

## 2. ネットワーク設定

`portfolio_papertrade` は yfinance（HTTPS/443）でデータ取得するだけです。**インバウンドポートの開放は不要**です。

必要な設定はSSH（ポート22）のみ。デフォルトのセキュリティリストで十分です。

**セキュリティリスト最小設定（確認のみ）:**
- コンソール → ネットワーキング → VCN → セキュリティリスト
- インバウンドルール: TCP/22 (SSH) のみ存在することを確認
- 余計なポートは開けない（攻撃面の最小化）

---

## 3. リポジトリをVMに載せる

VMのパブリックIPアドレスを確認（コンソールのインスタンス詳細ページ）し、SSHで接続:

```bash
ssh -i ~/.ssh/oracle_trading_sim ubuntu@<VM_PUBLIC_IP>
```

その後、以下のいずれかの方法でリポジトリを配置します。

---

### 方法(a): GitHub プライベートリポジトリ経由（推奨）

バックアップにもなるため、こちらを推奨します。

**ローカルマシン（Mac）で実施:**

```bash
cd ~/dev/trading-sim

# GitHubにプライベートリポジトリを作成（gh CLI使用）
gh repo create trading-sim --private --source=. --remote=origin --push

# または手動の場合:
# 1. GitHub.com でリポジトリ作成（private設定）
# 2. git remote add origin https://github.com/<your-username>/trading-sim.git
# 3. git push -u origin main
```

**VM上で実施:**

```bash
# GitHubへの認証設定（Personal Access Token方式）
# GitHub → Settings → Developer settings → Personal access tokens → Tokens (classic)
# 「repo」スコープのトークンを発行しておく

git clone https://<YOUR_GITHUB_TOKEN>@github.com/<your-username>/trading-sim.git ~/trading-sim
```

以降の変更をVMに反映するには:

```bash
# ローカルでコミット・プッシュ
git push origin main

# VM上でプル
cd ~/trading-sim && git pull
```

---

### 方法(b): scp で直接転送（簡易）

GitHubを使わない場合。ただしバックアップにはならない。

**ローカルマシン（Mac）で実施:**

```bash
# .venv は転送しない（VMで再作成するため）
scp -i ~/.ssh/oracle_trading_sim -r \
  --exclude='.venv' \
  --exclude='__pycache__' \
  --exclude='.git' \
  ~/dev/trading-sim \
  ubuntu@<VM_PUBLIC_IP>:~/trading-sim
```

> `scp` は `--exclude` オプションが使えない場合があります。その場合は rsync を使用:
> ```bash
> rsync -avz --exclude='.venv' --exclude='__pycache__' \
>   -e "ssh -i ~/.ssh/oracle_trading_sim" \
>   ~/dev/trading-sim/ ubuntu@<VM_PUBLIC_IP>:~/trading-sim/
> ```

---

## 4. セットアップ実行

VMにSSH接続し、セットアップスクリプトを実行:

```bash
ssh -i ~/.ssh/oracle_trading_sim ubuntu@<VM_PUBLIC_IP>

# スクリプトに実行権限を付与
chmod +x ~/trading-sim/deploy/setup.sh

# セットアップ実行（sudoパスワード不要、ubuntuはsudo権限あり）
cd ~/trading-sim && ./deploy/setup.sh
```

スクリプトが完了すると:
- Python 3.12 venv が `~/trading-sim/.venv/` に作成される
- 依存パッケージが全てインストールされる
- systemd サービスが登録・起動される
- ステータスが表示される

---

## 5. 確認・運用コマンド

### 起動確認

```bash
# サービス状態確認
sudo systemctl status trading-sim-papertrade

# ログをリアルタイムで確認
journalctl -u trading-sim-papertrade -f

# またはログファイル直接確認
tail -f ~/trading-sim/papertrade.log
```

### 停止・再起動

```bash
# 停止
sudo systemctl stop trading-sim-papertrade

# 再起動（設定変更後など）
sudo systemctl restart trading-sim-papertrade

# 自動起動の無効化（一時的に止めたい場合）
sudo systemctl disable trading-sim-papertrade
```

### OS再起動後の動作

`enable --now` で登録済みのため、VMを再起動しても自動でサービスが起動します。

```bash
# 確認方法
sudo reboot
# 再接続後
sudo systemctl status trading-sim-papertrade  # Active: active (running) となるはず
```

---

## 6. 戦略の差し替え方

### 設定ファイルを編集

```bash
# VM上で直接編集
nano ~/trading-sim/configs/portfolio_papertrade.yaml

# またはローカルで編集してGitHub経由で反映
# (ローカルで編集 → git commit → git push → VM で git pull)
```

主な変更ポイント:

```yaml
# 銘柄と配分ウェイト
symbols: [SPY, GLD, BTC-USD, TLT]
weights:
  SPY: 0.4
  GLD: 0.2
  BTC-USD: 0.2
  TLT: 0.2

# 戦略（全銘柄共通）
strategy: buy_and_hold  # buy_and_hold / sma_cross / rsi_threshold / momentum 等

# 銘柄ごとに戦略を個別設定する場合
per_symbol_strategy:
  SPY: sma_cross
  GLD: buy_and_hold

# リバランス頻度
rebalance: monthly  # none / daily / weekly / monthly
```

### サービス再起動で反映

```bash
sudo systemctl restart trading-sim-papertrade
```

### 状態ファイルについて

`examples/portfolio_papertrade_state.json`（`state_path` に設定したパス）に仮想現金・ポジション・取引履歴が保存されます。設定を変えてもこのファイルが残っていれば残高・ポジションは継続します。リセットしたい場合はファイルを削除してからサービスを再起動。

---

## 7. アイドル回収対策

### Oracleのポリシー

Oracle Always Free VMは、**7日間のCPU使用率の95パーセンタイルが20%未満**の場合、「遊休インスタンス」と判定され、停止・回収される場合があります。

`portfolio_papertrade` は低負荷（主にネットワーク待機）なので、このポリシーに引っかかる可能性があります。

### 運用方針

**まず keepalive なしで様子を見てください。** 実際に回収されるかどうかはリージョンや時期によります。回収された場合にのみ `keepalive.sh` を有効化します。

### keepalive.sh の有効化（任意）

```bash
# スクリプトに実行権限を付与
chmod +x ~/trading-sim/deploy/keepalive.sh

# crontab を編集
crontab -e

# 以下の行を追加（毎時0分に実行）:
0 * * * * /home/ubuntu/trading-sim/deploy/keepalive.sh >> /home/ubuntu/trading-sim/keepalive.log 2>&1
```

keepalive.sh は1時間に1回、約10秒だけ `openssl speed` でCPUを回します。月間のCPU追加使用は約0.28%程度で、無料枠の制限に影響しません。

---

## 8. コスト注意

### Always Free の範囲（2026年6月時点）

| リソース | Always Free 上限 |
|---------|-----------------|
| ARM A1 Compute | 最大4 OCPU / 24 GB RAM（インスタンス合計） |
| ブロック・ストレージ | 合計200 GB |
| アウトバウンド転送 | 月10 TB（yfinanceのトレードデータは数MB/日程度） |
| オブジェクト・ストレージ | 20 GB |

### 有料リソースを作らないための注意点

- シェイプ選択時に **"Always Free eligible"** が表示されていることを確認
- `VM.Standard.A1.Flex` を選び、**OCPU=2, Memory=12 GB** 以下に設定
- ロード・バランサー・データベース等は追加しない
- **「Free Trial」クレジット（$300）を消費するリソースは30日後に課金** → 避けること

### コストアラートの設定（推奨）

コンソール → 予算 → 予算の作成 → 月間 ¥1（またはUSD 0.01）で閾値アラートを設定しておくと、誤課金が即座に通知されます。

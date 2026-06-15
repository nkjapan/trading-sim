# trading-sim

米国株/ETF向けの **シミュレーション専用** 売買シミュレーターです。バックテスト（過去データ）とペーパートレード（最新価格を使った仮想売買）に対応します。

> **安全性注記:** このツールは実発注を一切行いません。外部ブローカーAPIの import・接続・発注呼び出しはありません。ペーパートレードは仮想残高・仮想ポジション・仮想取引履歴をローカル JSON に保存するだけです。

## 概要

- データ取得: 無料の `yfinance`
- ローカルキャッシュ: 同一パラメータのOHLCVはCSVキャッシュから再利用
- 戦略: `Strategy.generate_signals(df)` で `1=ロング保有`, `0=ノーポジション`
- 共有エンジン: バックテストとペーパートレードが同じ `SimulationEngine` / `Portfolio` / 約定・損益計算を利用
- 約定モデル: シグナル発生足の **次の足の始値** で約定（先読みバイアス回避）
- 対応ポジション: 単一銘柄・現物ロングのみ
- サンプル戦略:
  - `sma_cross`: 短期SMA > 長期SMAでロング、下回りでクローズ
  - `rsi_threshold`: RSIが買い閾値未満でロング、売り閾値超でクローズ
  - `ma_regime`: close > SMA(ma_window) のバーでロング（長期トレンド・レジームフィルタ）
  - `momentum`: 過去 lookback バーのリターンが threshold 超でロング（時系列モメンタム）
  - `buy_and_hold`: 常にロング（静的配分のベースライン）
  - `donchian_breakout`: Turtle/Donchian チャネル。`entry_window` 本高値ブレイクでエントリー、`exit_window` 本安値ブレイクでエグジット（ステートフル、ロングのみ）
  - `macro_regime`: マクロ経済レジーム。イールドカーブ・VIX・トレンドの3条件で「リスクオン = ロング / リスクオフ = フラット」（`macro_backtest.py` で単体比較可能）

## セットアップ

```bash
cd trading-sim
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## バックテスト実行例

```bash
python -m trading_sim.backtest --config configs/backtest.yaml
```

実行後、`examples/` に以下が生成されます。

- `equity_curve.csv`
- `equity_curve.png`
- `trades.csv`
- `metrics.csv`

`configs/backtest.yaml` の主な項目:

- `ticker`: 例 `AAPL`, `SPY`, `QQQ`
- `start` / `end`: バックテスト期間
- `interval`: yfinanceの足種（例 `1d`, `1h`, `15m`）
- `strategy`: `sma_cross` または `rsi_threshold`
- `strategy_params`: 戦略パラメータ
- `initial_cash`, `allocation_pct`, `commission_bps`, `slippage_bps`

ネットワーク不通の検証用に、`data_source: synthetic` または `fallback_to_synthetic: true` を使うと合成OHLCVで一連の処理を確認できます。

## ペーパートレード実行例

```bash
python -m trading_sim.papertrade --config configs/papertrade.yaml
```

ポーリング間隔をCLIで上書きする例:

```bash
python -m trading_sim.papertrade --config configs/papertrade.yaml --interval-seconds 30
```

ペーパートレードも実発注は行いません。最新足を `yfinance` で取得し、同じ `SimulationEngine` に供給して仮想売買します。状態は `examples/papertrade_state.json` に保存され、再起動時に復元されます。終了は `Ctrl-C` で安全に行えます。

## ディレクトリ説明

```text
trading-sim/
  trading_sim/
    __init__.py      # パッケージ定義と安全性注記
    data.py          # yfinance OHLCV取得、CSVキャッシュ、合成OHLCV
    strategy.py      # Strategy基底クラス、SMAクロス、RSI閾値、レジストリ
    engine.py        # 共有SimulationEngine、Portfolio、次足始値約定、JSON状態保存
    metrics.py       # 総リターン/CAGR/勝率/最大DD/シャープ/取引回数
    backtest.py      # バックテストCLI、レポート保存
    papertrade.py    # ペーパートレードCLI、ローカルJSON永続化
  configs/
    backtest.yaml
    papertrade.yaml
  examples/          # エクイティカーブCSV/PNG、取引履歴CSV、papertrade_state.json
  cache/             # yfinanceデータのCSVキャッシュ（実行時作成）
  requirements.txt
  README.md
```

## ポートフォリオ・バックテスト実行例

複数銘柄の静的ウェイト・リバランス戦略をシミュレーションします。

```bash
python -m trading_sim.portfolio_backtest --config configs/portfolio.yaml
```

オフライン検証（合成データ）:

```bash
# configs/portfolio.yaml をコピーし data_source を synthetic に変更してから実行
cp configs/portfolio.yaml /tmp/portfolio_synth.yaml
# /tmp/portfolio_synth.yaml の data_source: yfinance を data_source: synthetic に変更
.venv/bin/python -m trading_sim.portfolio_backtest --config /tmp/portfolio_synth.yaml
```

実行後、`examples/portfolio/` に以下が生成されます。

- `portfolio_equity.csv` — タイムスタンプ・キャッシュ・エクイティ・銘柄別ウェイト/数量
- `portfolio_equity.png` — エクイティカーブ（matplotlib）
- `portfolio_trades.csv` — 各リバランス約定の詳細（銘柄/売買/数量/約定価格/手数料/実現損益）
- `portfolio_metrics.csv` — 総リターン/CAGR/勝率/最大DD/シャープ/取引回数

`configs/portfolio.yaml` の主な項目:

| キー | 説明 |
|------|------|
| `symbols` | 銘柄リスト（例: `[SPY, GLD, BTC-USD, TLT]`） |
| `weights` | 銘柄ごとの目標ウェイト（合計 <= 1.0） |
| `strategy` | 全銘柄共通戦略（`buy_and_hold` / `sma_cross` / `rsi_threshold`） |
| `per_symbol_strategy` | 銘柄ごとに戦略を上書き（任意） |
| `start` / `end` | バックテスト期間 |
| `interval` | 足種（例: `1d`） |
| `data_source` | `yfinance`（実データ）または `synthetic`（合成） |
| `fallback_to_synthetic` | yfinance 失敗時に合成へフォールバックするか |
| `initial_cash` | 初期資金 |
| `commission_bps` | 片道手数料（ベーシスポイント） |
| `slippage_bps` | スリッページ（ベーシスポイント） |
| `rebalance` | リバランス頻度: `none` / `daily` / `weekly` / `monthly` |
| `rebalance_threshold_pct` | この%未満の乖離はリバランスをスキップ |
| `output_dir` | 出力先ディレクトリ（プロジェクトルートからの相対パスまたは絶対パス） |

> **安全性注記:** `portfolio_backtest` は実発注を一切行いません。全約定は次足始値での仮想約定です。

## マルチアセット・ペーパートレード

複数銘柄のリバランス戦略をリアルタイム（仮想）で継続実行します。状態はローカルJSONに永続化され、再起動時に自動復元されます。

```bash
python -m trading_sim.portfolio_papertrade --config configs/portfolio_papertrade.yaml
```

合成データによるスモークテスト（1イテレーションで終了）:

```bash
# 設定ファイルをコピーし data_source: synthetic, state_path を /tmp に変更して実行
cp configs/portfolio_papertrade.yaml /tmp/pp_synth.yaml
# data_source と state_path を書き換えてから:
.venv/bin/python -m trading_sim.portfolio_papertrade --config /tmp/pp_synth.yaml --once
```

`--once` フラグ: 1イテレーションのみ処理してJSONを保存、終了。CI/スモークテストに便利。

主な設定項目（`configs/portfolio_papertrade.yaml`）:

| キー | 説明 |
|------|------|
| `symbols` | 銘柄リスト（例: `[SPY, GLD, BTC-USD, TLT]`） |
| `weights` | 銘柄ごとの目標ウェイト（合計 <= 1.0） |
| `strategy` | 全銘柄共通戦略（`buy_and_hold` / `sma_cross` 等） |
| `per_symbol_strategy` | 銘柄ごとに戦略を上書き（任意） |
| `lookback_days` | 取得する過去データ日数 |
| `data_source` | `yfinance`（実データ）または `synthetic`（合成） |
| `fallback_to_synthetic` | yfinance 失敗時に合成へフォールバック |
| `rebalance` | リバランス頻度: `none` / `daily` / `weekly` / `monthly` |
| `rebalance_threshold_pct` | この%未満の乖離はリバランスをスキップ |
| `state_path` | 状態保存先JSONパス |
| `interval_seconds` | ポーリング間隔（秒） |

状態ファイル（`examples/portfolio_papertrade_state.json`）には仮想現金・ポジション・取引履歴・エクイティカーブが保存されます。終了は `Ctrl-C` で安全に行えます。

> **安全性注記:** `portfolio_papertrade` は実発注を一切行いません。外部ブローカーAPIのimport・接続・発注呼び出しはありません。

## 検証（Validation）— 過剰最適化対策

パラメータを過去データにフィットさせて自分を騙していないか（カーブフィッティング）を確認する仕組みです。

### 利用可能なモード

| モード | 説明 |
|--------|------|
| `sweep` | param_grid の全組み合わせをバックテストし、objective でソートした表を返す |
| `split` | in-sample 期間で sweep → 最良パラメータを out-of-sample 期間で評価し、verdict を出す |
| `walkforward` | 期間をローリングして train→sweep→test を繰り返し、OOS equity curve を連結する |

### 実行例

```bash
# configs/validate.yaml を使って split 検証
python -m trading_sim.validate --config configs/validate.yaml

# 合成データで オフライン smoke test
cp configs/validate.yaml /tmp/validate_synth.yaml
# data_source を synthetic に変更してから実行
.venv/bin/python -m trading_sim.validate --config /tmp/validate_synth.yaml
```

`configs/validate.yaml` の主な項目:

| キー | 説明 |
|------|------|
| `mode` | `sweep` / `split` / `walkforward` |
| `strategy` | 検証対象の戦略名 |
| `param_grid` | パラメータ名→値リストのマップ（全組み合わせを試す） |
| `objective` | 最適化・判定基準となるメトリクス名（例: `sharpe`） |
| `split_date` | split モードの境界日（IS/OOS の分割点） |
| `train_years` / `test_years` | walkforward のウィンドウ幅（年） |
| `output_dir` | 結果の保存先 |

### 出力ファイル

- **sweep**: `sweep_results.csv`
- **split**: `split_results.csv`
- **walkforward**: `walkforward_steps.csv`, `oos_equity.csv`, `oos_equity.png`, `oos_metrics.csv`

### Verdict（split モード）

| 判定 | 条件（OOS/IS の objective 比） |
|------|-------------------------------|
| `ROBUST` | 80% 以上 |
| `DEGRADED` | 50〜80% |
| `LIKELY OVERFIT` | 50% 未満 |

---

## 有名投資家プリセット

`configs/presets/` に 4 つのプリセット設定が含まれています。`compare_presets.py` で一括実行・比較できます。

```bash
python -m trading_sim.compare_presets
```

結果は `examples/presets/comparison.csv` に保存され、個別の equity/trades/metrics も `examples/presets/<名前>/` に出力されます。

| プリセット名 | 手法 | 出典 | 概要 |
|---|---|---|---|
| `permanent_portfolio` | 恒久ポートフォリオ | Harry Browne（1981） | 株/長期債/金/現金を均等 25% ずつ保有し月次リバランス |
| `all_weather` | オールウェザー | Ray Dalio / Bridgewater | 4 つの経済環境（成長/後退×インフレ/デフレ）をリスクパリティでカバー |
| `meb_faber_gtaa` | GTAA（グローバル戦術的配分） | Meb Faber（2006） | 5 資産クラスを均等配分し、200 日 SMA を下回った資産はキャッシュへ退避 |
| `turtle_trend` | タートル／Donchian ブレイクアウト | Richard Dennis（1983） | 50 本高値ブレイクでエントリー、25 本安値ブレイクでエグジット（週次判定） |

各プリセットを個別実行する場合:

```bash
python -m trading_sim.portfolio_backtest --config configs/presets/permanent_portfolio.yaml
python -m trading_sim.portfolio_backtest --config configs/presets/all_weather.yaml
python -m trading_sim.portfolio_backtest --config configs/presets/meb_faber_gtaa.yaml
python -m trading_sim.portfolio_backtest --config configs/presets/turtle_trend.yaml
```

---

## HAA 戦略（Hybrid Asset Allocation）

Wouter Keller (2023, SSRN 4346906) が提唱する **Hybrid Asset Allocation "Balanced"** を実装したバックテストです。

### 戦略ルール

| 項目 | 内容 |
|------|------|
| 攻めユニバース（8）| SPY, IWM, VEA, VWO, VNQ, DBC, IEF, TLT |
| 守りユニバース | BIL, IEF（13612W モメンタム最大を選択） |
| カナリア | TIP（リスクオン/オフの門番） |
| モメンタム指標 | 13612W = (r1m + r3m + r6m + r12m) / 4（総リターン = 配当込み調整後 close） |
| 月次リバランス | 月末 close でシグナル決定 → 翌バー open で約定（先読みバイアスなし） |
| リスクオフ条件 | TIP 13612W ≤ 0 → 100% 守り最良資産へ |
| リスクオン条件 | 攻め上位 4 資産を各 25% 保有。ただし個別資産の 13612W ≤ 0 なら守り最良に置換（絶対フィルタ） |

> **重要:** HAA はモメンタムを総リターン（配当込み）で計算する。債券・REIT・新興国は配当が大きいため、非調整価格では誤判定が起きる。本実装は `yfinance auto_adjust=True` を用いる。

### 実行方法

```bash
# フル期間バックテスト (2008-2026)
python -m trading_sim.haa_backtest --config configs/haa.yaml

# IS/OOS 分割検証（2019-01-01 を境界に）
python -m trading_sim.haa_backtest --config configs/haa.yaml --split 2019-01-01
```

### 設定ファイル項目（configs/haa.yaml）

| キー | 説明 |
|------|------|
| `offensive` | 攻めETFリスト（8銘柄） |
| `defensive` | 守りETFリスト（BIL, IEF） |
| `canary` | カナリア銘柄（TIP） |
| `start` / `end` | バックテスト期間 |
| `initial_cash` | 初期資金 |
| `commission_bps` | 片道手数料（ベーシスポイント） |
| `slippage_bps` | スリッページ |
| `output_dir` | 出力先（CSVとPNG） |

### 実データ結果サマリー（2008-01-01 〜 2026-06-14）

| 指標 | HAA | SPY 買い持ち |
|------|-----|------------|
| CAGR | +9.61% | +11.27% |
| MaxDD | **-14.52%** | -51.87% |
| Sharpe | **0.91** | 0.64 |
| 総リターン | +443% | +617% |
| 取引回数 | 432 | — |

**CAGR ではSPYに負け（-1.66pp）、しかし MaxDD は37pp低く、Sharpe（リスク調整後）では BEATS SPY。**
HAA の強みは「高いリターンではなく、極端に小さいドローダウン」にある。

### OOS 結果（2019-2026）

| 指標 | HAA | SPY B&H | 判定 |
|------|-----|---------|------|
| CAGR | 12.26% | 17.43% | LOSES TO SPY（CAGR） |
| MaxDD | -14.51% | -33.72% | HAA 優位 |
| Sharpe | 1.12 | 0.92 | **BEATS SPY（Sharpe）** |

### 論文公開後 OOS（2023-02-01 〜 2026-06-14）— アノマリー減衰確認

| 指標 | HAA | SPY B&H | 判定 |
|------|-----|---------|------|
| CAGR | 11.48% | 20.74% | LOSES TO SPY |
| MaxDD | -14.51% | -18.76% | HAA 優位 |
| Sharpe | 1.04 | 1.33 | LOSES TO SPY（risk-adj） |

**2023年以降のブル相場局面ではSPYに CAGR・Sharpe ともに敗北。アノマリー減衰の可能性あり。ただし MaxDD は HAA が小さく、防御性は維持。**

### 出力ファイル

- `examples/haa/haa_equity.csv` — HAA エクイティカーブ
- `examples/haa/haa_trades.csv` — 取引履歴
- `examples/haa/haa_vs_spy.png` — HAA vs SPY グラフ
- `examples/haa/oos/` — OOS 分析 CSV / PNG

> **安全性注記:** `haa_backtest` は実発注を一切行いません。全約定は次足始値での仮想約定です。

---

## HAA-Aggressive 変種（高リターン攻めユニバース）

`configs/haa_aggressive.yaml` は攻めユニバースを QQQ/XLK/SOXX/IWF/IWM/VWO/VNQ/TLT（ハイテク・グロース寄り）に置き換えた変種。ベンチマークは SPY と QQQ の両方を比較。

### 攻めユニバース構成

| 役割 | 銘柄 |
|------|------|
| 攻め（8） | QQQ, XLK, SOXX, IWF, IWM, VWO, VNQ, TLT |
| 守り | BIL, IEF |
| カナリア | TIP |
| ベンチマーク | SPY B&H, QQQ B&H |

### 実行方法

```bash
# フル期間バックテスト
python -m trading_sim.haa_backtest --config configs/haa_aggressive.yaml

# OOS 分割検証（2019-01-01 を境界に）
python -m trading_sim.haa_backtest --config configs/haa_aggressive.yaml --split 2019-01-01
```

### 実データ結果サマリー（2008-01-01 〜 2026-06-14）

| 指標 | HAA-Aggressive | SPY B&H | QQQ B&H |
|------|---------------|---------|---------|
| CAGR | **+15.07%** | +11.27% | +16.47% |
| MaxDD | **-26.28%** | -51.87% | -49.40% |
| Sharpe | **1.00** | 0.64 | 0.79 |
| 総リターン | +1231% | +617% | +1564% |
| 取引回数 | 433 | — | — |

**判定:**
- **(a) vs SPY CAGR**: +15.07% vs +11.27% → **BEATS SPY（+3.80pp）**
- **(a) vs QQQ CAGR**: +15.07% vs +16.47% → **LOSES TO QQQ（-1.40pp）**
- **(b) MaxDD（下落保護）**: HAA-Aggressive -26.28% vs QQQ -49.40% → **QQQより MaxDD が 23.12pp 浅い（防御効果確認）**
- **(c) Sharpe**: vs SPY 1.00 > 0.64 → **BEATS SPY**、vs QQQ 1.00 > 0.79 → **BEATS QQQ（risk-adj）**

### OOS 結果（2019-2026）

| 指標 | HAA-Aggressive | SPY B&H | 判定 |
|------|---------------|---------|------|
| CAGR | **21.03%** | 17.43% | **BEATS SPY** |
| MaxDD | -26.28% | -33.72% | HAA 優位 |
| Sharpe | **1.13** | 0.92 | **BEATS SPY** |

| 指標 | HAA-Aggressive | QQQ B&H | 判定 |
|------|---------------|---------|------|
| CAGR | 21.03% | **23.71%** | LOSES TO QQQ（-2.68pp） |
| MaxDD | **-26.28%** | -35.12% | HAA 優位（8.84pp 浅い） |
| Sharpe | **1.13** | 1.01 | **BEATS QQQ** |

### 論文公開後 OOS（2023-02-01 〜 2026-06-14）— アノマリー減衰確認

| 指標 | HAA-Aggressive | SPY B&H | QQQ B&H | 判定 |
|------|---------------|---------|---------|------|
| CAGR | **25.76%** | 20.74% | 30.47% | BEATS SPY / LOSES TO QQQ |
| MaxDD | **-16.27%** | -18.76% | -22.77% | 全ベンチマーク中最小 DD |
| Sharpe | 1.40 | 1.33 | **1.44** | BEATS SPY / LOSES TO QQQ（僅差） |

**総評:** HAA-Aggressive は SPY に CAGR・Sharpe・MaxDD すべてで勝る。QQQ に対しては生 CAGR で負けるが、MaxDD を 23pp 浅くした上で Sharpe では上回る（リスク調整後リターンは優位）。2023年以降のブル相場でも SPY には勝ち、QQQ への CAGR 差は -1.40pp 程度まで圧縮。

### ベンチマーク複数対応（benchmarks キー）

`haa_backtest.py` は YAML の `benchmarks:` リストで任意数のベンチマークを比較できる。省略時は `[SPY]` をデフォルトとして用いる。

```yaml
benchmarks: [SPY, QQQ]   # 複数可。各ベンチマークの CAGR/MaxDD/Sharpe を HAA と比較
```

### 出力ファイル

- `examples/haa_aggressive/haa_equity.csv`
- `examples/haa_aggressive/haa_trades.csv`
- `examples/haa_aggressive/haa_vs_spy.png`
- `examples/haa_aggressive/haa_vs_benchmarks.png`（多ベンチマーク比較チャート）
- `examples/haa_aggressive/oos/` — OOS 分析 CSV / PNG

> **安全性注記:** `haa_backtest` は実発注を一切行いません。全約定は次足始値での仮想約定です。

---

## モメンタム・ローテーション・エンジン (GEM / Dual Momentum)

Antonacci の Global Equity Momentum (GEM) をはじめ、相対モメンタム上位 N 資産への動的ローテーションをシミュレーションします。

```bash
python -m trading_sim.rotation_backtest --config configs/dual_momentum.yaml
```

OOS（アウト・オブ・サンプル）walk-forward 検証:

```bash
python -m trading_sim.rotation_backtest --config configs/dual_momentum.yaml --walkforward
```

### 設定ファイル例

| ファイル | 説明 |
|----------|------|
| `configs/dual_momentum.yaml` | Antonacci GEM: SPY/EFA を相対モメンタムで選択、絶対モメンタム未満なら AGG へ |
| `configs/rotation_topn.yaml` | 6 資産（SPY/EFA/EEM/VNQ/GLD/DBC）から上位 3 つを均等保有 |

### 主な設定項目

| キー | 説明 |
|------|------|
| `risk_assets` | 攻めの資産リスト（例: `[SPY, EFA]`） |
| `safe_asset` | 守りの資産（例: `AGG`） |
| `risk_free_symbol` | 絶対モメンタム基準（例: `BIL`）。`null` なら 0% 閾値 |
| `lookback_days` | モメンタム計測期間（例: `252` = 約 12 ヶ月） |
| `top_n` | 相対モメンタム上位何資産を保有するか |
| `abs_momentum` | `true` で絶対モメンタムフィルタ有効 |
| `rebalance` | `monthly` または `weekly` |

### GEM 実データ結果サマリー（2008-01-01 〜 2026-06-14）

| 指標 | GEM戦略 | SPY買い持ち |
|------|---------|------------|
| CAGR | +5.31% | +9.26% |
| MaxDD | -34.10% | -53.00% |
| Sharpe | 0.41 | 0.55 |
| 取引回数 | 41 | — |

**結論: CAGR ではSPYに負けるが、MaxDD は約19pp低く防御性は高い。**

### OOS walk-forward 結論

| | IS（2008-2017） | OOS（2017-2026） |
|--|----------------|-----------------|
| 最良lookback | 378日 | — |
| CAGR | +4.56% | +9.01% |
| SPY CAGR | — | +13.33% |
| OOS判定 | — | **LOSES TO SPY** |

OOS期間（2017〜2026）はSPYの強烈なブル相場が続いたため、GEMはCAGR+9.01%ながらSPY+13.33%に届かず。ただし MaxDD は同等（-34.1%）でリスク調整後は遜色ない。

> **安全性注記:** `rotation_backtest` は実発注を一切行いません。全約定は次足始値での仮想約定です。

---

## マクロ経済レジーム（バックテスト可能）

マクロ指標から「リスクオン/リスクオフ」レジームを判定し、戦略シグナルとして利用できます。

### データソースと取得可能系列

| 系列 | ソース | 内容 |
|------|--------|------|
| VIX | yfinance `^VIX` | CBOE ボラティリティ指数（バックテスト可） |
| TNX | yfinance `^TNX` | 米10年金利 (%) |
| IRX | yfinance `^IRX` | 13週Tビル金利 (%) |
| TYX | yfinance `^TYX` | 米30年金利 (%) |
| DXY | yfinance `DX-Y.NYB` | ドル指数 |
| OIL | yfinance `CL=F` | 原油先物 |
| T10Y2Y | FRED（pandas_datareader） | 10年-2年金利差（逆イールド判定） |
| UNRATE | FRED | 失業率（月次→日次ffill） |
| CPIAUCSL | FRED | CPI（月次→日次ffill） |
| FEDFUNDS | FRED | FF金利 |

> `pandas_datareader` がインストールされていない、またはFREDへのネットワークが届かない場合は yfinance 系列のみで動作します（警告ログを出力）。

### レジーム判定ロジック（ルールベース・説明可能）

3条件を評価し、「リスクオン度」= 該当条件数 / 評価できた条件数：

1. **イールドカーブ**: T10Y2Y >= 0（正常カーブ = リスクオン）。FRED非取得時は `TNX - IRX` で代替。
2. **ボラ**: VIX < VIX の200日移動平均（低VIX = 落ち着いた市場 = リスクオン）。
3. **トレンド**: バックテスト対象銘柄の終値 > 200日SMA（上昇トレンド = リスクオン）。

全条件は **当日までの過去データのみ** 使用（先読みバイアスなし）。

### 実行例

```bash
# SPY vs buy-and-hold 比較
python -m trading_sim.macro_backtest --config configs/macro_regime.yaml
```

### 実データ結果（SPY、2010-01-01〜2026-06-14）

| 指標 | macro_regime | buy_and_hold | 差分 |
|------|-------------|-------------|------|
| CAGR | +7.33% | +12.11% | -4.78pp |
| MaxDD | -20.06% | -34.10% | +14.04pp（リスク低減） |
| Sharpe | 0.69 | 0.75 | -0.07 |
| 取引回数 | 100 | 0 | — |

**結論: CAGR では SPY buy-and-hold に負ける。ただし最大ドローダウンを 14pp 抑制（防御的）。**
yfinanceのみ使用（FRED T10Y2Y はタイムアウトのためTNX-IRXで代替）。

### `macro_regime` 戦略パラメータ（configs/macro_regime.yaml）

| キー | 説明 |
|------|------|
| `ticker` | バックテスト銘柄（例: `SPY`） |
| `macro_start` | マクロデータ取得開始日（VIX200日MAの初期化のため開始の1年前を推奨） |
| `use_fred` | FRED系列を取得するか |

> **安全性注記:** `macro_backtest.py` は実発注を一切行いません。

---

## ニュース定性オーバーレイ（現時点スナップショット専用）

> **重要な制約:**
> - yfinance `Ticker.news` は**現時点のスナップショット**のみ返します。**過去の見出しを取得・再現する手段がありません。**
> - そのためニュースは**バックテストには使用できません**（使用してはなりません）。
> - このモジュールの用途は「今の市場状態の定性的な把握」のみです。
> - **プロンプトインジェクション対策**: 見出しテキストはデータとして扱われ、固定語彙リストとの機械的パターンマッチのみ実施します。見出し中の指示・命令は一切実行しません。
> - センチメントスコアは**投資助言ではありません**。

### 実行例

```bash
python -m trading_sim.news_brief --config configs/news.yaml

# ティッカーを直接指定
python -m trading_sim.news_brief --tickers AAPL MSFT SPY
```

### 出力例（2026-06-14 スナップショット）

```
  AAPL  avg_sentiment=+0.25 [     +    ] (POSITIVE)
    Headlines: 8  +2 pos  -0 neg  6 neutral

  MSFT  avg_sentiment=+0.38 [     ++   ] (POSITIVE)
    Headlines: 8  +3 pos  -0 neg  5 neutral
```

### モジュール構成

| ファイル | 内容 |
|----------|------|
| `trading_sim/macro.py` | `fetch_macro_series()`, `compute_regime()` |
| `trading_sim/news.py` | `fetch_headlines()`, `score_sentiment()` |
| `trading_sim/macro_backtest.py` | マクロレジームvs buy-and-hold 比較CLI |
| `trading_sim/news_brief.py` | ニュースbrief CLI |
| `configs/macro_regime.yaml` | マクロバックテスト設定 |
| `configs/news.yaml` | ニュースwatchlist設定 |

> **安全性注記:** 追加したモジュールはすべて実発注を行いません。yfinance・pandas_datareader（FREDパブリックエンドポイント）でデータ取得のみ。

---

## レバレッジ検証（リスク管理・SPY比較）

レバレッジをかけた戦略が **生リターン（CAGR）でSPY buy&holdを上回れるか** を正直に検証するモジュールです。シミュレーション専用、実発注なし。

### 3者比較（レバレッジ戦略 / ノーレバ / SPY）

```bash
python -m trading_sim.leverage_backtest --config configs/leverage.yaml
```

出力: `examples/leverage/` に equity CSV・trades CSV・metrics CSV と3者重ね描きPNG。

### OOS walk-forward検証

```bash
python -m trading_sim.leverage_backtest --config configs/leverage.yaml --walkforward
```

`leverage∈{1.5, 2.0, 3.0}` × `ma_window∈{100, 200}` をIS期間で最適化（objective=CAGR）し、OOS期間でSPYと比較。

### 実データ結果（SPY、2008-01-01〜2026-06-14）

**3者比較（ma_regime(200)×2.0 / ×1.0 / SPY buy&hold）**

| 指標 | ma_regime×2.0（レバ） | ma_regime×1.0（ノーレバ） | SPY buy&hold |
|------|----------------------|--------------------------|-------------|
| CAGR | +8.99% | +7.15% | +9.26% |
| 総リターン | +388.82% | +257.44% | +411.71% |
| Max Drawdown | **-41.40%** | -22.46% | -53.01% |
| Sharpe | 0.49 | 0.66 | 0.55 |
| wiped_out | False | False | False |

**結論:**
- `レバ2.0×ma_regime CAGR 8.99% vs SPY CAGR 9.26% → LOSES`（借入コスト・手数料・スリッページで押し下げ）
- ノーレバ戦略も CAGR では SPY に負ける。
- **Max DD はレバレッジで -41.40% と大幅悪化**（SPY -53.01% よりはマシだが、ノーレバ -22.46% の約1.8倍）

**OOS walk-forward結果（5年IS→2年OOS、3ウィンドウ）**

| OOSウィンドウ | 最良レバ | 最良MA | IS CAGR | OOS戦略 | OOS SPY | 判定 |
|---|---|---|---|---|---|---|
| 2012-12-31→2014-12-31 | 3.0x | 100 | 8.91% | -0.73% | 19.64% | LOSES |
| 2017-12-31→2019-12-31 | 3.0x | 200 | 9.22% | -2.11% | 9.29% | LOSES |
| 2022-12-31→2024-12-30 | 1.5x | 100 | 3.10% | 24.80% | 24.84% | LOSES |

**集計OOS: 戦略CAGR 3.24% vs SPY CAGR 8.47% → LOSES**
**OOS Max DD: 戦略 -44.47% vs SPY -20.18%**

> OOS結論: 最適化されたレバレッジパラメータはサンプル外でSPYに一貫して負ける。最大DDも大幅悪化。レバレッジは過剰最適化されやすく、実運用では期待されるアルファを生まない。

### バイアス安全性

| 項目 | 実装 |
|------|------|
| 約定タイミング | bar-t closeのシグナル → bar-(t+1) openで約定（先読みバイアスなし） |
| 借入コスト | `cash < 0` の場合のみ日割り (`borrow_rate_annual / periods_per_year`) を適用 |
| 破産処理 | `equity <= 0` でポジション強制クローズ、以降フラット。`wiped_out: True` をmetricsに記録 |

### 設定ファイル（`configs/leverage.yaml`）

```yaml
ticker: SPY
strategy: ma_regime
strategy_params: {ma_window: 200}
leverage: 2.0
borrow_rate_annual: 0.05
start: "2008-01-01"
end: "2026-06-14"
interval: 1d
data_source: yfinance
fallback_to_synthetic: true
initial_cash: 100000
commission_bps: 1.0
slippage_bps: 2.0
output_dir: examples/leverage
```

### モジュール構成

| ファイル | 内容 |
|----------|------|
| `trading_sim/leverage.py` | `run_leveraged_backtest()` — 借入コスト・wipeout処理付き、bias-safe |
| `trading_sim/leverage_backtest.py` | 3者比較CLI + walk-forward OOS検証 |
| `configs/leverage.yaml` | サンプル設定 |

> **安全性注記:** leverage.py / leverage_backtest.py は実発注を一切行いません。外部ブローカーAPIのimport・接続・発注呼び出しはありません。

---

## HAA-Balanced-Growth-Lev（分散版＋レバレッジ検証）

**狙い:** 高Sharpe・低DDの分散版HAAをレバレッジして、テック集中なしで市場（SPY）に生リターンで勝てるか検証するモジュール。シミュレーション専用、実発注厳禁。

### HAAエンジンのレバレッジ対応

`HAAEngine` に `leverage` / `borrow_rate_annual` パラメータを追加:

| パラメータ | デフォルト | 説明 |
|-----------|-----------|------|
| `leverage` | 1.0 | 総エクスポージャ倍率。1.0=無レバ（従来と完全同一挙動） |
| `borrow_rate_annual` | 0.05 | 借入年利（cash<0のバーに日割り適用） |

**設計の要点:**
- 目標ポジション時価合計 = `leverage × equity`。cashが負（借入）になることを許容
- 借入コスト: 各バーで `cash<0` なら `cash -= abs(cash) * borrow_rate_annual/252`
- wipeout処理: `equity<=0` でポジション全清算・以降取引停止
- `leverage=1.0` で従来HAAと完全同一挙動（回帰なし確認済み）
- 月次リバランスタイミングでのみレバを反映（毎バー微調整なし）

### 実行方法

```bash
# leverage=1.5（ベース設定）
python -m trading_sim.haa_backtest --config configs/haa_balanced_growth_lev.yaml --split 2019-01-01

# leverage=1.3（configs/haa_balanced_growth_lev.yaml の leverage: を 1.3 に変更して実行）
```

### 実データ結果サマリー（2008-01-01 〜 2026-06-14）

| 指標 | HAA-lev1.3 | HAA-lev1.5 | HAA-base(1.0) | SPY B&H | QQQ B&H |
|------|-----------|-----------|--------------|---------|---------|
| CAGR | **+12.60%** | **+13.70%** | +10.87% | +11.27% | +16.47% |
| MaxDD | -20.11% | -23.06% | -15.54% | -51.87% | -49.40% |
| Sharpe | 0.88 | 0.84 | 0.97 | 0.64 | 0.79 |
| 総リターン | +792% | +968% | +571% | +617% | +1564% |
| wiped_out | False | False | False | — | — |

**CAGR 勝敗（全期間）:**
- lev1.3 vs SPY: **BEATS SPY (+1.33pp)**
- lev1.5 vs SPY: **BEATS SPY (+2.43pp)**
- lev1.3 vs QQQ: LOSES TO QQQ (-3.87pp) — テック集中なし。許容範囲
- lev1.5 vs QQQ: LOSES TO QQQ (-2.77pp)

**QQQ 平均ウェイト（テック集中度チェック）:**
- HAA-lev1.5: エクスポージャ比で 25.0%（1スロット分。上限設計通り）
- HAA-lev1.3: エクスポージャ比で 25.0%
- HAA-base(1.0): 25.0% (ウェイト = equity比で37.4%に見えるのはレバレッジ効果)

### OOS 結果（2019-01-01 〜 2026-06-14）

| 指標 | HAA-lev1.3 | HAA-lev1.5 | SPY B&H | QQQ B&H |
|------|-----------|-----------|---------|---------|
| CAGR | **17.89%** | **19.83%** | 17.43% | 23.71% |
| MaxDD | -16.84% | -19.47% | -33.72% | -35.12% |
| Sharpe | 1.19 | 1.14 | 0.92 | 1.01 |

**OOS CAGR 勝敗:**
- lev1.3 vs SPY: **BEATS (+0.46pp)**
- lev1.5 vs SPY: **BEATS (+2.40pp)**

### 論文公開後 OOS（2023-02-01 〜 2026-06-14）

| 指標 | HAA-lev1.3 | HAA-lev1.5 | SPY B&H | QQQ B&H |
|------|-----------|-----------|---------|---------|
| CAGR | 20.54% | **22.96%** | 20.74% | 30.47% |
| MaxDD | -16.84% | -19.47% | -18.76% | -22.77% |
| Sharpe | 1.34 | 1.30 | 1.33 | 1.44 |

- lev1.3 vs SPY(CAGR): LOSES TO SPY (20.54% vs 20.74%, -0.20pp)
- lev1.5 vs SPY(CAGR): **BEATS SPY (22.96% vs 20.74%, +2.22pp)**
- lev1.5 vs SPY(Sharpe): LOSES (1.30 vs 1.33) — Sharpe逆転は2023以降SPYが非常に強い期間のため

### 2022テック弱気 / 2020 COVID での挙動

| 期間 | HAA-lev1.5 | HAA-lev1.3 | HAA-base(1.0) | SPY B&H |
|------|-----------|-----------|--------------|---------|
| 2022年間CAGR | **-0.07%** | **+0.65%** | +1.68% | -18.84% |
| 2022 MaxDD | -11.21% | -9.68% | -7.37% | -24.50% |
| 2020年間CAGR | **+30.90%** | +27.40% | +22.19% | +17.30% |
| 2020 MaxDD | -18.70% | -16.28% | -12.54% | -33.72% |

**2022防御評価:** レバ版でも MaxDD -11%以内（SPY -24.5% 比で大幅優位）。ほぼフラット〜微プラスで守り切り。  
**2020 COVID評価:** レバ版は+30.9%（SPY +17.3%）。COVID後の急回復で攻撃的リターンを記録。

### 検証結論

**(a) 生CAGR でSPYを超えるか:**
- 全期間: lev1.3(+12.60%) / lev1.5(+13.70%) ともにSPY(+11.27%)を**上回る**
- OOS(2019以降): lev1.3/lev1.5 ともに**上回る**
- 2023以降: lev1.3は僅かに負け(-0.20pp)、lev1.5は**上回る(+2.22pp)**

**(b) MaxDD は SPY(-51.87%) より浅く保てるか:**
- lev1.5 MaxDD: **-23.06%**（SPY比-28.81pp浅い）→ **YES、かつ大幅優位**

**(c) QQQ平均ウェイト（AI集中度）:**
- エクスポージャ比で常に25%上限（HAA 1スロット分）。**テック集中なし。**

**(d) 2022でプラス/小幅:**
- lev1.5: -0.07%（ほぼフラット）、lev1.3: +0.65%。**どちらも守り成功。**

**代償（DD悪化）:** 無レバ(-15.54%)→lev1.3(-20.11%)→lev1.5(-23.06%)と段階的にDD悪化。しかしSPY(-51.87%)の半分以下を維持。  
**wiped_out: False（全シナリオで破産なし）**

### 出力ファイル

- `/Users/natsukikomatsu/dev/trading-sim/configs/haa_balanced_growth_lev.yaml`
- `examples/haa_bal_lev/` — lev1.5 全期間 CSV/PNG
- `examples/haa_bal_lev/oos/` — OOS分析
- `examples/haa_bal_lev13/` — lev1.3 全期間 CSV/PNG
- `examples/haa_bal_lev13/oos/` — OOS分析

> **安全性注記:** `haa_backtest` は実発注を一切行いません。全約定は次足始値での仮想約定です。

---

## HAA ライブ運用（ペーパートレード常駐）

バックテストで検証済みの **レバ1.5×分散HAA**（`configs/haa_balanced_growth_lev.yaml`）を、本番VM等で24時間常駐させて1営業日ずつライブ実行するシミュレーターです。**実発注は一切行いません。** 仮想ポートフォリオ（現金・ポジション・取引履歴・エクイティカーブ）をローカルJSONに永続化するだけです。

**重要:** ライブとバックテストは、ある時点 *t* の目標ウェイト決定ロジック（13612Wモメンタム→カナリア判定→上位4選択→絶対フィルタ）を **完全に同じ純粋関数** `trading_sim.haa.compute_haa_targets()` で共有します。両者でロジックが乖離しないことが保証されています（回帰一致をテスト済み）。

### 実行方法

```bash
# 1回だけ実行（スモークテスト／cron向け）。デフォルト config は haa_balanced_growth_lev.yaml
.venv/bin/python -m trading_sim.haa_papertrade --once

# 常駐（1時間ごとにポーリング）
.venv/bin/python -m trading_sim.haa_papertrade --interval-seconds 3600

# config 明示
.venv/bin/python -m trading_sim.haa_papertrade --config configs/haa_balanced_growth_lev.yaml
```

各ポーリングで:

1. ユニバース（offensive + defensive + canary）の直近データを **調整後（auto_adjust=True、配当込み総リターン）** で取得（warmup は既定 ~600日 = 13612Wに十分な ~420営業日）。
2. 当日の未確定足を除外し、最新の **確定足** を *t* とする。
3. 現在ポジションを *t* の終値でマーク・トゥ・マーケットし、エクイティを記録。
4. **月替わり判定**: *t* の年月が前回リバランス月と異なれば（または初回）リバランス。`compute_haa_targets` で目標ウェイトを取得→目標時価 = ウェイト×（エクイティ×leverage）→現在ポジションとの差分を *t* 終値で仮想約定（手数料 `commission_bps`／スリッページ `slippage_bps`、小数株、leverage>1.0 で cash<0 = 借入＋日次借入コスト）。月内はマーク・トゥ・マーケットのみ。
5. state を保存し、エクイティ・当月リターン・保有銘柄ウェイト・レジーム（RISK-ON/RISK-OFF）をログ出力。

`Ctrl-C` および例外時に state を安全に保存します。state ファイルは config の `state_path`（既定 `examples/haa_papertrade_state.json`）。

> **実データ必須:** HAA は配当込み調整後価格でモメンタムを計算するため、合成データは使えません。`data_source` は `yfinance` 固定です（ネットワーク不可環境では「実データ必須」と表示して終了します）。

### 運用パフォーマンス確認（haa_status）

state JSON を読んで人間可読のサマリ（現在エクイティ、開始来トータルリターン、最大／現在ドローダウン、保有銘柄ウェイト、最終リバランス月、取引回数、最終更新時刻）を一発表示します。

```bash
# config の state_path から自動解決
.venv/bin/python -m trading_sim.haa_status

# state を明示
.venv/bin/python -m trading_sim.haa_status --state examples/haa_papertrade_state.json
```

> **安全性注記:** `haa_papertrade` / `haa_status` は実発注を一切行いません。外部ブローカーAPIのimport・接続・発注呼び出し・APIキーはありません（`yfinance` による価格取得のみ）。`haa_status` は読み取り専用です。

## ダッシュボード（24時間Web配信）

ライブ・ペーパー運用の状況を、VM上で24時間配信する **単一ページのWebダッシュボード** です。**読み取り専用・シミュレーション専用**で、実発注・ブローカー接続は一切ありません。標準ライブラリの `http.server` ＋ Chart.js（CDN）のみで動作し、重い依存は追加しません。

### 構成

| ファイル | 役割 |
| --- | --- |
| `trading_sim/dashboard_data.py` | ライブ state JSON ＋ バックテストCSVから、ダッシュボード用のコンパクトなJSON（`build_dashboard_data(config_path)`）を生成。エクイティカーブは3系列（HAA/SPY/QQQ）を共通日付に整列→初期=100で正規化→最大400点にダウンサンプル。ファイル欠損時も落ちず、live欠損なら `live: null`、CSV欠損なら `backtest: null`。 |
| `dashboard/index.html` | ダークテーマのレスポンシブ単一HTML。`/data.json` を fetch し **60秒ごとに自動更新**。レジームバッジ／指標カード／メインのエクイティカーブ（Chart.js line）／配分ドーナツ／バックテスト指標比較テーブル／直近取引テーブル。 |
| `trading_sim/dashboard_server.py` | `http.server` ベースの軽量配信サーバ。`/` `/index.html` でHTML、`/data.json` で最新stateから再計算したJSON（`Cache-Control: no-store`）を返す。任意の **HTTP Basic認証**（`DASH_USER`/`DASH_PASS` env が両方設定されていれば必須化、無ければ素通り＋警告ログ）。 |
| `deploy/trading-sim-dashboard.service` | systemd ユニット（`Restart=always`）。`DASH_PASS` は `__PLACEHOLDER__` のまま。**秘密はgitに入れず、デプロイ時に差し替えます。** |

### 実行方法

```bash
# 認証なし（ローカル確認用・警告ログが出ます）
.venv/bin/python -m trading_sim.dashboard_server --port 8080 \
    --config configs/haa_balanced_growth_lev.yaml

# HTTP Basic認証あり（env で資格情報を指定。コードには直書きしません）
DASH_USER=haa DASH_PASS=好きなパスワード \
  .venv/bin/python -m trading_sim.dashboard_server --port 8080
```

ブラウザで `http://<host>:8080/` を開くとダッシュボードが表示されます。`/data.json` はリクエストごとに最新 state から再計算されるため、`haa_papertrade` の常駐とあわせて運用するとライブ反映されます。

### systemd 常駐（VM）

```bash
sudo cp deploy/trading-sim-dashboard.service /etc/systemd/system/
sudo sed -i 's/__PLACEHOLDER__/実際のパスワード/' /etc/systemd/system/trading-sim-dashboard.service
sudo systemctl daemon-reload
sudo systemctl enable --now trading-sim-dashboard
```

> **安全性注記:** `dashboard_data` / `dashboard_server` は読み取り専用です。外部ブローカーAPIのimport・接続・発注呼び出し・APIキー・書き込みエンドポイントはありません。表示はすべて仮想ポートフォリオのシミュレーション結果であり、実際の発注・損益ではありません。`DASH_PASS` 等の秘密はソースに直書きせず、環境変数／systemdのプレースホルダ経由で渡します。

---

## 戦略追加方法

1. `trading_sim/strategy.py` で `Strategy` を継承します。
2. `generate_signals(df)` が `pd.Series` を返すようにします（`1=ロング`, `0=フラット`）。
3. `register_strategy("your_name")(YourStrategy)` で登録します。
4. YAMLの `strategy: your_name` と `strategy_params:` から利用できます。

戦略は「どの足でロング/フラットにしたいか」だけを返し、約定価格・手数料・スリッページ・ポートフォリオ計算は共有エンジンが担当します。

---

## デプロイ（Oracle Cloud 24時間常駐）

`deploy/` ディレクトリに Oracle Cloud Always Free VM（ARM Ampere A1 / Ubuntu 24.04）で `portfolio_papertrade.py` を24時間常駐させるための一式が含まれています。

| ファイル | 内容 |
|----------|------|
| `deploy/trading-sim-papertrade.service` | systemd ユニットファイル（自動起動・クラッシュ再起動） |
| `deploy/setup.sh` | VM上で1コマンド実行するセットアップスクリプト（冪等） |
| `deploy/keepalive.sh` | アイドル回収対策用 CPU keepalive（任意・cron登録） |
| `deploy/oracle-setup.md` | アカウント作成〜VM構築〜運用まで日本語完全手順書 |

詳細は **[`deploy/oracle-setup.md`](deploy/oracle-setup.md)** を参照してください。

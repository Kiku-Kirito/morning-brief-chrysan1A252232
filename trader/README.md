# trader（日本株デイトレの自動化）

楽天証券 マーケットスピード II RSS を使って、データ取得から売買までを自動化するためのツール群です。
データ収集、銘柄の癖の分析、戦略の検証までが入っています。**発注するコードはまだありません**。

## 構成

- Python … 分析と売買判断。xlwings で Excel を操作します。
- Excel + マーケットスピード II RSS … 株価の取得と発注。

## 準備（Windows PC）

1. マーケットスピード II をインストールしてログインする。
2. RSS をインストールし、Excel のリボンに「マーケットスピード II RSS」が出ることを確認する。
3. Python 3.11 以降を入れて `pip install xlwings pandas` を実行する。

## 1分足を貯める

```
cd trader
python collect_minute_bars.py
```

- 大引け後（15:45 以降）に1日1回実行します。RSS で取れるのは直近 3000 本（約9営業日）なので、毎日貯めないと過去分が消えていきます。
- 結果は `trader/data/minute/<銘柄コード>.csv` に追記されます（同じ日時の行は重複しません）。
- Windows のタスクスケジューラに平日 16:00 で登録すると自動化できます。
- 対象銘柄は `config.py` で変更します。

## 日足を取る（初回だけ）

```
python collect_daily_bars.py
```

約12年分の日足を `trader/data/daily/` に保存します。

## デイトレ向きの銘柄を選ぶ

```
pip install openpyxl
python screen_universe.py
```

JPX の上場銘柄一覧から TOPIX500 の銘柄を取り、RSS で約1年分の日足を取って、売買代金・値幅・1日の方向性で点数を付けます。500銘柄なので10〜30分かかります。結果は `trader/reports/screen.md` に保存されます。

## 銘柄の癖を調べる

```
python analyze_habits.py
```

売買代金、日中の値幅、窓の埋まりやすさ、曜日の癖を出します。1分足が貯まっていれば、寄り後30分の方向が続く率、時間帯別の値動き、VWAP から離れた後に戻る率も加えます。結果は `trader/reports/habits.md` に保存されます。

## 戦略を検証する

```
python backtest.py orb --minutes 15   # 寄り付き後レンジブレイク
python backtest.py vwap               # VWAP 押し目
```

- 資金100万円、1回の損失は資金の0.5%以内、利確は損切り幅の2倍、15:24 に強制決済、という前提です（`backtest.py` の先頭で変更できます）。
- 判断は足の確定後、約定は次の足の始値に滑り0.05%を足して計算し、未来のデータを使わないようにしています。
- 1分足が少ないうちは結果を信用しないでください。最低でも3か月分は欲しいところです。

## 日足で手法を検証する

```
pip install yfinance
python fetch_us_data.py                 # 前夜の米国市場（S&P500、NASDAQ、SOX、ドル円など）
python daily_strategies.py overnight    # 前夜の米国市場が大きく動いた日に、寄りで同じ方向に入る
python daily_strategies.py panic --dir screen   # 25日線から大きく下に離れた銘柄の急落日の反発狙い（約500銘柄）
```

overnight は、銘柄ごとに一番つられる米国指数を前半の期間だけで選び、後半の期間で成績を出します（後から都合よく選ぶズルを防ぐため）。どちらも年別の成績を出すので、毎年安定して勝てているかを見てください。

## 適時開示を AI で採点する（J-Quants の TDnet アドオンが必要）

```
pip install anthropic requests
set JQUANTS_API_KEY=...        # J-Quants の API キー
ant auth login                 # Claude API の認証（または ANTHROPIC_API_KEY を設定）
python disclosure_scorer.py collect 20261204
python disclosure_scorer.py evaluate
```

決算、業績修正、自社株買いなど値動きにつながりやすい開示だけを Claude で -2〜+2 に採点し、翌営業日の窓と寄り→引けの動きと照らし合わせます。2社目の AI での採点は `second_opinion()` に追加する前提です。

## 未確認の点

- J-Quants の TDnet アドオンの料金（個人向けの金額は未確認）。
- RssChart と RssChartPast の見出し名（`日付` `時刻` など）がマニュアルと一致しているか、初回実行時に確認が必要です。

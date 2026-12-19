"""指数を持つ枠（ペーパー、発注はしません）。Rihito 12/15 承認。

デイトレの枠とは別の財布（100 万円）で、TOPIX 連動 ETF（1306）を買って持ち続けたらどうなるかを毎日記録する。
- 始めるのは、この仕組みが動き始めた後の最初の寄り（START_FROM 以降で最初に日足がある日の始値）。過去にさかのぼらない。
- 自動では売らない（検証で、移動平均で逃げる型 4 種はどれも、持ち続けるより成績が悪かった）。
- 高値から -10%・-20% 下げたら ★ でお知らせだけする。
- 配当は入れていない（1306 は 1 月・7 月に分配。その分、実際より少し低く出る）。
- デイトレの成績（ledger.csv）や枠とは混ぜない。記録は data/paper/index_bucket.csv。

日足の出どころ（上から順に使う）: 楽天の大引け後の記録（data/eod の 1306）→ J-Quants の日付ごとの日足（13060）
→ Yahoo の 1306.T（data/us/TOPIX_ETF.csv）。

使い方:
    python index_bucket.py          # 記録を更新して、今の評価額を表示
"""

from __future__ import annotations

import json

import pandas as pd

from rss import DATA_DIR

START_FROM = "2026-12-15"
NOTIONAL = 1_000_000
UNIT = 10  # 1306 の売買単位（口）
SLIPPAGE = 0.0005
ALERTS = (-0.10, -0.20)
PAPER = DATA_DIR / "paper"
STATE = PAPER / "index_bucket.json"
LOG = PAPER / "index_bucket.csv"


def bars_1306() -> pd.DataFrame:
    rows = {}
    us = DATA_DIR / "us" / "TOPIX_ETF.csv"
    if us.exists():
        y = pd.read_csv(us, index_col=0, parse_dates=True)
        cols = {c.lower(): c for c in y.columns}
        if "open" in cols and "close" in cols:
            for d, o, c in zip(y.index, y[cols["open"]], y[cols["close"]]):
                rows[pd.Timestamp(d).normalize()] = (float(o), float(c), "Yahoo")
    for f in sorted((DATA_DIR / "jq" / "daily_by_date").glob("*.csv.gz"))[-60:]:
        try:
            j = pd.read_csv(f, dtype=str, usecols=lambda c: c in ("Date", "Code", "O", "C"))
        except Exception:
            continue
        j = j[j["Code"].astype(str).isin(["13060", "1306"])]
        for _, r in j.iterrows():
            try:
                rows[pd.Timestamp(r["Date"])] = (float(r["O"]), float(r["C"]), "J-Quants")
            except (TypeError, ValueError):
                continue
    for f in sorted((DATA_DIR / "eod").glob("*.csv"))[-60:]:
        try:
            e = pd.read_csv(f, dtype=str)
        except Exception:
            continue
        e = e[e["コード"].astype(str).str.replace(r"\.0$", "", regex=True) == "1306"]
        for _, r in e.iterrows():
            try:
                rows[pd.Timestamp(str(r["日付"]).replace("/", "-")[:10])] = (float(r["始値"]), float(r["現在値"]), "楽天")
            except (TypeError, ValueError, KeyError):
                continue
    if not rows:
        return pd.DataFrame(columns=["open", "close", "src"])
    return pd.DataFrame.from_dict(rows, orient="index", columns=["open", "close", "src"]).sort_index()


def main() -> None:
    PAPER.mkdir(parents=True, exist_ok=True)
    b = bars_1306()
    b = b[b.index >= pd.Timestamp(START_FROM)]
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else None
    if state is None:
        if b.empty:
            print(f"指数を持つ枠：{START_FROM} 以降の 1306 の日足がまだないので、最初の寄りで買うのを待っています")
            return
        day = b.index[0]
        entry = float(b["open"].iloc[0]) * (1 + SLIPPAGE)
        units = int(NOTIONAL / entry // UNIT) * UNIT
        state = {"start": f"{day:%Y-%m-%d}", "entry": entry, "units": units, "cash": NOTIONAL - units * entry,
                 "alerted": []}
        STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"指数を持つ枠：{day:%Y-%m-%d} の寄り {entry:,.1f} 円で 1306 を {units} 口買ったことにしました（ペーパー）")
    b = b[b.index >= pd.Timestamp(state["start"])]
    if b.empty:
        return
    value = state["cash"] + state["units"] * b["close"]
    peak = value.cummax().clip(lower=NOTIONAL)
    log = pd.DataFrame({"date": b.index.strftime("%Y-%m-%d"), "close": b["close"].round(2), "src": b["src"],
                        "value": value.round(0).astype(int), "return_pct": ((value / NOTIONAL - 1) * 100).round(2),
                        "drawdown_pct": ((value / peak - 1) * 100).round(2)})
    log.to_csv(LOG, index=False, encoding="utf-8")
    last = log.iloc[-1]
    print(f"■ 指数を持つ枠（1306、{state['start']} から、ペーパー・自動では売りません）")
    print(f"  {last['date']}: 評価額 {int(last['value']):,} 円（{last['return_pct']:+.2f}%）、"
          f"高値からの下げ {last['drawdown_pct']:+.2f}%、最大の下げ {log['drawdown_pct'].min():+.2f}%（{last['src']}）")
    for a in ALERTS:
        key = f"{a:.2f}"
        if last["drawdown_pct"] <= a * 100 and key not in state["alerted"]:
            print(f"★ 指数を持つ枠が高値から {a * 100:.0f}% 下げました（{last['drawdown_pct']:+.1f}%）。"
                  "決まりでは売りません。過去 10 年には -35% まで下げた時期があります")
            state["alerted"].append(key)
        elif last["drawdown_pct"] > a * 100 / 2 and key in state["alerted"]:
            state["alerted"].remove(key)  # 半分以上戻したら、次の下げでまた知らせる
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()

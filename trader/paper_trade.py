"""ペーパートレード（発注しない毎日の試運転）。

signals（朝 8:30、寄り付き前）:
    前夜の米国市場と前日までの日足から、今日のシグナルを出して data/paper/signals_YYYYMMDD.json に保存する。
    - overnight: 銘柄ごとに一番つられる米国指数（前日までの全期間で選ぶ）が閾値以上動いていれば、
      寄りで「つられる向き」に入る（相関がマイナスなら逆向き）。
    - panic: 前日終値が 25 日線より 10% 以上下で、今日の寄りが前日終値より 2% 以上安ければ寄りで買う。
      寄りの値段は朝の時点では分からないので「この値段以下で寄ったら買い」という条件付きで記録する。
settle（16:00 以降、当日の日足を取った後）:
    当日の日足で、各シグナルに入っていたら損益がいくらだったかを計算し、data/paper/ledger.csv に追記する。
    損切りに触れた日は損切り値で負けとして数える（検証と同じ保守的な扱い）。

使い方:
    python paper_trade.py signals
    python paper_trade.py settle
    python paper_trade.py summary
"""

from __future__ import annotations

import argparse
import datetime as dt
import json

import numpy as np
import pandas as pd

from config import SECTORS, SYMBOLS
from daily_strategies import MIN_CORR, SLIPPAGE, US_FACTORS, align_overnight, load_us
from loader import load_daily
from rss import DATA_DIR

PAPER = DATA_DIR / "paper"
OVERNIGHT_THRESHOLD = 0.015
OVERNIGHT_STOP = 0.02
PANIC_DEVIATION = -0.10
PANIC_GAP = -0.02
PANIC_STOP = 0.03
CAPITAL = 1_000_000
# 同時に持つ数の上限。同じ日に同じ材料（前夜の米国）で一斉に動くので、増やしすぎると実質ひとつの大きな賭けになる
MAX_POSITIONS = 5
MAX_POSITIONS_PER_SECTOR = 2


def today() -> str:
    return dt.date.today().strftime("%Y%m%d")


def make_signals(date: dt.date | None = None) -> list[dict]:
    date = pd.Timestamp(date or dt.date.today())
    us = {n: load_us(n) for n in US_FACTORS if (DATA_DIR / "us" / f"{n}.csv").exists()}
    out = []
    for sym in SYMBOLS:
        code = sym.split(".")[0]
        try:
            d = load_daily(code)
        except FileNotFoundError:
            continue
        d = d[d.index < date]
        if len(d) < 60:
            continue
        prev_close = d["close"].iloc[-1]

        # overnight: 前日までの全期間で一番強くつられる米国指数を選ぶ
        oc = d["close"] / d["open"] - 1
        best, best_c = None, 0.0
        for n, s in us.items():
            c = align_overnight(d.index, s).corr(oc)
            if pd.notna(c) and abs(c) > abs(best_c):
                best, best_c = n, c
        if best and abs(best_c) >= MIN_CORR:
            r = align_overnight(pd.DatetimeIndex([date]), us[best]).iloc[0]
            if pd.notna(r) and abs(r) >= OVERNIGHT_THRESHOLD:
                side = int(np.sign(r) * np.sign(best_c))
                out.append({"date": date.strftime("%Y-%m-%d"), "code": code, "strategy": "overnight", "side": side,
                            "reason": f"前夜の{best} {r * 100:+.1f}%（相関 {best_c:+.2f}）", "trigger": None,
                            "priority": abs(best_c),
                            "prev_close": prev_close, "stop_pct": OVERNIGHT_STOP})

        # panic: 寄りの値段次第の条件付き
        ma = d["close"].rolling(25).mean().iloc[-1]
        dev = prev_close / ma - 1
        if dev <= PANIC_DEVIATION:
            out.append({"date": date.strftime("%Y-%m-%d"), "code": code, "strategy": "panic", "side": 1,
                        "reason": f"25日線から {dev * 100:.1f}%", "trigger": round(prev_close * (1 + PANIC_GAP), 1),
                        "priority": 1 + abs(dev),
                        "prev_close": prev_close, "stop_pct": PANIC_STOP})
    return limit_positions(out)


def limit_positions(sigs: list[dict]) -> list[dict]:
    """優先度の高い順（急落後の反発 → 米国との相関が強い順）に、上限まで残す。"""
    kept, per_sector = [], {}
    for s in sorted(sigs, key=lambda x: -x["priority"]):
        sector = SECTORS.get(s["code"], "")
        if len(kept) >= MAX_POSITIONS or per_sector.get(sector, 0) >= MAX_POSITIONS_PER_SECTOR:
            continue
        kept.append({k: v for k, v in s.items() if k != "priority"})
        per_sector[sector] = per_sector.get(sector, 0) + 1
    if len(kept) < len(sigs):
        print(f"（同時に持つ数の上限で {len(sigs) - len(kept)} 件を見送り）")
    return kept


def settle_one(sig: dict, bar: pd.Series) -> dict | None:
    side, o = sig["side"], bar["open"]
    if sig["trigger"] is not None and o > sig["trigger"]:
        return {**sig, "entered": False, "pnl_pct": 0.0, "pnl_yen": 0, "exit": "条件不成立（寄りが下がらず）"}
    entry = o * (1 + SLIPPAGE * side)
    stop = o * (1 - sig["stop_pct"] * side)
    hit = bar["low"] <= stop if side > 0 else bar["high"] >= stop
    exit_px = (stop if hit else bar["close"]) * (1 - SLIPPAGE * side)
    ret = (exit_px / entry - 1) * side
    # 最小単位の 100 株で記録し、そのとき 1 回で資金の何 % を失いうるかも残す
    shares = 100
    risk_pct = o * sig["stop_pct"] * shares / CAPITAL * 100
    return {**sig, "entered": True, "open": float(o), "close": float(bar["close"]), "pnl_pct": round(float(ret) * 100, 3),
            "shares": shares, "pnl_yen": int(round((exit_px - entry) * side * shares)),
            "risk_pct": round(float(risk_pct), 2), "exit": "損切り" if hit else "大引け"}


def cmd_signals() -> None:
    PAPER.mkdir(parents=True, exist_ok=True)
    sigs = make_signals()
    (PAPER / f"signals_{today()}.json").write_text(json.dumps(sigs, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(f"■ 今日のシグナル（{dt.date.today()}、発注はしません）")
    if not sigs:
        print("なし（前夜の米国市場の動きが小さく、急落銘柄もありません）")
    for s in sigs:
        what = "買い" if s["side"] > 0 else "売り"
        cond = f"／寄りが {s['trigger']:,.1f} 円以下なら" if s["trigger"] else ""
        print(f"- {s['code']} {s['strategy']}：寄りで{what}{cond}（{s['reason']}、損切り {s['stop_pct'] * 100:.0f}%、引けで手仕舞い）")


def cmd_settle(date: str | None = None) -> None:
    path = PAPER / f"signals_{date or today()}.json"
    if not path.exists():
        print("今日のシグナルの記録がありません（朝の実行が動かなかった可能性があります）")
        return
    sigs = json.loads(path.read_text(encoding="utf-8"))
    rows = []
    for s in sigs:
        d = load_daily(s["code"])
        day = pd.Timestamp(s["date"])
        if day not in d.index:
            print(f"{s['code']}: 今日の日足がまだありません")
            continue
        r = settle_one(s, d.loc[day])
        rows.append(r)
        extra = f"、100株で1回の最大損失は資金の {r['risk_pct']}%" if r.get("risk_pct") else ""
        print(f"- {r['code']} {r['strategy']}: {r['exit']} {r['pnl_pct']:+.2f}%（{r['pnl_yen']:+,} 円{extra}）")
    if not rows:
        print("今日のシグナルはありませんでした")
        return
    ledger = PAPER / "ledger.csv"
    df = pd.DataFrame(rows)
    if ledger.exists():
        old = pd.read_csv(ledger, dtype=str)
        done = set(zip(old["date"], old["code"], old["strategy"]))
        df = df[[(str(r.date), str(r.code), str(r.strategy)) not in done for r in df.itertuples()]]
        if df.empty:
            print("この日の分はすでに記録済みです")
            cmd_summary()
            return
    df.to_csv(ledger, mode="a", header=not ledger.exists(), index=False, encoding="utf-8")
    cmd_summary()


def cmd_summary() -> None:
    ledger = PAPER / "ledger.csv"
    if not ledger.exists():
        print("まだ記録がありません")
        return
    df = pd.read_csv(ledger)
    df = df[df["entered"] == True]  # noqa: E712
    if df.empty:
        print("まだ実際に入ったシグナルがありません")
        return
    g = df.groupby("strategy")["pnl_pct"]
    s = pd.DataFrame({"回数": g.size(), "勝率%": g.apply(lambda x: (x > 0).mean() * 100).round(1),
                      "平均%": g.mean().round(3), "合計円": df.groupby("strategy")["pnl_yen"].sum()})
    print("\n■ ペーパートレードの累計（検証の PF 1.2〜1.3 前後に近いかを見る）")
    print(s.to_string())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["signals", "settle", "summary"])
    ap.add_argument("--date", help="settle で付け合わせる日（例 20261208）。省略で今日")
    a = ap.parse_args()
    if a.command == "settle":
        cmd_settle(a.date)
    else:
        {"signals": cmd_signals, "summary": cmd_summary}[a.command]()

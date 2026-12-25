"""1 分足で 2 つのデイトレ戦略を検証する（発注はしません）。

- orb: 寄り付き後レンジブレイク。最初の N 分の高値（安値）を終値で抜けたら次の足の始値で入る。
- vwap: VWAP 押し目。VWAP より上で推移し VWAP が上向きの日に、安値が VWAP に触れて
        終値で VWAP の上に戻したら買う（売りは逆）。

共通ルール（ズルを防ぐため、判断は足の確定後、約定は次の足の始値＋滑り）:
- 損切り: orb はレンジの反対側、vwap は入った足の安値（高値）から少し外。
- 利確: 損切り幅の TARGET_R 倍。同じ足で損切りと利確の両方に触れたら損切りとみなす（保守的）。
- 15:24 の足で強制決済（大引けのオークション前に手仕舞う）。1 銘柄 1 日 1 回まで。
- 株数: 1 回の損失が資金の RISK_PER_TRADE 以内になるよう 100 株単位で決め、建玉の上限も守る。

使い方: python backtest.py [orb|vwap] [--minutes 15]
"""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from loader import codes, load_minute

CAPITAL = 1_000_000  # 資金（円）
RISK_PER_TRADE = 0.005  # 1 回の許容損失（資金比）
MAX_POSITION = CAPITAL * 2.0  # 1 回の建玉の上限（円）。信用の上限 3.3 倍より余裕をもたせる
SLIPPAGE = 0.0005  # 片道の滑り（0.05%）
COMMISSION = 0.0  # 楽天証券ゼロコースは国内株の売買手数料が無料
TARGET_R = 2.0
EXIT_TIME = dt.time(15, 24)
LUNCH = (dt.time(11, 30), dt.time(12, 30))
SKIPPED: list = []  # 損切り幅が広すぎて見送ったシグナル


@dataclass
class Trade:
    code: str
    date: dt.date
    side: int  # 1 = 買い, -1 = 売り
    entry: float
    exit: float
    shares: int
    reason: str

    @property
    def pnl(self) -> float:
        gross = (self.exit - self.entry) * self.side * self.shares
        return gross - (self.entry + self.exit) * self.shares * COMMISSION


def size(entry: float, stop: float) -> int:
    risk = abs(entry - stop)
    if risk <= 0:
        return 0
    by_risk = CAPITAL * RISK_PER_TRADE / risk
    by_cap = MAX_POSITION / entry
    return int(min(by_risk, by_cap) // 100 * 100)


def simulate(code, day, i, side, stop, bars, reason="") -> Trade | None:
    """i 番目の足の確定でシグナル → i+1 の始値で約定し、決済まで進める。"""
    if i + 1 >= len(bars):
        return None
    entry = bars["open"].iloc[i + 1] * (1 + SLIPPAGE * side)
    if (entry - stop) * side <= 0:
        return None
    target = entry + (entry - stop) * TARGET_R
    shares = size(entry, stop)
    if shares == 0:
        SKIPPED.append((code, day))  # 100 株でも許容損失を超えるので見送り
        return None
    for j in range(i + 1, len(bars)):
        b = bars.iloc[j]
        hit_stop = b["low"] <= stop if side == 1 else b["high"] >= stop
        hit_target = b["high"] >= target if side == 1 else b["low"] <= target
        if hit_stop:
            px = min(stop, b["open"]) if side == 1 else max(stop, b["open"])  # 窓で飛んだら始値
            return Trade(code, day, side, entry, px * (1 - SLIPPAGE * side), shares, "損切り")
        if hit_target:
            return Trade(code, day, side, entry, target, shares, "利確")
        if bars.index[j].time() >= EXIT_TIME:
            return Trade(code, day, side, entry, b["close"] * (1 - SLIPPAGE * side), shares, "時間切れ")
    b = bars.iloc[-1]
    return Trade(code, day, side, entry, b["close"] * (1 - SLIPPAGE * side), shares, "時間切れ")


def orb(code: str, day, bars: pd.DataFrame, minutes: int = 15) -> Trade | None:
    start = dt.datetime.combine(day, dt.time(9, 0))
    rng = bars[bars.index < start + dt.timedelta(minutes=minutes)]
    if len(rng) < minutes * 0.6:
        return None
    hi, lo = rng["high"].max(), rng["low"].min()
    for i in range(len(rng), len(bars) - 1):
        t = bars.index[i].time()
        if t >= dt.time(11, 0):  # ブレイクは前場の早い時間だけ狙う
            return None
        c = bars["close"].iloc[i]
        # 損切りはレンジの中央。寄り直後のレンジは広く、反対側だと 100 株でも許容損失を超えやすいため
        mid = (hi + lo) / 2
        if c > hi:
            return simulate(code, day, i, 1, mid, bars)
        if c < lo:
            return simulate(code, day, i, -1, mid, bars)
    return None


def vwap_pullback(code: str, day, bars: pd.DataFrame) -> Trade | None:
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    vwap = (tp * bars["volume"]).cumsum() / bars["volume"].cumsum().replace(0, np.nan)
    slope = vwap.diff(30)
    for i in range(30, len(bars) - 1):
        t = bars.index[i].time()
        if t < dt.time(9, 30) or t >= dt.time(14, 30) or LUNCH[0] <= t < LUNCH[1]:
            continue
        b, v = bars.iloc[i], vwap.iloc[i]
        above = (bars["close"].iloc[i - 30 : i] > vwap.iloc[i - 30 : i]).mean() > 0.8
        below = (bars["close"].iloc[i - 30 : i] < vwap.iloc[i - 30 : i]).mean() > 0.8
        if above and slope.iloc[i] > 0 and b["low"] <= v < b["close"]:
            return simulate(code, day, i, 1, b["low"] * (1 - 0.001), bars)
        if below and slope.iloc[i] < 0 and b["high"] >= v > b["close"]:
            return simulate(code, day, i, -1, b["high"] * (1 + 0.001), bars)
    return None


def run(strategy: str, minutes: int = 15, data_dir=None) -> pd.DataFrame:
    kw = {"data_dir": data_dir} if data_dir else {}
    trades = []
    for code in codes("minute", **kw):
        m = load_minute(code, **kw)
        for day, bars in m.groupby(m.index.date):
            t = orb(code, day, bars, minutes) if strategy == "orb" else vwap_pullback(code, day, bars)
            if t:
                trades.append(t)
    df = pd.DataFrame([{**t.__dict__, "pnl": t.pnl} for t in trades])
    return df


def summarize(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame()

    def stats(g):
        wins, losses = g[g.pnl > 0].pnl, g[g.pnl <= 0].pnl
        equity = g.sort_values("date").pnl.cumsum()
        return pd.Series({
            "回数": len(g),
            "勝率%": round(len(wins) / len(g) * 100, 1),
            "平均利益": round(wins.mean(), 0) if len(wins) else 0,
            "平均損失": round(losses.mean(), 0) if len(losses) else 0,
            "PF": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else np.inf,
            "損益合計": round(g.pnl.sum(), 0),
            "最大DD": round((equity - equity.cummax()).min(), 0),
        })

    per = df.groupby("code").apply(stats)
    per.loc["合計"] = stats(df)
    return per


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("strategy", choices=["orb", "vwap"])
    ap.add_argument("--minutes", type=int, default=15, help="orb のレンジを作る分数")
    a = ap.parse_args()
    result = run(a.strategy, a.minutes)
    s = summarize(result)
    print(s.to_string() if not s.empty else "取引なし")
    if SKIPPED:
        print(f"損切り幅が広すぎて見送ったシグナル: {len(SKIPPED)} 件（100株でも1回の許容損失 {CAPITAL * RISK_PER_TRADE:,.0f} 円を超える）")

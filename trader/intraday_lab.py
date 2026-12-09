"""手法ラボ: ザラ場の手法をまとめて 1 分足でペーパー検証する（発注はしません）。

毎日 16:00 に、たまっている 1 分足すべてで各手法を動かし、手法ごとの成績表を出す。
ルールはこのファイルで固定し、成績を見てから都合よくいじらない（いじったら DESIGNED_ON を更新する）。
DESIGNED_ON より後の日だけが「作ったあとの本当の試験（フォワード）」になる。

共通ルール（ズルを防ぐため）:
- 判断は足の確定後、約定は次の足の始値 ± 滑り。滑りは片道 0.1%（実際の約定より甘く出ないよう多め）。
- 同じ足で損切りと利確の両方に触れたら損切り。窓で飛んだら始値で約定。
- 15:24 で強制決済。昼休み（11:30〜12:30）は新しく入らない。
- 1 銘柄・1 手法で 1 日 MAX_PER_DAY 回まで。前の取引が終わってから次に入る。
- 株数は 100 株固定で記録し、成績は % と R（損切り幅を 1 とした倍数）で見る。

使い方:
    python intraday_lab.py            # 全期間の成績表と今日の取引
    python intraday_lab.py --list     # 今日の取引を 1 件ずつ表示
"""

from __future__ import annotations

import argparse
import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from loader import codes, load_daily, load_minute
from rss import DATA_DIR

DESIGNED_ON = dt.date(2026, 12, 8)
# 後から足した手法は、足した日より後だけを本当の試験として数える
DESIGNED = {"大陽線続伸": dt.date(2026, 12, 9), "影:30分急落売り": dt.date(2026, 12, 9), "影:窓下げ続落売り": dt.date(2026, 12, 9)}
SLIPPAGE = 0.001
SHARES = 100
EXIT_TIME = dt.time(15, 24)
LUNCH = (dt.time(11, 30), dt.time(12, 30))
MAX_PER_DAY = 3
TF = 1  # 1 本の足の分数（--tf 5 で 5 分足、15 で 15 分足）
FOLDER = "minute"


def n(minutes: int) -> int:
    """「N 分ぶん」を足の本数に直す。"""
    return max(1, minutes // TF)


@dataclass
class Trade:
    strategy: str
    code: str
    date: dt.date
    time: str
    side: int
    entry: float
    exit: float
    stop: float
    reason: str

    @property
    def pnl_pct(self) -> float:
        return (self.exit / self.entry - 1) * self.side * 100

    @property
    def r(self) -> float:
        risk = abs(self.entry - self.stop)
        return (self.exit - self.entry) * self.side / risk if risk > 0 else 0.0

    @property
    def pnl_yen(self) -> float:
        return (self.exit - self.entry) * self.side * SHARES


def fill(name, code, day, bars, i, side, stop, target=None, reason="") -> tuple[Trade | None, int]:
    """i 番目の足の確定でシグナル → i+1 の始値で入り、決済まで進める。戻り値は (取引, 決済した足の番号)。"""
    if i + 1 >= len(bars):
        return None, len(bars)
    entry = bars["open"].iloc[i + 1] * (1 + SLIPPAGE * side)
    if (entry - stop) * side <= 0:
        return None, i + 1
    if target is None:
        target = entry + (entry - stop) * 2.0
    if (target - entry) * side <= 0:
        return None, i + 1
    t0 = bars.index[i + 1].strftime("%H:%M")
    for j in range(i + 1, len(bars)):
        b = bars.iloc[j]
        hit_stop = b["low"] <= stop if side == 1 else b["high"] >= stop
        hit_target = b["high"] >= target if side == 1 else b["low"] <= target
        if hit_stop:
            px = min(stop, b["open"]) if side == 1 else max(stop, b["open"])
            return Trade(name, code, day, t0, side, entry, px * (1 - SLIPPAGE * side), stop, "損切り"), j
        if hit_target:
            return Trade(name, code, day, t0, side, entry, target * (1 - SLIPPAGE * side), stop, "利確"), j
        if bars.index[j].time() >= EXIT_TIME:
            return Trade(name, code, day, t0, side, entry, b["close"] * (1 - SLIPPAGE * side), stop, "時間切れ"), j
    b = bars.iloc[-1]
    return Trade(name, code, day, t0, side, entry, b["close"] * (1 - SLIPPAGE * side), stop, "時間切れ"), len(bars)


def vwap_of(bars: pd.DataFrame) -> pd.Series:
    tp = (bars["high"] + bars["low"] + bars["close"]) / 3
    return (tp * bars["volume"]).cumsum() / bars["volume"].cumsum().replace(0, np.nan)


def can_enter(t: dt.time, start=dt.time(9, 0), end=dt.time(14, 30)) -> bool:
    return start <= t < end and not (LUNCH[0] <= t < LUNCH[1])


def loop(name, code, day, bars, signal, start=dt.time(9, 0), end=dt.time(14, 30)) -> list[Trade]:
    """signal(i) が (side, stop, target, reason) を返したら入る。決済後は次の足から再び探す。"""
    out, i = [], 1
    while i < len(bars) - 1 and len(out) < MAX_PER_DAY:
        if not can_enter(bars.index[i].time(), start, end):
            i += 1
            continue
        s = signal(i)
        if s is None:
            i += 1
            continue
        tr, j = fill(name, code, day, bars, i, *s)
        if tr:
            out.append(tr)
        i = j + 1
    return out


# ---- 手法 ----------------------------------------------------------------

def orb(minutes: int):
    """寄り後 N 分の高値・安値を終値で抜けたら順張り。損切りはレンジ中央。11 時まで。"""
    def run(code, day, bars, ctx):
        end_rng = dt.datetime.combine(day, dt.time(9, 0)) + dt.timedelta(minutes=minutes)
        rng = bars[bars.index < end_rng]
        if len(rng) < n(minutes) * 0.6:
            return []
        hi, lo = rng["high"].max(), rng["low"].min()
        mid = (hi + lo) / 2
        c = bars["close"]

        def sig(i):
            if bars.index[i] < end_rng:
                return None
            if c.iloc[i] > hi:
                return 1, mid, None, "上抜け"
            if c.iloc[i] < lo:
                return -1, mid, None, "下抜け"
            return None
        return loop(f"orb{minutes}", code, day, bars, sig, end=dt.time(11, 0))[:1]
    return run


def vwap_pullback(code, day, bars, ctx):
    """VWAP の上で推移し VWAP が上向きの日に、VWAP まで押して戻したら買い（売りは逆）。"""
    v = vwap_of(bars)
    slope = v.diff(n(30))
    c = bars["close"]
    above = (c > v).rolling(n(30)).mean()
    below = (c < v).rolling(n(30)).mean()

    def sig(i):
        if i < n(30):
            return None
        b = bars.iloc[i]
        if above.iloc[i - 1] > 0.8 and slope.iloc[i] > 0 and b["low"] <= v.iloc[i] < b["close"]:
            return 1, b["low"] * 0.999, None, "VWAP押し目"
        if below.iloc[i - 1] > 0.8 and slope.iloc[i] < 0 and b["high"] >= v.iloc[i] > b["close"]:
            return -1, b["high"] * 1.001, None, "VWAP戻り"
        return None
    return loop("vwap押し目", code, day, bars, sig, start=dt.time(9, 30))


def gap_fill(code, day, bars, ctx):
    """1.5% 以上の窓で始まり、最初の 5 分が窓を埋める向きに動いたら、前日終値を目標に入る。"""
    prev = ctx.get("prev_close")
    if not prev or len(bars) < n(10):
        return []
    o = bars["open"].iloc[0]
    gap = o / prev - 1
    if abs(gap) < 0.015:
        return []
    first = bars[bars.index < dt.datetime.combine(day, dt.time(9, 5))]
    if first.empty:
        return []
    i = len(first) - 1
    if gap > 0 and first["close"].iloc[-1] < o:
        return [t for t in [fill("窓埋め", code, day, bars, i, -1, first["high"].max() * 1.001, prev, "上窓埋め")[0]] if t]
    if gap < 0 and first["close"].iloc[-1] > o:
        return [t for t in [fill("窓埋め", code, day, bars, i, 1, first["low"].min() * 0.999, prev, "下窓埋め")[0]] if t]
    return []


def first_pullback(code, day, bars, ctx):
    """寄りから 30 分で 1.5% 以上動いた日に、最初に 5 分足の安値を割らずに再び高値を更新したら順張り。"""
    t30 = dt.datetime.combine(day, dt.time(9, 30))
    early = bars[bars.index < t30]
    if len(early) < n(20):
        return []
    o = bars["open"].iloc[0]
    move = early["close"].iloc[-1] / o - 1
    if abs(move) < 0.015:
        return []
    side = 1 if move > 0 else -1
    ext = early["high"].max() if side == 1 else early["low"].min()
    h, l = bars["high"], bars["low"]

    def sig(i):
        if bars.index[i] < t30 or i < n(5):
            return None
        if side == 1 and h.iloc[i] > ext and bars["close"].iloc[i] > ext:
            return 1, l.iloc[i - n(5) : i + 1].min() * 0.999, None, "押し目後の高値更新"
        if side == -1 and l.iloc[i] < ext and bars["close"].iloc[i] < ext:
            return -1, h.iloc[i - n(5) : i + 1].max() * 1.001, None, "戻り後の安値更新"
        return None
    return loop("初押し", code, day, bars, sig, end=dt.time(11, 0))[:1]


def afternoon_break(code, day, bars, ctx):
    """後場（12:30 以降）に前場の高値・安値を終値で抜けたら順張り。損切りは前場の中央。"""
    am = bars[bars.index.time < LUNCH[0]]
    if len(am) < n(60):
        return []
    hi, lo = am["high"].max(), am["low"].min()
    mid = (hi + lo) / 2
    c = bars["close"]

    def sig(i):
        if bars.index[i].time() < LUNCH[1]:
            return None
        if c.iloc[i] > hi:
            return 1, mid, None, "前場高値抜け"
        if c.iloc[i] < lo:
            return -1, mid, None, "前場安値割れ"
        return None
    return loop("後場ブレイク", code, day, bars, sig, start=dt.time(12, 30), end=dt.time(14, 30))[:1]


def vwap_band_revert(code, day, bars, ctx):
    """VWAP から 2 標準偏差以上離れたあと、足が帯の内側へ戻したら VWAP まで戻る方に入る。"""
    v = vwap_of(bars)
    dev = (bars["close"] - v)
    sd = dev.expanding(n(30)).std()
    c, h, l = bars["close"], bars["high"], bars["low"]

    def sig(i):
        if i < n(30) or pd.isna(sd.iloc[i]) or sd.iloc[i] <= 0:
            return None
        up, dn = v.iloc[i] + 2 * sd.iloc[i], v.iloc[i] - 2 * sd.iloc[i]
        if l.iloc[i] < dn and c.iloc[i] > dn and c.iloc[i - 1] < dn:
            return 1, l.iloc[i] * 0.999, v.iloc[i], "下に行き過ぎ→戻り"
        if h.iloc[i] > up and c.iloc[i] < up and c.iloc[i - 1] > up:
            return -1, h.iloc[i] * 1.001, v.iloc[i], "上に行き過ぎ→戻り"
        return None
    return loop("VWAP乖離戻り", code, day, bars, sig, start=dt.time(9, 30))


def close_trend(code, day, bars, ctx):
    """14:30 時点で寄りから 1% 以上動き VWAP の同じ側にいたら、その向きに乗って 15:24 まで持つ。"""
    t = dt.datetime.combine(day, dt.time(14, 30))
    idx = np.where(bars.index >= t)[0]
    if len(idx) == 0:
        return []
    i = idx[0] - 1
    if i < n(60):
        return []
    v = vwap_of(bars)
    c = bars["close"].iloc[i]
    move = c / bars["open"].iloc[0] - 1
    if move >= 0.01 and c > v.iloc[i]:
        return [t for t in [fill("引けの流れ", code, day, bars, i, 1, min(v.iloc[i], c * 0.99), c * 1.05, "上昇の流れ")[0]] if t]
    if move <= -0.01 and c < v.iloc[i]:
        return [t for t in [fill("引けの流れ", code, day, bars, i, -1, max(v.iloc[i], c * 1.01), c * 0.95, "下落の流れ")[0]] if t]
    return []


# ---- 12/09 追加: 勢いに乗る手法（反動の手法が負ける日に勝つ性格） -------------------
# 15 分足 91 日・5 分足 31 日の事前検証（往復 0.2%）: 大陽線続伸 PF 1.34 / 1.52（前半・後半とも 1 超）。
# 下げに乗る 2 つは PF は高いが 7〜9 月はトントン以下で、下げ相場に頼っている恐れ → 「影:」として記録だけ。

def _until(day, bars, t):
    return bars[bars.index < dt.datetime.combine(day, t)]


def strong_follow(code, day, bars, ctx):
    """前日 +5% 以上の大陽線 → 9:30 以降に、寄り後 30 分の高値を終値で上抜けたら買い。損切り 2%、大引けで手仕舞い。"""
    if ctx.get("prev_chg") is None or ctx["prev_chg"] < 0.05:
        return []
    early = _until(day, bars, dt.time(9, 30))
    if len(early) < n(20):
        return []
    hi = early["high"].max()
    c = bars["close"]

    def sig(i):
        if bars.index[i].time() < dt.time(9, 30) or c.iloc[i] <= hi:
            return None
        nxt = bars["open"].iloc[i + 1] if i + 1 < len(bars) else c.iloc[i]
        return 1, nxt * 0.98, nxt * 100, "大陽線の翌日に 30 分高値を上抜け"
    return loop("大陽線続伸", code, day, bars, sig, start=dt.time(9, 30))[:1]


def _short_at_930(name, reason):
    def run(code, day, bars, ctx, cond):
        early = _until(day, bars, dt.time(9, 30))
        if len(early) < n(20) or not cond(early, ctx):
            return []
        i = len(early) - 1
        nxt = bars["open"].iloc[i + 1] if i + 1 < len(bars) else early["close"].iloc[-1]
        return [t for t in [fill(name, code, day, bars, i, -1, nxt * 1.02, nxt * 0.01, reason)[0]] if t]
    return run


def drop_follow(code, day, bars, ctx):
    """寄り後 30 分で -2% 以上下げたら 9:30 に売り（影の記録のみ）。"""
    f = _short_at_930("影:30分急落売り", "寄り後 30 分で -2% 以上")
    return f(code, day, bars, ctx, lambda e, c: e["close"].iloc[-1] / e["open"].iloc[0] - 1 <= -0.02)


def gapdown_follow(code, day, bars, ctx):
    """-2% 以上の窓下げで始まり、9:30 時点でも寄りより下なら売り（影の記録のみ）。"""
    f = _short_at_930("影:窓下げ続落売り", "窓下げからさらに下げ")

    def cond(e, c):
        pc = c.get("prev_close")
        return pc is not None and e["open"].iloc[0] / pc - 1 <= -0.02 and e["close"].iloc[-1] < e["open"].iloc[0]
    return f(code, day, bars, ctx, cond)


STRATEGIES = {
    "orb15": orb(15),
    "orb30": orb(30),
    "vwap押し目": vwap_pullback,
    "窓埋め": gap_fill,
    "初押し": first_pullback,
    "後場ブレイク": afternoon_break,
    "VWAP乖離戻り": vwap_band_revert,
    "引けの流れ": close_trend,
    "大陽線続伸": strong_follow,
    "影:30分急落売り": drop_follow,
    "影:窓下げ続落売り": gapdown_follow,
}


# ---- 実行と集計 -----------------------------------------------------------

def run_all() -> pd.DataFrame:
    rows = []
    for code in codes(FOLDER):
        m = load_minute(code, folder=FOLDER)
        try:
            d = load_daily(code, fill_from_minute=False)
        except FileNotFoundError:
            d = pd.DataFrame(columns=["close"])
        closes = d["close"] if len(d) else pd.Series(dtype=float, index=pd.DatetimeIndex([]))
        days = sorted(set(m.index.date))
        for k, day in enumerate(days):
            bars = m[m.index.date == day]
            if len(bars) < n(60):
                continue
            prev = closes[closes.index < pd.Timestamp(day)]
            prev_close = prev.iloc[-1] if len(prev) else (m[m.index.date == days[k - 1]]["close"].iloc[-1] if k else None)
            # 前日の騰落率は、日足の前日と前々日がそろっていて、前日が本当に直前の取引日のときだけ使う
            prev_chg = None
            if len(prev) >= 2 and (k == 0 or prev.index[-1].date() >= days[k - 1]):
                prev_chg = prev.iloc[-1] / prev.iloc[-2] - 1
            ctx = {"prev_close": prev_close, "prev_chg": prev_chg}
            for name, fn in STRATEGIES.items():
                for t in fn(code, day, bars, ctx):
                    rows.append({**t.__dict__, "pnl_pct": t.pnl_pct, "r": t.r, "pnl_yen": t.pnl_yen})
    return pd.DataFrame(rows)


def table(df: pd.DataFrame) -> pd.DataFrame:
    def stats(g):
        w, l = g[g.pnl_pct > 0], g[g.pnl_pct <= 0]
        days = g["date"].nunique()
        return pd.Series({
            "回数": len(g),
            "1日あたり": round(len(g) / max(days, 1), 1),
            "勝率%": round(len(w) / len(g) * 100, 1),
            "平均%": round(g.pnl_pct.mean(), 3),
            "平均R": round(g.r.mean(), 2),
            "PF": round(w.pnl_pct.sum() / -l.pnl_pct.sum(), 2) if l.pnl_pct.sum() < 0 else np.inf,
            "合計円(100株)": int(g.pnl_yen.sum()),
        })
    t = df.groupby("strategy").apply(stats).sort_values("平均%", ascending=False)
    t["注意"] = ["回数不足" if n < 100 else ("要確認（良すぎる）" if p > 3 else "") for n, p in zip(t["回数"], t["PF"])]
    return t


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--tf", type=int, default=1, choices=[1, 5, 15], help="足の分数。5 なら data/min5 の 5 分足で検証")
    a = ap.parse_args()
    global TF, FOLDER
    TF, FOLDER = a.tf, {1: "minute", 5: "min5", 15: "min15"}[a.tf]
    df = run_all()
    if df.empty:
        print("取引なし（1 分足がまだありません）")
        return
    ndays = df["date"].nunique()
    designed = df["strategy"].map(lambda s: DESIGNED.get(s, DESIGNED_ON))
    before = df[df["date"] <= designed]
    after = df[df["date"] > designed]
    print(f"{TF} 分足で検証。対象: {df['code'].nunique()} 銘柄・{ndays} 営業日、1 日あたり全手法で平均 {len(df) / ndays:.1f} 回（滑り片道 {SLIPPAGE * 100:.1f}%）")
    print(f"\n■ 作ったあとの本当の試験（{DESIGNED_ON} より後）: 合格の判断はこちらで、1 手法 30 回以上たまってから")
    print(table(after).to_string() if not after.empty else "まだありません")
    print(f"\n■ 参考: 作る前のデータ（〜{DESIGNED_ON}。ここで良くても、まぐれの可能性あり）")
    print(table(before).to_string() if not before.empty else "なし")
    last = df["date"].max()
    today = df[df["date"] == last]
    print(f"\n■ {last} の取引: {len(today)} 回、合計 {int(today.pnl_yen.sum()):+,} 円（100 株ずつ）")
    if a.list or len(today) <= 30:
        for t in today.sort_values("time").itertuples():
            side = "買" if t.side > 0 else "売"
            print(f"  {t.time} {t.code} {t.strategy} {side} {t.entry:,.1f}→{t.exit:,.1f} {t.pnl_pct:+.2f}% {t.reason}")
    (DATA_DIR / "paper").mkdir(parents=True, exist_ok=True)
    df.to_csv(DATA_DIR / "paper" / ("intraday_lab.csv" if TF == 1 else f"intraday_lab_{TF}m.csv"), index=False, encoding="utf-8")


if __name__ == "__main__":
    main()

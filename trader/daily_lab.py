"""日足で検証できる実践的なデイトレ手法をまとめて試す（発注はしません）。

どれも「寄り付き前に分かる情報で決め、その日のうちに手仕舞う」（いちにち信用で持ち越さない）。
ルールはこのファイルで固定し、成績を見てから都合よくいじらない。

手法:
- 窓の逆張り: 前日終値から ±3% 以上の窓で始まったら、窓を埋める向きに寄りで入る。
- 出来高急増の追随: 前日が出来高 20 日平均の 3 倍以上・3% 以上の大陽線（大陰線）で高値（安値）圏引け → 寄りで同じ向き。
- NR7 ブレイク: 前日の値幅が直近 7 日で最も狭い → 当日、前日高値を上抜けたら買い・前日安値を割ったら売り（逆指値で入る）。
- RSI(2) 押し目: 200 日線より上で、2 日 RSI が 10 未満 → 寄りで買い（上昇相場の短い押し目を拾う）。
- 3 日続落の反発: 100 日線より上で 3 日続けて下げた → 寄りで買い。
- 前日大陽線の寄り天: 前日 +5% 以上で引け、当日さらに +1% 以上の窓 → 寄りで売り（買われすぎの反動）。
（12/09 追加。反動ではない手法。どれも DESIGNED 2026-12-09、ルールは成績を見る前に固定）
- 新高値の順張り: 前日終値が 60 日の最高値で、前日も上げて引けた → 寄りで買い（強い銘柄はさらに強い）。
- 新安値の売り: 前日終値が 60 日の最安値で、25 日線より下 → 寄りで売り（弱い銘柄はさらに弱い）。
- 月替わりの買い: 月の最終営業日と翌月の最初の 3 営業日に、25 日線より上の銘柄を寄りで買う
  （給料日・月初の資金流入で買われやすいと言われる。営業日の暦は前もって分かるので先読みではない）。

共通ルール:
- 約定は寄り（逆指値の手法はその値段）＋滑り片道 0.1%。大引けで手仕舞い。
- 損切りは各手法で決めた幅。日中の値動きは日足の高値・安値でしか分からないので、損切りに触れた日は
  損切り値で負けとして数える（保守的）。逆指値で入る手法は、入った日に損切りにも触れていたら負けとする。
- 成績は「前半 6 割の期間」と「後半 4 割の期間」に分けて出す。前半だけ良い手法は、時代が変わって効かなくなった可能性がある。

使い方:
    python daily_lab.py              # 設定の銘柄（data/daily、約 12 年）
    python daily_lab.py --dir screen # 選別ツールの約 500 銘柄（data/screen、約 1 年）
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from daily_strategies import load_daily_any
from loader import codes
from rss import DATA_DIR

SLIPPAGE = 0.001


def rsi(close: pd.Series, n: int = 2) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def at_open(d: pd.DataFrame, side: pd.Series, stop_pct: float) -> pd.Series:
    """寄りで side 方向に入り、大引けで出る。損切りに触れたら損切り値で出たとみなす。"""
    side = side.reindex(d.index).fillna(0)
    entry = d["open"] * (1 + SLIPPAGE * side)
    stop = d["open"] * (1 - stop_pct * side)
    hit = np.where(side > 0, d["low"] <= stop, np.where(side < 0, d["high"] >= stop, False))
    exit_px = np.where(hit, stop, d["close"]) * (1 - SLIPPAGE * side)
    ret = (exit_px / entry - 1) * side
    return pd.Series(np.where(side != 0, ret, np.nan), index=d.index).dropna()


def gap_fade(d):
    gap = d["open"] / d["close"].shift(1) - 1
    side = pd.Series(np.where(gap >= 0.03, -1, np.where(gap <= -0.03, 1, 0)), index=d.index)
    return at_open(d, side, 0.03)


def volume_follow(d):
    prev = d.shift(1)
    vol_avg = d["volume"].rolling(20).mean().shift(2)
    rng = (prev["high"] - prev["low"]).replace(0, np.nan)
    pos = (prev["close"] - prev["low"]) / rng
    chg = prev["close"] / d["close"].shift(2) - 1
    spike = prev["volume"] >= 3 * vol_avg
    side = np.where(spike & (chg >= 0.03) & (pos >= 0.75), 1, np.where(spike & (chg <= -0.03) & (pos <= 0.25), -1, 0))
    return at_open(d, pd.Series(side, index=d.index), 0.02)


def nr7_break(d):
    rng = d["high"] - d["low"]
    nr7 = (rng == rng.rolling(7).min()).shift(1).fillna(False).astype(bool)
    ph, pl = d["high"].shift(1), d["low"].shift(1)
    mid = (ph + pl) / 2
    out = []
    for t in d.index[nr7.to_numpy()]:
        b = d.loc[t]
        up, dn = b["high"] > ph[t], b["low"] < pl[t]
        if up and dn:  # 両方に触れた日はどちらが先か分からないので、損切りされた負けとして数える
            entry = max(b["open"], ph[t]) * (1 + SLIPPAGE)
            out.append((t, mid[t] * (1 - SLIPPAGE) / entry - 1))
        elif up:
            entry = max(b["open"], ph[t]) * (1 + SLIPPAGE)
            exit_px = mid[t] if b["low"] <= mid[t] else b["close"]  # 中央に触れた日は損切り（保守的）
            out.append((t, exit_px * (1 - SLIPPAGE) / entry - 1))
        elif dn:
            entry = min(b["open"], pl[t]) * (1 - SLIPPAGE)
            exit_px = mid[t] if b["high"] >= mid[t] else b["close"]
            out.append((t, 1 - exit_px * (1 + SLIPPAGE) / entry))
    return pd.Series(dict(out), dtype=float).sort_index()


def rsi2_dip(d):
    ok = (d["close"] > d["close"].rolling(200).mean()) & (rsi(d["close"]) < 10)
    return at_open(d, ok.shift(1).fillna(False).astype(int), 0.03)


def three_down(d):
    down = d["close"] < d["close"].shift(1)
    ok = down & down.shift(1) & down.shift(2) & (d["close"] > d["close"].rolling(100).mean())
    return at_open(d, ok.shift(1).fillna(False).astype(int), 0.03)


def exhaustion_short(d):
    prev_chg = d["close"].shift(1) / d["close"].shift(2) - 1
    gap = d["open"] / d["close"].shift(1) - 1
    side = pd.Series(np.where((prev_chg >= 0.05) & (gap >= 0.01), -1, 0), index=d.index)
    return at_open(d, side, 0.03)


def new_high_follow(d):
    c = d["close"]
    ok = (c >= c.rolling(60).max()) & (c > c.shift(1))
    return at_open(d, ok.shift(1).fillna(False).astype(int), 0.02)


def new_low_short(d):
    c = d["close"]
    ok = (c <= c.rolling(60).min()) & (c < c.rolling(25).mean())
    return at_open(d, -ok.shift(1).fillna(False).astype(int), 0.02)


def turn_of_month(d):
    idx = d.index
    month = pd.Series(idx.month, index=idx)
    last = month != month.shift(-1)  # 月の最終営業日（取引所の暦は前もって分かる）
    first = month != month.shift(1)
    pos = pd.Series(1, index=idx).groupby([idx.year, idx.month]).cumsum()
    window = last | (pos <= 3)
    window.iloc[-1] = False  # データ最終日は翌日の有無が分からないので使わない
    above = (d["close"] > d["close"].rolling(25).mean()).shift(1).fillna(False)
    return at_open(d, (window & above).astype(int), 0.03)


STRATEGIES = {
    "窓の逆張り": gap_fade,
    "出来高急増の追随": volume_follow,
    "NR7ブレイク": nr7_break,
    "RSI(2)押し目": rsi2_dip,
    "3日続落の反発": three_down,
    "前日大陽線の寄り天売り": exhaustion_short,
    "新高値の順張り": new_high_follow,
    "新安値の売り": new_low_short,
    "月替わりの買い": turn_of_month,
}


def caution(pf, n) -> str:
    """良すぎる・少なすぎる結果に印を付ける。PF 3 超はまず計算の誤りを疑う。"""
    if n is None or n < 100:
        return "回数不足"
    if pf is not None and pf > 3:
        return "要確認（良すぎる）"
    return ""


def stats(r: pd.Series) -> dict:
    if r.empty:
        return {"回数": 0}
    w, l = r[r > 0], r[r <= 0]
    return {
        "回数": len(r),
        "勝率%": round(len(w) / len(r) * 100, 1),
        "平均%": round(r.mean() * 100, 3),
        "PF": round(w.sum() / -l.sum(), 2) if l.sum() < 0 else np.inf,
    }


def conditions(r: pd.Series) -> pd.DataFrame:
    """各取引の日に、寄り付き前に分かっていた相場の状態を付ける。"""
    from market_regime import _close, _prev, features

    days = pd.DatetimeIndex(r.index).normalize()
    f = features(pd.DatetimeIndex(days.unique()))
    c = pd.DataFrame(index=days)
    c["地合い"] = f["地合い"].reindex(days).to_numpy()
    try:
        nk = _close("NIKKEI")
        trend = _prev(nk / nk.rolling(200).mean() - 1, pd.DatetimeIndex(days.unique()))
        c["日経の長期トレンド"] = np.where(trend.reindex(days).to_numpy() > 0, "200日線より上", "200日線より下")
        vix = f["VIX"].reindex(days).to_numpy()
        c["VIX"] = np.where(vix >= 20, "20以上（不安）", "20未満（平穏）")
    except FileNotFoundError:
        pass
    # 手法自身の直近の調子: その日より前の 50 回の平均がプラスかどうか（その日の結果は使わない）
    # 同じ日の他の取引の結果は、その朝にはまだ分からないので含めない（前日までに終わった取引だけ）
    vals, dts = r.to_numpy(), pd.DatetimeIndex(r.index).normalize()
    start = dts.searchsorted(dts, side="left")
    past = np.array([vals[max(0, j - 50):j].mean() if j >= 20 else np.nan for j in start])
    c["直近50回の調子"] = np.where(past > 0, "好調", np.where(~np.isnan(past), "不調", "不明"))
    return c


def by_condition(r: pd.Series) -> pd.DataFrame:
    """状態ごとの PF を、前半と後半に分けて出す。前半で良い状態が後半でも良ければ、使えるフィルター。"""
    r = r.sort_index()
    c = conditions(r)
    cut = int(len(r) * 0.6)
    rows = []
    for col in c.columns:
        for v in sorted(set(c[col].dropna())):
            m = (c[col] == v).to_numpy()
            first, second = r[m[:cut].tolist() + [False] * (len(r) - cut)], r[[False] * cut + m[cut:].tolist()]
            rows.append({"条件": col, "状態": v, "回数": int(m.sum()), "PF": stats(r[m]).get("PF"),
                         "前半PF": stats(first).get("PF"), "後半PF": stats(second).get("PF")})
    return pd.DataFrame(rows)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="daily", help="daily（設定の銘柄）か screen（約 500 銘柄）")
    a = ap.parse_args()
    data_dir: Path = DATA_DIR
    results = {k: [] for k in STRATEGIES}
    for code in codes(a.dir, data_dir):
        d = load_daily_any(code, data_dir, a.dir)
        if len(d) < 120:
            continue
        for name, fn in STRATEGIES.items():
            r = fn(d)
            if len(r):
                results[name].append(r)
    rows, years = [], {}
    for name, rs in results.items():
        if not rs:
            rows.append({"手法": name, "回数": 0})
            continue
        r = pd.concat(rs).sort_index()
        cut = r.index[int(len(r) * 0.6)] if len(r) > 10 else r.index[-1]
        first, second = r[r.index < cut], r[r.index >= cut]
        s = stats(r)
        rows.append({"手法": name, **s, "1日あたり": round(len(r) / r.index.nunique(), 2),
                     "前半PF": stats(first).get("PF"), "後半PF": stats(second).get("PF"),
                     "後半の始まり": cut.date()})
        years[name] = {y: stats(g).get("PF") for y, g in r.groupby(r.index.year)}
    pd.set_option("display.width", 220)
    print(f"■ 日足の手法ラボ（{a.dir}、滑り片道 {SLIPPAGE * 100:.1f}%、寄り→大引け）")
    print("  合格の目安: 回数 100 以上、全体 PF 1.2 以上、前半・後半どちらも PF 1.1 以上")
    t = pd.DataFrame(rows).sort_values("PF", ascending=False)
    t["注意"] = [caution(r.get("PF"), r.get("回数", 0)) for r in t.to_dict("records")]
    print(t.to_string(index=False))
    if years:
        print("\n■ 年別の PF（毎年安定しているか）")
        print(pd.DataFrame(years).T.to_string())
    print("\n■ 相場の状態別の PF（寄り付き前に分かる情報だけで、効く年・効かない年を見分けられるか）")
    print("  前半で良い状態が、後半でも良ければ、そのフィルターは本物の可能性が高い")
    for name, rs in results.items():
        if rs and sum(len(x) for x in rs) >= 100:
            print(f"\n【{name}】")
            print(by_condition(pd.concat(rs)).to_string(index=False))


if __name__ == "__main__":
    main()

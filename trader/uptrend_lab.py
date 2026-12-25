"""上げ相場で使える「買い」の手法を、全銘柄 10 年の日足（J-Quants、data/jq_daily）で確かめる（発注はしません）。

いまの 3 手法（窓下げ買い・パニック買い・寄り天売り）はどれも「行き過ぎの反動」を取るので、
相場が素直に上がり続ける時期は出番がない。その穴を埋める買い方があるかを調べる。

ルールは成績を見る前にここで固定した（DESIGNED 2026-12-15）。あとから都合よく変えない。

上げ相場の判定（前日の引けまでで分かる）:
    市場全体（売買の多い銘柄の 1 日の値動きの中央値をつないだ指数）が 25 日線より上で、
    25 日線が 5 日前より上向き。

手法（どれも買い。入るのは翌日の寄り）:
    A 押し目買い     : 25 日線より上で 25 日線が上向きの銘柄が、3 日続けて下げた
    B RSI2 押し目     : 同じく上向きの銘柄で、2 日 RSI が 10 未満
    C 新高値ブレイク : 終値が 60 日の最高値で、出来高が 20 日平均の 1.5 倍以上
    D 強い銘柄の小休止: 20 日の上昇率が上位 10%（その日の売買の多い銘柄の中で）で、前日は下げた
持ち方:
    1 日（寄り→大引け、いちにち信用）と、5 日（寄り→5 日目の大引け、損切り 5%）の 2 通り。
    損切りに触れた日は損切り値で負けとして数える（寄りで割り込んでいたら寄りの値段）。
コスト:
    滑り片道 0.1%。持ち越す分は信用の金利として 1 日 0.01% を引く。

比べる相手（これに勝てないなら手法の意味がない）:
    同じ日に入って同じだけ持った「市場全体の平均」。上げ相場ではただ持つだけで勝つので、
    勝率や PF だけでなく、市場全体よりどれだけ上か（超過）を見る。

成績は前半 6 割と後半 4 割に分ける。合格の目安:
    回数 100 以上、上げ相場の日で PF 1.2 以上、前半・後半とも PF 1.1 以上、かつ超過がどちらもプラス。

使い方:
    python uptrend_lab.py              # data/jq_daily（全銘柄 10 年）
    python uptrend_lab.py --dir screen # ほかのフォルダで試すとき
"""

from __future__ import annotations

import argparse

import numpy as np
import pandas as pd

from daily_strategies import load_daily_any
from loader import codes
from rss import DATA_DIR

SLIPPAGE = 0.001
CARRY = 0.0001  # 持ち越し 1 日あたりの金利の目安
MIN_TURNOVER = 5e8  # 20 日平均の売買代金（円）
HOLDS = {"1日": (1, 0.03), "5日": (5, 0.05)}


def rsi(close: pd.Series, n: int = 2) -> pd.Series:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    return 100 - 100 / (1 + up / dn.replace(0, np.nan))


def load_all(kind: str) -> dict[str, pd.DataFrame]:
    out = {}
    for code in codes(kind, DATA_DIR):
        try:
            d = load_daily_any(code, DATA_DIR, kind)
        except Exception:
            continue
        if len(d) < 120:
            continue
        d = d[~d.index.duplicated()].sort_index()
        d["turn20"] = (d["close"] * d["volume"]).rolling(20).mean()
        out[code] = d
    return out


def market_index(data: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """売買の多い銘柄の、その日の値動き（前日終値→終値）の中央値をつないだ指数と、上げ相場の判定。"""
    rets = []
    for d in data.values():
        r = d["close"].pct_change()
        liquid = d["turn20"].shift(1) >= MIN_TURNOVER
        rets.append(r[liquid & r.abs().lt(0.5)])
    med = pd.concat(rets, axis=1, sort=True).median(axis=1).dropna()
    idx = (1 + med).cumprod()
    ma = idx.rolling(25).mean()
    up = (idx > ma) & (ma > ma.shift(5))
    # 前日の引けまでで判定し、当日の朝に使う
    return pd.DataFrame({"idx": idx, "up_today": up.shift(1).fillna(False).astype(bool)})


def signals(d: pd.DataFrame, top20: pd.Series) -> dict[str, pd.Series]:
    """前日の引けで条件を満たしたか（True の翌日の寄りで入る）。"""
    c = d["close"]
    ma25 = c.rolling(25).mean()
    trend = (c > ma25) & (ma25 > ma25.shift(5))
    down = c < c.shift(1)
    vol_ok = d["volume"] >= 1.5 * d["volume"].rolling(20).mean().shift(1)
    liquid = d["turn20"] >= MIN_TURNOVER
    raw = {
        "A 押し目買い（3日続落）": trend & down & down.shift(1) & down.shift(2),
        "B RSI2 押し目": trend & (rsi(c) < 10),
        "C 新高値ブレイク（出来高1.5倍）": (c >= c.rolling(60).max()) & vol_ok,
        "D 強い銘柄の小休止": top20.reindex(d.index).fillna(False).astype(bool) & down,
    }
    return {k: (v & liquid).fillna(False) for k, v in raw.items()}


def trade(d: pd.DataFrame, i: int, hold: int, stop_pct: float) -> float | None:
    """i 日目の寄りで買い、hold 日目の大引けで売る。損切りに触れたら損切り値（寄りで割っていれば寄り）。"""
    if i + hold - 1 >= len(d):
        return None
    o, lo, cl = d["open"].to_numpy(), d["low"].to_numpy(), d["close"].to_numpy()
    entry = o[i]
    if not np.isfinite(entry) or entry <= 0:
        return None
    stop = entry * (1 - stop_pct)
    exit_px, days = cl[i + hold - 1], hold
    for k in range(i, i + hold):
        if k > i and o[k] <= stop:  # 翌日以降、寄りで損切りを割った
            exit_px, days = o[k], k - i + 1
            break
        if lo[k] <= stop:
            exit_px, days = stop, k - i + 1
            break
    return (exit_px * (1 - SLIPPAGE)) / (entry * (1 + SLIPPAGE)) - 1 - CARRY * (days - 1)


def stats(r: pd.Series) -> dict:
    if len(r) == 0:
        return {"回数": 0}
    w, l = r[r > 0], r[r <= 0]
    return {"回数": len(r), "勝率%": round(len(w) / len(r) * 100, 1), "平均%": round(r.mean() * 100, 3),
            "PF": round(w.sum() / -l.sum(), 2) if l.sum() < 0 else np.inf}


def pf(r: pd.Series):
    return stats(r).get("PF")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="jq_daily")
    a = ap.parse_args()
    data = load_all(a.dir)
    if not data:
        raise SystemExit(f"data/{a.dir} に日足がありません")
    mkt = market_index(data)
    up_days = mkt["up_today"]
    # 市場全体を同じ日に同じ日数持ったときの値動き（比べる相手）
    o_med = {}
    for h, (n, _) in HOLDS.items():
        parts = []
        for d in data.values():
            liquid = d["turn20"].shift(1) >= MIN_TURNOVER
            r = d["close"].shift(-(n - 1)) / d["open"] - 1
            parts.append(r[liquid & r.abs().lt(0.8)])
        o_med[h] = pd.concat(parts, axis=1, sort=True).mean(axis=1)
    # D 用：20 日の上昇率がその日の上位 10%
    mom = pd.concat({k: d["close"] / d["close"].shift(20) - 1 for k, d in data.items()}, axis=1)
    liq = pd.concat({k: d["turn20"] >= MIN_TURNOVER for k, d in data.items()}, axis=1).reindex(mom.index).fillna(False)
    mom = mom.where(liq)
    top = mom.ge(mom.quantile(0.9, axis=1), axis=0)

    rows = []
    for code, d in data.items():
        sig = signals(d, top[code] if code in top else pd.Series(False, index=d.index))
        for name, s in sig.items():
            hits = np.flatnonzero(s.to_numpy()[:-1]) + 1  # 条件の翌日に入る
            for i in hits:
                day = d.index[i]
                for h, (n, stop) in HOLDS.items():
                    r = trade(d, i, n, stop)
                    if r is None:
                        continue
                    base = o_med[h].get(day, np.nan)
                    rows.append((name, h, day, r, r - base if np.isfinite(base) else np.nan,
                                 bool(up_days.get(day, False))))
    t = pd.DataFrame(rows, columns=["手法", "持ち方", "日", "損益", "超過", "上げ相場"]).sort_values("日")
    if t.empty:
        raise SystemExit("取引がありませんでした")
    cut = t["日"].iloc[int(len(t) * 0.6)]
    out = []
    for (name, h, up), g in t.groupby(["手法", "持ち方", "上げ相場"]):
        r = g.set_index("日")["損益"]
        ex = g.set_index("日")["超過"]
        f, s = r[r.index < cut], r[r.index >= cut]
        out.append({"手法": name, "持ち方": h, "相場": "上げ" if up else "それ以外", **stats(r),
                    "前半PF": pf(f), "後半PF": pf(s),
                    "超過%(前半)": round(ex[ex.index < cut].mean() * 100, 3),
                    "超過%(後半)": round(ex[ex.index >= cut].mean() * 100, 3)})
    res = pd.DataFrame(out)
    ok = ((res["相場"] == "上げ") & (res["回数"] >= 100) & (res["PF"] >= 1.2) & (res["前半PF"] >= 1.1)
          & (res["後半PF"] >= 1.1) & (res["超過%(前半)"] > 0) & (res["超過%(後半)"] > 0))
    res["判定"] = np.where(ok, "合格", "")
    res.loc[res["PF"].astype(float) > 3, "判定"] = "要確認（良すぎる）"
    pd.set_option("display.width", 240)
    print(f"■ 上げ相場の買い手法（{a.dir}、{len(data)} 銘柄、{t['日'].min():%Y-%m-%d}〜{t['日'].max():%Y-%m-%d}）")
    print(f"  上げ相場の日: {int(up_days.sum())} / {len(up_days)} 日。後半の始まり {cut:%Y-%m-%d}")
    print("  超過 = 同じ日に市場全体を同じだけ持ったときより、1 回あたり何 % 上か")
    print(res.to_string(index=False))
    print("\n■ 比べる相手：上げ相場の日に市場全体を持ったとき（1 回あたりの平均）")
    for h in HOLDS:
        b = o_med[h][o_med[h].index.isin(up_days[up_days].index)]
        print(f"  {h}: {b.mean() * 100:+.3f}%（{len(b)} 日、コスト前）")
    print("\n■ 年別の PF（上げ相場の日だけ）")
    u = t[t["上げ相場"]]
    print(u.groupby(["手法", "持ち方", u["日"].dt.year])["損益"].apply(pf).unstack().to_string())


if __name__ == "__main__":
    main()

"""日足で検証できる 2 つの手法を試す（発注はしません）。

overnight: 前夜の米国市場が大きく動いた日に、寄り付きで同じ方向に入り、大引けで手仕舞う。
    銘柄ごとに、どの米国指数に一番つられるかを「前半の期間」だけで選び、「後半の期間」で成績を見る
    （後から都合よく選ぶズルを防ぐため）。
panic: 25 日移動平均から大きく下に離れた銘柄が、さらに窓を開けて下げて始まった日に、
    寄り付きで買って大引けで売る（急落日の反発狙い。BNF 型の考え方を日中に落としたもの）。

どちらも、日中の値動きは日足の高値・安値でしか分からないので、損切りに触れた日は
損切り値で負けたものとして数える（保守的）。

使い方:
    python fetch_us_data.py            # 先に米国データを取る（overnight のみ必要）
    python daily_strategies.py overnight
    python daily_strategies.py panic [--dir screen]   # screen を指定すると選別ツールの約 500 銘柄で試す
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from loader import codes, load_daily
from rss import DATA_DIR

SLIPPAGE = 0.0005  # 片道
US_FACTORS = ["SP500", "NASDAQ", "SOX", "USDJPY"]
MIN_CORR = 0.1  # 前半でこれより弱い関係しかない銘柄は対象外（偶然の相関を拾わない）


def load_us(name: str, data_dir: Path = DATA_DIR) -> pd.Series:
    """米国の日次リターン。index は米国の取引日。"""
    df = pd.read_csv(data_dir / "us" / f"{name}.csv", index_col=0, parse_dates=True)
    return df["close"].pct_change().dropna()


def align_overnight(jp_index: pd.DatetimeIndex, us: pd.Series) -> pd.Series:
    """日本の各営業日 d に、d より前の最後の米国取引日のリターンを対応させる。

    米国の d-1 の取引は日本時間の d の朝に終わるので、寄り付き前に分かっている情報だけを使う。
    """
    us = us.sort_index()
    pos = us.index.searchsorted(jp_index, side="left") - 1
    vals = np.where(pos >= 0, us.to_numpy()[np.clip(pos, 0, None)], np.nan)
    return pd.Series(vals, index=jp_index)


def day_trade(d: pd.DataFrame, side: pd.Series, stop_pct: float) -> pd.Series:
    """寄りで side 方向に入り、引けで出る。損切りに触れたら損切り値で出たとみなす。リターン（率）を返す。"""
    side = side.reindex(d.index).fillna(0)
    entry = d["open"] * (1 + SLIPPAGE * side)
    stop = d["open"] * (1 - stop_pct * side)
    hit = np.where(side > 0, d["low"] <= stop, np.where(side < 0, d["high"] >= stop, False))
    exit_px = np.where(hit, stop, d["close"]) * (1 - SLIPPAGE * side)
    ret = (exit_px / entry - 1) * side
    return pd.Series(np.where(side != 0, ret, np.nan), index=d.index).dropna()


def stats(r: pd.Series) -> dict:
    if r.empty:
        return {"回数": 0}
    wins, losses = r[r > 0], r[r <= 0]
    return {
        "回数": len(r),
        "勝率%": round(len(wins) / len(r) * 100, 1),
        "平均%": round(r.mean() * 100, 3),
        "PF": round(wins.sum() / -losses.sum(), 2) if losses.sum() < 0 else np.inf,
        "合計%": round(r.sum() * 100, 1),
    }


def overnight(data_dir: Path = DATA_DIR, kind: str = "daily", threshold: float = 0.015, stop_pct: float = 0.02):
    us = {n: load_us(n, data_dir) for n in US_FACTORS if (data_dir / "us" / f"{n}.csv").exists()}
    rows, all_r = [], []
    for code in codes(kind, data_dir):
        d = load_daily_any(code, data_dir, kind)
        if len(d) < 300:
            continue
        d = d.assign(oc=d["close"] / d["open"] - 1)
        half = d.index[len(d) // 2]
        train, test = d[d.index < half], d[d.index >= half]
        # 前半で、寄り→引けのリターンと一番強く同じ向きに動く米国指数を選ぶ
        best, best_c = None, 0.0
        for n, s in us.items():
            x = align_overnight(train.index, s)
            c = x.corr(train["oc"])
            if pd.notna(c) and abs(c) > abs(best_c):
                best, best_c = n, c
        if best is None or abs(best_c) < MIN_CORR:
            continue
        x = align_overnight(test.index, us[best])
        side = pd.Series(np.where(x >= threshold, 1, np.where(x <= -threshold, -1, 0)), index=test.index)
        side = side * np.sign(best_c)  # 逆に動く関係なら逆向きに入る
        r = day_trade(test, side, stop_pct)
        all_r.append(r)
        rows.append({"code": code, "指数": best, "前半の相関": round(best_c, 3), **stats(r)})
    return _finish(rows, all_r)


def panic(data_dir: Path = DATA_DIR, kind: str = "daily", deviation: float = -0.10, gap: float = -0.02, stop_pct: float = 0.03):
    rows, all_r = [], []
    for code in codes(kind, data_dir):
        d = load_daily_any(code, data_dir, kind)
        if len(d) < 60:
            continue
        ma = d["close"].rolling(25).mean()
        dev_prev = (d["close"] / ma - 1).shift(1)  # 前日の終値時点の乖離（寄り前に分かる）
        g = d["open"] / d["close"].shift(1) - 1
        side = pd.Series(np.where((dev_prev <= deviation) & (g <= gap), 1, 0), index=d.index)
        r = day_trade(d, side, stop_pct)
        if len(r):
            all_r.append(r)
            rows.append({"code": code, **stats(r)})
    return _finish(rows, all_r)


SURPRISE_FACTORS = ["SP500", "NASDAQ", "SOX", "USDJPY", "NIKKEI_FUT", "US10Y", "COPPER", "OIL", "NVDA", "MU", "BANKS"]


def gap_surprise(data_dir: Path = DATA_DIR, kind: str = "daily", threshold: float = 0.02, stop_pct: float = 0.03):
    """窓の大きさが、前夜の米国の材料から見込める大きさとずれた分を取る。

    銘柄ごとに、前半の期間で「窓（寄り÷前日終値）」と一番よく連動する米国の材料を選び、
    窓 ≒ 係数 × 材料の変化率 の係数を前半だけで決める。後半の期間で、実際の窓が見込みより
    threshold 以上大きければ行き過ぎとして逆向きに、寄りで入って引けで手仕舞う。
    （逆に「見込みより小さい窓は追いつく方向に動く」なら、この手法の PF は 1 を下回る）
    """
    us = {n: load_us(n, data_dir) for n in SURPRISE_FACTORS if (data_dir / "us" / f"{n}.csv").exists()}
    rows, all_r = [], []
    for code in codes(kind, data_dir):
        d = load_daily_any(code, data_dir, kind)
        if len(d) < 300:
            continue
        gap = d["open"] / d["close"].shift(1) - 1
        half = d.index[len(d) // 2]
        tr = d.index < half
        best, best_c, beta = None, 0.0, 0.0
        for n, s in us.items():
            x = align_overnight(d.index, s)
            c = x[tr].corr(gap[tr])
            if pd.notna(c) and abs(c) > abs(best_c):
                xv, gv = x[tr], gap[tr]
                ok = xv.notna() & gv.notna()
                best, best_c = n, c
                beta = float(np.polyfit(xv[ok], gv[ok], 1)[0])
        if best is None or abs(best_c) < 0.2:
            continue
        x = align_overnight(d.index, us[best])
        surprise = gap - beta * x
        test = ~tr
        side = pd.Series(np.where(surprise >= threshold, -1, np.where(surprise <= -threshold, 1, 0)), index=d.index)
        side[~test] = 0
        r = day_trade(d[test], side[test], stop_pct)
        if len(r):
            all_r.append(r)
            rows.append({"code": code, "材料": best, "窓との相関": round(best_c, 2), "係数": round(beta, 2), **stats(r)})
    return _finish(rows, all_r)


def load_daily_any(code: str, data_dir: Path, kind: str) -> pd.DataFrame:
    if kind == "daily":
        return load_daily(code, data_dir)
    from loader import _clean

    df = pd.read_csv(data_dir / kind / f"{code}.csv", dtype=str)
    df.index = pd.to_datetime(df["日付"].str.replace("/", "-").str[:10])
    return _clean(df)


def _finish(rows, all_r):
    per = pd.DataFrame(rows)
    if not all_r:
        return per, pd.DataFrame()
    r = pd.concat(all_r)
    by_year = pd.DataFrame({y: stats(g) for y, g in r.groupby(r.index.year)}).T
    by_year.loc["全体"] = stats(r)
    return per, by_year


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("strategy", choices=["overnight", "panic", "surprise"])
    ap.add_argument("--dir", default="daily", help="daily（設定の銘柄）か screen（選別ツールの約 500 銘柄）")
    a = ap.parse_args()
    per, by_year = {"overnight": overnight, "panic": panic, "surprise": gap_surprise}[a.strategy](kind=a.dir)
    pd.set_option("display.width", 200)
    print("■ 銘柄別\n", per.to_string(index=False) if not per.empty else "該当なし")
    print("\n■ 年別（毎年安定して勝てているかを見る）\n", by_year.to_string() if not by_year.empty else "該当なし")

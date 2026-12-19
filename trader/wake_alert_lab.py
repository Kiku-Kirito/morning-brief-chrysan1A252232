"""「明日（今朝）は全体が売られそう」を、寄りの前にどれだけ当てられるか（発注はしません）。DESIGNED 2026-12-18。

目的：窓下げの買い・急落の戻りは「寄りで全体が売られた日」（売買の多い銘柄のうち、-3% 以上の窓下げが 31 銘柄以上、
または急落の条件が 11 銘柄以上）にだけ入る。そういう日は年に十数日しかないので、その日だけ早起きすれば足りる。
朝 7:00 ごろまでに分かる情報で、その日を当てられれば、「起こす知らせ」を出せる。

使う情報（日本時間の朝 7 時ごろには全部分かる）:
    CME の日経平均先物（NIY=F）の終値 ÷ 前日の日経平均の終値 − 1（＝寄りの窓の見込み）
    S&P500・NASDAQ・SOX（半導体）の前日の値動き、ドル円の値動き
ルールは前半の期間だけで決め（しきい値）、後半で当たり具合を見る。

出すもの:
    しきい値ごとに、知らせを出した日数（年あたり）、そのうち本当に売られた日の割合（当たり）、
    売られた日のうち知らせが出ていた割合（取りこぼしの少なさ）。前半・後半それぞれ。

使う日足: data/jq_daily（全銘柄 10 年）、data/us（fetch_us_data.py）。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from daily_strategies import align_overnight
from rss import DATA_DIR

MIN_TURNOVER = 5e8
GAPDOWN, PANIC_GAP, PANIC_DEV, PANIC_MIN_VOL = -0.03, -0.02, -0.10, 3.1
GD_LINE, PN_LINE = int(__import__("os").environ.get("GD_LINE", 31)), 11


def gate_days() -> pd.DataFrame:
    parts = []
    for p in (DATA_DIR / "jq_daily").glob("*.csv"):
        d = pd.read_csv(p, dtype=str)
        if len(d) < 60:
            continue
        idx = pd.to_datetime(d["日付"].str.replace("/", "-").str[:10])
        o = pd.to_numeric(d["始値"], errors="coerce").to_numpy()
        c = pd.to_numeric(d["終値"], errors="coerce")
        v = pd.to_numeric(d["出来高"], errors="coerce")
        c.index = v.index = idx
        o = pd.Series(o, index=idx)
        liquid = (c * v).rolling(20).mean().shift(1) >= MIN_TURNOVER
        gap = o / c.shift(1) - 1
        dev = (c / c.rolling(25).mean() - 1).shift(1)
        vol = (c.pct_change().rolling(20).std() * 100).shift(1)
        parts.append(pd.DataFrame({"gd": (liquid & (gap <= GAPDOWN)).astype(int),
                                   "pn": (liquid & (dev <= PANIC_DEV) & (gap <= PANIC_GAP) & (vol >= PANIC_MIN_VOL)).astype(int),
                                   "n": liquid.astype(int)}))
    b = pd.concat(parts).groupby(level=0).sum()
    b = b[b["n"] >= 0.5 * b["n"].median()]  # 銘柄が少なすぎる日（データの抜け）は除く
    b["gate"] = (b["gd"] >= GD_LINE) | (b["pn"] >= PN_LINE)
    return b


def us(name: str) -> pd.Series:
    df = pd.read_csv(DATA_DIR / "us" / f"{name}.csv", index_col=0, parse_dates=True)
    return df["close"].sort_index()


def main() -> None:
    b = gate_days()
    days = b.index
    feat = pd.DataFrame(index=days)
    nk = us("NIKKEI")
    # 前営業日の日経平均の終値（日本の日付で前の日）
    pos = nk.index.searchsorted(days, side="left") - 1
    feat["nk_prev"] = np.where(pos >= 0, nk.to_numpy()[np.clip(pos, 0, None)], np.nan)
    fut = us("NIKKEI_FUT")
    feat["fut"] = align_overnight(days, fut).to_numpy()
    feat["窓の見込み%"] = (feat["fut"] / feat["nk_prev"] - 1) * 100
    for n in ("SP500", "NASDAQ", "SOX", "USDJPY"):
        try:
            feat[n + "%"] = align_overnight(days, us(n).pct_change()).to_numpy() * 100
        except FileNotFoundError:
            pass
    feat = feat.join(b[["gate", "gd", "pn"]]).dropna(subset=["窓の見込み%"])
    cut = feat.index[int(len(feat) * 0.5)]
    first, second = feat[feat.index < cut], feat[feat.index >= cut]
    yrs1 = (first.index[-1] - first.index[0]).days / 365.25
    yrs2 = (second.index[-1] - second.index[0]).days / 365.25
    print(f"■ 起こす知らせの当たり具合（{feat.index[0]:%Y-%m-%d}〜{feat.index[-1]:%Y-%m-%d}、後半の始まり {cut:%Y-%m-%d}）")
    print(f"  全体が売られた日（入る日）: 前半 {int(first['gate'].sum())} 日（年 {first['gate'].sum() / yrs1:.1f}）、"
          f"後半 {int(second['gate'].sum())} 日（年 {second['gate'].sum() / yrs2:.1f}）")
    rows = []
    for col in [c for c in feat.columns if c.endswith("%")]:
        for th in (-0.5, -0.75, -1.0, -1.25, -1.5, -2.0, -2.5, -3.0):
            r = {"材料": col, "しきい値%": th}
            for name, part, yrs in (("前半", first, yrs1), ("後半", second, yrs2)):
                alert = part[col] <= th
                hit = alert & part["gate"]
                r[f"{name}:知らせ/年"] = round(alert.sum() / yrs, 1)
                r[f"{name}:当たり%"] = round(hit.sum() / max(1, alert.sum()) * 100, 1)
                r[f"{name}:拾えた%"] = round(hit.sum() / max(1, part["gate"].sum()) * 100, 1)
            rows.append(r)
    t = pd.DataFrame(rows)
    # 前半だけで選ぶ：入る日の 80% 以上を拾えるもののうち、知らせの日数が一番少ないもの（材料ごと）
    best = (t[t["前半:拾えた%"] >= 80].sort_values("前半:知らせ/年").groupby("材料").head(1))
    pd.set_option("display.width", 240)
    print("\n■ 材料・しきい値ごと（知らせ/年 = 起きる日数、当たり% = そのうち本当に入る日、拾えた% = 入る日のうち知らせが出ていた割合）")
    print(t.to_string(index=False))
    print("\n■ 前半で選んだもの（入る日の 8 割以上を拾える中で、起きる日が一番少ない）→ 後半の成績を見る")
    print(best.to_string(index=False) if len(best) else "なし")
    print("\n  参考：入る日に知らせが出なかった日（後半、窓の見込みが小さかったのに全体が売られた日）")
    miss = second[second["gate"] & (second["窓の見込み%"] > -1.0)]
    print(miss[["窓の見込み%", "gd", "pn"]].round(2).tail(15).to_string() if len(miss) else "  なし")


if __name__ == "__main__":
    main()

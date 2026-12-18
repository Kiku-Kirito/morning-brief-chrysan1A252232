"""朝 9:00 に起きていなくても回せる形を確かめる（発注はしません）。DESIGNED 2026-12-18、ルールは成績を見る前に固定。

いまの 3 手法（窓下げの買い・急落の戻り・寄り天売り）を、入り方だけ変えて比べる。条件（前日までの情報・寄りの窓・
前日の TOPIX・荒さ）はペーパーと同じ。
    A 寄りで入る（今のやり方。全体の売られ方の条件あり）
    B 10:00 に入る（条件は同じ。全体の売られ方は 9:06 に分かるので使える）
    C 12:30（後場の寄り）に入る
    D 前の晩に予約（寄指）。寄りで条件に合えば約定。全体の売られ方の条件は使えない。損切りの逆指値も予約できる前提
    E D と同じで、損切りなし（いちにち信用は大引けで自動的に返済される）
どれも大引けで手仕舞い。損切りは入った値段から 3%（触れたらその値段。寄り付き・足の始まりで飛び越えていたら、その値段）。

データ: 1 分足は J-Quants（data/jq_min1、約 217 銘柄・2 年、分割の調整なし）。窓や値段は 1 分足だけで計算し、
荒さ・25 日線からの離れ・全体の売られ方・売買代金は日足（data/jq_daily、調整後）の比率から取る（調整の有無で比率は変わらない）。
コストは片道 0.1%（往復 0.2%）。成績は前半・後半に分ける。

使い方:
    python late_entry_lab.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from rss import DATA_DIR

COST = 0.001
STOP = 0.03
MIN_TURNOVER = 5e8
GAPDOWN, PANIC_GAP, PANIC_DEV, EXHAUST, EXHAUST_GAP = -0.03, -0.02, -0.10, 0.05, 0.01
PANIC_MIN_VOL, EXHAUST_MIN_VOL = 3.1, 3.9
GAPDOWN_MIN_BREADTH, PANIC_MIN_BREADTH = 31, 11
TOPIX_FLOOR = -0.01


def load_daily(code: str) -> pd.DataFrame | None:
    p = DATA_DIR / "jq_daily" / f"{code}.csv"
    if not p.exists():
        return None
    d = pd.read_csv(p, dtype=str)
    d.index = pd.to_datetime(d["日付"].str.replace("/", "-").str[:10])
    d = pd.DataFrame({k: pd.to_numeric(d[c], errors="coerce") for k, c in
                      [("o", "始値"), ("h", "高値"), ("l", "安値"), ("c", "終値"), ("v", "出来高")]}, index=d.index)
    d = d.dropna().sort_index()
    return d[~d.index.duplicated(keep="last")]


def features(d: pd.DataFrame) -> pd.DataFrame:
    """前日の引けまでで分かる値（その日の朝に使う）。"""
    c = d["c"]
    f = pd.DataFrame(index=d.index)
    f["dev25"] = (c / c.rolling(25).mean() - 1).shift(1)
    f["vol20"] = (c.pct_change().rolling(20).std() * 100).shift(1)
    f["chg1"] = (c / c.shift(1) - 1).shift(1)  # 前日の値動き
    f["turn20"] = (c * d["v"]).rolling(20).mean().shift(1)
    f["gap"] = d["o"] / c.shift(1) - 1  # 当日の寄りの窓（寄りで分かる）
    return f


def breadth(all_feat: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """全銘柄の日足から、その日の寄りで窓下げ・急落の条件に合った銘柄数を数える（9:06 には分かる値）。"""
    parts = []
    for f in all_feat.values():
        liquid = f["turn20"] >= MIN_TURNOVER
        g = f["gap"]
        parts.append(pd.DataFrame({"gd": (liquid & (g <= GAPDOWN)).astype(int),
                                   "pn": (liquid & (f["dev25"] <= PANIC_DEV) & (g <= PANIC_GAP)
                                          & (f["vol20"] >= PANIC_MIN_VOL)).astype(int)}))
    b = pd.concat(parts).groupby(level=0).sum()
    return b


def topix_prev() -> pd.Series:
    p = DATA_DIR / "jq" / "topix.csv"
    if p.exists():
        t = pd.read_csv(p)
        dc = next(c for c in t.columns if c.lower() == "date")
        cc = next((c for c in t.columns if c in ("C", "Close", "close")), None)
        if cc:
            s = pd.Series(pd.to_numeric(t[cc], errors="coerce").to_numpy(), index=pd.to_datetime(t[dc])).sort_index()
            return s.pct_change().shift(1)  # 前日の TOPIX の騰落（その日の朝に分かる）
    print("★ data/jq/topix.csv がないため、前日 TOPIX の条件は使いません")
    return pd.Series(dtype=float)


def load_min(code: str) -> pd.DataFrame | None:
    p = DATA_DIR / "jq_min1" / f"{code}.csv"
    if not p.exists():
        return None
    m = pd.read_csv(p, dtype=str)
    m["day"] = pd.to_datetime(m["日付"].str.replace("/", "-").str[:10])
    m["t"] = m["時刻"].astype(str).str[:5]
    for k, c in [("o", "始値"), ("h", "高値"), ("l", "安値"), ("c", "終値")]:
        m[k] = pd.to_numeric(m[c], errors="coerce")
    return m.dropna(subset=["o", "h", "l", "c"]).sort_values(["day", "t"])


def run_trade(bars: pd.DataFrame, side: int, start: str, entry_px: float | None = None, stop: bool = True) -> float | None:
    """start 時刻以降の最初の足の始値（entry_px があればその値段）で入り、大引けで出る。"""
    b = bars[bars["t"] >= start]
    if b.empty:
        return None
    entry = float(entry_px if entry_px is not None else b["o"].iloc[0])
    sp = entry * (1 - STOP * side)
    exit_px = float(b["c"].iloc[-1])
    if stop:
        for o, h, lo in zip(b["o"], b["h"], b["l"]):
            if side > 0 and lo <= sp:
                exit_px = min(o, sp)
                break
            if side < 0 and h >= sp:
                exit_px = max(o, sp)
                break
    return (exit_px / entry - 1) * side - 2 * COST


def pf(r: pd.Series):
    w, l = r[r > 0].sum(), -r[r <= 0].sum()
    return round(w / l, 2) if l > 0 else np.inf


def main() -> None:
    min_codes = sorted(p.stem for p in (DATA_DIR / "jq_min1").glob("*.csv"))
    if not min_codes:
        raise SystemExit("data/jq_min1 に 1 分足がありません")
    all_feat = {}
    for p in (DATA_DIR / "jq_daily").glob("*.csv"):
        d = load_daily(p.stem)
        if d is not None and len(d) > 60:
            all_feat[p.stem] = features(d)
    br = breadth(all_feat)
    tpx = topix_prev()
    rows = []
    for code in min_codes:
        f = all_feat.get(code)
        m = load_min(code)
        if f is None or m is None or m.empty:
            continue
        days = m.groupby("day")
        prev_close = None
        for day, bars in days:
            if bars["t"].iloc[0] > "09:10":  # 寄りが遅い日（特別気配など）は寄りの値段が分からないので飛ばす
                prev_close = float(bars["c"].iloc[-1])
                continue
            o = float(bars["o"].iloc[0])
            pc, prev_close = prev_close, float(bars["c"].iloc[-1])
            if pc is None or day not in f.index:
                continue
            gap = o / pc - 1
            if abs(gap) > 0.3:  # 分割などで基準が違う
                continue
            x = f.loc[day]
            if not (x["turn20"] >= MIN_TURNOVER):
                continue
            t_ok = (tpx.get(day, np.nan) > TOPIX_FLOOR) if len(tpx) else True
            b = br.loc[day] if day in br.index else None
            cands = []
            if gap <= GAPDOWN and t_ok:
                cands.append(("窓下げの買い", 1, b is not None and b["gd"] >= GAPDOWN_MIN_BREADTH))
            if x["dev25"] <= PANIC_DEV and gap <= PANIC_GAP and x["vol20"] >= PANIC_MIN_VOL and t_ok:
                cands.append(("急落の戻り", 1, b is not None and b["pn"] >= PANIC_MIN_BREADTH))
            if x["chg1"] >= EXHAUST and gap >= EXHAUST_GAP and x["vol20"] >= EXHAUST_MIN_VOL:
                cands.append(("寄り天売り", -1, True))  # 寄り天売りは全体の条件なし
            for name, side, breadth_ok in cands:
                res = {}
                if breadth_ok:
                    res["A 寄り（今）"] = run_trade(bars, side, "09:00", entry_px=o)
                    res["B 10:00に入る"] = run_trade(bars, side, "10:00")
                    res["C 12:30に入る"] = run_trade(bars, side, "12:30")
                res["D 前夜予約（損切りあり）"] = run_trade(bars, side, "09:00", entry_px=o)
                res["E 前夜予約（損切りなし）"] = run_trade(bars, side, "09:00", entry_px=o, stop=False)
                for k, r in res.items():
                    if r is not None:
                        rows.append((name, k, day, r))
    t = pd.DataFrame(rows, columns=["手法", "入り方", "日", "損益"])
    if t.empty:
        raise SystemExit("取引がありませんでした")
    cut = t["日"].sort_values().iloc[int(len(t) * 0.5)]
    out = []
    for (name, how), g in t.groupby(["手法", "入り方"]):
        r = g["損益"]
        out.append({"手法": name, "入り方": how, "回数": len(r), "勝率%": round((r > 0).mean() * 100, 1),
                    "平均%": round(r.mean() * 100, 3), "PF": pf(r),
                    "前半PF": pf(g.loc[g["日"] < cut, "損益"]), "後半PF": pf(g.loc[g["日"] >= cut, "損益"])})
    res = pd.DataFrame(out)
    pd.set_option("display.width", 220)
    print(f"■ 朝起きていなくても回せるか（1 分足 {len(min_codes)} 銘柄、{t['日'].min():%Y-%m-%d}〜{t['日'].max():%Y-%m-%d}、"
          f"往復コスト {COST * 200:.1f}%、後半の始まり {cut:%Y-%m-%d}）")
    print("  合格の目安: 回数 100 以上、PF 1.2 以上、前半・後半とも 1.1 以上。A（今のやり方）より大きく落ちないか")
    print(res.to_string(index=False))


if __name__ == "__main__":
    main()

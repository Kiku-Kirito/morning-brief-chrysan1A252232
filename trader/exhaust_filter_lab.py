"""寄り天売りが「上げ相場の日」に踏まれるのを避けられるか（発注はしません）。DESIGNED 2026-12-21、区切りは成績を見る前に固定。

きっかけ: 12/17 に寄り天売り 4 件が全敗（寄りのあともさらに上がる日）。Rihito さんの問い「それを回避する案は？」。
同じ信号（前日 +5% 以上・寄りが前日終値 +1% 以上・荒さ 3.9 以上・売買代金 5 億以上）を、寄りの時点で分かる
材料ごとに分けて、前半・後半とも成績が悪い区分があるか（＝休めば良くなるか）を見る。

  1 日足（data/jq_daily 全銘柄 10 年。寄りで売り、大引けで買い戻し。損切り 3% は日足の高値で判定し、
    触れたら必ず -3%（順番が分からないので不利な側に数える））
      a 前夜の米国（NASDAQ・SOX の騰落）          ← data/us（fetch_us_data.py）
      b TOPIX の流れ（前日終値の 25 日線からの離れ）  ← data/jq/topix.csv
      c 寄りの地合い（売買の多い銘柄のうち、窓を開けて高く始まった割合。9:06 に分かる）
      d その銘柄自身の窓の大きさ、前日の上げ幅
  2 1 分足（data/jq_min1 約 217 銘柄 2 年）: 寄りですぐ売らず「寄り天を確かめてから」売る
      A 寄りで売る（今）
      B 9:15 に売る（条件なし）            C 9:15 の値段が寄りより下のときだけ売る
      D 9:30 に売る（条件なし）            E 9:30 の値段が寄りより下のときだけ売る
往復コスト 0.2%。合格の目安：休む区分が前半・後半とも PF 1 未満で、休んだあとの残りが両半分とも良くなること。

使い方:
    python exhaust_filter_lab.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from rss import DATA_DIR

COST = 0.001
STOP = 0.03
MIN_TURNOVER = 5e8
EXHAUST, EXHAUST_GAP, EXHAUST_MIN_VOL = 0.05, 0.01, 3.9


def pf(r: pd.Series):
    w, l = r[r > 0].sum(), -r[r <= 0].sum()
    return round(w / l, 2) if l > 0 else np.inf


def load_daily(p) -> pd.DataFrame | None:
    d = pd.read_csv(p, dtype=str)
    if len(d) < 60:
        return None
    d.index = pd.to_datetime(d["日付"].str.replace("/", "-").str[:10])
    d = pd.DataFrame({k: pd.to_numeric(d[c], errors="coerce") for k, c in
                      [("o", "始値"), ("h", "高値"), ("l", "安値"), ("c", "終値"), ("v", "出来高")]}, index=d.index)
    d = d.dropna().sort_index()
    return d[~d.index.duplicated(keep="last")]


def daily_signals():
    sigs, breadth = [], []
    for p in sorted((DATA_DIR / "jq_daily").glob("*.csv")):
        d = load_daily(p)
        if d is None:
            continue
        c = d["c"]
        liquid = (c * d["v"]).rolling(20).mean().shift(1) >= MIN_TURNOVER
        gap = d["o"] / c.shift(1) - 1
        chg1 = (c / c.shift(1) - 1).shift(1)
        vol20 = (c.pct_change().rolling(20).std() * 100).shift(1)
        breadth.append(pd.DataFrame({"up": (liquid & (gap >= 0.005)).astype(int),
                                     "dn": (liquid & (gap <= -0.005)).astype(int), "n": liquid.astype(int)}))
        hit = liquid & (chg1 >= EXHAUST) & (gap >= EXHAUST_GAP) & (vol20 >= EXHAUST_MIN_VOL) & (gap.abs() < 0.3)
        for day in d.index[hit.fillna(False)]:
            o, h, cl = d.at[day, "o"], d.at[day, "h"], d.at[day, "c"]
            ret = -STOP if h >= o * (1 + STOP) else -(cl / o - 1)
            sigs.append({"code": p.stem, "日": day, "損益": ret - 2 * COST, "窓%": gap[day] * 100,
                         "前日%": chg1[day] * 100})
    b = pd.concat(breadth).groupby(level=0).sum()
    b = b[b["n"] >= 0.5 * b["n"].median()]
    b["上げ寄り%"] = b["up"] / b["n"] * 100
    return pd.DataFrame(sigs), b


def us_overnight(days: pd.DatetimeIndex) -> pd.DataFrame:
    from daily_strategies import align_overnight

    out = pd.DataFrame(index=days)
    for n in ("NASDAQ", "SOX"):
        p = DATA_DIR / "us" / f"{n}.csv"
        if p.exists():
            s = pd.read_csv(p, index_col=0, parse_dates=True)["close"].sort_index()
            out[n + "%"] = align_overnight(days, s.pct_change()).to_numpy() * 100
        else:
            print(f"★ data/us/{n}.csv がありません")
    return out


def topix_dev(days: pd.DatetimeIndex) -> pd.Series:
    p = DATA_DIR / "jq" / "topix.csv"
    if not p.exists():
        print("★ data/jq/topix.csv がありません")
        return pd.Series(np.nan, index=days)
    t = pd.read_csv(p)
    dc = next(c for c in t.columns if c.lower() == "date")
    cc = next(c for c in t.columns if c in ("C", "Close", "close"))
    s = pd.Series(pd.to_numeric(t[cc], errors="coerce").to_numpy(), index=pd.to_datetime(t[dc])).sort_index()
    dev = ((s / s.rolling(25).mean() - 1) * 100).shift(1)  # 前日の引けで分かる
    return dev.reindex(days)


def bucket_table(t: pd.DataFrame, col: str, edges: list[float], cut) -> pd.DataFrame:
    rows = []
    labels = [f"{a:g}〜{b:g}" for a, b in zip([-np.inf] + edges, edges + [np.inf])]
    t = t.assign(区分=pd.cut(t[col], [-np.inf] + edges + [np.inf], labels=labels, right=False))
    for lab, g in t.groupby("区分", observed=True):
        a, b = g[g["日"] < cut]["損益"], g[g["日"] >= cut]["損益"]
        rows.append({"材料": col, "区分": lab, "回数": len(g), "平均%": round(g["損益"].mean() * 100, 2),
                     "PF": pf(g["損益"]), "前半回数": len(a), "前半PF": pf(a), "後半回数": len(b), "後半PF": pf(b)})
    return pd.DataFrame(rows)


def part_daily() -> None:
    t, b = daily_signals()
    if t.empty:
        print("日足の信号がありません")
        return
    days = pd.DatetimeIndex(t["日"].unique()).sort_values()
    t = t.merge(us_overnight(days), left_on="日", right_index=True, how="left")
    t["TOPIX25日線%"] = t["日"].map(topix_dev(days))
    t["上げ寄り%"] = t["日"].map(b["上げ寄り%"])
    t = t.sort_values("日").reset_index(drop=True)
    cut = t["日"].iloc[len(t) // 2]
    print(f"■ 1 日足：寄り天売り {len(t)} 回（{t['日'].min():%Y-%m-%d}〜{t['日'].max():%Y-%m-%d}、後半の始まり {cut:%Y-%m-%d}）")
    print(f"  全体: PF {pf(t['損益'])}（前半 {pf(t[t['日'] < cut]['損益'])}・後半 {pf(t[t['日'] >= cut]['損益'])}）、平均 {t['損益'].mean() * 100:.2f}%")
    # 上げ寄り% の区切りは前半の 3 等分で決める
    q = t[t["日"] < cut]["上げ寄り%"].quantile([1 / 3, 2 / 3]).round(0).tolist()
    tabs = [bucket_table(t, "NASDAQ%", [-1, 0, 1, 2], cut), bucket_table(t, "SOX%", [-2, 0, 2, 3], cut),
            bucket_table(t, "TOPIX25日線%", [-3, 0, 3], cut), bucket_table(t, "上げ寄り%", q, cut),
            bucket_table(t, "窓%", [3, 6, 10], cut), bucket_table(t, "前日%", [8, 12, 18], cut)]
    pd.set_option("display.width", 240)
    print(pd.concat(tabs).to_string(index=False))
    print("  見方：前半・後半とも PF が 1 を大きく下回る区分があれば、その日は休む候補（回数 100 以上で判断）")
    # 普通に起きる負けの幅（12/22 Rihito に約束）：10 年の取引から、日ごとのまとまりのまま n 回分を無作為に引き直す。
    # 同じ日の取引は一緒に動くので、1 件ずつではなく日単位で引く（1 日最大 2 件 = 今の上限に合わせる）
    rng = np.random.default_rng(0)
    byday = [g["損益"].to_numpy()[:2] for _, g in t.groupby("日")]
    print("\n■ 普通に起きる成績の幅（10 年の取引から、同じ件数を 1 万回引き直した場合）")
    for n in (18, 30, 50):
        wins, pfs = [], []
        for _ in range(10000):
            r = []
            while len(r) < n:
                r.extend(byday[rng.integers(len(byday))])
            r = np.array(r[:n])
            wins.append((r > 0).mean() * 100)
            w, l = r[r > 0].sum(), -r[r <= 0].sum()
            pfs.append(w / l if l > 0 else 9.9)
        wins, pfs = np.array(wins), np.array(pfs)
        print(f"  {n} 件：勝率 下位 5% {np.percentile(wins, 5):.0f}%・下位 1% {np.percentile(wins, 1):.0f}%、"
              f"PF 下位 5% {np.percentile(pfs, 5):.2f}・下位 1% {np.percentile(pfs, 1):.2f}、"
              f"勝率 30% 未満かつ PF 1 未満になる割合 {((wins < 30) & (pfs < 1)).mean() * 100:.1f}%")


def part_minute() -> None:
    codes = sorted(p.stem for p in (DATA_DIR / "jq_min1").glob("*.csv"))
    if not codes:
        print("1 分足がありません")
        return
    rows = []
    for code in codes:
        p = DATA_DIR / "jq_daily" / f"{code}.csv"
        d = load_daily(p) if p.exists() else None
        if d is None:
            continue
        c = d["c"]
        liquid = (c * d["v"]).rolling(20).mean().shift(1) >= MIN_TURNOVER
        chg1 = (c / c.shift(1) - 1).shift(1)
        vol20 = (c.pct_change().rolling(20).std() * 100).shift(1)
        m = pd.read_csv(DATA_DIR / "jq_min1" / f"{code}.csv", dtype=str)
        m["day"] = pd.to_datetime(m["日付"].str.replace("/", "-").str[:10])
        m["t"] = m["時刻"].astype(str).str[:5]
        for k, col in [("o", "始値"), ("h", "高値"), ("l", "安値"), ("c", "終値")]:
            m[k] = pd.to_numeric(m[col], errors="coerce")
        m = m.dropna(subset=["o", "h", "l", "c"]).sort_values(["day", "t"])
        prev_close = None
        for day, bars in m.groupby("day"):
            pc, prev_close = prev_close, float(bars["c"].iloc[-1])
            if pc is None or bars["t"].iloc[0] > "09:10" or day not in d.index:
                continue
            o = float(bars["o"].iloc[0])
            gap = o / pc - 1
            if abs(gap) > 0.3 or not (liquid.get(day, False) and chg1.get(day, 0) >= EXHAUST
                                      and gap >= EXHAUST_GAP and vol20.get(day, 0) >= EXHAUST_MIN_VOL):
                continue

            def short(start: str, need_below: bool):
                b = bars[bars["t"] >= start]
                if b.empty:
                    return None
                entry = float(b["o"].iloc[0])
                if need_below and not entry < o:
                    return None
                sp = entry * (1 + STOP)
                exit_px = float(b["c"].iloc[-1])
                for oo, hh in zip(b["o"], b["h"]):
                    if hh >= sp:
                        exit_px = max(oo, sp)
                        break
                return -(exit_px / entry - 1) - 2 * COST

            for name, start, cond in (("A 寄りで売る（今）", "09:00", False), ("B 9:15に売る", "09:15", False),
                                      ("C 9:15に寄りより下なら売る", "09:15", True), ("D 9:30に売る", "09:30", False),
                                      ("E 9:30に寄りより下なら売る", "09:30", True)):
                r = short(start, cond)
                if r is not None:
                    rows.append((name, day, r))
    t = pd.DataFrame(rows, columns=["入り方", "日", "損益"])
    if t.empty:
        print("1 分足で信号がありません")
        return
    cut = t[t["入り方"].str.startswith("A")]["日"].sort_values().iloc[(t["入り方"].str.startswith("A")).sum() // 2]
    out = []
    for how, g in t.groupby("入り方"):
        r = g["損益"]
        out.append({"入り方": how, "回数": len(r), "勝率%": round((r > 0).mean() * 100, 1), "平均%": round(r.mean() * 100, 3),
                    "PF": pf(r), "前半PF": pf(g[g["日"] < cut]["損益"]), "後半PF": pf(g[g["日"] >= cut]["損益"])})
    print(f"\n■ 2 1 分足：寄り天を確かめてから売る（{len(codes)} 銘柄、{t['日'].min():%Y-%m-%d}〜{t['日'].max():%Y-%m-%d}、後半の始まり {cut:%Y-%m-%d}）")
    print(pd.DataFrame(out).to_string(index=False))
    print("  見方：C・E が A より前半・後半とも良ければ「確かめてから売る」に意味がある（回数が減る分も見る）")


def main() -> None:
    part_daily()
    part_minute()


if __name__ == "__main__":
    main()

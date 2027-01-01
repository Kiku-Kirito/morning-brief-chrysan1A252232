"""枠の分け方（ポートフォリオの組み方）を、全銘柄・10 年の日足で比べる（発注はしません）。

ペーパーと同じルールで毎日の候補を作り、同時に持つ枠（5、同じ業種は 2 まで）の割り当て方だけを変えて比べる。
  A 先着: 急落の反発・寄り天売りを優先度の順に先に入れ、残った枠を窓下げの買いで埋める（12/11 までのやり方。
          ただし前夜の米国の手法は検証で負けたので入れない）
  B 配分: 急落の反発 2・窓下げの買い 2・寄り天売り 1 をまず割り当て、余った枠を強い手法から（12/11 から）
手法の条件（ペーパーと同じ）:
  急落の反発: 前日終値が 25 日線より 10% 以上下、寄りが前日終値より 2% 以上安い、前日 TOPIX > -1%、荒さ ≥ 3.1%
  窓下げの買い: 寄りが前日終値より 3% 以上安い、前日 TOPIX > -1%、決算の反応日でない。荒さ 2.2〜4.2% を優先、その中は下げの大きい順
  寄り天売り: 前日 +5% 以上、寄りが前日終値より 1% 以上高い、荒さ ≥ 3.9%（空売り）
  いずれも寄りで入り、損切り 3%（安値・高値が触れたら損切り値で）、引けで手仕舞い
株数: 1 回の損切りで資金 100 万円の 2% まで、1 銘柄 100 万円まで（100 株単位）。買えない値段の銘柄は枠を使わない
対象: 前日までの 20 日平均の売買代金 5 億円以上の普通株（data/jq_daily、上場廃止を含む）

使い方:
    python portfolio_lab.py              # 片道コスト 0.1%（往復 0.2%、これまでの検証と同じ厳しさ）
    python portfolio_lab.py --cost 0.05  # 片道 0.05%（ペーパーと同じ）
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from rss import DATA_DIR

JQ = DATA_DIR / "jq"
CAPITAL, RISK, STOP = 1_000_000, 0.02, 0.03
MAX_POS, MAX_SECTOR = 5, 2
QUOTA = {"panic": 2, "gapdown": 2, "exhaust": 1}
ORDER = ["panic", "gapdown", "exhaust"]
LIQUID_COUNT: dict = {}


def load_topix() -> pd.Series:
    """TOPIX の終値（J-Quants）。前日の騰落率の判定に使う。"""
    cands = [JQ / "topix.csv"] + sorted(JQ.glob("bulk/indices/bars/daily/topix/**/*.csv*"))
    parts = []
    for p in cands:
        if p.exists():
            try:
                parts.append(pd.read_csv(p, dtype=str))
            except pd.errors.EmptyDataError:
                pass
    if not parts:
        raise SystemExit("TOPIX のデータがありません（data/jq/topix.csv か bulk の topix）")
    t = pd.concat(parts)
    col = "C" if "C" in t.columns else "Close"
    s = pd.Series(pd.to_numeric(t[col], errors="coerce").values, index=pd.to_datetime(t["Date"])).dropna()
    return s[~s.index.duplicated(keep="last")].sort_index()


def load_reaction_days(days: pd.DatetimeIndex) -> set[tuple[str, pd.Timestamp]]:
    """決算短信などの開示（fins/summary）から、反応日（開示のあと最初の寄り付きの日）を作る。"""
    pats = ["bulk/fins/summary/**/*.csv*", "fins/**/*.csv*"]
    parts = []
    for pat in pats:
        for p in sorted(JQ.glob(pat)):
            try:
                parts.append(pd.read_csv(p, dtype=str, usecols=lambda c: c in ("DiscDate", "DiscTime", "Code")))
            except (pd.errors.EmptyDataError, ValueError):
                pass
    if not parts:
        print("注意：決算の開示データが見つからないため、決算の反応日の除外なしで比べます")
        return set()
    f = pd.concat(parts).dropna(subset=["DiscDate"]).drop_duplicates()
    ts = pd.to_datetime(f["DiscDate"] + " " + f["DiscTime"].fillna("00:00:00").str[:8], errors="coerce")
    opens = days + pd.Timedelta(hours=9)
    idx = opens.searchsorted(ts.values, side="right")  # 開示より後の最初の寄り
    out = set()
    for code, i in zip(f["Code"], idx):
        if 0 <= i < len(days):
            c = str(code)
            out.add((c[:4] if len(c) == 5 and c.endswith("0") else c, days[i]))
    return out


def sectors() -> dict[str, str]:
    p = JQ / "issues.csv"
    if not p.exists():
        return {}
    iss = pd.read_csv(p, dtype=str)
    return dict(zip(iss["code"], iss.get("S33", pd.Series("", index=iss.index)).fillna("")))


def candidates(cost: float) -> pd.DataFrame:
    tpx = load_topix()
    tpx_ret = tpx.pct_change()
    days = pd.DatetimeIndex(tpx.index)
    react = load_reaction_days(days)
    rows = []
    for p in sorted((DATA_DIR / "jq_daily").glob("*.csv")):
        d = pd.read_csv(p, dtype=str)
        if len(d) < 30:
            continue
        idx = pd.to_datetime(d["日付"].str.replace("/", "-"))
        o, h, l, c, v = (pd.to_numeric(d[k], errors="coerce").to_numpy() for k in ("始値", "高値", "安値", "終値", "出来高"))
        cs = pd.Series(c)
        pc = cs.shift(1).to_numpy()  # 前日終値
        chg = (cs / cs.shift(1) - 1).shift(1).to_numpy()  # 前日の騰落率
        vol20 = (cs.pct_change().rolling(20).std() * 100).shift(1).to_numpy()
        dev = (cs / cs.rolling(25).mean() - 1).shift(1).to_numpy()
        turn = (cs * pd.Series(v)).rolling(20).mean().shift(1).to_numpy()
        prev_day = pd.Series(idx).shift(1)
        tprev = tpx_ret.reindex(prev_day).to_numpy()
        gap = o / pc - 1
        liquid = turn >= 5e8
        buy_ok = tprev > -0.01
        code = p.stem
        for i in np.flatnonzero(np.nan_to_num(liquid, nan=0).astype(bool)):
            LIQUID_COUNT[idx[i]] = LIQUID_COUNT.get(idx[i], 0) + 1
        for strat, side, mask, prio in [
            ("panic", 1, liquid & (dev <= -0.10) & (gap <= -0.02) & buy_ok & (vol20 >= 3.1), 1 + np.abs(dev)),
            ("gapdown", 1, liquid & (gap <= -0.03) & buy_ok, gap),
            ("exhaust", -1, liquid & (chg >= 0.05) & (gap >= 0.01) & (vol20 >= 3.9), 0.5 + chg),
        ]:
            for i in np.flatnonzero(np.nan_to_num(mask, nan=0).astype(bool)):
                day = idx[i]
                if strat == "gapdown" and (code, day) in react:
                    continue
                stop = o[i] * (1 - STOP * side)
                hit = l[i] <= stop if side > 0 else h[i] >= stop
                entry = o[i] * (1 + cost * side)
                exit_px = (stop if hit else c[i]) * (1 - cost * side)
                shares = int(min(CAPITAL * RISK / (o[i] * STOP), CAPITAL / o[i]) // 100) * 100
                rows.append({"date": day, "code": code, "strategy": strat, "prio": float(prio[i]),
                             "vol20": float(vol20[i]), "ret": (exit_px / entry - 1) * side,
                             "yen": (exit_px - entry) * side * shares, "shares": shares})
    df = pd.DataFrame(rows)
    # 同じ日・同じ銘柄で急落の反発と窓下げの買いが両方なら、反発だけ（ペーパーと同じ）
    pan = set(zip(df.loc[df.strategy == "panic", "date"], df.loc[df.strategy == "panic", "code"]))
    df = df[~((df.strategy == "gapdown") & np.array([(a, b) in pan for a, b in zip(df["date"], df["code"])], dtype=bool))]
    return df[df["shares"] > 0]


def allocate_day(g: pd.DataFrame, scheme: str, sec: dict) -> pd.DataFrame:
    by = {k: g[g.strategy == k] for k in ORDER}
    by["gapdown"] = by["gapdown"].assign(_mid=lambda x: ~x["vol20"].between(2.2, 4.2)).sort_values(["_mid", "prio"])
    by["panic"] = by["panic"].sort_values("prio", ascending=False)
    by["exhaust"] = by["exhaust"].sort_values("prio", ascending=False)
    chosen, per = [], {}

    def take(i, r) -> bool:
        s = sec.get(r.code, "")
        if len(chosen) >= MAX_POS or (s and per.get(s, 0) >= MAX_SECTOR):
            return False
        chosen.append(i)
        if s:
            per[s] = per.get(s, 0) + 1
        return True

    if scheme == "A":
        first = pd.concat([by["panic"], by["exhaust"]]).sort_values("prio", ascending=False)
        for i, r in first.iterrows():
            take(i, r)
        for i, r in by["gapdown"].iterrows():
            take(i, r)
    else:
        for k in ORDER:
            n = 0
            for i, r in by[k].iterrows():
                if n >= QUOTA[k]:
                    break
                n += take(i, r)
        for k in ORDER:
            for i, r in by[k].iterrows():
                if i not in chosen:
                    take(i, r)
    return g.loc[chosen]


def summarize(name: str, t: pd.DataFrame, all_days: pd.DatetimeIndex) -> dict:
    daily = t.groupby("date")["yen"].sum().reindex(all_days, fill_value=0.0)
    eq = daily.cumsum()
    dd = (eq - eq.cummax()).min()
    half = all_days[len(all_days) // 2]

    def pf(x):
        w, l = x[x > 0].sum(), -x[x <= 0].sum()
        return round(w / l, 2) if l > 0 else np.inf

    return {"組み方": name, "取引数": len(t), "PF": pf(t["ret"]), "前半PF": pf(t[t.date < half]["ret"]),
            "後半PF": pf(t[t.date >= half]["ret"]), "合計(万円)": round(daily.sum() / 1e4, 1),
            "前半(万円)": round(daily[daily.index < half].sum() / 1e4, 1),
            "後半(万円)": round(daily[daily.index >= half].sum() / 1e4, 1),
            "最大の落ち込み(万円)": round(dd / 1e4, 1), "最悪の日(万円)": round(daily.min() / 1e4, 1),
            "勝ち越した年": f"{int((daily.groupby(daily.index.year).sum() > 0).sum())}/{daily.index.year.nunique()}"}


def breadth(df: pd.DataFrame, subset: int, seed: int = 0) -> None:
    """「同じ日に条件を満たした銘柄の数」で成績を分ける。朝に見られるのは約 200 銘柄なので、
    毎年ランダムに subset 銘柄を選び、その中で数えたときにも同じ傾向が出るか、線を前半で決めて後半で確かめる。"""
    days = pd.DatetimeIndex(sorted(df["date"].unique()))
    half = days[len(days) // 2]
    rng = np.random.default_rng(seed)
    liquid_codes = df.groupby(df["date"].dt.year)["code"].unique()
    pick = {y: set(rng.choice(c, size=min(subset, len(c)), replace=False)) for y, c in liquid_codes.items()}
    sub = df[[c in pick[d.year] for c, d in zip(df["code"], df["date"])]]

    def pf(x):
        w, l = x[x > 0].sum(), -x[x <= 0].sum()
        return round(w / l, 2) if l > 0 else np.inf

    for strat in ("gapdown", "panic", "exhaust"):
        for label, data in (("全銘柄", df), (f"{subset}銘柄", sub)):
            t = data[data.strategy == strat].copy()
            if t.empty:
                continue
            t["n"] = t.groupby("date")["code"].transform("count")
            # 前半で、それ以上の日だけ取ると PF が一番良い線（回数 100 以上）を選ぶ → 後半で確かめる
            first, second = t[t.date < half], t[t.date >= half]
            best, best_pf = 1, -1.0
            for k in sorted(set(first["n"])):
                f = first[first["n"] >= k]
                if len(f) >= 100 and pf(f["ret"]) > best_pf:
                    best, best_pf = k, pf(f["ret"])
            s2 = second[second["n"] >= best]
            rest = second[second["n"] < best]
            print(f"  {strat}（{label}で数える）: 線 = {best} 銘柄以上 → 前半 PF {best_pf}（{len(first[first['n'] >= best])} 回）"
                  f"／後半 PF {pf(s2['ret'])}（{len(s2)} 回）、線未満の後半 PF {pf(rest['ret'])}（{len(rest)} 回）"
                  f"／条件なしの後半 PF {pf(second['ret'])}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cost", type=float, default=0.1, help="片道のコスト（%）")
    ap.add_argument("--breadth", type=int, default=0, help="数える銘柄数（例 200）。条件を満たした銘柄の数で成績を分ける")
    a = ap.parse_args()
    cost = a.cost / 100
    df = candidates(cost)
    if a.breadth:
        print(f"■ 全体が売られた日だけ効くか（同じ日に条件を満たした銘柄の数で分ける。片道コスト {a.cost}%）")
        for seed in range(3):  # 選ぶ銘柄で結果が変わらないかを 3 回
            print(f"- ランダムに選んだ銘柄の組 {seed + 1}")
            breadth(df, a.breadth, seed)
        return
    sec = sectors()
    all_days = pd.DatetimeIndex(sorted(df["date"].unique()))
    print(f"■ 枠の組み方の比較（全銘柄・{all_days.min():%Y-%m}〜{all_days.max():%Y-%m}、片道コスト {a.cost}%、"
          f"枠 {MAX_POS}・同じ業種 {MAX_SECTOR} まで、発注なし）")
    print("  候補（枠をかける前）: " + "、".join(f"{k} {int((df.strategy == k).sum())} 回" for k in ORDER))
    res, picked = [], {}
    for scheme, name in [("A", "A 先着（反発・寄り天売りが先）"), ("B", "B 配分（反発2・窓下げ2・寄り天売り1）")]:
        t = pd.concat([allocate_day(g, scheme, sec) for _, g in df.groupby("date")])
        picked[scheme] = t
        res.append(summarize(name, t, all_days))
        print(f"  {name}: " + "、".join(f"{k} {int((t.strategy == k).sum())} 回" for k in ORDER))
    out = pd.DataFrame(res).set_index("組み方")
    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(out.T)
    for s, t in picked.items():
        yearly = t.groupby(t["date"].dt.year)["yen"].sum() / 1e4
        print(f"  年ごと（万円） {s}: " + "  ".join(f"{y}:{v:+.0f}" for y, v in yearly.items()))
    path = DATA_DIR / "paper" / "portfolio_lab_trades.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.concat([t.assign(scheme=s) for s, t in picked.items()]).to_csv(path, index=False, encoding="utf-8")
    print(f"  取引の一覧: {path}")
    print("  ※ 前夜の米国の手法は、検証で負けたため入れていません。研究用の比較で、売買の推奨ではありません")


if __name__ == "__main__":
    main()

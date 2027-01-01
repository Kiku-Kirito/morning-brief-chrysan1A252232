"""投資家の意見・資料にある手法を、2 年分の分足で 1 つずつ確かめる（発注はしません）。

出典ごとに、主張をそのまま機械的なルールにして試す（成績を見てから条件をいじらない）。
  SBI 証券 デイトレードセミナー資料（2008）:
    5 本線と 25 本線のゴールデン／デッドクロス、株価の 25 本線上抜け、ボックス上抜け、出来高を伴う長い下ヒゲ／上ヒゲ、
    上昇傾向（日足 5 日線・25 日線の上）の銘柄だけ買う、利確 5%・損切り 2% のルール
  note「デイトレ（板読み）」:
    同じ業種の先行銘柄が動いたら、遅れている銘柄を同じ向きに（先行遅行）
    寄り後 15 分以降、前日比プラスだった銘柄に大きな売りが出て前日終値を割ったら買い（投げの後の反発）
    ※ 板の注文の偏り（OFI）は 10 秒で効果が消えるとされ、1 分ごとの板記録では検証できないので対象外
  知恵袋の回答: 値段だけのテクニカルはほぼ無効、ボリンジャーバンド（回帰）は例外
    → 5 分足の ±2σ タッチからの戻り

共通ルール: 5 分足（1 分足から作る）。判断は足の確定後、入るのは次の足の始値。損切り 2%（ルールにより別の決済も）、
15:20 以降の足で手仕舞い。1 銘柄・1 手法で 1 日 1 回まで。コストは片道 COST（0.05% = 往復 0.1%、楽天の
信用デイトレは手数料 0 円で、板の記録から測った気配の幅が 0.01〜0.04% のため）。--cost 0.1 で厳しめ（往復 0.2%）も見る。
成績は 1 年目・2 年目に分けて出す。両方で PF 1.1 以上、かつ回数 200 以上を「候補」とする。

使い方:
    python ideas_lab.py               # data/jq_min1 の全銘柄
    python ideas_lab.py --cost 0.1    # 往復 0.2% で
"""

from __future__ import annotations

import argparse
import datetime as dt
import itertools

import numpy as np
import pandas as pd

from rss import DATA_DIR

COST = 0.0005
STOP = 0.02
EXIT = dt.time(15, 20)


def load5(code: str) -> pd.DataFrame:
    from stock_lab import load

    m = load(code)
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    out = []
    for day, g in m.groupby(m.index.date):
        out.append(g.resample("5min", label="left", closed="left").agg(agg).dropna())
    return pd.concat(out) if out else pd.DataFrame()


def simulate(bars, i, side, exit_kind="close", ma5=None, target=None):
    """i 本目の確定で判断 → i+1 本目の始値で入る。損切り 2%、exit_kind で決済。"""
    n = len(bars)
    if i + 1 >= n:
        return None
    o, h, l, c = (bars[k].to_numpy() for k in ("open", "high", "low", "close"))
    t = bars.index.time
    entry = o[i + 1]
    stop = entry * (1 - STOP * side)
    tp = entry * (1 + 0.05 * side) if exit_kind == "tp5" else target
    for j in range(i + 1, n):
        if (side > 0 and l[j] <= stop) or (side < 0 and h[j] >= stop):
            px = min(stop, o[j]) if side > 0 else max(stop, o[j])
            return (px / entry - 1) * side - 2 * COST
        if tp is not None and ((side > 0 and h[j] >= tp) or (side < 0 and l[j] <= tp)):
            return (tp / entry - 1) * side - 2 * COST
        if t[j] >= EXIT:
            return (c[j] / entry - 1) * side - 2 * COST
        if exit_kind == "ma5" and ma5 is not None and j > i + 1:
            if (side > 0 and c[j] < ma5[j]) or (side < 0 and c[j] > ma5[j]):
                return (c[j] / entry - 1) * side - 2 * COST  # 確定足で判断（次の足を待たない分、わずかに甘い）
    return (c[-1] / entry - 1) * side - 2 * COST


def first_signal(cond: np.ndarray, times, start=dt.time(9, 15), end=dt.time(14, 30)):
    for i in np.flatnonzero(cond):
        if start <= times[i] < end:
            return int(i)
    return None


def day_rules(bars: pd.DataFrame, ctx: dict) -> dict:
    """1 銘柄・1 日分。各ルールの損益（率）を返す。"""
    c, o, h, l, v = (bars[k].to_numpy() for k in ("close", "open", "high", "low", "volume"))
    t = bars.index.time
    s5 = pd.Series(c).rolling(5).mean().to_numpy()
    s25 = pd.Series(c).rolling(25).mean().to_numpy()
    out = {}
    up_trend = ctx["above5"] and ctx["above25"]

    # SBI: ゴールデンクロス（5 本線が 25 本線を上抜け）→ 買い、デッドクロスで手仕舞い（ここでは 5 本線割れで代用）
    gc = (s5 > s25) & (np.roll(s5, 1) <= np.roll(s25, 1))
    dc = (s5 < s25) & (np.roll(s5, 1) >= np.roll(s25, 1))
    gc[:26] = dc[:26] = False
    i = first_signal(gc, t)
    if i is not None:
        out["SBI:GC買い"] = simulate(bars, i, 1, "ma5", s5)
        if up_trend:
            out["SBI:GC買い(上昇銘柄のみ)"] = simulate(bars, i, 1, "ma5", s5)
    i = first_signal(dc, t)
    if i is not None:
        out["SBI:DC売り"] = simulate(bars, i, -1, "ma5", s5)

    # SBI: 株価が 25 本線を上抜け → 買い、25 本線割れで手仕舞い（5 本線割れで代用）
    x = (c > s25) & (np.roll(c, 1) <= np.roll(s25, 1))
    x[:26] = False
    i = first_signal(x, t)
    if i is not None:
        out["SBI:25本線上抜け買い"] = simulate(bars, i, 1, "ma5", s5)

    # SBI: ボックス上抜け（直近 12 本の値幅が 1.5% 以内）→ 買い、5 本線割れで手仕舞い
    hh = pd.Series(h).rolling(12).max().shift(1).to_numpy()
    ll = pd.Series(l).rolling(12).min().shift(1).to_numpy()
    box = (hh / ll - 1 <= 0.015) & (c > hh)
    box[:13] = False
    i = first_signal(np.nan_to_num(box).astype(bool), t)
    if i is not None:
        out["SBI:ボックス上抜け買い"] = simulate(bars, i, 1, "ma5", s5)
        out["SBI:ボックス上抜け買い(利確5%損切2%)"] = simulate(bars, i, 1, "tp5")

    # SBI: 出来高を伴う長い下ヒゲ（下ヒゲが実体の 2 倍以上・出来高が平均の 2 倍以上）→ 5 本線上抜けで買い
    va = pd.Series(v).rolling(20).mean().shift(1).to_numpy()
    body = np.abs(c - o)
    lw, uw = np.minimum(o, c) - l, h - np.maximum(o, c)
    hammer = (lw >= 2 * np.maximum(body, 1e-9)) & (v >= 2 * va) & (lw / c >= 0.003)
    star = (uw >= 2 * np.maximum(body, 1e-9)) & (v >= 2 * va) & (uw / c >= 0.003)
    k = first_signal(np.nan_to_num(hammer).astype(bool), t)
    if k is not None:
        after = np.zeros(len(c), bool)
        after[k + 1:] = c[k + 1:] > s5[k + 1:]
        i = first_signal(after, t)
        if i is not None:
            out["SBI:下ヒゲ後の買い"] = simulate(bars, i, 1, "close")
    i = first_signal(np.nan_to_num(star).astype(bool), t)
    if i is not None:
        out["SBI:上ヒゲ売り"] = simulate(bars, i, -1, "close")

    # note: 投げの後の反発。9:15 以降、前日比プラスだった銘柄で、出来高急増の陰線が前日終値を割ったら買い
    pc = ctx["prev_close"]
    was_up = np.maximum.accumulate(c) > pc
    dump = (v >= 5 * va) & (c < o) & (c < pc) & (np.roll(c, 1) >= pc) & was_up
    i = first_signal(np.nan_to_num(dump).astype(bool), t)
    if i is not None:
        out["note:投げ後の反発買い"] = simulate(bars, i, 1, "close")

    # 知恵袋: ボリンジャーバンド（20 本・±2σ）。下に外れて戻したら買い、ミドルで利確
    m20 = pd.Series(c).rolling(20).mean().to_numpy()
    sd = pd.Series(c).rolling(20).std().to_numpy()
    lo, hi = m20 - 2 * sd, m20 + 2 * sd
    back_in_lo = (np.roll(c, 1) < np.roll(lo, 1)) & (c > lo)
    back_in_hi = (np.roll(c, 1) > np.roll(hi, 1)) & (c < hi)
    back_in_lo[:21] = back_in_hi[:21] = False
    i = first_signal(np.nan_to_num(back_in_lo).astype(bool), t)
    if i is not None:
        out["知恵袋:BB下限から戻り買い"] = simulate(bars, i, 1, "close", target=m20[i])
    i = first_signal(np.nan_to_num(back_in_hi).astype(bool), t)
    if i is not None:
        out["知恵袋:BB上限から戻り売り"] = simulate(bars, i, -1, "close", target=m20[i])
    return {k: v for k, v in out.items() if v is not None}


def daily_ctx(code: str) -> pd.DataFrame | None:
    """日足（調整済み）から、前日までの 5 日線・25 日線の上下と前日終値。分足の前日終値は分割で狂うので分足側で取る。"""
    p = DATA_DIR / "jq_daily" / f"{code}.csv"
    if not p.exists():
        return None
    d = pd.read_csv(p, dtype=str)
    d.index = pd.to_datetime(d["日付"].str.replace("/", "-"))
    cl = pd.to_numeric(d["終値"], errors="coerce")
    return pd.DataFrame({"above5": (cl > cl.rolling(5).mean()).shift(1),
                         "above25": (cl > cl.rolling(25).mean()).shift(1)})


def lead_lag(bars5: dict[str, pd.DataFrame], sectors: dict[str, str]) -> pd.DataFrame:
    """note: 先行遅行。1 年目に「A の 5 分足の動きに B が次の足でついてくる」相関が強いペアを選び、2 年目に取引。
    取引: A の 5 分足が ±1% 以上動き、同じ足で B が 0.3% 未満しか動いていない → 次の足で B を同じ向きに、引けまで。"""
    rets = {k: v["close"].pct_change() for k, v in bars5.items()}
    days = sorted(set(itertools.chain.from_iterable(set(v.index.date) for v in bars5.values())))
    cut = days[len(days) // 2]
    by_sector: dict[str, list[str]] = {}
    for code, sec in sectors.items():
        if code in bars5 and sec:
            by_sector.setdefault(sec, []).append(code)
    pairs = []
    for sec, codes in by_sector.items():
        for a, b in itertools.permutations(codes, 2):
            ra, rb = rets[a], rets[b]
            j = pd.concat([ra.rename("a"), rb.shift(-1).rename("b")], axis=1).dropna()
            j = j[j.index.date < cut]
            if len(j) > 1000:
                pairs.append((a, b, j["a"].corr(j["b"])))
    if not pairs:
        return pd.DataFrame()
    pairs.sort(key=lambda x: -x[2])
    top = {(a, b) for a, b, _ in pairs[: max(5, len(pairs) // 10)]}
    rows = []
    for a, b, _ in pairs:
        A, B = bars5[a], bars5[b]
        ra = A["close"] / A["open"] - 1
        rb = B["close"] / B["open"] - 1
        common = ra.index.intersection(rb.index)
        fired = set()
        for ts in common:
            if ts.date() in fired or not (dt.time(9, 15) <= ts.time() < dt.time(14, 30)):
                continue
            if abs(ra[ts]) >= 0.01 and abs(rb[ts]) < 0.003:
                day = B[B.index.date == ts.date()]
                i = day.index.get_loc(ts)
                r = simulate(day, i, int(np.sign(ra[ts])), "close")
                if r is not None:
                    rows.append({"date": ts.date(), "rule": "note:先行遅行(相関上位ペア)" if (a, b) in top else "note:先行遅行(全ペア)",
                                 "ret": r, "code": b})
                    fired.add(ts.date())
    return pd.DataFrame(rows)


def pf(x):
    w, l = x[x > 0].sum(), -x[x <= 0].sum()
    return round(w / l, 2) if l > 0 else np.inf


def main() -> None:
    global COST
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="*")
    ap.add_argument("--cost", type=float, default=0.05, help="片道のコスト（%）。0.05 = 往復 0.1%")
    a = ap.parse_args()
    COST = a.cost / 100
    codes = a.codes or sorted(p.stem for p in (DATA_DIR / "jq_min1").glob("*.csv"))
    from config import SCREEN_CSV, SECTORS

    sectors = dict(SECTORS)
    if SCREEN_CSV.exists():
        scr = pd.read_csv(SCREEN_CSV, dtype=str)
        sectors.update(zip(scr["code"].str.strip(), scr["sector"].fillna("")))
    rows, bars5 = [], {}
    for code in codes:
        try:
            b = load5(code)
        except FileNotFoundError:
            continue
        if b.empty:
            continue
        bars5[code] = b
        dctx = daily_ctx(code)
        prev_close = None
        for day, g in b.groupby(b.index.date):
            if prev_close and abs(g["open"].iloc[0] / prev_close - 1) < 0.2 and len(g) >= 40:
                ts = pd.Timestamp(day)
                ab5 = bool(dctx["above5"].get(ts, False)) if dctx is not None else False
                ab25 = bool(dctx["above25"].get(ts, False)) if dctx is not None else False
                for k, r in day_rules(g, {"prev_close": prev_close, "above5": ab5, "above25": ab25}).items():
                    rows.append({"date": day, "rule": k, "ret": r, "code": code})
            prev_close = g["close"].iloc[-1]
    df = pd.DataFrame(rows)
    ll = lead_lag(bars5, sectors)
    if not ll.empty:
        df = pd.concat([df, ll], ignore_index=True)
    if df.empty:
        print("取引なし")
        return
    days = sorted(df["date"].unique())
    cut = days[len(days) // 2]
    out = []
    for rule, g in df.groupby("rule"):
        y1, y2 = g[g.date < cut].ret, g[g.date >= cut].ret
        ok = len(g) >= 200 and pf(y1) >= 1.1 and pf(y2) >= 1.1
        out.append({"手法": rule, "回数": len(g), "勝率%": round((g.ret > 0).mean() * 100, 1),
                    "平均%": round(g.ret.mean() * 100, 3), "PF": pf(g.ret), "1年目PF": pf(y1), "2年目PF": pf(y2),
                    "候補": "◎" if ok else ""})
    print(f"■ 投資家の意見の検証（{len(bars5)} 銘柄・5 分足、往復コスト {COST * 200:.2f}%、損切り 2%）")
    print("  候補 = 回数 200 以上、1 年目・2 年目とも PF 1.1 以上。先行遅行は 1 年目でペアを選ぶので 2 年目だけが本当の試験")
    print(pd.DataFrame(out).sort_values("PF", ascending=False).to_string(index=False))
    (DATA_DIR / "paper").mkdir(parents=True, exist_ok=True)
    df.to_csv(DATA_DIR / "paper" / "ideas_lab_trades.csv", index=False, encoding="utf-8")


if __name__ == "__main__":
    main()

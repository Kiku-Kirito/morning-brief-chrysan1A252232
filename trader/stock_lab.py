"""銘柄ごとの癖を学んで、本当に使えるかを「学んでいない期間」で確かめる（テスタ型の銘柄専用ルール探し。発注はしません）。

全銘柄に共通の手法ではなく、「この銘柄は、こういう日は、こう動きやすい」を銘柄ごとに探す。
ただし 1 銘柄のデータは少なく、まぐれを拾いやすいので、必ず次の手順で確かめる:

  1. 前半（学習期間）で、決まった候補ルール（下の RULES、成績を見る前に固定）を全部試す
  2. 学習期間で成績の良かったルールを、銘柄ごとに選ぶ（回数 MIN_N 以上・PF 最大）
  3. 選んだルールを、後半（試験期間＝学習に使っていない期間）でそのまま動かす
  4. 「選んだルールの試験成績」と「全ルールの試験成績の平均」を比べる。
     選んだほうが良ければ、その銘柄の癖は本物の可能性がある。差がなければ、学習期間の良さはまぐれ。

ルールの共通条件: 判断は足の確定後、入るのは次の足の始値、滑り片道 0.05%＋手数料相当 0.05%、
損切り STOP、15:24 の足で手仕舞い。1 日 1 回まで。

データ: 1 分足（J-Quants の 2 年分 data/jq_min1、なければ data/minute）。分足は分割の調整がないので、
前日終値から ±20% 以上の窓の日は除く。

使い方:
    python stock_lab.py                      # 集中銘柄（stock_profile.FOCUS）
    python stock_lab.py 8035 6323 5803       # 指定銘柄
    python stock_lab.py --all                # data/jq_min1 の全銘柄（集計だけ表示）
"""

from __future__ import annotations

import argparse
import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from rss import DATA_DIR

COST = 0.001  # 往復ではなく片道あたり（滑り 0.05% ＋ 手数料相当 0.05%）
STOP = 0.015
MIN_N = 20
TRAIN_FRAC = 0.5
EXIT = dt.time(15, 24)
REPORTS = Path(__file__).parent / "reports"


def load(code: str) -> pd.DataFrame:
    for folder in ("jq_min1", "minute"):
        p = DATA_DIR / folder / f"{code}.csv"
        if p.exists():
            df = pd.read_csv(p, dtype=str)
            ts = pd.to_datetime(df["日付"].str.replace("/", "-").str[:10] + " " + df["時刻"].str[:5])
            out = pd.DataFrame({c: pd.to_numeric(df[j], errors="coerce") for c, j in
                                [("open", "始値"), ("high", "高値"), ("low", "安値"), ("close", "終値"), ("volume", "出来高")]})
            out.index = ts
            return out.dropna().sort_index().loc[lambda x: ~x.index.duplicated(keep="last")]
    raise FileNotFoundError(code)


def trade(bars: pd.DataFrame, i: int, side: int) -> float | None:
    """i 本目の確定で判断 → i+1 本目の始値で入る。損切りか 15:24 で出る。損益（率）を返す。"""
    if i + 1 >= len(bars):
        return None
    o, h, l, c = (bars[k].to_numpy() for k in ("open", "high", "low", "close"))
    times = bars.index.time
    entry = o[i + 1]
    stop = entry * (1 - STOP * side)
    for j in range(i + 1, len(bars)):
        if (side > 0 and l[j] <= stop) or (side < 0 and h[j] >= stop):
            px = min(stop, o[j]) if side > 0 else max(stop, o[j])
            return (px / entry - 1) * side - 2 * COST
        if times[j] >= EXIT:
            return (c[j] / entry - 1) * side - 2 * COST
    return (c[-1] / entry - 1) * side - 2 * COST


def idx_at(bars: pd.DataFrame, t: dt.time) -> int | None:
    """時刻 t より前に確定した最後の足の番号。"""
    k = np.searchsorted(bars.index.time, t) - 1  # type: ignore[arg-type]
    return int(k) if k >= 0 else None


# ---- 候補ルール（成績を見る前に固定。足したら DESIGNED を更新） ----------------------
DESIGNED = dt.date(2026, 12, 10)


def r_gap(sign_gap: int, follow: bool):
    """±1% 以上の窓。寄り後 5 分の確定で、窓の向きに乗る（follow）か逆らう。"""
    def f(day, bars, ctx):
        g = bars["open"].iloc[0] / ctx["prev_close"] - 1
        if sign_gap * g < 0.01:
            return None
        i = idx_at(bars, dt.time(9, 5))
        return (i, sign_gap * (1 if follow else -1)) if i is not None else None
    return f


def r_first30(follow: bool):
    """寄り後 30 分で ±1% 以上動いたら、9:30 の確定でその向きに乗るか逆らう。"""
    def f(day, bars, ctx):
        i = idx_at(bars, dt.time(9, 30))
        if i is None:
            return None
        m = bars["close"].iloc[i] / bars["open"].iloc[0] - 1
        if abs(m) < 0.01:
            return None
        return i, int(np.sign(m)) * (1 if follow else -1)
    return f


def r_prevday(follow: bool):
    """前日 ±3% 以上動いた翌日、9:05 の確定で前日の向きに乗るか逆らう。"""
    def f(day, bars, ctx):
        if ctx["prev_ret"] is None or abs(ctx["prev_ret"]) < 0.03:
            return None
        i = idx_at(bars, dt.time(9, 5))
        return (i, int(np.sign(ctx["prev_ret"])) * (1 if follow else -1)) if i is not None else None
    return f


def r_morning(follow: bool):
    """前場（9:00〜11:30）で ±1.5% 以上動いた日、後場寄り（12:35 の確定）で前場の向きに乗るか逆らう。"""
    def f(day, bars, ctx):
        i = idx_at(bars, dt.time(12, 35))
        am = idx_at(bars, dt.time(11, 30))
        if i is None or am is None or bars.index[i].time() < dt.time(12, 30):
            return None
        m = bars["close"].iloc[am] / bars["open"].iloc[0] - 1
        if abs(m) < 0.015:
            return None
        return i, int(np.sign(m)) * (1 if follow else -1)
    return f


def r_high_break(minutes: int):
    """寄り後 N 分の高値を、その後 11:00 までに終値で上抜けたら買い（安値割れは売り）。"""
    def f(day, bars, ctx):
        k = idx_at(bars, (dt.datetime.combine(day, dt.time(9, 0)) + dt.timedelta(minutes=minutes)).time())
        if k is None:
            return None
        hi, lo = bars["high"].iloc[: k + 1].max(), bars["low"].iloc[: k + 1].min()
        for i in range(k + 1, len(bars)):
            if bars.index[i].time() >= dt.time(11, 0):
                return None
            c = bars["close"].iloc[i]
            if c > hi:
                return i, 1
            if c < lo:
                return i, -1
        return None
    return f


def r_close_drift(follow: bool):
    """14:30 時点で寄りから ±1% 以上動いていたら、その向きに乗るか逆らう（引けまで）。"""
    def f(day, bars, ctx):
        i = idx_at(bars, dt.time(14, 30))
        if i is None:
            return None
        m = bars["close"].iloc[i] / bars["open"].iloc[0] - 1
        if abs(m) < 0.01:
            return None
        return i, int(np.sign(m)) * (1 if follow else -1)
    return f


RULES = {
    "上窓に乗る": r_gap(1, True), "上窓に逆らう": r_gap(1, False),
    "下窓に乗る": r_gap(-1, True), "下窓に逆らう": r_gap(-1, False),
    "寄り30分に乗る": r_first30(True), "寄り30分に逆らう": r_first30(False),
    "前日大きく動いた向きに乗る": r_prevday(True), "前日の逆": r_prevday(False),
    "前場の流れに乗る": r_morning(True), "前場の流れに逆らう": r_morning(False),
    "寄り15分ブレイク": r_high_break(15), "寄り30分ブレイク": r_high_break(30),
    "引けの流れに乗る": r_close_drift(True), "引けの流れに逆らう": r_close_drift(False),
}


def run_stock(code: str) -> pd.DataFrame:
    m = load(code)
    days = sorted(set(m.index.date))
    rows, prev_close, prev_ret, prev_prev = [], None, None, None
    for day in days:
        bars = m[m.index.date == day]
        if len(bars) < 60:
            prev_close = None
            continue
        if prev_close and abs(bars["open"].iloc[0] / prev_close - 1) < 0.2:
            ctx = {"prev_close": prev_close, "prev_ret": prev_ret}
            for name, rule in RULES.items():
                s = rule(day, bars, ctx)
                if s is None:
                    continue
                r = trade(bars, *s)
                if r is not None:
                    rows.append({"code": code, "date": day, "rule": name, "ret": r})
        last = bars["close"].iloc[-1]
        prev_ret = last / prev_close - 1 if prev_close else None
        prev_close = last
    return pd.DataFrame(rows)


def pf(x: pd.Series) -> float:
    w, l = x[x > 0].sum(), -x[x <= 0].sum()
    return round(w / l, 2) if l > 0 else np.inf


def evaluate(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    days = sorted(df["date"].unique())
    cut = days[int(len(days) * TRAIN_FRAC)]
    train, test = df[df["date"] < cut], df[df["date"] >= cut]
    tab = []
    for name in RULES:
        a, b = train[train.rule == name].ret, test[test.rule == name].ret
        tab.append({"ルール": name, "学習の回数": len(a), "学習PF": pf(a) if len(a) else np.nan,
                    "学習の平均%": round(a.mean() * 100, 3) if len(a) else np.nan,
                    "試験の回数": len(b), "試験PF": pf(b) if len(b) else np.nan,
                    "試験の平均%": round(b.mean() * 100, 3) if len(b) else np.nan})
    t = pd.DataFrame(tab)
    ok = t[(t["学習の回数"] >= MIN_N) & (t["学習PF"] > 1.2)].sort_values("学習PF", ascending=False).head(3)
    chosen = test[test.rule.isin(ok["ルール"])].ret
    summary = {"学習期間": f"〜{cut}", "選んだルール": "、".join(ok["ルール"]) or "なし",
               "選んだルールの試験PF": pf(chosen) if len(chosen) else np.nan, "試験の回数": len(chosen),
               "全ルールの試験PF": pf(test.ret) if len(test) else np.nan}
    return t, summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("codes", nargs="*")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    if a.all:
        codes = sorted(p.stem for p in (DATA_DIR / "jq_min1").glob("*.csv"))
    else:
        from stock_profile import FOCUS

        codes = a.codes or FOCUS
    REPORTS.mkdir(exist_ok=True)
    summaries, all_chosen = [], []
    for code in codes:
        try:
            df = run_stock(code)
        except FileNotFoundError:
            print(f"{code}: 分足がありません")
            continue
        if df.empty:
            continue
        t, s = evaluate(df)
        summaries.append({"銘柄": code, **s})
        if not a.all:
            print(f"\n■ {code}（{df['date'].min()}〜{df['date'].max()}）")
            print(t.to_string(index=False))
            print(f"→ 学習期間で選んだ: {s['選んだルール']}／試験 PF {s['選んだルールの試験PF']}（{s['試験の回数']} 回）"
                  f"／全ルールの試験 PF {s['全ルールの試験PF']}")
    if summaries:
        out = pd.DataFrame(summaries)
        print("\n■ まとめ（選んだルールの試験 PF が、全ルールより高い銘柄が多ければ「銘柄の癖」は学べている）")
        print(out.to_string(index=False))
        better = (out["選んだルールの試験PF"] > out["全ルールの試験PF"]).mean() * 100
        print(f"\n選んだほうが良かった銘柄: {better:.0f}%（50% 前後なら、癖の学習はまぐれと区別できない）")
        out.to_csv(REPORTS / "stock_lab.csv", index=False, encoding="utf-8-sig")


if __name__ == "__main__":
    main()

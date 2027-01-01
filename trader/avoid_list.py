"""スイング枠の「買わない銘柄リスト」を作る（読み取りと計算だけ。発注はしません）。

12/11 の J-Quants 10 年の検証で、前半 5 年・後半 5 年とも「その後 20 日で TOPIX に負けやすい」と出た条件:
  A 信用の買い残が、1 日の出来高（直近 20 日平均）の 1.2 日分以上            … 20 日で約 -1.4%
  B 大口の空売り（発行株数の 0.5% 以上の報告）の合計が 2.44% 以上            … 約 -1.0%
  C 直近 20 営業日に、大口の空売りが新しく報告された（前回の報告がない）      … 約 -1.4%
使うのは、その時点で公表済みのデータだけ:
  信用残は公表日（PubDate）の翌営業日から。公表日がない古いデータは基準日の 4 営業日後から
  空売りの報告は公表日（DiscDate）の翌営業日から
対象は、直近 20 日の平均売買代金 5 億円以上・株価 200 円以上の普通株（data/jq_daily）。
デイトレの 3 手法では、この条件で成績が良くなるかは確かめていないので「参考の表示」だけにする。

使い方:
    python jquants_fetch.py recent   # 直近の日足・信用残・空売りの報告を足す（run_daily が毎日実行）
    python jquants_fetch.py build
    python avoid_list.py             # → reports/avoid_list_YYYYMMDD.csv（YYYYMMDD = 次の営業日）
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from rss import DATA_DIR

JQ = DATA_DIR / "jq"
REPORTS = Path(__file__).resolve().parent / "reports"
MARGIN_DAYS = 1.2
SHORT_SUM_PCT = 2.44
NEW_SHORT_DAYS = 20
MIN_TURNOVER = 5e8
MIN_PRICE = 200


def _code4(c) -> str:
    c = str(c).strip()
    return c[:4] if len(c) == 5 and c.endswith("0") else c


def _read_all(patterns: list[str]) -> pd.DataFrame:
    parts = []
    for pat in patterns:
        base = JQ
        while pat.startswith("../"):  # data/jq の外（data/free など）
            base, pat = base.parent, pat[3:]
        for p in sorted(base.glob(pat)):
            try:
                parts.append(pd.read_csv(p, dtype=str))
            except (pd.errors.EmptyDataError, OSError):
                continue
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()


def trading_days() -> pd.DatetimeIndex:
    cal = pd.read_csv(JQ / "calendar.csv", dtype=str)
    return pd.DatetimeIndex(pd.to_datetime(cal.loc[cal["HolDiv"].isin(["1", "2"]), "Date"])).sort_values()


def next_day(days: pd.DatetimeIndex, d: pd.Timestamp, n: int = 1) -> pd.Timestamp:
    i = days.searchsorted(d, side="right") + n - 1
    return days[min(i, len(days) - 1)]


def load_eod(before: pd.Timestamp | None = None) -> pd.DataFrame:
    """楽天の RSS で大引け後に記録した日足（tape_recorder の data/eod）。J-Quants の日足の続きとして使う。"""
    files = sorted((DATA_DIR / "eod").glob("*.csv"))
    parts = [pd.read_csv(p, dtype=str) for p in files if before is None or pd.Timestamp(p.stem) < before]
    if not parts:
        return pd.DataFrame(columns=["日付", "コード"])
    e = pd.concat(parts, ignore_index=True)
    e["コード"] = e["コード"].astype(str).str.replace(r"\.0$", "", regex=True)
    e = e[pd.to_numeric(e["現在値"], errors="coerce").notna()]
    return e.rename(columns={"現在値": "終値"})


def daily_bars(code: str, eod: pd.DataFrame | None = None) -> pd.DataFrame:
    """銘柄の日足：J-Quants の保存分（data/jq_daily）に、楽天で記録した新しい日（data/eod）をつなげる。"""
    p = DATA_DIR / "jq_daily" / f"{code}.csv"
    d = pd.read_csv(p, dtype=str) if p.exists() else pd.DataFrame(columns=["日付", "始値", "高値", "安値", "終値", "出来高"])
    if eod is not None and len(eod):
        e = eod[eod["コード"] == code]
        if len(e):
            last = d["日付"].max() if len(d) else ""
            e = e[e["日付"] > last][["日付", "始値", "高値", "安値", "終値", "出来高"]]
            d = pd.concat([d, e], ignore_index=True)
    return d


def universe(asof: pd.Timestamp, min_price: float = MIN_PRICE, min_turnover: float = MIN_TURNOVER) -> pd.DataFrame:
    rows = []
    eod = load_eod(before=asof)
    codes = {p.stem for p in (DATA_DIR / "jq_daily").glob("*.csv")} | set(eod["コード"].unique() if len(eod) else [])
    codes.discard("1306")
    for code in sorted(codes):
        d = daily_bars(code, eod)
        d = d[pd.to_datetime(d["日付"].str.replace("/", "-")) < asof].tail(26)
        if len(d) < 26:
            continue
        c, v = pd.to_numeric(d["終値"], errors="coerce"), pd.to_numeric(d["出来高"], errors="coerce")
        turnover = float((c * v).tail(20).mean())
        if turnover >= min_turnover and c.iloc[-1] >= min_price:
            rows.append({"code": code, "last_date": d["日付"].iloc[-1], "close": float(c.iloc[-1]),
                         "avg_vol20": float(v.tail(20).mean()), "turnover_oku": round(turnover / 1e8, 1),
                         # 朝の「全体の売られ方」を数えるための値（前日まで）: 25 日線からの乖離と、20 日の荒さ（%）
                         "dev25": round(float(c.iloc[-1] / c.tail(25).mean() - 1), 4),
                         "vol20": round(float(c.pct_change().tail(20).std() * 100), 2)})
    return pd.DataFrame(rows)


def write_open_universe(asof: pd.Timestamp) -> Path:
    """寄り付きの記録（tape_recorder）と、窓下げ・急落の「全体の売られ方」の数え方に使う銘柄の一覧。
    検証と同じく、前日までの 20 日平均の売買代金 5 億円以上の普通株（株価の下限なし）。
    1/4 からは、急落の戻り・窓下げの買いの対象を 1 億円以上に広げるため（12/30 Rihito 了承、10 年で 1〜5 億円も
    前半・後半とも PF 1.15〜1.43）、1 億円以上を載せる。「全体の売られ方」を数えるのは今までどおり 5 億円以上だけ
    （turnover_oku 列で分ける。線 31・11 は 5 億円以上で決めたため）。"""
    u = universe(asof, min_price=0, min_turnover=1e8)
    path = REPORTS / f"open_universe_{asof:%Y%m%d}.csv"
    REPORTS.mkdir(exist_ok=True)
    cols = [c for c in ["code", "close", "dev25", "vol20", "turnover_oku"] if c in u.columns]
    u[cols].to_csv(path, index=False, encoding="utf-8")
    return path


def margin_flags(asof: pd.Timestamp, days: pd.DatetimeIndex) -> pd.DataFrame:
    # J-Quants をやめたあとは、楽天の RSS の「信用買残」（大引け後の記録、その時点で公表済みの最新の値）を使う
    eod = load_eod(before=asof)
    if len(eod) and "信用買残" in eod.columns:
        last = eod[eod["日付"] == eod["日付"].max()]
        lv = pd.to_numeric(last["信用買残"], errors="coerce")
        if lv.notna().mean() > 0.5:
            return pd.DataFrame({"code": last["コード"], "long_vol": lv,
                                 "margin_date": last["日付"].str.replace("/", "-") + "（楽天）"})
    m = _read_all(["margin/*.csv", "bulk/markets/margin-interest/**/*.csv*"])
    if m.empty:
        return pd.DataFrame(columns=["code", "long_vol", "margin_date"])
    m = m.drop_duplicates(["Date", "Code"], keep="last")
    base = pd.to_datetime(m["Date"])
    pub = pd.to_datetime(m["PubDate"], errors="coerce") if "PubDate" in m else pd.Series(pd.NaT, index=m.index)
    usable = [next_day(days, p) if pd.notna(p) else next_day(days, b, 4) for b, p in zip(base, pub)]
    m = m.assign(usable=usable, base=base)
    m = m[m["usable"] <= asof].sort_values("base").drop_duplicates("Code", keep="last")
    return pd.DataFrame({"code": m["Code"].map(_code4), "long_vol": pd.to_numeric(m["LongVol"], errors="coerce"),
                         "margin_date": m["base"].dt.strftime("%Y-%m-%d")})


def short_flags(asof: pd.Timestamp, days: pd.DatetimeIndex) -> pd.DataFrame:
    s = _read_all(["short_report_by_date/*.csv", "short_report/**/*.csv*", "bulk/markets/short-sale-report/**/*.csv*",
                   "../free/short_positions/*.csv"])  # 最後は JPX の無料の公表（free_data.py）
    if s.empty:
        return pd.DataFrame(columns=["code", "short_sum_pct", "new_short"])
    s["Code"] = s["Code"].map(_code4)  # J-Quants は 5 桁、JPX は 4 桁なので 4 桁にそろえる
    for c in ("SSName", "FundName", "DICName"):
        # J-Quants は空欄を "-"、JPX は空白で書くので、そろえないと同じ報告が 2 回数えられる
        s[c] = s.get(c, pd.Series("", index=s.index)).fillna("").astype(str).str.strip().replace({"-": "", "－": ""})
    # J-Quants も JPX（free_data.py が比率にそろえる）も比率（0.0052 = 0.52%）。50% を超える行は誤りとして除く
    # （以前は「最大が 1 以下なら比率」と自動判定していたが、10 年分に 1 を超える誤った行が 26 あり、全体が % 扱いになっていた）
    ratio = pd.to_numeric(s["ShrtPosToSO"], errors="coerce")
    s = s[ratio.notna() & (ratio > 0) & (ratio <= 0.5)].copy()
    s["pct"] = pd.to_numeric(s["ShrtPosToSO"], errors="coerce") * 100
    s["pct_key"] = s["pct"].round(4)
    s = s.drop_duplicates(["DiscDate", "CalcDate", "Code", "SSName", "FundName", "pct_key"])
    s["disc"] = pd.to_datetime(s["DiscDate"])
    s["usable"] = [next_day(days, d) for d in s["disc"]]
    s = s[s["usable"] <= asof]
    # 空売りした人・ファンドごとに最新の報告だけを残し、0.5% 以上の分を合計する
    latest = s.sort_values(["CalcDate", "disc"]).drop_duplicates(["Code", "SSName", "FundName"], keep="last")
    total = latest[latest["pct"] >= 0.5].groupby("Code")["pct"].sum()
    # 新しい報告：前回の報告がない（空・0）もので、使える日が直近 NEW_SHORT_DAYS 営業日以内
    prev = pd.to_numeric(s["PrevRptRatio"], errors="coerce").fillna(0)
    start = days[max(0, days.searchsorted(asof) - NEW_SHORT_DAYS)]
    new = s[(prev == 0) & (s["usable"] >= start)].groupby("Code").size()
    codes = sorted(set(total.index) | set(new.index))
    return pd.DataFrame({"code": [_code4(c) for c in codes],
                         "short_sum_pct": [round(float(total.get(c, 0.0)), 2) for c in codes],
                         "new_short": [int(new.get(c, 0)) for c in codes]})


def build(asof: pd.Timestamp | None = None) -> pd.DataFrame:
    days = trading_days()
    if asof is None:  # 今日の夕方に作って、次の営業日の朝に使う
        asof = next_day(days, pd.Timestamp.today().normalize())
    u = universe(asof)
    if u.empty:
        sys.exit("data/jq_daily に日足がありません。先に python jquants_fetch.py build を実行してください")
    df = u.merge(margin_flags(asof, days), on="code", how="left").merge(short_flags(asof, days), on="code", how="left")
    df["margin_days"] = (df["long_vol"] / df["avg_vol20"]).round(2)
    df["A_信用買い残"] = df["margin_days"] >= MARGIN_DAYS
    df["B_大口空売り多い"] = df["short_sum_pct"].fillna(0) >= SHORT_SUM_PCT
    df["C_大口空売り新規"] = df["new_short"].fillna(0) > 0
    flags = ["A_信用買い残", "B_大口空売り多い", "C_大口空売り新規"]
    df["該当数"] = df[flags].sum(axis=1)
    issues = JQ / "issues.csv"
    if issues.exists():
        iss = pd.read_csv(issues, dtype=str)
        name_col = next((c for c in ("CoName", "CompanyName") if c in iss.columns), None)
        if name_col:
            df = df.merge(iss[["code", name_col]].rename(columns={name_col: "name"}), on="code", how="left")
    df.insert(0, "for_date", asof.strftime("%Y-%m-%d"))
    return df.sort_values(["該当数", "code"], ascending=[False, True])


def load_avoid(date: pd.Timestamp) -> dict[str, str]:
    """シグナルの表示用：その日のリストの該当銘柄 → 該当した条件（A,B,C）。リストがなければ空。"""
    p = REPORTS / f"avoid_list_{date:%Y%m%d}.csv"
    if not p.exists():
        return {}
    df = pd.read_csv(p, dtype=str)
    out = {}
    for _, r in df.iterrows():
        hit = [k[0] for k in ("A_信用買い残", "B_大口空売り多い", "C_大口空売り新規") if str(r.get(k)) == "True"]
        if hit:
            out[str(r["code"])] = ",".join(hit)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", help="使う日（YYYY-MM-DD）。省略時は次の営業日")
    a = ap.parse_args()
    df = build(pd.Timestamp(a.date) if a.date else None)
    asof = pd.Timestamp(df["for_date"].iloc[0])
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"avoid_list_{asof:%Y%m%d}.csv"
    df.to_csv(path, index=False, encoding="utf-8-sig")
    up = write_open_universe(asof)
    print(f"■ 寄り付きで全体の売られ方を数える銘柄の一覧 → {up.name}（{sum(1 for _ in open(up, encoding='utf-8')) - 1} 銘柄）")
    hit = df[df["該当数"] > 0]
    print(f"■ 買わない銘柄リスト（{asof:%Y-%m-%d} 用、スイング枠の買いで避ける）→ {path.name}")
    print(f"  対象 {len(df)} 銘柄のうち {len(hit)} 銘柄が該当："
          f"信用買い残 {int(df['A_信用買い残'].sum())}、大口空売り多い {int(df['B_大口空売り多い'].sum())}、"
          f"大口空売り新規 {int(df['C_大口空売り新規'].sum())}（重複あり）")
    print(f"  信用残の基準日（最新）: {df['margin_date'].dropna().max() if df['margin_date'].notna().any() else 'なし'}"
          f"／日足の最終日: {df['last_date'].max()}")
    from config import SYMBOLS

    core = {s.split(".")[0] for s in SYMBOLS}
    mine = hit[hit["code"].isin(core)]
    if len(mine):
        print("  いまの対象銘柄で該当: " + "、".join(
            f"{r.code}（{'・'.join(k[2:] for k in ('A_信用買い残', 'B_大口空売り多い', 'C_大口空売り新規') if r[k])}）"
            for _, r in mine.iterrows()))


if __name__ == "__main__":
    main()

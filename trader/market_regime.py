"""地合い（その日の相場の空気）を寄り付き前の数字だけで判定し、記録・検証する（発注はしません）。

地合いは「売買のきっかけ」ではなく「フィルター」として使う。まず危ない日を避ける・量を減らす方向から。
判定ルールはここで固定し、効くかどうかは「地合い別の手法成績」で確かめてから使う。

判定に使う数字（すべて日本の寄り付き前に分かるもの）:
- 前夜の S&P500・NASDAQ・SOX（半導体）・ドル円の変化率
- 前夜の VIX の水準と前日比
- 日経平均の前日終値が 25 日線から何 % 離れているか
- SQ の日（毎月第 2 金曜。3・6・9・12 月はメジャー SQ）
- data/events.csv に書いた予定（FOMC、日銀会合、米雇用統計・CPI、決算など。任意）

判定:
- 守り: VIX 25 以上、VIX が前日比 +15% 以上、SOX -3% 以下、S&P500 -2% 以下、日経が 25 日線から -5% 以下 のどれか
- 攻め: VIX 18 未満、日経が 25 日線より上、前夜の米国 3 指数がどれも ±1.5% 以内（荒れていない）
- それ以外は 普通

使い方:
    python market_regime.py today      # 朝の地合いレポート（data/regime.csv に記録）
    python market_regime.py backtest   # 日足 2 手法と手法ラボの成績を地合い別に出す
"""

from __future__ import annotations

import argparse
import datetime as dt

import numpy as np
import pandas as pd

from daily_strategies import align_overnight
from rss import DATA_DIR

US = DATA_DIR / "us"
LOG = DATA_DIR / "regime.csv"
EVENTS = DATA_DIR / "events.csv"  # 列: date,event（例 2026-12-17,FOMC）


def _close(name: str) -> pd.Series:
    df = pd.read_csv(US / f"{name}.csv", index_col=0, parse_dates=True)
    return df["close"].dropna().sort_index()


def _prev(series: pd.Series, days: pd.DatetimeIndex) -> pd.Series:
    """日本の各営業日に、その日より前の最後の値を対応させる。"""
    pos = series.index.searchsorted(days, side="left") - 1
    vals = np.where(pos >= 0, series.to_numpy()[np.clip(pos, 0, None)], np.nan)
    return pd.Series(vals, index=days)


def is_sq(day: pd.Timestamp) -> str:
    if day.weekday() == 4 and 8 <= day.day <= 14:
        return "メジャーSQ" if day.month in (3, 6, 9, 12) else "SQ"
    return ""


def features(days: pd.DatetimeIndex) -> pd.DataFrame:
    days = pd.DatetimeIndex(days).normalize()
    f = pd.DataFrame(index=days)
    for n in ("SP500", "NASDAQ", "SOX", "USDJPY"):
        if (US / f"{n}.csv").exists():
            f[n] = align_overnight(days, _close(n).pct_change().dropna()) * 100
    if (US / "VIX.csv").exists():
        vix = _close("VIX")
        f["VIX"] = _prev(vix, days)
        f["VIX前日比"] = _prev(vix.pct_change() * 100, days)
    if (US / "NIKKEI.csv").exists():
        nk = _close("NIKKEI")
        f["日経25日線乖離"] = _prev((nk / nk.rolling(25).mean() - 1) * 100, days)
    f["SQ"] = [is_sq(d) for d in days]
    if EVENTS.exists():
        ev = pd.read_csv(EVENTS, dtype=str)
        ev["date"] = pd.to_datetime(ev["date"])
        f["予定"] = [" / ".join(ev.loc[ev["date"] == d, "event"]) for d in days]
    else:
        f["予定"] = ""
    f["地合い"] = f.apply(label, axis=1)
    return f


def label(r: pd.Series) -> str:
    g = lambda k: r.get(k, np.nan)  # noqa: E731
    if (g("VIX") >= 25) or (g("VIX前日比") >= 15) or (g("SOX") <= -3) or (g("SP500") <= -2) or (g("日経25日線乖離") <= -5):
        return "守り"
    calm = all(abs(g(k)) <= 1.5 for k in ("SP500", "NASDAQ", "SOX") if pd.notna(g(k)))
    if g("VIX") < 18 and g("日経25日線乖離") > 0 and calm:
        return "攻め"
    return "普通"


ADVICE = {
    "守り": "新規は急落後の反発だけに絞り、量は半分。ブレイク系は休む候補。",
    "普通": "通常どおり。",
    "攻め": "通常どおり（地合いが良くても量は増やさない。増やすのは地合い別の成績で確かめてから）。",
}


def cmd_today() -> None:
    day = pd.Timestamp(dt.date.today())
    f = features(pd.DatetimeIndex([day])).iloc[0]
    print(f"■ 朝の地合い（{day.date()}）: {f['地合い']}")
    for k in ("SP500", "NASDAQ", "SOX", "USDJPY", "VIX前日比"):
        if k in f and pd.notna(f[k]):
            print(f"  前夜の{k}: {f[k]:+.2f}%")
    if "VIX" in f and pd.notna(f["VIX"]):
        print(f"  VIX: {f['VIX']:.1f}")
    if "日経25日線乖離" in f and pd.notna(f["日経25日線乖離"]):
        print(f"  日経平均の 25 日線からの乖離: {f['日経25日線乖離']:+.1f}%")
    if f["SQ"]:
        print(f"  今日は {f['SQ']} の日（寄りの値が荒れやすい）")
    if f["予定"]:
        print(f"  今日の予定: {f['予定']}")
    print(f"  方針: {ADVICE[f['地合い']]}")
    print_news(day)
    row = f.to_frame().T
    row.index.name = "date"
    if LOG.exists():
        old = pd.read_csv(LOG, index_col=0, parse_dates=True)
        row = pd.concat([old[old.index != day], row])
    row.to_csv(LOG, encoding="utf-8")


NEWS_URL = "https://raw.githubusercontent.com/Kiku-Kirito/morning-brief-chrysan1A252232/claude/project-thread-2jm203/trader/news/{}.json"


def print_news(day: pd.Timestamp) -> None:
    """毎朝 7:50 の定期実行が作る「業種の見通し」を読み、対象銘柄の業種を中心に表示して data/news/ に残す。
    ニュースの点数は記録して効き目を確かめるまで、売買の判断には使わない。"""
    import json
    import urllib.request

    from config import SECTORS

    date = day.strftime("%Y-%m-%d")
    try:
        with urllib.request.urlopen(NEWS_URL.format(date), timeout=20) as r:
            news = json.loads(r.read().decode("utf-8"))
    except Exception:
        print("  業種の見通し: 今朝の分がまだありません")
        return
    (DATA_DIR / "news").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "news" / f"{date}.json").write_text(json.dumps(news, ensure_ascii=False, indent=1), encoding="utf-8")
    risk = news.get("risk") or {}
    print(f"\n■ ニュースから見た業種の見通し（記録用。売買にはまだ使いません）")
    print(f"  市場全体: {risk.get('level', '?')}（{risk.get('reason', '')}）")
    mine = set(SECTORS.values())
    for s in sorted(news.get("sectors", []), key=lambda x: -abs(x.get("score", 0))):
        mark = "★" if s.get("sector") in mine else "  "
        print(f"  {mark}{s.get('sector')}: {s.get('score'):+d}  {s.get('reason', '')}")
    for e in news.get("events_today", []):
        print(f"  予定: {e}")
    print("  （★は対象銘柄のある業種）")


def by_regime(r: pd.Series, f: pd.DataFrame) -> pd.DataFrame:
    from daily_strategies import stats

    lab = f["地合い"].reindex(pd.DatetimeIndex(r.index).normalize()).to_numpy()
    out = {k: stats(g) for k, g in r.groupby(lab)}
    out["全体"] = stats(r)
    return pd.DataFrame(out).T


def cmd_backtest() -> None:
    import daily_strategies as ds

    pd.set_option("display.width", 200)
    if (US / "NIKKEI.csv").exists():
        days = _close("NIKKEI").index[-2500:]
        share = features(days)["地合い"].value_counts(normalize=True).mul(100).round(1)
        print("■ 直近約 10 年の全営業日に占める割合（%）: " + "、".join(f"{k} {v}" for k, v in share.items()))
        print("  （手法の取引日は荒れた日に偏るので、手法別の表では守りの割合が高く出ます）")
    for name, fn in (("前夜の米国市場からの寄り付き戦略", ds.overnight), ("急落日の反発", ds.panic)):
        rets = _returns(fn)
        if rets.empty:
            print(f"■ {name}: 取引なし")
            continue
        f = features(pd.DatetimeIndex(rets.index.unique()))
        print(f"\n■ {name}（地合い別。守りの日に成績が悪ければ、その日は休むルールが効く）")
        print(by_regime(rets, f).to_string())
    lab_path = DATA_DIR / "paper" / "intraday_lab.csv"
    if lab_path.exists():
        lab = pd.read_csv(lab_path, parse_dates=["date"])
        f = features(pd.DatetimeIndex(lab["date"].unique()))
        lab["地合い"] = f["地合い"].reindex(lab["date"].dt.normalize()).to_numpy()
        t = lab.pivot_table(index="strategy", columns="地合い", values="pnl_pct", aggfunc=["count", "mean"]).round(3)
        print("\n■ 手法ラボ（地合い別の回数と平均%）")
        print(t.to_string())


def _returns(fn) -> pd.Series:
    """daily_strategies の各手法を動かし、全銘柄の日別リターンをひとつにまとめる。"""
    import daily_strategies as ds

    captured = []
    orig = ds._finish
    ds._finish = lambda rows, all_r: (captured.extend(all_r), orig(rows, all_r))[1]
    try:
        fn()
    finally:
        ds._finish = orig
    return pd.concat(captured) if captured else pd.Series(dtype=float)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["today", "backtest"])
    {"today": cmd_today, "backtest": cmd_backtest}[ap.parse_args().command]()

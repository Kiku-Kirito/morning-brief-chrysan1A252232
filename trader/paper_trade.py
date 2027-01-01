"""ペーパートレード（発注しない毎日の試運転）。

signals（朝 8:30、寄り付き前）:
    前夜の米国市場と前日までの日足から、今日のシグナルを出して data/paper/signals_YYYYMMDD.json に保存する。
    - overnight: 銘柄ごとに一番つられる米国指数（前日までの全期間で選ぶ）が閾値以上動いていれば、
      寄りで「つられる向き」に入る（相関がマイナスなら逆向き）。
    - panic: 前日終値が 25 日線より 10% 以上下で、今日の寄りが前日終値より 2% 以上安ければ寄りで買う。
      寄りの値段は朝の時点では分からないので「この値段以下で寄ったら買い」という条件付きで記録する。
settle（16:00 以降、当日の日足を取った後）:
    当日の日足で、各シグナルに入っていたら損益がいくらだったかを計算し、data/paper/ledger.csv に追記する。
    損切りに触れた日は損切り値で負けとして数える（検証と同じ保守的な扱い）。

使い方:
    python paper_trade.py signals
    python paper_trade.py settle
    python paper_trade.py summary
"""

from __future__ import annotations

import argparse
import datetime as dt
import json

import numpy as np
import pandas as pd

from config import SECTORS, SYMBOLS
from daily_strategies import MIN_CORR, SLIPPAGE, US_FACTORS, align_overnight, load_us
from loader import load_daily
from rss import DATA_DIR

PAPER = DATA_DIR / "paper"
OVERNIGHT_THRESHOLD = 0.015
OVERNIGHT_STOP = 0.02
PANIC_DEVIATION = -0.10
PANIC_GAP = -0.02
PANIC_STOP = 0.03
CAPITAL = 1_000_000
# 同時に持つ数の上限。同じ日に同じ材料（前夜の米国）で一斉に動くので、増やしすぎると実質ひとつの大きな賭けになる
# 幅広い銘柄（選別で条件を満たした約 200 銘柄、data/screen）で使う 2 手法。TOPIX500 の 1 年で PF 1.2 前後
GAPDOWN = -0.03  # 寄りで -3% 以上の窓下げ → 寄りで買い、引けで手仕舞い
GAPDOWN_STOP = 0.03
EXHAUST = 0.05  # 前日 +5% 以上 → 翌日寄りで売り（空売り）、引けで買い戻し
EXHAUST_STOP = 0.03
# 1 回の損切りで失うのは資金の 2% まで（12/10: 一律 100 株だと 6532 で 4.5%、8035 で 2.5% になったため）
RISK_PER_TRADE = 0.02  # 12/10 Rihito が 2% を選択
MAX_NOTIONAL = CAPITAL  # 1 銘柄に使う金額の上限
# 12/10 全銘柄・10 年（J-Quants）の検証で決めた条件（前半 5 年・後半 5 年とも PF 1 超）
TOPIX_FLOOR = -0.01  # 前日の TOPIX が -1% より悪い日は、窓下げの買いと急落の戻りを見送る（PF 1.04→1.18 / 1.08→1.25）
EXHAUST_MIN_GAP = 0.01  # 寄り天売りは、寄りが前日終値より +1% 以上高く始まったときだけ（PF 0.93→1.13）
# 値動きの荒さ（前日までの 20 日の日次騰落率の標準偏差、%）。境目は J-Quants 2017〜2021 年の 3 分位（12/11 追加）
EXHAUST_MIN_VOL = 3.9  # 寄り天売りは荒い銘柄だけ（荒い PF 1.22/1.23、おとなしい 0.91/1.11）
PANIC_MIN_VOL = 3.1  # 急落の戻りは中以上の荒さ（荒い 1.42/1.26、おとなしい 1.20/1.02）
GAPDOWN_VOL_BAND = (2.2, 4.2)  # 窓下げの買いは中くらいの荒さを優先（中 1.28/1.32）
MAX_POSITIONS = 5
WIDE_EXHAUST_FROM = "2026-12-15"  # 寄り天売りの監視を、売買の多い全銘柄（約 850）に広げた日（Rihito 12/15 承認）
WIDE_MIN_PRICE = 200  # 広げた分は、前日終値 200 円以上だけ（検証と同じ）
# 12/11 Rihito「手法は分散しても良い」: 手法ごとに枠を配分し、余った枠はほかの手法に回す（付け合わせで決める）
QUOTA = {"panic": 2, "gapdown": 2, "exhaust": 1}
QUOTA_ORDER = ["panic", "gapdown", "exhaust"]  # 検証で強い順
# 12/11: 前夜の米国につられる手法（overnight）は影の記録だけにする。J-Quants 10 年・全銘柄で、
# 癖を前半で決めて後半で試すと PF 0.84（約 10 万回）、逆でも 0.83。買いも売りも負け
SHADOW_ONLY = {"overnight": "前夜の米国の手法は検証で負け（PF 0.84）のため影の記録のみ"}
MAX_POSITIONS_PER_SECTOR = 2
# 12/11 Rihito 承認：決算の反応日（発表後、最初の寄り付きの日）の窓下げは買わない（影の記録のみ）。
# J-Quants 10 年：反応日 PF 0.93（前半 0.85／後半 1.01）、それ以外の日 1.24（1.23／1.25）
EARNINGS_NOTE = "決算の翌日（反応日）で見送り"
TOPIX_UNKNOWN_NOTE = "前日TOPIXが朝に分からず見送り"
TOPIX_SKIP_NOTE = "前日TOPIX -1%未満で見送り"


def today() -> str:
    return dt.date.today().strftime("%Y%m%d")


def prev_trading_day(date: pd.Timestamp, core_last: list[pd.Timestamp]) -> pd.Timestamp | None:
    """前営業日を、銘柄データとは別の情報（日経平均の日付）で決める。
    銘柄のデータが古いまま止まっていても、それに引きずられないようにするため。"""
    cal = None
    path = DATA_DIR / "us" / "NIKKEI.csv"
    if path.exists():
        idx = pd.read_csv(path, index_col=0, parse_dates=True).index.normalize()
        idx = idx[idx < date]
        if len(idx):
            cal = idx.max()
    # 平日の前日（休日は考えない）より前なら、日経平均のデータ自体が古い可能性がある
    weekday_prev = date - pd.offsets.BDay(1)
    if cal is not None and cal < weekday_prev - pd.Timedelta(days=4):
        print(f"注意：日経平均のデータが {cal:%Y-%m-%d} で止まっています。前営業日の判定に使いません")
        cal = None
    if cal is None:
        cal = max(core_last) if core_last else None
        if cal is not None and cal < weekday_prev - pd.Timedelta(days=4):
            return None
    return cal


def vol20(d: pd.DataFrame) -> float:
    """前日までの 20 日の日次騰落率の標準偏差（%）。d は前日までのデータ。"""
    return float(d["close"].pct_change().iloc[-20:].std() * 100)


def topix_prev_return(expected: pd.Timestamp) -> float | None:
    """前営業日（expected）の TOPIX の騰落率。まず J-Quants の TOPIX（指数そのもの）、取れなければ
    TOPIX 連動 ETF（1306、Yahoo）の終値で代用する。どちらも分からなければ None。
    12/11: Yahoo の 1306 に 12/10 の足がまだなく、朝に「分からない」で見送りになったため J-Quants を先に使う。"""
    try:
        import jquants_fetch as jq

        rows = jq.get("/indices/bars/daily/topix", **{"from": f"{expected - pd.Timedelta(days=14):%Y-%m-%d}",
                                                       "to": f"{expected:%Y-%m-%d}"})
        t = pd.Series({pd.Timestamp(r["Date"]): float(r["C"]) for r in rows if r.get("C") not in (None, "")}).sort_index()
        if expected in t.index and (t.index < expected).any():
            print(f"前営業日の TOPIX（J-Quants）: {t.loc[expected]:,.2f}")
            return float(t.loc[expected] / t[t.index < expected].iloc[-1] - 1)
        print(f"J-Quants の TOPIX に {expected:%Y-%m-%d} の値がまだありません。ETF（1306）で代用します")
    except (Exception, SystemExit) as e:
        print(f"J-Quants の TOPIX が取れませんでした（{e}）。ETF（1306）で代用します")
    eod = DATA_DIR / "eod" / f"{expected:%Y%m%d}.csv"
    if eod.exists():  # 楽天の RSS で大引け後に記録した TOPIX 連動 ETF（1306）
        e = pd.read_csv(eod, dtype=str)
        r = e[e["コード"].astype(str).str.replace(r"\.0$", "", regex=True) == "1306"]
        if len(r):
            c, pc = pd.to_numeric(r["現在値"].iloc[0], errors="coerce"), pd.to_numeric(r["前日終値"].iloc[0], errors="coerce")
            if pd.notna(c) and pd.notna(pc) and pc > 0:
                print(f"前営業日の TOPIX の代わり（楽天で記録した 1306）: {c / pc - 1:+.2%}")
                return float(c / pc - 1)
    path = DATA_DIR / "us" / "TOPIX_ETF.csv"
    if not path.exists():
        return None
    c = pd.read_csv(path, index_col=0, parse_dates=True)["close"].dropna()
    c.index = c.index.normalize()
    if expected not in c.index:
        print(f"★要確認：ETF（1306）にも {expected:%Y-%m-%d} の値がありません（最新 {c.index.max():%Y-%m-%d}）")
        return None
    prev = c[c.index < expected]
    return float(c.loc[expected] / prev.iloc[-1] - 1) if len(prev) else None


def _code4(c: str) -> str:
    c = str(c).strip()
    return c[:4] if len(c) == 5 and c.endswith("0") else c


def free_earnings_codes(expected: pd.Timestamp) -> set[str]:
    """無料の決算予定（J-Quants 無料プラン・JPX の Excel、free_data.py が集める）で、予定日が前営業日だった銘柄。
    発表の時刻は分からないので、前営業日に発表予定 → 今日が反応日とみなす（場中・引け後の発表がほとんどのため）。"""
    p = DATA_DIR / "free" / "earnings_calendar.csv"
    if not p.exists():
        return set()
    c = pd.read_csv(p, dtype=str)
    return set(c.loc[c["Date"] == f"{expected:%Y-%m-%d}", "Code"])


def earnings_reaction_codes(date: pd.Timestamp, expected: pd.Timestamp, fresh: bool = False) -> set[str] | None:
    """今日（date）が「決算の反応日」になる銘柄。前営業日 expected の 9:00 より後〜今日の 9:00 より前に
    決算短信などを出した銘柄（J-Quants /fins/summary）と、予定日が expected だった銘柄（/fins/earnings-date、
    短信データの反映が遅れたときの予備）。取れなければ None。結果は data/jq/earn_react に保存して使い回す。"""
    cache = DATA_DIR / "jq" / "earn_react" / f"{date:%Y%m%d}_{expected:%Y%m%d}.json"
    if cache.exists() and not fresh:  # 夕方の付け合わせでは、朝より後に反映された分も拾うため取り直す
        return set(json.loads(cache.read_text(encoding="utf-8")))
    try:
        import jquants_fetch as jq

        lo, hi = expected + pd.Timedelta(hours=9), date + pd.Timedelta(hours=9)
        codes = set()
        for day in pd.date_range(expected, date):
            for r in jq.get("/fins/summary", date=f"{day:%Y-%m-%d}"):
                t = pd.Timestamp(f"{r.get('DiscDate', '')} {r.get('DiscTime') or '00:00:00'}")
                if lo < t < hi:
                    codes.add(_code4(r.get("Code", "")))
        for r in jq.get("/fins/earnings-date", scheduled_date=f"{expected:%Y-%m-%d}"):
            codes.add(_code4(r.get("Code", "")))
    except (Exception, SystemExit) as e:  # キーがない・通信できない・有料プランをやめたあと など
        free = free_earnings_codes(expected)
        if (DATA_DIR / "free" / "earnings_calendar.csv").exists():
            print(f"J-Quants の決算データが取れないため、無料の決算予定（free_data.py）だけで判定します（{e}）")
            return free
        print(f"決算の予定が確かめられませんでした（{e}）。夕方の付け合わせでもう一度確かめます")
        return None
    codes.discard("")
    cache.parent.mkdir(parents=True, exist_ok=True)
    codes |= free_earnings_codes(expected)
    cache.write_text(json.dumps(sorted(codes)), encoding="utf-8")
    return codes


def make_signals(date: dt.date | None = None) -> list[dict]:
    date = pd.Timestamp(date or dt.date.today())
    core = {}
    for sym in SYMBOLS:
        try:
            core[sym.split(".")[0]] = load_daily(sym.split(".")[0])
        except FileNotFoundError:
            pass
    expected = prev_trading_day(date, [d[d.index < date].index.max() for d in core.values() if (d.index < date).any()])
    if expected is None:
        print("前営業日が確かめられないため、今日はシグナルを出しません（データが古い可能性）")
        return []
    print(f"前営業日 = {expected:%Y-%m-%d}。この日の日足がそろっている銘柄だけでシグナルを出します")
    tpx = topix_prev_return(expected)
    buy_ok = tpx is not None and tpx > TOPIX_FLOOR
    global TOPIX_SKIP_NOTE
    TOPIX_SKIP_NOTE = TOPIX_UNKNOWN_NOTE if tpx is None else "前日TOPIX -1%未満で見送り"
    if tpx is None:
        print("前営業日の TOPIX が分からないため、窓下げの買いと急落の戻りは見送ります")
    elif not buy_ok:
        print(f"前営業日の TOPIX が {tpx * 100:+.1f}%（-1% より悪い）ため、窓下げの買いと急落の戻りは見送ります（影の記録のみ）")
    us = {n: load_us(n) for n in US_FACTORS if (DATA_DIR / "us" / f"{n}.csv").exists()}
    out = []
    for code, d in core.items():
        d = d[d.index < date]
        if len(d) < 60:
            continue
        if d.index[-1] != expected:
            print(f"{code}: 前営業日 {expected:%Y-%m-%d} の日足がない（最新 {d.index[-1]:%Y-%m-%d}）ので出しません")
            continue
        prev_close = d["close"].iloc[-1]

        # overnight: 前日までの全期間で一番強くつられる米国指数を選ぶ
        oc = d["close"] / d["open"] - 1
        best, best_c = None, 0.0
        for n, s in us.items():
            c = align_overnight(d.index, s).corr(oc)
            if pd.notna(c) and abs(c) > abs(best_c):
                best, best_c = n, c
        if best and abs(best_c) >= MIN_CORR:
            r = align_overnight(pd.DatetimeIndex([date]), us[best]).iloc[0]
            if pd.notna(r) and abs(r) >= OVERNIGHT_THRESHOLD:
                side = int(np.sign(r) * np.sign(best_c))
                out.append({"date": date.strftime("%Y-%m-%d"), "code": code, "strategy": "overnight", "basis_date": f"{expected:%Y-%m-%d}", "side": side,
                            "reason": f"前夜の{best} {r * 100:+.1f}%（相関 {best_c:+.2f}）", "trigger": None,
                            "priority": abs(best_c),
                            "prev_close": prev_close, "stop_pct": OVERNIGHT_STOP})

        # panic: 寄りの値段次第の条件付き
        ma = d["close"].rolling(25).mean().iloc[-1]
        dev = prev_close / ma - 1
        if dev <= PANIC_DEVIATION:
            v = vol20(d)
            skip_note = (TOPIX_SKIP_NOTE if not buy_ok else
                         f"荒さ {v:.1f}% < {PANIC_MIN_VOL} で見送り" if v < PANIC_MIN_VOL else None)
            out.append({**({"shadow": True, "note": skip_note} if skip_note else {}), "vol20": round(v, 2), "date": date.strftime("%Y-%m-%d"), "code": code, "strategy": "panic", "side": 1, "basis_date": f"{expected:%Y-%m-%d}",
                        "reason": f"25日線から {dev * 100:.1f}%", "trigger": round(prev_close * (1 + PANIC_GAP), 1),
                        "priority": 1 + abs(dev),
                        "prev_close": prev_close, "stop_pct": PANIC_STOP})
    out += broad_signals(date, {s["code"] for s in out if s["strategy"] == "panic"}, expected, buy_ok)
    return limit_positions(out)


def load_any(code: str) -> pd.DataFrame:
    """対象銘柄は data/daily（当日分は 1 分足で補う）、選別銘柄は data/screen、
    それ以外（12/15 に広げた寄り天売りの銘柄）は J-Quants の日足＋楽天の大引け後の記録から読む。"""
    from daily_strategies import load_daily_any

    if (DATA_DIR / "daily" / f"{code}.csv").exists():
        return load_daily(code)
    if (DATA_DIR / "screen" / f"{code}.csv").exists():
        return load_daily_any(code, DATA_DIR, "screen")
    d = wide_bars(code)
    if d.empty:
        raise FileNotFoundError(code)
    return d


_WIDE: dict = {}


def _jq_recent() -> dict:
    """J-Quants の日付ごとの日足（調整前、直近 40 日）を銘柄ごとに。data/jq_daily を作り直す前の日の分を足すのに使う。"""
    if "jq" not in _WIDE:
        out = {}
        files = sorted((DATA_DIR / "jq" / "daily_by_date").glob("*.csv.gz"))[-40:]
        parts = []
        for f in files:
            try:
                parts.append(pd.read_csv(f, dtype=str, usecols=lambda c: c in ("Date", "Code", "O", "H", "L", "C", "Vo", "AdjFactor")))
            except Exception:
                continue
        if parts:
            j = pd.concat(parts, ignore_index=True)
            j["code"] = j["Code"].astype(str).map(lambda c: c[:4] if len(c) == 5 and c.endswith("0") else c)
            for c, g in j.groupby("code"):
                out[c] = g
        _WIDE["jq"] = out
    return _WIDE["jq"]


def wide_bars(code: str) -> pd.DataFrame:
    """J-Quants の銘柄ごとの日足（data/jq_daily、調整後）に、楽天の大引け後の記録（data/eod、調整前・前日終値つき）と
    J-Quants の直近の日足（調整前）をつなぐ。つなぎ目で値段の基準がずれる（株式分割など）銘柄は、split_bad=True にする。"""
    from avoid_list import daily_bars, load_eod

    if "eod" not in _WIDE:
        _WIDE["eod"] = load_eod()
    eod = _WIDE["eod"]
    d = daily_bars(code, eod).copy()
    if d.empty:
        return pd.DataFrame()
    d["src"] = "jq"
    if len(eod):
        e = eod[eod["コード"] == code]
        if len(e) and "前日終値" in e.columns:
            pc = dict(zip(e["日付"], pd.to_numeric(e["前日終値"], errors="coerce")))
            d["rss_prev"] = d["日付"].map(pc)
            d.loc[d["日付"].isin(pc), "src"] = "eod"
    g = _jq_recent().get(code)
    bad = False
    if g is not None and len(g):
        last = d["日付"].max()
        g = g.assign(日付=g["Date"].str.replace("-", "/").str[:10])
        g = g[g["日付"] > last]
        if len(g):
            if (pd.to_numeric(g["AdjFactor"], errors="coerce").fillna(1) != 1).any():
                bad = True
            add = pd.DataFrame({"日付": g["日付"], "始値": g["O"], "高値": g["H"], "安値": g["L"], "終値": g["C"],
                                "出来高": g["Vo"], "src": "jq_raw"})
            d = pd.concat([d, add], ignore_index=True)
    d.index = pd.to_datetime(d["日付"].astype(str).str.replace("/", "-").str[:10])
    out = pd.DataFrame({"open": pd.to_numeric(d["始値"], errors="coerce"), "high": pd.to_numeric(d["高値"], errors="coerce"),
                        "low": pd.to_numeric(d["安値"], errors="coerce"), "close": pd.to_numeric(d["終値"], errors="coerce"),
                        "volume": pd.to_numeric(d["出来高"], errors="coerce"), "src": d["src"].to_numpy(),
                        "rss_prev": pd.to_numeric(d.get("rss_prev"), errors="coerce") if "rss_prev" in d else np.nan},
                       index=d.index)
    out = out.dropna(subset=["open", "high", "low", "close"]).sort_index()
    out = out[~out.index.duplicated(keep="last")]
    out.attrs["split_bad"] = bad
    return out


WIDE_PANIC_FROM = "2027-01-04"  # 12/30 Rihito「検索範囲を広げよう」：急落の戻りも約 880 銘柄に（10 年の検証と同じ範囲）


def wide_exhaust_signals(date: pd.Timestamp, expected: pd.Timestamp, known: set[str], buy_ok: bool = True,
                         earn: set | None = None) -> list[dict]:
    """寄り天売りだけ、売買の多い全銘柄（20 日平均の売買代金 5 億円以上・前日終値 200 円以上）に広げる。
    ルール（前日 +5%、寄りが +1% 以上、荒さ 3.9% 以上、損切り 3%、引けで手仕舞い）は同じ。universe=new で記録する。"""
    if date < pd.Timestamp(WIDE_EXHAUST_FROM):
        return []
    from pathlib import Path

    up = Path(__file__).resolve().parent / "reports" / f"open_universe_{date:%Y%m%d}.csv"
    try:
        if not up.exists():
            from avoid_list import write_open_universe

            up = write_open_universe(date)
        uni = pd.read_csv(up, dtype={"code": str})
    except Exception as e:
        print(f"★ 寄り天売りの広い監視：銘柄の一覧が作れませんでした（{e}）")
        return []
    sectors = _issue_sectors()
    turn = dict(zip(uni["code"].astype(str).str.strip(), pd.to_numeric(uni.get("turnover_oku", pd.Series(99, index=uni.index)), errors="coerce").fillna(99)))
    out, stale, split_bad, n = [], 0, 0, 0
    for code in uni["code"].astype(str).str.strip():
        if code in known or code == "1306":
            continue
        tag = "wide5" if turn.get(code, 99) >= 5 else "wide1"  # 売買代金 5 億円以上か、1〜5 億円か
        try:
            d = wide_bars(code)
        except Exception:
            continue
        d = d[d.index < date]
        if len(d) < 22:
            continue
        n += 1
        if d.index[-1] != expected:
            stale += 1
            continue
        prev_close = float(d["close"].iloc[-1])
        if prev_close < WIDE_MIN_PRICE:
            continue
        base_prev = float(d["close"].iloc[-2])
        rp = d["rss_prev"].iloc[-1] if "rss_prev" in d else np.nan
        if pd.notna(rp) and rp > 0:
            # 楽天の前日終値（調整前）と、つないだ前日の終値がずれていれば、分割などで基準が違う
            if abs(base_prev / rp - 1) > 0.005:
                split_bad += 1
                continue
            base_prev = float(rp)
        if d.attrs.get("split_bad") and (d["src"].iloc[-2:] == "jq_raw").any():
            split_bad += 1
            continue
        chg = prev_close / base_prev - 1
        if date >= pd.Timestamp(WIDE_PANIC_FROM) and len(d) >= 25 and not d.attrs.get("split_bad"):
            v = vol20(d)
            SECTORS.setdefault(code, sectors.get(code, ""))
            dev = prev_close / d["close"].iloc[-25:].mean() - 1
            if dev <= PANIC_DEVIATION:
                skip_note = (TOPIX_SKIP_NOTE if not buy_ok else
                             f"荒さ {v:.1f}% < {PANIC_MIN_VOL} で見送り" if v < PANIC_MIN_VOL else None)
                out.append({**({"shadow": True, "note": skip_note} if skip_note else {}), "vol20": round(v, 2),
                            "date": date.strftime("%Y-%m-%d"), "code": code, "strategy": "panic", "side": 1,
                            "basis_date": f"{expected:%Y-%m-%d}", "universe": tag,
                            "reason": f"25日線から {dev * 100:.1f}%（広げた銘柄）", "trigger": round(prev_close * (1 + PANIC_GAP), 1),
                            "priority": 1 + abs(dev), "prev_close": prev_close, "stop_pct": PANIC_STOP})
            else:  # 窓下げの買い（急落の条件の銘柄は急落の戻りで扱う。選別銘柄と同じ）
                skip_note = (TOPIX_SKIP_NOTE if not buy_ok else EARNINGS_NOTE if earn and code in earn else None)
                out.append({"date": date.strftime("%Y-%m-%d"), "code": code, "prev_close": prev_close,
                            "basis_date": expected.strftime("%Y-%m-%d"), "vol20": round(v, 2), "universe": tag,
                            **({"shadow": True, "note": skip_note} if skip_note else {}), "earn_checked": earn is not None,
                            "strategy": "gapdown", "side": 1, "reason": "寄りで -3% 以上の窓下げなら（広げた銘柄）",
                            "trigger": round(prev_close * (1 + GAPDOWN), 1), "priority": 0.9, "stop_pct": GAPDOWN_STOP,
                            "conditional": True})
        if chg < EXHAUST or tag != "wide5":  # 寄り天売りは今までどおり 5 億円以上だけ
            continue
        v = vol20(d)
        SECTORS.setdefault(code, sectors.get(code, ""))
        out.append({"date": date.strftime("%Y-%m-%d"), "code": code, "prev_close": prev_close,
                    "basis_date": expected.strftime("%Y-%m-%d"), "vol20": round(v, 2), "universe": "new",
                    **({"shadow": True, "note": f"荒さ {v:.1f}% < {EXHAUST_MIN_VOL} で見送り"} if v < EXHAUST_MIN_VOL else {}),
                    "strategy": "exhaust", "side": -1,
                    "reason": f"前日 {chg * 100:+.1f}% の大陽線／寄りが {prev_close * (1 + EXHAUST_MIN_GAP):,.1f} 円以上なら（広げた銘柄）",
                    "trigger": round(prev_close * (1 + EXHAUST_MIN_GAP), 1), "trigger_dir": "above",
                    "priority": 0.5 + chg, "stop_pct": EXHAUST_STOP})
    n_by = {k: sum(1 for o in out if o["strategy"] == k) for k in ("exhaust", "panic", "gapdown")}
    print(f"広い監視：{n} 銘柄を確認、寄り天売りの候補 {n_by['exhaust']}・急落の戻りの候補 {n_by['panic']}・窓下げの見張り {n_by['gapdown']}"
          + (f"（前営業日の足がない {stale}）" if stale else "") + (f"（分割などで基準が合わず除外 {split_bad}）" if split_bad else ""))
    return out


def _issue_sectors() -> dict:
    p = DATA_DIR / "jq" / "issues.csv"
    if not p.exists():
        return {}
    try:
        iss = pd.read_csv(p, dtype=str)
        col = "S33Nm" if "S33Nm" in iss.columns else "S33"
        return dict(zip(iss["code"].astype(str), iss[col].fillna("")))
    except Exception:
        return {}


def broad_signals(date: pd.Timestamp, skip: set[str], expected: pd.Timestamp | None, buy_ok: bool = True) -> list[dict]:
    """選別銘柄（data/screen）で、窓下げの買いと大陽線翌日の売りを出す。
    expected（前営業日）の足がない銘柄は出さない。12/09 に、12/04 で止まった日足から
    「前日 +7.6%」と誤判定したため（実際は 12/04 の値動き）。"""
    from config import SCREEN_CSV

    if not SCREEN_CSV.exists():
        return []
    screen = pd.read_csv(SCREEN_CSV, dtype=str)
    sectors = dict(zip(screen["code"].str.strip(), screen["sector"].fillna("")))
    if expected is None:
        print("前営業日が分からないため、選別銘柄のシグナルは出しません")
        return []
    earn = earnings_reaction_codes(date, expected)
    if earn:
        print(f"決算の反応日にあたる銘柄が {len(earn)} あります（窓下げの買いは見送り、影の記録のみ）")
    out, stale = [], 0
    for code, sector in sectors.items():
        SECTORS.setdefault(code, sector)
        try:
            d = load_any(code)
        except FileNotFoundError:
            continue
        d = d[d.index < date]
        if len(d) < 3:
            continue
        if d.index[-1] != expected:  # 前営業日の足がない（古いデータ）なら出さない
            stale += 1
            continue
        prev_close, chg = d["close"].iloc[-1], d["close"].iloc[-1] / d["close"].iloc[-2] - 1
        v = vol20(d)
        base = {"date": date.strftime("%Y-%m-%d"), "code": code, "prev_close": prev_close,
                "basis_date": expected.strftime("%Y-%m-%d"), "vol20": round(v, 2)}
        if code not in skip:
            skip_note = (TOPIX_SKIP_NOTE if not buy_ok else
                         EARNINGS_NOTE if earn and code in earn else None)
            out.append({**base, **({"shadow": True, "note": skip_note} if skip_note else {}),
                        **({"earn_checked": earn is not None}),
                        "strategy": "gapdown", "side": 1, "reason": "寄りで -3% 以上の窓下げなら",
                        "trigger": round(prev_close * (1 + GAPDOWN), 1), "priority": 0.9, "stop_pct": GAPDOWN_STOP,
                        "conditional": True})
        if chg >= EXHAUST:
            out.append({**base, **({"shadow": True, "note": f"荒さ {v:.1f}% < {EXHAUST_MIN_VOL} で見送り"} if v < EXHAUST_MIN_VOL else {}),
                        "strategy": "exhaust", "side": -1, "universe": "old",
                        "reason": f"前日 {chg * 100:+.1f}% の大陽線／寄りが {prev_close * (1 + EXHAUST_MIN_GAP):,.1f} 円以上なら",
                        "trigger": round(prev_close * (1 + EXHAUST_MIN_GAP), 1), "trigger_dir": "above", "priority": 0.5 + chg, "stop_pct": EXHAUST_STOP})
    if stale:
        print(f"（選別銘柄のうち {stale} 銘柄は前営業日 {expected:%Y-%m-%d} の日足がなく、シグナルを出していません）")
    known = set(sectors) | set(SECTORS) | set(skip)
    out += wide_exhaust_signals(date, expected, known, buy_ok, earn)
    return out


def check_basis(sig: dict, d: pd.DataFrame) -> str | None:
    """選別銘柄のシグナルが、正しい前営業日の足にもとづいていたかを、付け合わせのときに確かめ直す。
    問題があれば理由を返す（その取引は無効として成績に入れない）。"""
    before = d[d.index < pd.Timestamp(sig["date"])]
    if len(before) < 2:
        return "前日の足がない"
    prev_close = before["close"].iloc[-1]
    if sig.get("basis_date") and before.index[-1] != pd.Timestamp(sig["basis_date"]):
        return f"前営業日が違う（シグナル {sig['basis_date']} / 実際 {before.index[-1]:%Y-%m-%d}）"
    if abs(prev_close / float(sig["prev_close"]) - 1) > 0.002:
        return f"前日終値が違う（シグナル {float(sig['prev_close']):,.1f} / 実際 {prev_close:,.1f}）"
    if sig["strategy"] == "exhaust" and prev_close / before["close"].iloc[-2] - 1 < EXHAUST:
        return "前日は +5% 以上ではなかった"
    return None


def limit_positions(sigs: list[dict]) -> list[dict]:
    """優先度の高い順（急落後の反発 → 米国との相関が強い順）に、上限まで残す。"""
    # 窓下げの買いは寄りの値段次第で、ほとんどは成立しない。上限に数えず全部記録し、付け合わせのときに上限をかける
    cond = [{k: v for k, v in s.items() if k != "priority"} for s in sigs if s.get("conditional")]
    sigs = [s for s in sigs if not s.get("conditional")]
    kept, per_sector, shadow = [], {}, []
    for s in sorted(sigs, key=lambda x: -x["priority"]):
        sector = SECTORS.get(s["code"], "")
        if s.get("shadow"):  # 条件（前日の TOPIX など）で最初から見送りのもの。枠は使わない
            shadow.append({k: v for k, v in s.items() if k != "priority"})
            continue
        if size_shares(float(s["prev_close"]), s["stop_pct"]) == 0:
            # 値段が高く、100 株でも 1 回のリスクが上限を超える → 枠を使わず影の記録へ
            shadow.append({**{k: v for k, v in s.items() if k != "priority"}, "shadow": True,
                           "note": "100株でもリスク上限超え（影）"})
            continue
        if s["strategy"] in SHADOW_ONLY:
            shadow.append({**{k: v for k, v in s.items() if k != "priority"}, "shadow": True,
                           "note": SHADOW_ONLY[s["strategy"]]})
            continue
        # 枠は付け合わせのときに手法ごとの配分で決める（寄りの値段で成立するかが分からないため、朝は全部残す）
        kept.append({**{k: v for k, v in s.items() if k != "priority"}, "rank": s["priority"]})
    if len(kept) < len(sigs):
        print(f"（{len(sigs) - len(kept)} 件は影の記録のみ。枠（全体 {MAX_POSITIONS}、手法ごと {QUOTA}）は寄りのあとに決めます）")
    return kept + cond + shadow


def settle_one(sig: dict, bar: pd.Series) -> dict | None:
    side, o = sig["side"], bar["open"]
    if sig["trigger"] is not None:
        if sig.get("trigger_dir") == "above" and o < sig["trigger"]:
            return {**sig, "entered": False, "pnl_pct": 0.0, "pnl_yen": 0, "exit": "条件不成立（寄りが +1% に届かず）"}
        if sig.get("trigger_dir") != "above" and o > sig["trigger"]:
            return {**sig, "entered": False, "pnl_pct": 0.0, "pnl_yen": 0, "exit": "条件不成立（寄りが下がらず）"}
    entry = o * (1 + SLIPPAGE * side)
    stop = o * (1 - sig["stop_pct"] * side)
    hit = bar["low"] <= stop if side > 0 else bar["high"] >= stop
    exit_px = (stop if hit else bar["close"]) * (1 - SLIPPAGE * side)
    ret = (exit_px / entry - 1) * side
    # 株数は 1 回のリスクが資金の 1% 以内になるように決め、そのとき 1 回で資金の何 % を失いうるかも残す
    shares = size_shares(o, sig["stop_pct"])
    if shares == 0:
        # 100 株でもリスクか金額が上限を超える → 入らない。成績（%）は影の記録として残す
        shares, over = 100, True
    else:
        over = False
    risk_pct = o * sig["stop_pct"] * shares / CAPITAL * 100
    return {**sig, "entered": True, "open": float(o), "close": float(bar["close"]), "pnl_pct": round(float(ret) * 100, 3),
            "shares": shares, "pnl_yen": int(round((exit_px - entry) * side * shares)),
            "risk_pct": round(float(risk_pct), 2), "exit": "損切り" if hit else "大引け",
            **({"shadow": True, "note": "100株でもリスク上限超え（影）"} if over else {})}


def size_shares(price: float, stop_pct: float) -> int:
    """1 回の損切りが資金の RISK_PER_TRADE 以内、金額が MAX_NOTIONAL 以内になる株数（100 株単位）。買えなければ 0。"""
    by_risk = CAPITAL * RISK_PER_TRADE / (price * stop_pct)
    by_cash = MAX_NOTIONAL / price
    return int(min(by_risk, by_cash) // 100) * 100


def cmd_signals() -> None:
    PAPER.mkdir(parents=True, exist_ok=True)
    sigs = make_signals()
    (PAPER / f"signals_{today()}.json").write_text(json.dumps(sigs, ensure_ascii=False, indent=1, default=float), encoding="utf-8")
    print(f"■ 今日のシグナル（{dt.date.today()}、発注はしません）")
    if not sigs:
        print("なし（前夜の米国市場の動きが小さく、急落銘柄もありません）")
    n_cond = sum(1 for s in sigs if s.get("conditional"))
    if n_cond:
        print(f"- 窓下げの買い：選別銘柄 {n_cond} 銘柄を監視（寄りで -3% 以上下げて始まったものを、上限 {MAX_POSITIONS} 銘柄まで記録）")
        n_earn = sum(1 for s in sigs if s.get("conditional") and s.get("note") == EARNINGS_NOTE)
        if n_earn:
            print(f"  うち {n_earn} 銘柄は決算の翌日のため見送り（影の記録のみ）")
    try:  # スイング枠の「買わない銘柄リスト」（デイトレでは参考の表示だけ。条件として使うかは未検証）
        from avoid_list import load_avoid

        avoid = load_avoid(pd.Timestamp(dt.date.today()))
    except Exception:
        avoid = {}
    for s in sigs:
        if s.get("conditional"):
            continue
        what = "買い" if s["side"] > 0 else "売り"
        cond = f"／寄りが {s['trigger']:,.1f} 円以下なら" if s["trigger"] else ""
        vol = f"、荒さ {s['vol20']:.1f}%" if s.get("vol20") is not None else ""
        shadow = f"［影：{s.get('note', '上限で見送り')}］" if s.get("shadow") else ""
        av = f"［参考：買わない銘柄リスト {avoid[s['code']]}］" if s["code"] in avoid else ""
        print(f"- {s['code']} {s['strategy']}：寄りで{what}{cond}（{s['reason']}{vol}、損切り {s['stop_pct'] * 100:.0f}%、引けで手仕舞い）{shadow}{av}")


def _sector_map() -> dict:
    sector_of = dict(SECTORS)
    from config import SCREEN_CSV

    if SCREEN_CSV.exists():
        scr = pd.read_csv(SCREEN_CSV, dtype=str)
        for c, sec in zip(scr["code"].str.strip(), scr["sector"].fillna("")):
            sector_of.setdefault(c, sec)
    return sector_of


def choose(cands: list[dict], scheme: str = "B", max_pos: int = MAX_POSITIONS, per_sector_max: int = MAX_POSITIONS_PER_SECTOR,
           quota: dict | None = None, cap: dict | None = None) -> list[dict]:
    """枠に入る取引を選ぶ。B = 手法ごとの配分（QUOTA、余りは強い手法へ）、A = 先着（急落の反発・寄り天売りを
    優先度の順に先に入れ、残りを窓下げの買いで埋める。12/11 までのやり方）。同じ業種は MAX_POSITIONS_PER_SECTOR まで。"""
    lo, hi = GAPDOWN_VOL_BAND
    by = {k: [] for k in QUOTA_ORDER}
    for r in cands:
        by[r["strategy"]].append(r)
    # 窓下げの買いは中くらいの荒さを優先し、その中では下げの大きい順。ほかは朝の優先度の順
    by["gapdown"].sort(key=lambda r: (not (lo <= float(r.get("vol20", 0)) <= hi), float(r["rank"])))
    for k in ("panic", "exhaust"):
        by[k].sort(key=lambda r: -float(r.get("rank", 0)))
    chosen, per_sector = [], {}
    sector_of = _sector_map()

    cap = cap or {}

    def take(r) -> bool:
        if any(r is c for c in chosen):
            return False
        k = r["strategy"]
        if k in cap and sum(1 for c in chosen if c["strategy"] == k) >= cap[k]:
            return False
        sec = sector_of.get(r["code"], "")
        if len(chosen) >= max_pos or (sec and per_sector.get(sec, 0) >= per_sector_max):
            return False
        chosen.append(r)
        if sec:
            per_sector[sec] = per_sector.get(sec, 0) + 1
        return True

    quota = quota or QUOTA
    if scheme == "A":
        for r in sorted(by["panic"] + by["exhaust"], key=lambda r: -float(r.get("rank", 0))):
            take(r)
        for r in by["gapdown"]:
            take(r)
        return chosen
    for k in QUOTA_ORDER:  # まず手法ごとの配分まで
        n = 0
        for r in by[k]:
            if n >= quota[k]:
                break
            n += take(r)
    for k in QUOTA_ORDER:  # 余った枠を強い手法から
        for r in by[k]:
            take(r)
    return chosen


def allocate(cands: list[dict]) -> list[dict]:
    """本線は B（配分）。比べるため、A（先着）なら入っていたかも slot_A に残す（12/11 Rihito「どっちも試して」）。"""
    # 12/22 Rihito「まかせる」：寄り天売りは 1 日 2 つまで（12/21 に空き枠が全部寄り天売りで埋まり 5 つとも損切り -91,829 円）。
    # 撤退の線（計 30 件で勝率 30% 未満かつ PF 1.0 未満なら止める）までの措置。5 分けの型は比べるため上限なしのまま
    cap = exhaust_cap(cands[0]["date"]) if cands else None
    chosen_b, chosen_a = choose(cands, "B", cap=cap), choose(cands, "A", cap=cap)
    # 12/11 Rihito「10 枠でも記録して、良ければ切り替え」: 10 枠・同じ業種 3 まで・配分は倍、1 回の損切りは資金の 1%
    # （1 日に失いうる上限は 5 枠×2% と同じ 10%）
    chosen_10 = choose(cands, "B", max_pos=10, per_sector_max=3, quota={k: v * 2 for k, v in QUOTA.items()})
    # 12/21 Rihito 了承：寄り天売りを絞らず候補を最大 5 つまで少しずつ（10 年で 1 つだけより安定）。資金 150 万円の想定、
    # 寄り天 5・急落 2・窓下げ 2、同じ業種 3 まで。1 回の損切りは 150 万円の 1%、1 銘柄の金額は 30 万円まで
    chosen_x5 = choose(cands, "B", max_pos=9, per_sector_max=3, quota={"panic": 2, "gapdown": 2, "exhaust": 5})
    out = []
    for r in cands:
        in_b, in_a, in_10 = (any(r is c for c in ch) for ch in (chosen_b, chosen_a, chosen_10))
        in_x5 = any(r is c for c in chosen_x5)
        row = r if in_b else {**r, "shadow": True, "note": "枠の上限（手法ごとの配分）で見送り"}
        extra = {}
        if in_10 and r.get("open"):
            sh10 = int(min(CAPITAL * RISK_10 / (float(r["open"]) * r["stop_pct"]), MAX_NOTIONAL / float(r["open"])) // 100) * 100
            extra = {"shares_10": sh10, "pnl_yen_10": int(round(sh10 * float(r["open"]) * float(r["pnl_pct"]) / 100))}
        if in_x5 and r.get("open"):
            px = float(r["open"])
            shx = int(min(CAPITAL_X5 * RISK_X5 / (px * r["stop_pct"]), NOTIONAL_X5 / px) // 100) * 100
            extra.update({"shares_x5": shx, "pnl_yen_x5": int(round(shx * px * float(r["pnl_pct"]) / 100))})
        out.append({**row, "slot_A": in_a, "slot_B": in_b, "slot_10": in_10 and bool(extra.get("shares_10")),
                    "slot_x5": in_x5 and bool(extra.get("shares_x5")), **extra})
    for name, ch in (("B 配分", chosen_b), ("A 先着", chosen_a), ("10 枠", chosen_10), ("寄り天 5 分け", chosen_x5)):
        n_by = {k: sum(1 for c in ch if c["strategy"] == k) for k in QUOTA_ORDER}
        print(f"（{name}：寄りで成立 {len(cands)} 件 → 枠 {len(ch)} 件：" + "、".join(f"{k} {v}" for k, v in n_by.items()) + "）")
    return out


# 12/11 Rihito 承認：窓下げの買い・急落の反発は「全体が売られた日」だけ（J-Quants 10 年・全銘柄で、
# 寄りで条件を満たした銘柄が少ない日は前半・後半とも負け：窓下げ 30 以下 PF 0.64〜0.89、31 以上 1.49〜1.76。
# 急落の反発 10 以下 0.65〜1.01、11 以上 1.20〜2.05）。数えるのは売買代金 5 億円以上の約 800〜1,000 銘柄
RISK_10 = 0.01  # 10 枠の型の 1 回あたりのリスク
# 本線（B・A）で寄り天売りに使える枠の上限。12/22〜 2、12/24〜 0（影の記録だけ）：12/23 時点で 25 戦 4 勝・-242,125 円、
# 撤退の線（30 件で勝率 30% 未満かつ PF 1 未満）に残り 5 件を全勝しても届かないため（Rihito「まかせる」12/22）。
# 5 分け・10 枠の比べる記録には残し、再び効き始めたかを数字で見る
EXHAUST_CAP_FROM = [("2026-12-22", 2), ("2026-12-24", 0)]  # 取引日で決める（付け合わせの日ではない）


def exhaust_cap(date: str) -> dict | None:
    """その取引日に本線で寄り天売りに使える枠の上限。12/24 の付け合わせで 12/23 の分に 0 を当ててしまったため、日付で決める。"""
    cap = None
    for since, n in EXHAUST_CAP_FROM:
        if str(date)[:10] >= since:
            cap = {"exhaust": n}
    return cap
CAPITAL_X5, RISK_X5, NOTIONAL_X5 = 1_500_000, 0.01, 300_000  # 寄り天 5 分けの型（12/21〜）
GAPDOWN_MIN_BREADTH = 31
PANIC_MIN_BREADTH = 11


def market_breadth(date: pd.Timestamp) -> dict | None:
    """その日の寄りで、窓下げ（-3% 以下）と急落の反発の条件を満たした銘柄の数。
    まず寄り付きの記録（tape_recorder が 9:06・9:20 に取る data/open_snapshot）、なければ J-Quants の当日の日足。"""
    from pathlib import Path

    up = Path(__file__).resolve().parent / "reports" / f"open_universe_{date:%Y%m%d}.csv"
    if not up.exists():
        print(f"全体の売られ方を数える一覧（{up.name}）がありません")
        return None
    uni = pd.read_csv(up, dtype={"code": str})
    if "turnover_oku" in uni.columns:  # 数えるのは 5 億円以上だけ（線はこの範囲で決めた）
        uni = uni[pd.to_numeric(uni["turnover_oku"], errors="coerce") >= 5]
    snap = None
    for label in ("0906", "0920"):  # 9:06 の記録を優先（本番で判断できる時刻に近い）。寄りが付いていない銘柄が多ければ 9:20
        p = DATA_DIR / "open_snapshot" / f"{date:%Y%m%d}_{label}.csv"
        if p.exists():
            s = pd.read_csv(p, dtype={"コード": str})
            s["o"], s["pc"] = pd.to_numeric(s["始値"], errors="coerce"), pd.to_numeric(s["前日終値"], errors="coerce")
            # 9:20 でも半分も取れていなければ（ログインが遅れた日など）使わず、大引け後の記録で数える（12/30 は 0/879 で 0 と数えていた）
            if s["o"].notna().mean() >= 0.8 or (label == "0920" and s["o"].notna().mean() >= 0.5):
                snap, src = s.rename(columns={"コード": "code"})[["code", "o", "pc"]], f"寄り付きの記録 {label}"
                break
    if snap is None:
        p = DATA_DIR / "eod" / f"{date:%Y%m%d}.csv"  # 楽天の大引け後の記録（始値・前日終値、どちらも調整前）
        if p.exists():
            e = pd.read_csv(p, dtype={"コード": str})
            e["o"], e["pc"] = pd.to_numeric(e["始値"], errors="coerce"), pd.to_numeric(e["前日終値"], errors="coerce")
            if e["o"].notna().mean() >= 0.5:
                snap, src = e.rename(columns={"コード": "code"})[["code", "o", "pc"]], "大引け後の記録の始値"
    if snap is None:
        try:
            import jquants_fetch as jq

            c4 = lambda c: c[:4] if len(c) == 5 and c.endswith("0") else c  # noqa: E731
            today_rows = pd.DataFrame(jq.get("/equities/bars/daily", date=f"{date:%Y-%m-%d}"))
            prev = prev_trading_day(date, [])
            prev_rows = pd.DataFrame(jq.get("/equities/bars/daily", date=f"{prev:%Y-%m-%d}")) if prev is not None else pd.DataFrame()
            if not today_rows.empty and not prev_rows.empty:
                # 当日の始値と前日の終値は、どちらも生の値段（分割の調整前）でそろえる
                t = today_rows.assign(code=today_rows["Code"].map(c4), o=pd.to_numeric(today_rows["O"], errors="coerce"))
                q = prev_rows.assign(code=prev_rows["Code"].map(c4), pc=pd.to_numeric(prev_rows["C"], errors="coerce"))
                snap = t[["code", "o"]].merge(q[["code", "pc"]], on="code")
                src = "J-Quants の当日・前日の日足"
        except (Exception, SystemExit) as e:
            print(f"J-Quants の当日の日足が取れませんでした（{e}）")
    if snap is None or snap.empty:
        return None
    m = uni.merge(snap, on="code", how="inner").dropna(subset=["o", "pc"])
    m = m[m["pc"] > 0]
    gap = m["o"] / m["pc"] - 1
    n_gap = int((gap <= GAPDOWN).sum())
    n_panic = int(((m["dev25"] <= PANIC_DEVIATION) & (gap <= PANIC_GAP) & (m["vol20"] >= PANIC_MIN_VOL)).sum())
    print(f"全体の売られ方（{src}、{len(m)}/{len(uni)} 銘柄）: 窓下げ -3% 以下 {n_gap} 銘柄（線 {GAPDOWN_MIN_BREADTH}）、"
          f"急落の反発の条件 {n_panic} 銘柄（線 {PANIC_MIN_BREADTH}）")
    if len(m) < 0.5 * len(uni):
        print("★ 数えられた銘柄が一覧の半分未満です。判定は参考程度")
    return {"gapdown": n_gap, "panic": n_panic, "covered": len(m), "universe": len(uni)}


def cmd_settle(date: str | None = None, partial_ok: bool = False) -> None:
    path = PAPER / f"signals_{date or today()}.json"
    if not path.exists():
        print("今日のシグナルの記録がありません（朝の実行が動かなかった可能性があります）")
        return
    sigs = json.loads(path.read_text(encoding="utf-8"))
    if not partial_ok and sigs:
        # 日足のそろっていない銘柄があるときは、その日を丸ごとあとに回す（枠の配分を 1 回で正しく決めるため）。
        # Excel が使えない日や、広げた銘柄の日足が翌朝にしか来ない日は、翌朝の catchup で付け合わせる。
        day0 = pd.Timestamp(sigs[0]["date"])
        missing = set()
        for x in sigs:
            try:
                if day0 not in load_any(x["code"]).index:
                    missing.add(x["code"])
            except FileNotFoundError:
                continue
        if missing:
            print(f"{day0:%m/%d} の日足がまだない銘柄が {len(missing)} あるので、付け合わせは日足がそろってから行います"
                  f"（例 {', '.join(sorted(missing)[:5])}）")
            return
    rows, cands = [], []
    # 朝に決算の予定が確かめられなかった（または後から短信が反映された）分を、付け合わせの前に確かめ直す
    earn_cache: dict = {}
    # 朝に前日の TOPIX が取れず見送りにしたもの（12/11）は、夕方に取れた TOPIX で判定し直す。
    # ルールの成績を正しく測るため。実際の売買なら入れなかった取引なので、メモを残す
    tpx_cache: dict = {}
    for s in sigs:
        # 12/11 朝の版は「不明」でも「-1%未満」と書いていたので、両方を判定し直す（本当に -1% 未満なら見送りのまま）
        if s.get("note") in (TOPIX_UNKNOWN_NOTE, "前日TOPIX -1%未満で見送り") and s.get("basis_date"):
            b = s["basis_date"]
            if b not in tpx_cache:
                tpx_cache[b] = topix_prev_return(pd.Timestamp(b))
            t = tpx_cache[b]
            if t is not None and t > TOPIX_FLOOR:
                s["shadow"] = False
                s["note"] = f"朝は TOPIX 不明、夕方に判定（{t * 100:+.1f}%）"
                if s["strategy"] == "panic" and float(s.get("vol20") or 0) < PANIC_MIN_VOL:
                    s["shadow"], s["note"] = True, f"荒さ {float(s['vol20']):.1f}% < {PANIC_MIN_VOL} で見送り"
            elif t is not None:
                s["note"] = "前日TOPIX -1%未満で見送り"
    for s in sigs:
        if s.get("strategy") == "gapdown" and not s.get("shadow") and s.get("basis_date"):
            key = (s["date"], s["basis_date"])
            if key not in earn_cache:
                earn_cache[key] = earnings_reaction_codes(pd.Timestamp(s["date"]), pd.Timestamp(s["basis_date"]), fresh=True)
            if earn_cache[key] and s["code"] in earn_cache[key]:
                s["shadow"], s["note"] = True, EARNINGS_NOTE
    if any(s.get("strategy") in ("gapdown", "panic") and not s.get("shadow") for s in sigs):
        br = market_breadth(pd.Timestamp(sigs[0]["date"]))
        need = {"gapdown": GAPDOWN_MIN_BREADTH, "panic": PANIC_MIN_BREADTH}
        for s in sigs:
            k = s.get("strategy")
            if k in need and not s.get("shadow"):
                s["breadth"] = None if br is None else br[k]
                if br is None:
                    s["shadow"], s["note"] = True, "全体の売られ方が分からず見送り"
                elif br[k] < need[k]:
                    s["shadow"], s["note"] = True, f"全体が売られた日ではない（{br[k]} 銘柄 < {need[k]}）"
    for s in sigs:
        try:
            d = load_any(s["code"])
        except FileNotFoundError:
            continue
        day = pd.Timestamp(s["date"])
        if day not in d.index:
            if not s.get("conditional"):
                print(f"{s['code']}: 今日の日足がまだありません")
            continue
        bad = check_basis(s, d)
        if bad:
            print(f"- {s['code']} {s['strategy']}: 無効（古いデータで出たシグナル：{bad}）。成績には入れません")
            rows.append({**s, "entered": False, "pnl_pct": 0.0, "pnl_yen": 0, "exit": f"無効（{bad}）"})
            continue
        r = settle_one(s, d.loc[day])
        if r["entered"] and not r.get("shadow") and s["strategy"] in QUOTA:
            if s["strategy"] == "gapdown":
                r["rank"] = (d.loc[day, "open"] / s["prev_close"] - 1)
            cands.append(r)
            continue
        rows.append(r)
    rows += allocate(cands)
    scores = news_scores(rows[0]["date"]) if rows else {}
    sector_of = dict(SECTORS)
    from config import SCREEN_CSV

    if SCREEN_CSV.exists():
        scr = pd.read_csv(SCREEN_CSV, dtype=str)
        for c, sec in zip(scr["code"].str.strip(), scr["sector"].fillna("")):
            sector_of.setdefault(c, sec)
    for r in rows:
        sc = scores.get(sector_of.get(r["code"], ""))
        r["news_score"] = sc if sc is not None else 0
        r["news_align"] = "なし" if not sc else ("順" if sc * r["side"] > 0 else "逆")
    for r in rows:
        if r.get("strategy") == "exhaust":
            r.update(us_tag(r["date"]))
    for r in rows:
        r["shadow"] = bool(r.get("shadow", False))
    for r in [r for r in rows if not r["shadow"]]:
        extra = f"、{r.get('shares', 100)}株で1回の最大損失は資金の {r['risk_pct']}%" if r.get("risk_pct") else ""
        print(f"- {r['code']} {r['strategy']}: {r['exit']} {r['pnl_pct']:+.2f}%（{r['pnl_yen']:+,} 円{extra}）")
    if not rows:
        print("今日のシグナルはありませんでした")
        return
    ledger = PAPER / "ledger.csv"
    df = pd.DataFrame(rows).drop(columns=["conditional"], errors="ignore")
    if ledger.exists():
        old = pd.read_csv(ledger, dtype=str)
        done = set(zip(old["date"], old["code"], old["strategy"]))
        df = df[[(str(r.date), str(r.code), str(r.strategy)) not in done for r in df.itertuples()]]
        if df.empty:
            print("この日の分はすでに記録済みです")
            cmd_summary()
            return
        df = pd.concat([old, df.astype(str)], ignore_index=True)
    df.to_csv(ledger, index=False, encoding="utf-8")
    cmd_summary()


def cmd_catchup(days: int = 10) -> None:
    """付け合わせできなかった過去の日（Excel が使えなかった日など）を、日足がそろってから付け合わせる。

    今日の分は対象外（夕方の settle に任せる）。判定（前日 TOPIX・全体の売られ方・決算）は、
    cmd_settle がシグナルの日付で行う。その日の銘柄の日足が 1 つでも欠けていれば、そろうまで待つ。
    """
    ledger = PAPER / "ledger.csv"
    remove_late_rows()
    fix_cap_1223()
    done, settled_days = set(), set()
    if ledger.exists():
        old = pd.read_csv(ledger, dtype=str)
        done = set(zip(old["date"], old["code"], old["strategy"]))
        settled_days = set(old["date"])
    limit = (pd.Timestamp.today().normalize() - pd.Timedelta(days=days)).strftime("%Y%m%d")
    found = False
    for path in sorted(PAPER.glob("signals_*.json")):
        day_s = path.stem.split("_")[1]
        if day_s >= today() or day_s < limit:
            continue
        sigs = json.loads(path.read_text(encoding="utf-8"))
        todo = [x for x in sigs if (str(x["date"]), str(x["code"]), str(x["strategy"])) not in done]
        if not todo:
            continue
        day = pd.Timestamp(day_s)
        if f"{day:%Y-%m-%d}" in settled_days:
            # その日はすでに付け合わせ済み。あとから 1 件だけ足すと、枠の配分が二重になる（12/15 に 12/09 の 6525 が足された）
            continue
        missing = []
        for x in sigs:
            try:
                if day not in load_any(x["code"]).index:
                    missing.append(x["code"])
            except FileNotFoundError:
                continue
        late = len(pd.bdate_range(day, pd.Timestamp.today().normalize())) > 4
        if missing and not late:
            print(f"{day:%m/%d}: まだ日足がない銘柄があるので待ちます（{', '.join(sorted(set(missing))[:10])}）")
            continue
        found = True
        print(f"\n■ {day:%m/%d} の付け合わせ（遅れて実行）" + ("。日足が来ない銘柄は除いて記録" if missing else ""))
        cmd_settle(day_s, partial_ok=True)
    if not found:
        print("遅れて付け合わせる日はありません")


def fix_cap_1223() -> None:
    """12/23 の寄り天売り（その日の上限は 2）が、12/24 の付け合わせで上限 0 を当てられ影になった分を本線に戻す（1 回だけ効く）。"""
    ledger = PAPER / "ledger.csv"
    if not ledger.exists():
        return
    df = pd.read_csv(ledger, dtype=str)
    m = ((df["date"] == "2026-12-23") & (df["strategy"] == "exhaust") & (df["entered"] == "True")
         & (df["shadow"] == "True") & (df.get("note", "") == "枠の上限（手法ごとの配分）で見送り"))
    real = ((df["date"] == "2026-12-23") & (df["strategy"] == "exhaust") & (df["entered"] == "True") & (df["shadow"] != "True")).sum()
    idx = list(df.index[m])[: max(0, 2 - int(real))]
    if not idx:
        return
    df.loc[idx, "shadow"] = "False"
    df.loc[idx, "note"] = ""
    if "slot_B" in df.columns:
        df.loc[idx, "slot_B"] = "True"
    df.to_csv(ledger, index=False, encoding="utf-8")
    for i in idx:
        print(f"★ 12/23 の寄り天売り {df.at[i, 'code']}（{df.at[i, 'pnl_yen']} 円）を本線に戻しました（その日の上限は 2 だったため）")


def remove_late_rows() -> None:
    """付け合わせ済みの日に、あとから足された行を取り除く（ledger_removed.csv に移す）。

    12/15 の catchup が、12/09（付け合わせ済み）に 6525 の寄り天売りを 1 件足した。その日の枠はすでに使われていたので、
    二重に数えたことになる。ledger は日付の順に追記されるので、「前の行より古い日付で、しかもその日の行が前にもある」行が対象。"""
    ledger = PAPER / "ledger.csv"
    if not ledger.exists():
        return
    df = pd.read_csv(ledger, dtype=str)
    out = PAPER / "ledger_removed.csv"

    def key(r) -> tuple:
        return (str(r.get("date")), str(r.get("code")), str(r.get("strategy")))

    def real(r) -> bool:  # 本番扱いで建てた取引（損益に入る）
        return str(r.get("entered")) == "True" and str(r.get("shadow")) != "True"

    # 12/21 見直し：以前は「済んだ日にあとから来た行」を全部外していた（12/17 に 12/10 の見送り行 214 件なども外れた）。
    # 外すのは、同じ日・銘柄・手法の行がすでにある重複か、済んだ日にあとから足された本番扱いの取引（枠の二重使い）だけにする。
    # 以前に外した行のうち、そのどちらでもないもの（損益に入らない見送り・影の行）は戻す。
    if out.exists():
        rem = pd.read_csv(out, dtype=str)
        have = {key(r) for r in df.to_dict("records")}
        back = [r for r in rem.to_dict("records") if not real(r) and key(r) not in have and not have.add(key(r))]
        if back:
            df = pd.concat([df, pd.DataFrame(back)], ignore_index=True)
            keep = rem[~rem.apply(lambda r: any(key(r) == key(b) and not real(r) for b in back), axis=1)]
            keep.to_csv(out, index=False, encoding="utf-8")
            df.to_csv(ledger, index=False, encoding="utf-8")
            print(f"以前に外した行のうち、重複ではない見送り・影の行 {len(back)} 件を記録に戻しました（損益には入りません）")
    seen, keys, latest, bad = set(), set(), "", []
    for i, r in enumerate(df.to_dict("records")):
        d = str(r["date"])
        if d < latest and d in seen and (key(r) in keys or real(r)):
            bad.append(i)
        seen.add(d)
        keys.add(key(r))
        latest = max(latest, d)
    if not bad:
        return
    gone = df.iloc[bad]
    gone.to_csv(out, mode="a", header=not out.exists(), index=False, encoding="utf-8")
    df.drop(df.index[bad]).to_csv(ledger, index=False, encoding="utf-8")
    for r in gone.itertuples():
        print(f"★ 付け合わせ済みの日にあとから足された行を除きました：{r.date} {r.code} {r.strategy} {r.pnl_yen} 円（ledger_removed.csv に保存）")


def news_scores(date: str) -> dict:
    """朝 7:50 の「業種の見通し」の点数（業種 → -2〜+2）。取引の向きと同じか逆かを記録するためだけに使う。"""
    import urllib.request

    from market_regime import NEWS_URL

    path = DATA_DIR / "news" / f"{date}.json"
    try:
        if path.exists():
            news = json.loads(path.read_text(encoding="utf-8"))
        else:
            with urllib.request.urlopen(NEWS_URL.format(date), timeout=20) as r:
                news = json.loads(r.read().decode("utf-8"))
    except Exception:
        return {}
    return {x.get("sector"): x.get("score", 0) for x in news.get("sectors", [])}


_NASDAQ = None


def us_tag(date) -> dict:
    """前夜の米国（NASDAQ）の騰落の印。寄り天売りは 10 年で「米国が下げた朝」が PF 約 1.0、上げた朝が 1.2〜1.3
    （12/21 の検証。決まりは変えず、印を付けてペーパーで差を確かめる。Rihito さん承認 12/21）。寄りの前に分かる値だけ。"""
    global _NASDAQ
    try:
        if _NASDAQ is None:
            _NASDAQ = load_us("NASDAQ")
        v = float(align_overnight(pd.DatetimeIndex([pd.Timestamp(date)]), _NASDAQ).iloc[0])
    except Exception:
        return {}
    if not np.isfinite(v):
        return {}
    return {"us_nasdaq": round(v * 100, 2), "us_tag": "米国下げ" if v <= 0 else "米国上げ"}


def cmd_summary() -> None:
    ledger = PAPER / "ledger.csv"
    if not ledger.exists():
        print("まだ記録がありません")
        return
    df = pd.read_csv(ledger)
    df = df[df["entered"] == True]  # noqa: E712
    shadow = df[df["shadow"] == True] if "shadow" in df.columns else df.iloc[0:0]  # noqa: E712
    df = df[df["shadow"] != True] if "shadow" in df.columns else df  # noqa: E712
    if df.empty:
        print("まだ実際に入ったシグナルがありません")
        return
    g = df.groupby("strategy")["pnl_pct"]
    s = pd.DataFrame({"回数": g.size(), "勝率%": g.apply(lambda x: (x > 0).mean() * 100).round(1),
                      "平均%": g.mean().round(3), "合計円": df.groupby("strategy")["pnl_yen"].sum()})
    print("\n■ ペーパートレードの累計（検証の PF 1.2〜1.3 前後に近いかを見る）")
    print(s.to_string())
    if not shadow.empty:
        g2 = shadow.groupby("strategy")["pnl_pct"]
        print("\n■ 影の記録（上限で見送ったシグナル。入っていたらどうだったか）")
        print(pd.DataFrame({"回数": g2.size(), "勝率%": g2.apply(lambda x: (x > 0).mean() * 100).round(1),
                            "平均%": g2.mean().round(3)}).to_string())
    allrows = pd.read_csv(ledger)
    if "slot_A" in allrows.columns:
        e = allrows[allrows["entered"] == True]  # noqa: E712
        print("\n■ 枠の分け方の比較（12/12 以降。A 先着・B 配分。同じ取引の候補から、どちらの枠に入ったか）")
        for col, name, yen in (("slot_A", "A 先着", "pnl_yen"), ("slot_B", "B 配分（本線）", "pnl_yen"),
                               ("slot_10", "10 枠（1 回 1%）", "pnl_yen_10"),
                               ("slot_x5", "寄り天 5 分け（150 万円想定、12/21〜）", "pnl_yen_x5")):
            if col not in e.columns:
                continue
            t = e[e[col].astype(str) == "True"]
            pf = t.loc[t.pnl_pct > 0, "pnl_pct"].sum() / max(1e-9, -t.loc[t.pnl_pct <= 0, "pnl_pct"].sum())
            pf_s = f"{pf:.2f}" if pf < 1e6 else "—（負けなし）"
            total = pd.to_numeric(t[yen], errors="coerce").sum() if yen in t.columns else 0
            print(f"  {name}: {len(t)} 回、合計 {total:+,.0f} 円、PF {pf_s}")
    if "universe" in df.columns:
        ex = df[df["strategy"].isin(["exhaust", "panic", "gapdown"])].copy()
        ex["universe"] = ex["universe"].fillna("old")
        if len(ex):
            g = ex.groupby(["strategy", "universe"])["pnl_pct"]
            print("\n■ 前からの銘柄（old）と広げた銘柄（寄り天売り new は 12/15〜。1/4〜 急落・窓下げの wide5 = 売買代金 5 億円以上、wide1 = 1〜5 億円）")
            print(pd.DataFrame({"回数": g.size(), "勝率%": g.apply(lambda x: (x > 0).mean() * 100).round(1),
                                "平均%": g.mean().round(3)}).to_string())
    ex = df[df["strategy"] == "exhaust"].copy()
    if len(ex):
        tags = ex["us_tag"] if "us_tag" in ex.columns else pd.Series(index=ex.index, dtype=object)
        miss = tags.isna()
        if miss.any():  # 印を付ける前の記録にも、日付から後付けする（寄り前に分かる値なので後付けでも同じ）
            tags = tags.copy()
            tags[miss] = [us_tag(d).get("us_tag") for d in ex.loc[miss, "date"]]
        ex["us_tag"] = tags
        ex = ex[ex["us_tag"].notna() & ~ex.get("shadow", pd.Series(False, index=ex.index)).astype(str).eq("True")]
        if len(ex):
            keys = ["us_tag"] + (["universe"] if "universe" in ex.columns else [])
            if "universe" in ex.columns:
                ex["universe"] = ex["universe"].fillna("old")
            g = ex.groupby(keys)["pnl_pct"]
            pfs = g.apply(lambda x: x[x > 0].sum() / max(1e-9, -x[x <= 0].sum())).round(2)
            pfs = pfs.where(pfs < 1e6)  # 負けなしは空欄
            print("\n■ 寄り天売り：前夜の米国（NASDAQ）が下げた朝／上げた朝（10 年では下げ PF 約 1.0、上げ 1.2〜1.3。差が続くかを見る）")
            print(pd.DataFrame({"回数": g.size(), "勝率%": g.apply(lambda x: (x > 0).mean() * 100).round(1),
                                "平均%": g.mean().round(3), "PF": pfs}).to_string())
    if "news_align" in df.columns and df["news_align"].notna().any():
        g = df.groupby("news_align")["pnl_pct"]
        t = pd.DataFrame({"回数": g.size(), "勝率%": g.apply(lambda x: (x > 0).mean() * 100).round(1), "平均%": g.mean().round(3)})
        print("\n■ 朝の業種の見通しと同じ向き（順）か逆向き（逆）か（ニュースを見送りに使ってよいかの判断材料）")
        print(t.to_string())


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["signals", "settle", "summary", "catchup"])
    ap.add_argument("--date", help="settle で付け合わせる日（例 20261208）。省略で今日")
    a = ap.parse_args()
    if a.command == "settle":
        cmd_settle(a.date)
    elif a.command == "catchup":
        cmd_catchup()
    else:
        {"signals": cmd_signals, "summary": cmd_summary}[a.command]()

"""朝の実行の前に、プログラムとデータに問題がないかを点検する（読み取りだけ。発注はしません）。

12/11 に「前日の TOPIX がまだない」「歩み値の午前の分が消えた」と、実行してから気づいた問題が続いたため、
実行の前に分かることは先に確かめて、問題があれば ★要確認 として報告の一番上に出す。

点検すること:
  1. 全部の .py が壊れていない（GitHub からの更新が途中で切れていない）、主な部品が読み込める
  2. 前営業日（J-Quants の営業日カレンダー）の日足が、対象銘柄・選別銘柄にそろっている
  3. 前営業日の TOPIX が取れる（窓下げの買い・急落の反発の判定に必要）
  4. 前夜の米国データが新しい
  5. J-Quants の API キーがある、決算の予定が取れる、買わない銘柄リストがある
  6. 主な計算の自己テスト（株数の決め方、歩み値の重複の見分け方、前日終値の確かめ直し）
  7. ディスクの空き

使い方:
    python preflight.py          # 朝（run_morning が signals の前に実行）
    python preflight.py tape     # 板・歩み値の記録の前（run_tape が実行）。Excel と RSS の部品も確かめる
"""

from __future__ import annotations

import datetime as dt
import importlib
import py_compile
import shutil
import sys
import traceback
from pathlib import Path

import pandas as pd

from rss import DATA_DIR

HERE = Path(__file__).resolve().parent
problems: list[str] = []
notes: list[str] = []


def bad(msg: str) -> None:
    problems.append(msg)
    print(f"★ {msg}", flush=True)


def ok(msg: str) -> None:
    notes.append(msg)
    print(f"  OK {msg}", flush=True)


def check(name: str, fn) -> None:
    try:
        fn()
    except Exception as e:  # 点検そのものが失敗しても、ほかの点検は続ける
        bad(f"{name} の点検中にエラー: {e.__class__.__name__}: {e}")
        traceback.print_exc(limit=1)


def prev_trading_day(today: pd.Timestamp) -> pd.Timestamp | None:
    cal = DATA_DIR / "jq" / "calendar.csv"
    if cal.exists():
        c = pd.read_csv(cal, dtype=str)
        days = pd.to_datetime(c.loc[c["HolDiv"].isin(["1", "2"]), "Date"])
        if days.max() >= today:
            return days[days < today].max()
    return None


def code_files() -> None:
    broken = []
    for p in sorted(HERE.glob("*.py")):
        try:
            py_compile.compile(str(p), doraise=True)
        except py_compile.PyCompileError as e:
            broken.append(f"{p.name}（{str(e).splitlines()[-1][:80]}）")
    if broken:
        bad("壊れているプログラム: " + "、".join(broken) + " → GitHub からの更新が途中で切れた可能性")
    else:
        ok(f"プログラム {len(list(HERE.glob('*.py')))} 本はすべて読める")
    for mod in ("paper_trade", "daily_strategies", "loader", "config", "market_regime", "jquants_fetch", "avoid_list"):
        try:
            importlib.import_module(mod)
        except Exception as e:
            bad(f"{mod}.py を読み込めない: {e.__class__.__name__}: {e}")


def data_fresh(expected: pd.Timestamp) -> None:
    from config import SCREEN_CSV, SYMBOLS
    from loader import load_daily

    stale = []
    for sym in SYMBOLS:
        code = sym.split(".")[0]
        try:
            d = load_daily(code)
        except FileNotFoundError:
            stale.append(f"{code}（ファイルなし）")
            continue
        last = d.index.max()
        if last < expected:
            stale.append(f"{code}（{last:%m/%d} まで）")
    if stale:
        bad(f"前営業日 {expected:%m/%d} の日足がない対象銘柄: " + "、".join(stale[:10])
            + ("…" if len(stale) > 10 else "") + "（その銘柄はシグナルが出ません）")
    else:
        ok(f"対象銘柄 {len(SYMBOLS)} の日足は {expected:%m/%d} までそろっている")
    if SCREEN_CSV.exists():
        codes = pd.read_csv(SCREEN_CSV, dtype=str)["code"].str.strip()
        lasts = []
        for c in codes:
            p = DATA_DIR / "screen" / f"{c}.csv"
            if p.exists():
                d = pd.read_csv(p, dtype=str, usecols=[0])
                lasts.append(pd.Timestamp(str(d.iloc[-1, 0]).replace("/", "-")[:10]))
        n_ok = sum(1 for x in lasts if x >= expected)
        if lasts and n_ok < 0.8 * len(lasts):
            bad(f"選別銘柄の日足が古い: {len(lasts)} 銘柄のうち {expected:%m/%d} まであるのは {n_ok}（窓下げの買い・寄り天売りが減ります）")
        else:
            ok(f"選別銘柄の日足: {n_ok}/{len(lasts)} 銘柄が {expected:%m/%d} まで")


def topix(expected: pd.Timestamp) -> None:
    import paper_trade

    r = paper_trade.topix_prev_return(expected)
    if r is None:
        bad(f"前営業日 {expected:%m/%d} の TOPIX が取れない → 今日は窓下げの買いと急落の反発が判定できません")
    else:
        ok(f"前営業日の TOPIX {r * 100:+.2f}%")


def us_data(expected: pd.Timestamp) -> None:
    us = DATA_DIR / "us"
    old = []
    for name in ("SP500", "NASDAQ", "SOX", "VIX", "NIKKEI", "TOPIX_ETF"):
        p = us / f"{name}.csv"
        if not p.exists():
            old.append(f"{name}（なし）")
            continue
        last = pd.read_csv(p, index_col=0, parse_dates=True).index.max().normalize()
        if last < expected - pd.Timedelta(days=4):
            old.append(f"{name}（{last:%m/%d} まで）")
    if old:
        bad("米国などのデータが古い: " + "、".join(old))
    else:
        ok("米国などのデータは新しい")


def jquants(today: pd.Timestamp, expected: pd.Timestamp) -> None:
    import jquants_fetch as jq
    import paper_trade

    try:
        jq.api_key()
    except SystemExit:
        bad("J-Quants の API キーが見つからない（決算日の除外・TOPIX・買わない銘柄リストが動きません）")
        return
    earn = paper_trade.earnings_reaction_codes(today, expected)
    if earn is None:
        bad("決算の予定が取れない（窓下げの買いで決算の翌日を外せません。夕方に確かめ直します）")
    else:
        ok(f"決算の反応日にあたる銘柄: {len(earn)}")
    p = HERE / "reports" / f"avoid_list_{today:%Y%m%d}.csv"
    if p.exists():
        ok("買わない銘柄リストあり")
    else:
        bad(f"今日の買わない銘柄リスト（{p.name}）がない（昨日 16:00 の実行が動かなかった可能性。参考表示だけなので売買には影響なし）")


def self_test() -> None:
    import paper_trade as P

    assert P.size_shares(1000, 0.03) == 600, P.size_shares(1000, 0.03)  # 2 万円 ÷ 30 円 = 666 → 600 株
    assert P.size_shares(9000, 0.03) == 0  # 100 株でも 2.7 万円の損 → 入らない
    d = pd.DataFrame({"close": [100.0, 110.0]}, index=pd.to_datetime(["2026-12-09", "2026-12-10"]))
    good = {"date": "2026-12-11", "basis_date": "2026-12-10", "prev_close": 110.0, "strategy": "gapdown"}
    assert P.check_basis(good, d) is None
    assert P.check_basis({**good, "prev_close": 100.0}, d) is not None  # 前日終値の読み違いを見つける
    assert P.check_basis({**good, "basis_date": "2026-12-09"}, d) is not None
    if (HERE / "tape_recorder.py").exists():
        import tempfile

        fake = "xlwings" not in sys.modules
        if fake:  # 自己テストでは Excel を使わないので、仮の部品で読み込む（あとで外す）
            sys.modules["xlwings"] = type(sys)("xlwings")
        try:
            import tape_recorder as T
        finally:
            if fake:
                sys.modules.pop("xlwings", None)

        with tempfile.TemporaryDirectory() as tmp:
            s = T.TickStore(Path(tmp) / "t.csv")
            df = pd.DataFrame([["09:00:01", 100, 5000], ["09:00:01", 100, 5000]], columns=T.TICK_HEADERS)
            assert s.add(df) == 2 and s.add(df) == 0
            assert T.TickStore(Path(tmp) / "t.csv").add(df.iloc[:1]) == 0  # 起動し直しても重ねて書かない
    ok("計算の自己テスト（株数・前日終値の確かめ直し・歩み値の重複）")


def free_parts(expected: pd.Timestamp) -> None:
    """J-Quants をやめたあとに使う、楽天の大引けの記録と無料データがそろっているか。"""
    for mod in ("xlrd", "openpyxl"):
        try:
            __import__(mod)
        except ImportError:
            bad(f"Excel を読む部品 {mod} がない（JPX の無料データが読めません）→ python -m pip install {mod}")
    eod = DATA_DIR / "eod" / f"{expected:%Y%m%d}.csv"
    if eod.exists():
        ok(f"楽天で記録した前営業日の大引け（{len(pd.read_csv(eod))} 銘柄）")
    else:
        bad(f"楽天で記録した前営業日 {expected:%m/%d} の大引けがない（板・歩み値の記録が 15:31 まで動いていなかった可能性）")
    cal = DATA_DIR / "free" / "earnings_calendar.csv"
    if cal.exists():
        ok(f"無料の決算予定 {len(pd.read_csv(cal))} 件")
    else:
        bad("無料の決算予定（free_data.py）がまだない")


def disk() -> None:
    free = shutil.disk_usage(DATA_DIR if DATA_DIR.exists() else HERE).free / 1e9
    (bad if free < 2 else ok)(f"ディスクの空き {free:.1f} GB")


def excel_rss() -> None:
    """Excel が使えて、RSS から値段が届くか（12/14 に Office のライセンス切れで Excel が新しいブックを作れず、
    記録が全部止まりかけたため）。新しいブックに RssMarket を 1 つ書いて、数字が返るかを見る。"""
    import time

    try:
        import xlwings as xw
        from rss import close_book, new_book
    except Exception as e:
        bad(f"xlwings を読み込めない: {e}")
        return
    try:
        book = new_book()
    except Exception as e:
        bad(f"Excel で新しいブックが作れない（ライセンス切れ・Excel が固まっている など）: {e}"
            " → Excel の「ファイル」→「アカウント」でサインインし直してください")
        return
    try:
        try:
            opened = [str(book.app.api.AddIns(i).Name) for i in range(1, book.app.api.AddIns.Count + 1)
                      if "marketspeed2" in str(book.app.api.AddIns(i).Name).lower() and book.app.api.AddIns(i).IsOpen]
            if opened:
                ok(f"楽天 RSS の部品が読み込まれている（{', '.join(opened)}）")
            else:
                bad("楽天 RSS の部品（アドイン）が Excel に読み込まれていない")
        except Exception:
            pass
        sh = book.sheets[0]
        sh.range("A1").formula = '=RssMarket("1306.T","前日終値")'
        v = None
        for _ in range(20):
            time.sleep(1)
            v = sh.range("A1").value
            if isinstance(v, (int, float)):
                break
        if isinstance(v, (int, float)):
            ok(f"Excel と RSS がつながっている（1306 の前日終値 {v:,.1f}）")
        else:
            bad(f"RSS から値段が届かない（返ってきた値: {v}）→ マーケットスピード II にログインし、RSS を「接続中」にしてください")
    except Exception as e:
        bad(f"Excel に式を書けない（ライセンス切れの可能性）: {e}")
    finally:
        try:
            close_book(book)
        except Exception:
            pass


def tape_parts() -> None:
    try:
        import xlwings  # noqa: F401
        ok("Excel をつなぐ部品（xlwings）あり")
    except Exception as e:
        bad(f"xlwings を読み込めない: {e}")


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "morning"
    if mode == "excel":  # 夕方の処理の前に、Excel と RSS が使えるかだけを見る（使えなければ終了コード 1）
        excel_rss()
        sys.exit(1 if problems else 0)
    today = pd.Timestamp(dt.date.today())
    print(f"■ 実行前の点検（{mode}、{dt.datetime.now():%Y-%m-%d %H:%M}）", flush=True)
    check("プログラム", code_files)
    check("計算の自己テスト", self_test)
    check("ディスク", disk)
    if mode == "tape":
        check("記録の部品", tape_parts)
        check("Excel と RSS", excel_rss)
    else:
        expected = prev_trading_day(today)
        if expected is None:
            bad("J-Quants の営業日カレンダーがない・古い（data/jq/calendar.csv）。前営業日の確かめに使えません")
        else:
            print(f"  前営業日 = {expected:%Y-%m-%d}（J-Quants の営業日カレンダー）", flush=True)
            check("日足", lambda: data_fresh(expected))
            check("TOPIX", lambda: topix(expected))
            check("米国データ", lambda: us_data(expected))
            check("J-Quants", lambda: jquants(today, expected))
            check("無料データ", lambda: free_parts(expected))
            if sys.platform == "win32":  # 朝 8:30 の時点で Excel と RSS が使えるかも先に見ておく（8:50 の記録に備える）
                check("Excel と RSS", excel_rss)
    print(f"\n点検の結果: {'問題なし' if not problems else f'★要確認 {len(problems)} 件'}", flush=True)
    out = HERE / "reports" / f"preflight_{mode}_{today:%Y%m%d}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join([f"★ {p}" for p in problems] + [f"OK {n}" for n in notes]), encoding="utf-8")


if __name__ == "__main__":
    main()

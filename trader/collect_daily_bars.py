"""RSS の RssChartPast で日足（最大 3000 本、約 12 年分）を取得し、data/daily/<コード>.csv に保存する。

使い方（発注は一切行いません）:
    python collect_daily_bars.py            # 対象銘柄の日足（約 12 年）
    python collect_daily_bars.py --screen   # 選別で条件を満たした銘柄（reports/screen.csv）の直近 10 日を data/screen に足す
    python collect_daily_bars.py --screen-long  # 同じ銘柄の約 12 年分を data/screen_long に取る（1 回だけ、30〜60 分）

RssChartPast は前日までしか返さないので、当日の足は RssChart の日足（"D"）で取って足す。
"""

from __future__ import annotations

import datetime as dt

import xlwings as xw

from rss import close_book, new_book

from config import SYMBOLS
from rss import DATA_DIR, append_csv, fetch_table

# 上場が新しい銘柄（キオクシアなど）は古い開始日だとデータが返らないので、短い期間で取り直す
STARTS = [(dt.date.today() - dt.timedelta(days=365 * y)).strftime("%Y%m%d") for y in (12, 5, 2, 1)]


def main() -> None:
    book = new_book()
    try:
        for code in SYMBOLS:
            bars = None
            for start in STARTS:
                try:
                    bars = fetch_table(book, "D_" + code.replace(".", "_"), f'RssChartPast({{h}},"{code}","D",{start},3000)')
                    break
                except TimeoutError:
                    print(f"{code}: {start} からは取れず、期間を短くして再試行")
            if bars is None:
                print(f"{code}: 取得できず（スキップ）")
                continue
            added = append_csv(DATA_DIR / "daily" / f"{code.split('.')[0]}.csv", bars, keys=("日付",))
            added += append_today(book, code, DATA_DIR / "daily")
            print(f"{code}: 日足 {len(bars)} 本取得、{added} 本を追加")
    finally:
        close_book(book)


def append_today(book, code: str, folder, n: int = 10, sheet: str | None = None) -> int:
    """RssChart の日足で直近 n 日（当日を含む）を取って足す。"""
    try:
        bars = fetch_table(book, sheet or "T_" + code.replace(".", "_"), f'RssChart({{h}},"{code}","D",{n})')
    except TimeoutError:
        return 0
    return append_csv(folder / f"{code.split('.')[0]}.csv", bars, keys=("日付",))


def screen_recent() -> None:
    import pandas as pd

    from config import SCREEN_CSV

    if not SCREEN_CSV.exists():
        print("reports/screen.csv がありません（screen_universe.py を先に実行）")
        return
    codes = pd.read_csv(SCREEN_CSV, dtype=str)["code"].str.strip().tolist()
    book = new_book()
    total = 0
    try:
        for i, code in enumerate(codes, 1):
            total += append_today(book, f"{code}.T", DATA_DIR / "screen", 10, sheet="T_SCREEN")
            if i % 50 == 0:
                print(f"{i}/{len(codes)} 銘柄")
    finally:
        close_book(book)
    print(f"選別銘柄 {len(codes)} 銘柄の直近日足を更新（{total} 本を追加）")


def screen_long() -> None:
    import pandas as pd

    from config import SCREEN_CSV

    codes = pd.read_csv(SCREEN_CSV, dtype=str)["code"].str.strip().tolist()
    book = new_book()
    try:
        for i, code in enumerate(codes, 1):
            path = DATA_DIR / "screen_long" / f"{code}.csv"
            if path.exists():
                continue  # 途中で止めても、やり直すと続きから取る
            for start in STARTS:
                try:
                    bars = fetch_table(book, "LONG", f'RssChartPast({{h}},"{code}.T","D",{start},3000)')
                    append_csv(path, bars, keys=("日付",))
                    break
                except TimeoutError:
                    continue
            if i % 20 == 0:
                print(f"{i}/{len(codes)} 銘柄")
    finally:
        close_book(book)
    print("完了。python daily_lab.py --dir screen_long で検証できます")


if __name__ == "__main__":
    import sys

    if "--screen-long" in sys.argv:
        screen_long()
    elif "--screen" in sys.argv:
        screen_recent()
    else:
        main()

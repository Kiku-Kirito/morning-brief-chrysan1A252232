"""RSS の RssChartPast で日足（最大 3000 本、約 12 年分）を取得し、data/daily/<コード>.csv に保存する。

使い方: python collect_daily_bars.py   （発注は一切行いません）
"""

from __future__ import annotations

import datetime as dt

import xlwings as xw

from config import SYMBOLS
from rss import DATA_DIR, append_csv, fetch_table

# 上場が新しい銘柄（キオクシアなど）は古い開始日だとデータが返らないので、短い期間で取り直す
STARTS = [(dt.date.today() - dt.timedelta(days=365 * y)).strftime("%Y%m%d") for y in (12, 5, 2, 1)]


def main() -> None:
    book = xw.Book()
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
            print(f"{code}: 日足 {len(bars)} 本取得、{added} 本を追加")
    finally:
        book.close()


if __name__ == "__main__":
    main()

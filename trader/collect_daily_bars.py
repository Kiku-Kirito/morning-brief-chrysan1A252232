"""RSS の RssChartPast で日足（最大 3000 本、約 12 年分）を取得し、data/daily/<コード>.csv に保存する。

使い方: python collect_daily_bars.py   （発注は一切行いません）
"""

from __future__ import annotations

import datetime as dt

import xlwings as xw

from config import SYMBOLS
from rss import DATA_DIR, append_csv, fetch_table

START = (dt.date.today() - dt.timedelta(days=365 * 12)).strftime("%Y%m%d")


def main() -> None:
    book = xw.Book()
    try:
        for code in SYMBOLS:
            bars = fetch_table(book, "D_" + code.replace(".", "_"), f'RssChartPast({{h}},"{code}","D",{START},3000)')
            added = append_csv(DATA_DIR / "daily" / f"{code.split('.')[0]}.csv", bars, keys=("日付",))
            print(f"{code}: 日足 {len(bars)} 本取得、{added} 本を追加")
    finally:
        book.close()


if __name__ == "__main__":
    main()

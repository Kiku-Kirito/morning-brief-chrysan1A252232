"""楽天証券 マーケットスピード II RSS から 1 分足を取得し、銘柄ごとの CSV に追記する。

使い方（Windows、マーケットスピード II にログインし、Excel で RSS アドインが有効な状態で）:
    pip install xlwings pandas
    python collect_minute_bars.py          # 1 分足（約 9 営業日分）→ data/minute
    python collect_minute_bars.py 5M       # 5 分足（約 50 営業日分）→ data/min5
    python collect_minute_bars.py 15M      # 15 分足（約 150 営業日分）→ data/min15

毎日の大引け後（15:45 以降）に 1 回実行すれば、RSS で取れる直近 3000 本を
data/minute/<銘柄コード>.csv に重複なしで貯めていけます。
タスクスケジューラに登録すると自動で毎日実行できます。

このスクリプトは発注を一切行いません（データ取得のみ）。
"""

from __future__ import annotations

import xlwings as xw

from rss import close_book, new_book

from config import BARS, SYMBOLS
from rss import DATA_DIR, append_csv, fetch_table


FOLDERS = {"1M": "minute", "5M": "min5", "15M": "min15"}


def main(tf: str = "1M") -> None:
    folder = FOLDERS[tf]
    book = new_book()  # 新しいブックを開く（既存の作業ブックには触れない）
    try:
        for code in SYMBOLS:
            try:
                bars = fetch_table(book, code.replace(".", "_"), f'RssChart({{h}},"{code}","{tf}",{BARS})')
            except TimeoutError:
                print(f"{code}: 取得できず（スキップ）")
                continue
            added = append_csv(DATA_DIR / folder / f"{code.split('.')[0]}.csv", bars)
            print(f"{code}: {len(bars)} 本取得、{added} 本を追加")
    finally:
        close_book(book)


if __name__ == "__main__":
    import sys

    main(sys.argv[1].upper() if len(sys.argv) > 1 else "1M")

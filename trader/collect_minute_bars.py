"""楽天証券 マーケットスピード II RSS から 1 分足を取得し、銘柄ごとの CSV に追記する。

使い方（Windows、マーケットスピード II にログインし、Excel で RSS アドインが有効な状態で）:
    pip install xlwings pandas
    python collect_minute_bars.py

毎日の大引け後（15:45 以降）に 1 回実行すれば、RSS で取れる直近 3000 本を
data/minute/<銘柄コード>.csv に重複なしで貯めていけます。
タスクスケジューラに登録すると自動で毎日実行できます。

このスクリプトは発注を一切行いません（データ取得のみ）。
"""

from __future__ import annotations

import xlwings as xw

from config import BARS, SYMBOLS
from rss import DATA_DIR, append_csv, fetch_table


def main() -> None:
    book = xw.Book()  # 新しいブックを開く（既存の作業ブックには触れない）
    try:
        for code in SYMBOLS:
            bars = fetch_table(book, code.replace(".", "_"), f'RssChart({{h}},"{code}","1M",{BARS})')
            added = append_csv(DATA_DIR / "minute" / f"{code.split('.')[0]}.csv", bars)
            print(f"{code}: {len(bars)} 本取得、{added} 本を追加")
    finally:
        book.close()


if __name__ == "__main__":
    main()

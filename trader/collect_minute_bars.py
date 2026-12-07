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

import time
from pathlib import Path

import pandas as pd
import xlwings as xw

from config import BARS, SYMBOLS

DATA_DIR = Path(__file__).parent / "data" / "minute"

# RSS の RssChart に渡す見出し。RSS 関数マニュアルの「RssChart」の項目名と一致させる。
HEADERS = ["日付", "時刻", "始値", "高値", "安値", "終値", "出来高"]

WAIT_SECONDS = 60  # RSS がサーバーからデータを受け取るまでの最大待ち時間


def build_sheet(book: xw.Book, code: str) -> xw.Sheet:
    """銘柄ごとにシートを作り、見出しと RssChart 関数を書き込む。"""
    name = code.replace(".", "_")
    sheet = next((s for s in book.sheets if s.name == name), None) or book.sheets.add(name)
    sheet.clear()
    sheet.range("A1").value = HEADERS
    last_col = chr(ord("A") + len(HEADERS) - 1)
    sheet.range("A2").formula = f'=RssChart(A1:{last_col}1,"{code}","1M",{BARS})'
    return sheet


def read_bars(sheet: xw.Sheet) -> pd.DataFrame:
    """RSS が展開した表を読み取る。データ行が揃うまで待つ。"""
    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        values = sheet.range("A1").expand("table").value
        rows = [r for r in values[1:] if r and r[0] not in (None, "", "RssChart")]
        if len(rows) > 10:
            df = pd.DataFrame(rows, columns=values[0][: len(rows[0])])
            return df.dropna(subset=["日付", "時刻"])
        time.sleep(2)
    raise TimeoutError(f"{sheet.name}: RSS からデータが返ってきませんでした")


def append_csv(code: str, new: pd.DataFrame) -> int:
    """既存の CSV と結合し、日付と時刻で重複を除いて保存する。追加した行数を返す。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"{code.split('.')[0]}.csv"
    new = new.astype({"日付": str, "時刻": str})
    if path.exists():
        old = pd.read_csv(path, dtype={"日付": str, "時刻": str})
        merged = pd.concat([old, new]).drop_duplicates(subset=["日付", "時刻"], keep="last")
        added = len(merged) - len(old)
    else:
        merged, added = new, len(new)
    merged.sort_values(["日付", "時刻"]).to_csv(path, index=False, encoding="utf-8")
    return added


def main() -> None:
    book = xw.Book()  # 新しいブックを開く（既存の作業ブックには触れない）
    try:
        for code in SYMBOLS:
            sheet = build_sheet(book, code)
            bars = read_bars(sheet)
            added = append_csv(code, bars)
            print(f"{code}: {len(bars)} 本取得、{added} 本を追加")
    finally:
        book.close()


if __name__ == "__main__":
    main()

"""今日、東証が開いているかを答える（休みなら終了コード 7、それ以外は 0。エラーで止まっても「休み」とは扱わない）。
run_morning.ps1・run_tape.ps1 が、休場日（年末年始・祝日）に寄りの記録やシグナルを出さないために使う。
J-Quants の営業日カレンダー（data/jq/calendar.csv、先の日付まで入っている）を使い、
今日が入っていなければ土日と年末年始（12/31〜1/3）だけで判断する。"""
import datetime as dt
import sys

from pathlib import Path
import os

DATA_DIR = Path(os.environ.get("TRADER_DATA_DIR", Path(__file__).resolve().parent / "data"))


def is_open(day: dt.date) -> bool:
    cal = DATA_DIR / "jq" / "calendar.csv"
    if cal.exists():
        try:
            import pandas as pd

            c = pd.read_csv(cal, dtype=str)
            row = c[pd.to_datetime(c["Date"]).dt.date == day]
            if len(row):
                return row["HolDiv"].iloc[0] in ("1", "2")
        except Exception:
            pass
    if day.weekday() >= 5:
        return False
    return not ((day.month == 12 and day.day == 31) or (day.month == 1 and day.day <= 3))


if __name__ == "__main__":
    d = dt.date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else dt.date.today()
    ok = is_open(d)
    print(f"{d} は{'取引日' if ok else '休場日'}です")
    sys.exit(0 if ok else 7)

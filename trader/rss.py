"""マーケットスピード II RSS の表を Excel 経由で読み取る共通処理（Windows 専用）。"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pandas as pd

# 検査（sanity_check.py）では環境変数で疑似データの場所に差し替える
DATA_DIR = Path(os.environ.get("TRADER_DATA_DIR") or Path(__file__).parent / "data")

# RssChart / RssChartPast に渡す見出し。RSS 関数マニュアルの項目名と一致させる。
HEADERS = ["日付", "時刻", "始値", "高値", "安値", "終値", "出来高"]

WAIT_SECONDS = 60  # RSS がサーバーからデータを受け取るまでの最大待ち時間


def _col(n: int) -> str:
    return chr(ord("A") + n - 1)


def fetch_table(book, sheet_name: str, formula_args: str, headers=HEADERS) -> pd.DataFrame:
    """シートに見出しと RSS 関数を書き、展開された表を DataFrame で返す。

    formula_args は関数名と見出し以降の引数。例: 'RssChart({h},"7203.T","1M",3000)'
    {h} は見出し範囲に置き換える。
    """
    sheet = next((s for s in book.sheets if s.name == sheet_name), None) or book.sheets.add(sheet_name)
    sheet.clear()
    sheet.range("A1").value = headers
    header_range = f"A1:{_col(len(headers))}1"
    sheet.range("A2").formula = "=" + formula_args.format(h=header_range)

    deadline = time.time() + WAIT_SECONDS
    while time.time() < deadline:
        values = sheet.range("A1").expand("table").value
        rows = [r for r in values[1:] if isinstance(r, list) and _looks_like_date(r[0])]
        if len(rows) > 5:
            return pd.DataFrame(rows, columns=headers[: len(rows[0])])
        time.sleep(2)
    raise TimeoutError(f"{sheet_name}: RSS からデータが返ってきませんでした")


def _looks_like_date(v) -> bool:
    if v is None:
        return False
    if hasattr(v, "year"):
        return True
    s = str(v)
    return len(s) >= 8 and s[:4].isdigit()


def _norm_date(df: pd.DataFrame) -> pd.DataFrame:
    """日付を YYYY/MM/DD にそろえる（RSS は表の先頭行だけ日時型で返すことがあり、そのままだと重複が残る）。"""
    if "日付" in df.columns:
        df = df.copy()
        df["日付"] = df["日付"].astype(str).str.replace("-", "/").str[:10]
    return df


def append_csv(path: Path, new: pd.DataFrame, keys=("日付", "時刻")) -> int:
    """既存の CSV と結合し、keys で重複を除いて保存する。追加した行数を返す。"""
    keys = [k for k in keys if k in new.columns]
    path.parent.mkdir(parents=True, exist_ok=True)
    new = _norm_date(new.astype({k: str for k in keys}))
    if path.exists():
        old = _norm_date(pd.read_csv(path, dtype={k: str for k in keys}))
        merged = pd.concat([old, new]).drop_duplicates(subset=keys, keep="last")
        added = len(merged) - len(old)
    else:
        merged, added = new, len(new)
    merged.sort_values(keys).to_csv(path, index=False, encoding="utf-8")
    return added

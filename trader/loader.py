"""収集した CSV を分析用の形（英語列名、日時インデックス）に読み込む。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from rss import DATA_DIR

RENAME = {"始値": "open", "高値": "high", "安値": "low", "終値": "close", "出来高": "volume"}


def _clean(df: pd.DataFrame) -> pd.DataFrame:
    df = df.rename(columns=RENAME)
    for c in RENAME.values():
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df.dropna(subset=list(RENAME.values())).sort_index()


def load_daily(code: str, data_dir: Path = DATA_DIR) -> pd.DataFrame:
    df = pd.read_csv(data_dir / "daily" / f"{code}.csv", dtype=str)
    df.index = pd.to_datetime(df["日付"].str.replace("/", "-").str[:10])
    return _clean(df)


def load_minute(code: str, data_dir: Path = DATA_DIR) -> pd.DataFrame:
    """1 分足。バーの時刻は RSS の表記どおり（足の開始時刻）として扱う。"""
    df = pd.read_csv(data_dir / "minute" / f"{code}.csv", dtype=str)
    date = df["日付"].str.replace("/", "-").str[:10]
    time = df["時刻"].str.slice(0, 5)
    df.index = pd.to_datetime(date + " " + time)
    return _clean(df)


def codes(kind: str, data_dir: Path = DATA_DIR) -> list[str]:
    return sorted(p.stem for p in (data_dir / kind).glob("*.csv"))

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
    df = df.dropna(subset=list(RENAME.values())).sort_index()
    return df[~df.index.duplicated(keep="last")]  # 同じ日時が書き方違いで 2 回入っていても 1 回にする


def load_daily(code: str, data_dir: Path = DATA_DIR, fill_from_minute: bool = True) -> pd.DataFrame:
    """日足。RssChartPast は前日までしか返さないので、それより新しい日は 1 分足から作って補う。"""
    df = pd.read_csv(data_dir / "daily" / f"{code}.csv", dtype=str)
    df.index = pd.to_datetime(df["日付"].str.replace("/", "-").str[:10])
    df = _clean(df)
    if fill_from_minute and (data_dir / "minute" / f"{code}.csv").exists():
        extra = daily_from_minute(load_minute(code, data_dir))
        extra = extra[extra.index > (df.index.max() if len(df) else pd.Timestamp.min)]
        if len(extra):
            df = pd.concat([df, extra]).sort_index()
    return df


def daily_from_minute(m: pd.DataFrame) -> pd.DataFrame:
    """1 分足を日ごとにまとめて始値・高値・安値・終値・出来高を作る。"""
    if m.empty:
        return pd.DataFrame(columns=list(RENAME.values()))
    g = m.groupby(m.index.normalize())
    out = pd.DataFrame({
        "open": g["open"].first(),
        "high": g["high"].max(),
        "low": g["low"].min(),
        "close": g["close"].last(),
        "volume": g["volume"].sum(),
    })
    return out


def load_minute(code: str, data_dir: Path = DATA_DIR, folder: str = "minute") -> pd.DataFrame:
    """分足（folder: minute=1 分足、min5=5 分足、min15=15 分足）。バーの時刻は RSS の表記どおり（足の開始時刻）として扱う。"""
    df = pd.read_csv(data_dir / folder / f"{code}.csv", dtype=str)
    date = df["日付"].str.replace("/", "-").str[:10]
    time = df["時刻"].str.slice(0, 5)
    df.index = pd.to_datetime(date + " " + time)
    return _clean(df)


def codes(kind: str, data_dir: Path = DATA_DIR) -> list[str]:
    return sorted(p.stem for p in (data_dir / kind).glob("*.csv"))

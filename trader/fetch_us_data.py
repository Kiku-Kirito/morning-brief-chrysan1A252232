"""前夜の米国市場のデータ（指数・為替の日足）を Yahoo Finance から取り、data/us/ に保存する。

PC で実行します（この取得は楽天 RSS を使いません）。
    pip install yfinance
    python fetch_us_data.py
"""

from __future__ import annotations

from rss import DATA_DIR

# 名前 → Yahoo Finance のシンボル
US_SYMBOLS = {
    "SP500": "^GSPC",
    "NASDAQ": "^IXIC",
    "SOX": "^SOX",  # 半導体株指数
    "USDJPY": "JPY=X",
    "VIX": "^VIX",
    "NIKKEI": "^N225",  # 地合いの判定用（日本の指数）
}


def main(years: int = 12) -> None:
    import yfinance as yf

    out = DATA_DIR / "us"
    out.mkdir(parents=True, exist_ok=True)
    for name, sym in US_SYMBOLS.items():
        df = yf.download(sym, period=f"{years}y", interval="1d", progress=False, auto_adjust=False)
        if df.empty:
            print(f"{name}: 取得できず")
            continue
        if hasattr(df.columns, "levels"):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)[["open", "high", "low", "close"]]
        df.index.name = "date"
        df.to_csv(out / f"{name}.csv")
        print(f"{name}: {len(df)} 本")


if __name__ == "__main__":
    main()

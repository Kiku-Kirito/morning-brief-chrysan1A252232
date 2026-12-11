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
    "TOPIX_ETF": "1306.T",  # TOPIX 連動 ETF。前日の TOPIX の騰落の代わり（窓下げの買い・急落の戻りの条件）
    # 業種ごとに効きそうな米国の材料（窓の大きさが材料に見合っているかを見る手法で使う）
    "NIKKEI_FUT": "NIY=F",  # CME の日経平均先物（円建て）。日本時間の朝 7 時ごろまで動く
    "US10Y": "^TNX",  # 米 10 年債利回り（銀行）
    "COPPER": "HG=F",  # 銅（電線・非鉄）
    "OIL": "CL=F",  # 原油（商社・資源）
    "NVDA": "NVDA",  # エヌビディア（AI・半導体）
    "MU": "MU",  # マイクロン（メモリ）
    "BANKS": "KBE",  # 米銀行株 ETF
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

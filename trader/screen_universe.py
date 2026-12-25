"""TOPIX500（Core30 + Large70 + Mid400）からデイトレ向きの銘柄を選ぶ。発注はしません。

1. JPX の「東証上場銘柄一覧」から TOPIX500 の銘柄コードを取る
2. RSS で各銘柄の日足を約 1 年分（250 本）取る（500 銘柄で 10〜30 分かかります）
3. 直近 60 日の数字で絞り込み、点数の高い順に reports/screen.md に書き出す

使い方（マーケットスピード II にログインした状態で）:
    pip install openpyxl
    python screen_universe.py
"""

from __future__ import annotations

import datetime as dt
from pathlib import Path

import numpy as np
import pandas as pd

from rss import DATA_DIR

JPX_LIST_URL = "https://www.jpx.co.jp/markets/statistics-equities/misc/tvdivq0000001vg2-att/data_j.xlsx"
SIZES = ("TOPIX Core30", "TOPIX Large70", "TOPIX Mid400")

MIN_TURNOVER = 30e8  # 売買代金の中央値の下限（30 億円）。これ未満は板が薄く損切りが滑りやすい
MAX_LOT_YEN = 1_500_000  # 100 株の代金の上限（資金 100 万円・信用で無理なく持てる額）
MIN_RANGE = 0.02  # 日中値幅の中央値の下限（2%）。動かない銘柄ではデイトレの利益が出ない
LOOKBACK = 60
REPORT = Path(__file__).parent / "reports" / "screen.md"
REPORT_CSV = Path(__file__).parent / "reports" / "screen.csv"  # 条件を満たした全銘柄（config.py が使う）


def universe(path_or_url: str = JPX_LIST_URL) -> pd.DataFrame:
    df = pd.read_excel(path_or_url, dtype=str)
    code_col = next(c for c in df.columns if c.strip() == "コード")
    name_col = next(c for c in df.columns if "銘柄名" in c)
    size_col = next(c for c in df.columns if "規模区分" in c)
    sector_col = next((c for c in df.columns if "33業種区分" in c), None)
    df = df[df[size_col].str.strip().isin(SIZES)]
    out = pd.DataFrame({"code": df[code_col].str.strip(), "name": df[name_col], "size": df[size_col]})
    out["sector"] = df[sector_col] if sector_col else ""
    return out.reset_index(drop=True)


def metrics(d: pd.DataFrame) -> dict | None:
    """日足（英語列名）から直近 LOOKBACK 日の指標を出す。"""
    d = d.tail(LOOKBACK + 1)
    if len(d) < LOOKBACK * 0.8:
        return None
    prev = d["close"].shift(1)
    d = d.iloc[1:]
    prev = prev.iloc[1:]
    rng = (d["high"] - d["low"]) / prev
    body = (d["close"] - d["open"]).abs()
    span = (d["high"] - d["low"]).replace(0, np.nan)
    return {
        "終値": d["close"].iloc[-1],
        "100株代金(万円)": d["close"].iloc[-1] * 100 / 1e4,
        "売買代金(億円)": (d["close"] * d["volume"]).median() / 1e8,
        "値幅%": rng.median() * 100,
        # 1 日の値幅のうち、寄りから引けまで一方向に動いた割合。高いほどトレンドが出やすい
        "方向性": (body / span).mean(),
        # 寄りから引けまでに動いた幅の中央値。デイトレで取れる幅の目安
        "寄引幅%": (body / d["open"]).median() * 100,
    }


def score(rows: pd.DataFrame) -> pd.DataFrame:
    ok = rows[
        (rows["売買代金(億円)"] * 1e8 >= MIN_TURNOVER)
        & (rows["100株代金(万円)"] * 1e4 <= MAX_LOT_YEN)
        & (rows["値幅%"] >= MIN_RANGE * 100)
    ].copy()
    # 取れる幅 × 流動性（対数で効きを弱める）。売買代金が大きいほど滑りにくい
    ok["点数"] = ok["寄引幅%"] * np.log10(ok["売買代金(億円)"].clip(lower=1) + 1)
    return ok.sort_values("点数", ascending=False)


def fetch_all(codes: list[str]) -> dict[str, pd.DataFrame]:
    import xlwings as xw
    from rss import close_book, new_book

    from loader import RENAME
    from rss import append_csv, fetch_table

    start = (dt.date.today() - dt.timedelta(days=380)).strftime("%Y%m%d")
    book = new_book()
    out = {}
    try:
        for i, code in enumerate(codes, 1):
            try:
                raw = fetch_table(book, "SCREEN", f'RssChartPast({{h}},"{code}.T","D",{start},250)')
            except TimeoutError:
                print(f"{code}: 取得できず（スキップ）")
                continue
            append_csv(DATA_DIR / "screen" / f"{code}.csv", raw, keys=("日付",))
            d = raw.rename(columns=RENAME)
            for c in RENAME.values():
                d[c] = pd.to_numeric(d[c], errors="coerce")
            out[code] = d.dropna(subset=list(RENAME.values()))
            if i % 50 == 0:
                print(f"{i}/{len(codes)} 銘柄取得")
    finally:
        close_book(book)
    return out


def report(ranked: pd.DataFrame, total: int, top: int = 30) -> str:
    cols = ["code", "name", "size", "sector", "終値", "100株代金(万円)", "売買代金(億円)", "値幅%", "方向性", "寄引幅%", "点数"]
    t = ranked[cols].head(top).round(2)
    lines = [
        f"# デイトレ向き銘柄の候補（{dt.date.today()}、直近{LOOKBACK}日）",
        "",
        f"TOPIX500 の {total} 銘柄のうち、条件（売買代金 {MIN_TURNOVER / 1e8:.0f} 億円以上、"
        f"100 株 {MAX_LOT_YEN / 1e4:.0f} 万円以下、値幅 {MIN_RANGE * 100:.0f}% 以上）を満たしたのは {len(ranked)} 銘柄。",
        "",
        "| " + " | ".join(cols) + " |",
        "|" + "---|" * len(cols),
    ]
    lines += ["| " + " | ".join(str(v) for v in r) + " |" for r in t.itertuples(index=False)]
    return "\n".join(lines) + "\n"


def load_cached(codes: list[str]) -> dict[str, pd.DataFrame]:
    from loader import RENAME

    out = {}
    for code in codes:
        f = DATA_DIR / "screen" / f"{code}.csv"
        if not f.exists():
            continue
        d = pd.read_csv(f, dtype=str)
        d.index = pd.to_datetime(d["日付"].str.replace("/", "-").str[:10])
        d = d.rename(columns=RENAME).sort_index()
        for c in RENAME.values():
            d[c] = pd.to_numeric(d[c], errors="coerce")
        out[code] = d.dropna(subset=list(RENAME.values()))
    return out


def main(cached: bool = False) -> None:
    uni = universe()
    print(f"TOPIX500: {len(uni)} 銘柄")
    data = load_cached(uni["code"].tolist()) if cached else fetch_all(uni["code"].tolist())
    rows = []
    for _, u in uni.iterrows():
        d = data.get(u["code"])
        m = metrics(d) if d is not None else None
        if m:
            rows.append({**u.to_dict(), **m})
    ranked = score(pd.DataFrame(rows))
    text = report(ranked, len(uni))
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text, encoding="utf-8")
    ranked.to_csv(REPORT_CSV, index=False, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    import sys

    main(cached="--cached" in sys.argv)

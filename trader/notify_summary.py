"""夕方の処理の最後に出す Windows の通知の中身（2〜3 行）を作る。外には何も送らない。

使い方: python notify_summary.py reports\\daily_YYYYMMDD.txt
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd

from rss import DATA_DIR

PAPER = DATA_DIR / "paper"


def main() -> None:
    lines = []
    led = PAPER / "ledger.csv"
    if led.exists():
        df = pd.read_csv(led, dtype=str)
        real = df[(df["entered"] == "True") & (df["shadow"] != "True")].copy()
        real["yen"] = pd.to_numeric(real["pnl_yen"], errors="coerce").fillna(0)
        if len(real):
            last = real["date"].max()
            day = real[real["date"] == last]
            md = f"{int(last[5:7])}/{int(last[8:10])}"
            lines.append(f"答え合わせ {md} 分：{int(day['yen'].sum()):+,} 円（{len(day)} 件）／累計 {int(real['yen'].sum()):+,} 円")
    ib = PAPER / "index_bucket.csv"
    if ib.exists():
        b = pd.read_csv(ib)
        if len(b):
            r = b.iloc[-1]
            lines.append(f"指数の枠 {int(r['value']):,} 円（{float(r['return_pct']):+.2f}%）")
    if len(sys.argv) > 1 and Path(sys.argv[1]).exists():
        text = Path(sys.argv[1]).read_text(encoding="utf-8", errors="ignore")
        n = sum(1 for ln in text.splitlines() if "★" in ln)
        lines.append(f"★ 注意 {n} 件（レポートを見てください）" if n else "異常なし")
    print("\n".join(lines) if lines else "結果の記録が見つかりませんでした")


if __name__ == "__main__":
    main()

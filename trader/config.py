"""対象銘柄と取得設定。

CORE は 2026-12-07 の選別（TOPIX500、直近60日）から手で選んだ 9 銘柄で、いつも対象に入れる。
reports/screen.csv（screen_universe.py が書き出す）があれば、そこから点数の高い順に銘柄を足して
MAX_SYMBOLS 銘柄まで増やす。同じ業種は MAX_PER_SECTOR 銘柄まで。
同時に持つ数の上限は paper_trade.py（MAX_POSITIONS、同じ業種は MAX_POSITIONS_PER_SECTOR まで）で決める。
"""

from __future__ import annotations

from pathlib import Path

# 東証銘柄は末尾に .T を付ける（RSS の銘柄コード形式）
CORE = {
    "285A": "電気機器",  # キオクシアホールディングス（半導体メモリ）
    "8035": "電気機器",  # 東京エレクトロン（半導体製造装置）
    "6976": "電気機器",  # 太陽誘電（電子部品）
    "5801": "非鉄金属",  # 古河電気工業（電線）
    "5803": "非鉄金属",  # フジクラ（電線）
    "9984": "情報・通信業",  # ソフトバンクグループ
    "6323": "機械",  # ローツェ
    "3110": "ガラス・土石製品",  # 日東紡績
    "8411": "銀行業",  # みずほフィナンシャルグループ（AI と別の動きをする分散枠）
}
MAX_SYMBOLS = 20
MAX_PER_SECTOR = 3
SCREEN_CSV = Path(__file__).parent / "reports" / "screen.csv"

# RssChart で取得する本数（上限 3000、1 分足でおよそ 9 営業日分）
BARS = 3000


def _select() -> dict[str, str]:
    """銘柄コード → 業種。screen.csv があれば点数順に足す。"""
    chosen = dict(CORE)
    if not SCREEN_CSV.exists():
        return chosen
    import pandas as pd

    ranked = pd.read_csv(SCREEN_CSV, dtype=str)
    count: dict[str, int] = {}
    for s in chosen.values():
        count[s] = count.get(s, 0) + 1
    for r in ranked.itertuples(index=False):
        if len(chosen) >= MAX_SYMBOLS:
            break
        code, sector = str(r.code).strip(), str(r.sector).strip()
        if code in chosen or count.get(sector, 0) >= MAX_PER_SECTOR:
            continue
        chosen[code] = sector
        count[sector] = count.get(sector, 0) + 1
    return chosen


SECTORS = _select()
SYMBOLS = [f"{c}.T" for c in SECTORS]

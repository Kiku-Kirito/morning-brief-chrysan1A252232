"""集中銘柄の板（気配 10 本）と歩み値を、場中ずっと記録する（読み取り専用。発注は一切しません）。

使うのは RSS の読み取り関数だけ:
- RssMarket("コード.T","項目") … 現在値・出来高・最良売気配値1〜10・数量 など（1 分ごとに板を記録）
- RssTickList(見出し,"コード.T",300) … 直近 300 本の歩み値（10 秒ごとに読み、新しい分だけ足す）

保存先:
    data/board/<コード>/YYYYMMDD.csv   … 1 分ごとの板
    data/ticks/<コード>/YYYYMMDD.csv   … 歩み値（時刻・出来高・約定値）

使い方（マーケットスピード II にログインし、RSS を「接続中」にした状態で）:
    python tape_recorder.py          # 8:55〜15:35 の間、記録し続ける（それ以外の時間はすぐ終わる）
"""

from __future__ import annotations

import datetime as dt
import time

import pandas as pd

from rss import DATA_DIR
from stock_profile import FOCUS

START, END = dt.time(8, 55), dt.time(15, 35)
TICK_EVERY, BOARD_EVERY = 10, 60
BOARD_ITEMS = (["現在値", "現在値詳細時刻", "出来高", "売買代金", "売成行数量", "買成行数量", "OVER気配数量", "UNDER気配数量"]
               + [f"最良売気配値{i}" for i in range(1, 11)] + [f"最良売気配数量{i}" for i in range(1, 11)]
               + [f"最良買気配値{i}" for i in range(1, 11)] + [f"最良買気配数量{i}" for i in range(1, 11)])
TICK_HEADERS = ["時刻", "出来高", "約定値"]


def _col(n: int) -> str:
    s = ""
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def setup(book):
    """板のシート（1 行 = 1 銘柄）と、銘柄ごとの歩み値のシートに RSS 関数を書く。"""
    board = book.sheets.add("BOARD")
    board.range("A1").value = ["コード"] + BOARD_ITEMS
    for r, code in enumerate(FOCUS, start=2):
        board.range(f"A{r}").value = code
        board.range(f"B{r}").formula = [[f'=RssMarket("{code}.T","{item}")' for item in BOARD_ITEMS]]
    ticks = {}
    for code in FOCUS:
        sh = book.sheets.add(f"TICK_{code}")
        sh.range("A1").value = TICK_HEADERS
        ticks[code] = sh
        refresh_ticks(sh, code)
    return board, ticks


def read_board(board) -> pd.DataFrame:
    n = len(FOCUS)
    values = board.range(f"A2:{_col(len(BOARD_ITEMS) + 1)}{n + 1}").value
    if n == 1:
        values = [values]
    df = pd.DataFrame(values, columns=["コード"] + BOARD_ITEMS)
    # Excel から読むと 8035 が 8035.0 になるので、設定のコードをそのまま使う
    df["コード"] = [str(c) for c in FOCUS]
    df.insert(0, "記録時刻", dt.datetime.now().strftime("%H:%M:%S"))
    return df


def _is_number(x) -> bool:
    # RssTickList は見出しの下に「--------」の区切り行を返すので、値段が数値の行だけ残す
    try:
        float(x)
        return True
    except (TypeError, ValueError):
        return False


def refresh_ticks(sh, code: str) -> None:
    """RssTickList は一度データを書き込むと式が値に置き換わり、その後は更新されない（12/09 に確認）。
    なので毎回、表を消して式を書き直し、新しいデータが入るのを待つ。"""
    sh.range("A2:C302").clear_contents()
    sh.range("A2").formula = f'=RssTickList(A1:C1,"{code}.T",300)'


def _wait_ticks(sh, timeout: float = 6.0) -> None:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if _is_number(sh.range("C3").value) or _is_number(sh.range("C2").value):
            return
        time.sleep(0.5)


def _fmt_time(x) -> str:
    """時刻をそろえる。Excel の時刻（0.535… のような 1 日の割合）や time 型を HH:MM:SS にする。"""
    if isinstance(x, (dt.time, dt.datetime)):
        return x.strftime("%H:%M:%S")
    if isinstance(x, float) and 0 <= x < 1:
        sec = int(round(x * 86400))
        return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"
    return str(x).strip()


def read_ticks(sh, code: str) -> pd.DataFrame:
    refresh_ticks(sh, code)
    _wait_ticks(sh)
    values = sh.range("A2:C302").value
    rows = [r for r in values if r and r[0] not in (None, "") and _is_number(r[2])]
    df = pd.DataFrame(rows, columns=TICK_HEADERS)
    df["時刻"] = df["時刻"].map(_fmt_time)
    return df


def append(path, df: pd.DataFrame, keys=None) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    if keys and path.exists():
        old = pd.read_csv(path, dtype=str)
        old = old[~old.iloc[:, 0].astype(str).str.startswith("-")]  # 以前の区切り行を取り除く
        if "時刻" in old.columns:  # 以前の「0.535…」形式の時刻もそろえる
            old["時刻"] = old["時刻"].map(lambda v: _fmt_time(float(v)) if _is_number(v) and float(v) < 1 else v)
        new = df.astype(str)
        # 同じ秒・同じ値段・同じ株数の約定が続くことがあるので、同じ組の「何回目か」まで含めて重複を判定する
        for x in (old, new):
            x["_n"] = x.groupby(keys).cumcount()
        merged = pd.concat([old, new]).drop_duplicates(subset=keys + ["_n"], keep="first").drop(columns="_n")
        added = len(merged) - len(old)
        merged.sort_values("時刻", kind="stable").to_csv(path, index=False, encoding="utf-8")
        return added
    df.to_csv(path, mode="a", header=not path.exists(), index=False, encoding="utf-8")
    return len(df)


def main() -> None:
    import xlwings as xw

    now = dt.datetime.now().time()
    if not (START <= now < END) or dt.date.today().weekday() >= 5:
        print("場の時間外なので終了します")
        return
    book = xw.Book()
    day = dt.date.today().strftime("%Y%m%d")
    try:
        board, ticks = setup(book)
        time.sleep(15)  # RSS がデータを受け取るまで待つ
        last_board = 0.0
        while dt.datetime.now().time() < END:
            t0 = time.time()
            for code, sh in ticks.items():
                try:
                    append(DATA_DIR / "ticks" / code / f"{day}.csv", read_ticks(sh, code), keys=TICK_HEADERS)
                except Exception as e:  # 1 回読めなくても止めずに続ける
                    print(f"{code} 歩み値: 読み取り失敗 {e}")
            if t0 - last_board >= BOARD_EVERY:
                try:
                    b = read_board(board)
                    for code, g in b.groupby("コード"):
                        append(DATA_DIR / "board" / str(code) / f"{day}.csv", g)
                    last_board = t0
                except Exception as e:
                    print(f"板: 読み取り失敗 {e}")
            time.sleep(max(1.0, TICK_EVERY - (time.time() - t0)))
    finally:
        book.close()
    print("大引け後なので記録を終了しました")


if __name__ == "__main__":
    main()

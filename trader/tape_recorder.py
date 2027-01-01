"""集中銘柄の板（気配 10 本）と歩み値を、場中ずっと記録する（読み取り専用。発注は一切しません）。

使うのは RSS の読み取り関数だけ:
- RssMarket("コード.T","項目") … 現在値・出来高・最良売気配値1〜10・数量 など（数秒ごとに板を記録）
- RssTickList(見出し,"コード.T",300) … 直近 300 本の歩み値（2〜3 秒ごとに読み、新しい分だけ足す）

保存先:
    data/board/<コード>/YYYYMMDD.csv   … 数秒ごとの板（記録時刻・現在値詳細時刻つき）
    data/ticks/<コード>/YYYYMMDD.csv   … 歩み値（時刻・出来高・約定値）

使い方（マーケットスピード II にログインし、RSS を「接続中」にした状態で）:
    python tape_recorder.py          # 8:55〜15:35 の間、記録し続ける（それ以外の時間はすぐ終わる）
"""

from __future__ import annotations

import datetime as dt
import functools
import time
from collections import Counter

import pandas as pd

from rss import DATA_DIR, kick, reconnect
from stock_profile import FOCUS

print = functools.partial(print, flush=True)  # 途中経過がすぐ記録ファイルに出るように（12/11 は終わるまで 0 バイトだった）

START, END = dt.time(8, 55), dt.time(15, 35)
TICK_EVERY = 3  # 12/10: 10 秒では 9984 で約 13% 取りこぼしたので 3 秒に
# 12/11: 板読みの検証のため、板は 1 周に 2 回（歩み値の表を待つ前と後）記録する（以前は 60 秒ごと）
# 約定が集中する時間帯は 3 秒ごとに読む（1 回に読めるのは直近 300 件まで）
FAST_EVERY = 2
FAST_WINDOWS = [(dt.time(8, 59), dt.time(9, 30)), (dt.time(12, 29), dt.time(12, 35)), (dt.time(15, 20), dt.time(15, 31))]
TICK_ROWS = 300


def tick_interval(now: dt.time) -> int:
    return FAST_EVERY if any(a <= now < b for a, b in FAST_WINDOWS) else TICK_EVERY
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
    df.insert(0, "記録時刻", dt.datetime.now().strftime("%H:%M:%S.%f")[:-3])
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


def read_ticks(sh, code: str, refresh: bool = True) -> pd.DataFrame:
    if refresh:
        refresh_ticks(sh, code)
        _wait_ticks(sh)
    values = sh.range("A2:C302").value
    rows = [r for r in values if r and r[0] not in (None, "") and _is_number(r[2])]
    df = pd.DataFrame(rows, columns=TICK_HEADERS)
    df["時刻"] = df["時刻"].map(_fmt_time)
    return df


def _tick_key(r) -> tuple:
    def num(x):
        try:
            return float(x)
        except (TypeError, ValueError):
            return x
    return (str(r[0]).strip(), num(r[1]), num(r[2]))


class TickStore:
    """歩み値を、ファイルの書き直しをせずに「新しい分だけ追記」する（12/11 に午前の分が消えたため）。
    同じ秒・同じ値段・同じ株数の約定が続くことがあるので、組ごとに「何件目か」で新しい分を見分ける。
    すでに記録済みの件数はメモリに持ち、起動し直したときはファイルから読み直す。"""

    def __init__(self, path):
        self.path = path
        self.seen: Counter = Counter()
        if path.exists():
            try:
                old = pd.read_csv(path, dtype=str)
                old = old[old["約定値"].map(_is_number)]
                self.seen = Counter(_tick_key(r) for r in old[TICK_HEADERS].itertuples(index=False))
            except Exception as e:
                print(f"{path}: 既存の記録を読めませんでした（{e}）。新しい分だけ追記を続けます")

    def add(self, df: pd.DataFrame) -> int:
        if df.empty:
            return 0
        keys = [_tick_key(r) for r in df[TICK_HEADERS].itertuples(index=False)]
        occ, new_idx = Counter(), []
        for i, k in enumerate(keys):
            if occ[k] >= self.seen[k]:
                new_idx.append(i)
            occ[k] += 1
        for k, n in occ.items():
            self.seen[k] = max(self.seen[k], n)
        new = df.iloc[new_idx].sort_values("時刻", kind="stable")
        if len(new):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new.to_csv(self.path, mode="a", header=not self.path.exists(), index=False, encoding="utf-8")
        return len(new)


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


OPEN_SNAPSHOTS = [dt.time(9, 6), dt.time(9, 20)]
OPEN_BATCH = 400  # 寄りがつくのが遅い日（全体が売られる日）もあるので 2 回


def read_many(book, codes: list[str], items: list[str]) -> pd.DataFrame:
    """多くの銘柄の RssMarket の値を、OPEN_BATCH 銘柄ずつ読む。
    楽天の RSS は一度に見られる銘柄がおよそ 500 まで（12/11 に 853 銘柄で「表示銘柄数超過」を確認）。
    板・歩み値の分も使うので、まとまりごとに式を書いて読み、消してから次へ。"""
    try:
        sh = book.sheets["OPENS"]
    except Exception:
        sh = book.sheets.add("OPENS")
    last = _col(len(items) + 1)
    parts = []
    for b0 in range(0, len(codes), OPEN_BATCH):
        batch = codes[b0:b0 + OPEN_BATCH]
        n = len(batch)
        sh.range("A1").value = ["コード"] + items
        sh.range("A2").options(transpose=True).value = batch
        sh.range(f"B2:{last}{n + 1}").formula = [[f'=RssMarket("{c}.T","{it}")' for it in items] for c in batch]
        t0 = time.time()
        while time.time() - t0 < 30:  # 値が入るまで最大 30 秒
            time.sleep(3)
            kick()
            # 前日終値は寄りの前から必ずある値なので、これがそろったかで読み込みの完了を見る
            ci = _col(items.index("前日終値") + 2) if "前日終値" in items else "B"
            vals = sh.range(f"{ci}2:{ci}{n + 1}").value
            vals = vals if isinstance(vals, list) else [vals]
            if sum(1 for v in vals if _is_number(v)) >= 0.95 * n:
                break
        rows = sh.range(f"A2:{last}{n + 1}").value
        rows = rows if n > 1 else [rows]
        part = pd.DataFrame(rows, columns=["コード"] + items)
        part["コード"] = batch
        parts.append(part)
        sh.range(f"A2:{last}{n + 1}").clear_contents()
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=["コード"] + items)


EOD_ITEMS = ["始値", "高値", "安値", "現在値", "出来高", "売買代金", "前日終値", "信用買残", "信用売残"]
EOD_AT = dt.time(15, 31)


def snapshot_eod(book, day: str) -> None:
    """大引け後に、約 1,000 銘柄と TOPIX 連動 ETF（1306）の日足と信用残を記録する（J-Quants をやめても日足を続けるため）。
    data/eod/YYYYMMDD.csv。avoid_list.py と paper_trade.py が、J-Quants の日足の続きとして使う。"""
    from pathlib import Path

    up = Path(__file__).resolve().parent / "reports" / f"open_universe_{day}.csv"
    codes = pd.read_csv(up, dtype=str)["code"].tolist() if up.exists() else []
    from config import SYMBOLS, SCREEN_CSV

    codes += [s.split(".")[0] for s in SYMBOLS] + ["1306"]
    if SCREEN_CSV.exists():
        codes += pd.read_csv(SCREEN_CSV, dtype=str)["code"].str.strip().tolist()
    codes = list(dict.fromkeys(codes))
    df = read_many(book, codes, EOD_ITEMS)
    df.insert(0, "日付", f"{day[:4]}/{day[4:6]}/{day[6:]}")
    out = DATA_DIR / "eod" / f"{day}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False, encoding="utf-8")
    ok = int(df["現在値"].map(_is_number).sum())
    print(f"{dt.datetime.now():%H:%M:%S} 大引けの記録: {len(codes)} 銘柄中 {ok} 銘柄の値段を取得"
          + (" ★半分も取れていません" if ok < len(codes) / 2 else ""))


def snapshot_opens(book, day: str, label: str) -> None:
    """寄り付きの値段を、売買代金の多い約 800〜1,000 銘柄でまとめて記録する（全体が売られた日かを数えるため）。
    一覧は前日 16:00 の avoid_list.py が作る reports/open_universe_YYYYMMDD.csv。読んだら式は消して、RSS の負担を残さない。"""
    from pathlib import Path

    up = Path(__file__).resolve().parent / "reports" / f"open_universe_{day}.csv"
    if not up.exists():  # 前日 16:00 に作られていなければ、ここで作る（J-Quants の日足から。数十秒かかる）
        try:
            from avoid_list import write_open_universe

            write_open_universe(pd.Timestamp(dt.date.today()))
        except Exception as e:
            print(f"★ 寄り付きの一覧 {up.name} がなく、作ることもできませんでした（{e}）")
            return
    codes = pd.read_csv(up, dtype=str)["code"].tolist()
    df = read_many(book, codes, ["始値", "前日終値", "現在値"])
    n = len(codes)
    df.insert(0, "記録時刻", dt.datetime.now().strftime("%H:%M:%S"))
    out = DATA_DIR / "open_snapshot" / f"{day}_{label}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False, encoding="utf-8")
    got = int(df["前日終値"].map(_is_number).sum())
    opened = int(df["始値"].map(_is_number).sum())
    print(f"{dt.datetime.now():%H:%M:%S} 寄り付きの記録（{label}）: {n} 銘柄中、前日終値 {got}・始値 {opened} を取得"
          + (" ★半分も取れていません" if got < n / 2 else ""))


def main() -> None:
    import xlwings as xw
    from rss import close_book, new_book

    now = dt.datetime.now().time()
    if now >= END or dt.date.today().weekday() >= 5:
        print("場の時間外なので終了します")
        return
    if now < START:  # 8:50 の自動起動など、少し早く始まったら 8:55 まで待つ（12/10 に早すぎて何もせず終わったため）
        wait = (dt.datetime.combine(dt.date.today(), START) - dt.datetime.now()).total_seconds()
        print(f"{START:%H:%M} まで {wait / 60:.0f} 分待ってから記録を始めます")
        time.sleep(max(0, wait))
    book = new_book()
    day = dt.date.today().strftime("%Y%m%d")
    try:
        board, ticks = setup(book)
        time.sleep(15)  # RSS がデータを受け取るまで待つ
        # RSS が「接続中」で、値段が届いているかを確かめる。届かなければ 1 分ごとに確かめ直し、目立つように残す
        for i in range(30):
            kick()
            try:
                px = read_board(board)["現在値"].map(_is_number)
            except Exception:
                px = pd.Series([False])
            if px.any():
                print(f"{dt.datetime.now():%H:%M:%S} RSS から値段が届いています。記録を始めます")
                break
            print(f"★ {dt.datetime.now():%H:%M:%S} RSS から値段が届いていません。マーケットスピード II のログインと RSS の「接続中」を確かめてください")
            if i % 5 == 4 and reconnect():  # 遅れてログインした場合に備え、5 分ごとに接続用ファイルを開き直す
                print(f"{dt.datetime.now():%H:%M:%S} 接続用ファイルを開き直して、RSS につながりました")
            time.sleep(60)
        last_tick = {}  # 銘柄ごとに、前回までに記録した一番新しい約定時刻
        overflow = {code: 0 for code in ticks}
        stores = {code: TickStore(DATA_DIR / "ticks" / code / f"{day}.csv") for code in ticks}
        added = Counter()
        n_board, last_status = 0, time.time()

        last_px = [time.time()]  # 最後に値段が届いた時刻
        last_retry = [time.time()]

        def save_board() -> None:
            nonlocal n_board
            try:
                b = read_board(board)
                if any(b[c].map(_is_number).any() for c in ("現在値", "最良売気配値1", "最良買気配値1")):
                    last_px[0] = time.time()
                elif time.time() - last_px[0] > 300 and time.time() - last_retry[0] > 300:
                    # 5 分以上値段が来ない（ログインが遅れた・接続が切れた）→ 接続用ファイルを開き直す
                    last_retry[0] = time.time()
                    ok_ = reconnect()
                    print(f"{dt.datetime.now():%H:%M:%S} 値段が届かないので接続を試しました："
                          + ("つながりました" if ok_ else "★まだつながりません（ログインと「接続」を確かめてください）"))
                for code, g in b.groupby("コード"):
                    append(DATA_DIR / "board" / str(code) / f"{day}.csv", g)
                n_board += 1
            except Exception as e:
                print(f"板: 読み取り失敗 {e}")

        snaps_done = set()
        eod_done = False
        while dt.datetime.now().time() < END:
            t0 = time.time()
            kick()
            if not eod_done and dt.datetime.now().time() >= EOD_AT:
                eod_done = True
                try:
                    snapshot_eod(book, day)
                except Exception as e:
                    print(f"★ 大引けの記録に失敗 {e}")
            for st in OPEN_SNAPSHOTS:
                if st not in snaps_done and dt.datetime.now().time() >= st:
                    snaps_done.add(st)
                    if dt.datetime.now().time() < (dt.datetime.combine(dt.date.today(), st) + dt.timedelta(minutes=30)).time():
                        try:
                            snapshot_opens(book, day, f"{st:%H%M}")
                        except Exception as e:
                            print(f"★ 寄り付きの記録に失敗 {e}")
            # 全銘柄の式を書き直してから、まとめて待って読む（1 銘柄ずつ待つと周期が延びるため）
            for code, sh in ticks.items():
                try:
                    refresh_ticks(sh, code)
                except Exception as e:
                    print(f"{code} 歩み値: 式の書き直しに失敗 {e}")
            save_board()  # 歩み値の表が埋まるのを待つ間に板を取る（1 周で 2 回。12/11 は 1 回で約 7.7 秒おきだった）
            _wait_ticks(next(iter(ticks.values())))
            time.sleep(1)
            for code, sh in ticks.items():
                try:
                    t = read_ticks(sh, code, refresh=False)
                    # 300 件いっぱいで、一番古い約定が前回の最新より新しい → 間を取りこぼした可能性
                    # 300 件に満たなくても、一番古い約定が前回の最新より新しければ間が抜けている
                    if len(t) and code in last_tick and t["時刻"].min() > last_tick[code]:
                        overflow[code] += 1
                        print(f"{code} 歩み値: {last_tick[code]}〜{t['時刻'].min()} の間を取りこぼした可能性")
                    if len(t):
                        last_tick[code] = max(last_tick.get(code, ""), t["時刻"].max())
                    added[code] += stores[code].add(t)
                except Exception as e:  # 1 回読めなくても止めずに続ける
                    print(f"{code} 歩み値: 読み取り失敗 {e}")
            save_board()
            if time.time() - last_status >= 600:  # 10 分ごとに途中経過（止まっていないかを後から確かめられるように）
                now_t = dt.datetime.now().time()
                in_session = dt.time(9, 5) <= now_t < dt.time(11, 30) or dt.time(12, 35) <= now_t < dt.time(15, 25)
                warn = "★歩み値が 1 件も増えていません（記録できていない可能性）。" if in_session and not any(added.values()) else ""
                print(f"{warn}{dt.datetime.now():%H:%M} 途中経過：板 {n_board} 回、歩み値の追加 "
                      + "、".join(f"{c} {added[c]}" for c in ticks) + "（直近 10 分）")
                added.clear()
                n_board, last_status = 0, time.time()
            every = tick_interval(dt.datetime.now().time())
            time.sleep(max(0.5, every - (time.time() - t0)))
    finally:
        close_book(book)
    print("大引け後なので記録を終了しました")
    completeness(day, overflow)


def completeness(day: str, overflow: dict | None = None) -> None:
    """取りこぼしの点検：板の出来高の増え方と、記録した歩み値の出来高の合計を比べる。"""
    print("\n■ 記録の点検（歩み値の出来高合計 ÷ 板の出来高の増加。100% に近いほど取りこぼしなし）")
    for code in FOCUS:
        code = str(code)
        bp, tp = DATA_DIR / "board" / code / f"{day}.csv", DATA_DIR / "ticks" / code / f"{day}.csv"
        if not bp.exists() or not tp.exists():
            print(f"{code}: 記録なし")
            continue
        b = pd.read_csv(bp)
        t = pd.read_csv(tp, dtype=str)
        t = t[t["約定値"].map(_is_number)]
        vol = pd.to_numeric(b["出来高"], errors="coerce").dropna()
        tv = pd.to_numeric(t["出来高"], errors="coerce").sum()
        # 最初の板の時刻より後の歩み値だけを比べる
        first = str(b["記録時刻"].iloc[0])[:8]
        tv_after = pd.to_numeric(t.loc[t["時刻"] > first, "出来高"], errors="coerce").sum()
        inc = vol.iloc[-1] - vol.iloc[0] if len(vol) > 1 else 0
        ratio = f"{tv_after / inc * 100:.0f}%" if inc > 0 else "—"
        ov = (overflow or {}).get(code, 0)
        ts = pd.to_datetime(day + " " + b["記録時刻"].astype(str), format="mixed", errors="coerce").dropna()
        gap = ts.diff().dt.total_seconds()
        gap = gap[gap < 1800]  # 昼休みの空きは除く
        gs = f"、板の間隔 中央 {gap.median():.1f} 秒・最大 {gap.max():.0f} 秒" if len(gap) else ""
        # 歩み値の最初の約定より前に、板の出来高がすでに増えていたら、その間の歩み値が抜けている（12/11 は午前が丸ごと抜けた）
        if len(t):
            t_first = str(t["時刻"].min())
            bt = b.assign(_v=pd.to_numeric(b["出来高"], errors="coerce")).dropna(subset=["_v"])
            before = bt[bt["記録時刻"].astype(str).str[:8] < t_first]["_v"]
            missing = (before.max() - before.min()) if len(before) else 0
            if missing > 0:
                ratio += f"（★歩み値は {t_first} から。それまでの出来高 {missing:,.0f} 株分が記録にない）"
        print(f"{code}: 板 {len(b)} 回{gs}、歩み値 {len(t)} 件（出来高 {tv:,.0f}）、点検 {ratio}、取りこぼしの疑い {ov} 回")


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 2 and sys.argv[1] == "--check":
        completeness(sys.argv[2])  # 例: python tape_recorder.py --check 20261209
    else:
        main()

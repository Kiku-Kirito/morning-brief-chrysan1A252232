"""マーケットスピード II RSS の表を Excel 経由で読み取る共通処理（Windows 専用）。"""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import pandas as pd

# 検査（sanity_check.py）では環境変数で疑似データの場所に差し替える
DATA_DIR = Path(os.environ.get("TRADER_DATA_DIR") or Path(__file__).parent / "data")

# RssChart / RssChartPast に渡す見出し。RSS 関数マニュアルの項目名と一致させる。
HEADERS = ["日付", "時刻", "始値", "高値", "安値", "終値", "出来高"]

WAIT_SECONDS = 60  # RSS がサーバーからデータを受け取るまでの最大待ち時間


RSS_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "MarketSpeed2" / "Bin" / "rss"


def rss_loaded(app) -> bool:
    """この Excel に楽天 RSS の部品がもう読み込まれているか。"""
    api = app.api
    try:
        funcs = api.RegisteredFunctions
        if funcs and any("marketspeed2" in str(row[0]).lower() for row in funcs):
            return True
    except Exception:
        pass
    try:
        for i in range(1, api.AddIns.Count + 1):
            a = api.AddIns(i)
            if "marketspeed2" in str(a.Name).lower() and str(a.Name).lower().endswith(".xll") and a.IsOpen:
                return True
    except Exception:
        pass
    return False


def ensure_rss(app) -> bool:
    """Excel に楽天 RSS の部品（アドイン）を読み込む。読み込めたら True。

    プログラムから起動した Excel は、登録済みのアドインを自動では読み込まない（12/18：Installed=True でも
    IsOpen=False のままで RssMarket が #NAME? になり、板の記録が午前中ずっと空だった）。そこで毎回、明示的に読み込む。"""
    api = app.api
    if rss_loaded(app):  # すでに読み込み済みなら何もしない（読み込み直すと接続が二重になり、
        return True       # 「rtdsrv の応答がありません」の窓が出て RssChart が返らなくなる：12/18 夜に 3 回）
    ok = False
    for name in ("MarketSpeed2_RSS_64bit.xll", "MarketSpeed2_RSS_32bit.xll"):
        f = RSS_DIR / name
        if f.exists():
            try:
                if api.RegisterXLL(str(f)):
                    ok = True
                    break
            except Exception:
                continue
    xlam = RSS_DIR / "MarketSpeed2_RSS_VBA.xlam"
    if xlam.exists():
        try:
            names = {str(b.name).lower() for b in app.books}
            if xlam.name.lower() not in names:
                api.Workbooks.Open(str(xlam))
        except Exception:
            pass
    if not ok:  # 場所が違うときは、登録済みのアドインを入れ直して読み込ませる
        try:
            for i in range(1, api.AddIns.Count + 1):
                a = api.AddIns(i)
                if "marketspeed2" in str(a.Name).lower() and a.Installed:
                    a.Installed = False
                    a.Installed = True
                    ok = ok or str(a.Name).lower().endswith(".xll")
        except Exception:
            pass
    if not ok:
        print("★ 楽天 RSS の部品（アドイン）を Excel に読み込めませんでした。"
              "Excel の「ファイル」→「オプション」→「アドイン」で MarketSpeed2_RSS にチェックが入っているか見てください", flush=True)
    return ok


# RSS 関数を書いて保存した Excel ファイル。楽天の説明では「ログイン後、RSS 関数を使ったファイルを開くと自動で接続」される
# （各種設定の「RSS 自動接続」）。空のブックに式を書くだけでは接続されず、毎回「接続」を押す必要があった（12/18）。
CONNECT_BOOK = Path(__file__).parent / "rss_connect.xlsx"
CONNECT_FORMULA = '=RssMarket("1306.T","前日終値")'

# ---- 見張り役：Excel に確認の窓（「rtdsrv の応答がありません。再起動しますか」など）が出ると、
# Excel への呼び出しが返ってこなくなり、処理が何時間も止まる（12/14・12/18）。一定時間進まなければ、理由を書いて終了する。
_last_kick = time.time()
_limit = 0.0
_watch_started = False


def kick() -> None:
    """「まだ動いている」を見張り役に知らせる。長い処理の途中で呼ぶ。"""
    global _last_kick
    _last_kick = time.time()


def start_watchdog(limit: float = 300) -> None:
    global _limit, _watch_started
    _limit = limit
    kick()
    if _watch_started:
        return
    _watch_started = True

    def run() -> None:
        while True:
            time.sleep(5)
            if _limit and time.time() - _last_kick > _limit:
                print(f"★ Excel が {_limit / 60:.0f} 分以上応答しません。Excel に確認の窓"
                      "（「リアルタイム データ サーバー … 応答がありません。再起動しますか」など）が出て止まっている可能性があります。"
                      "窓の「はい」を押すか、Excel を閉じてください。この処理はここで終了します", flush=True)
                os._exit(3)

    threading.Thread(target=run, daemon=True).start()


def stop_watchdog() -> None:
    global _limit
    _limit = 0.0


def close_book(book) -> None:
    """new_book() で作ったブックを閉じ、見張り役を止める（このあとの Excel を使わない処理で誤って止めないように）。
    接続用ファイルは開いたままにして、接続を保つ。"""
    try:
        book.close()
    finally:
        stop_watchdog()


def _find_book(name: str):
    import xlwings as xw

    for app in xw.apps:
        for b in app.books:
            if str(b.name).lower() == name.lower():
                return b
    return None


def _make_connect_book() -> None:
    """接続用のファイルを 1 度だけ作る（RSS 関数を 1 つ書いて保存）。"""
    import xlwings as xw

    had_excel = xw.apps.count > 0
    app = xw.apps.active if had_excel else xw.App(visible=True, add_book=False)
    ensure_rss(app)
    book = app.books.add()
    book.sheets[0].range("A1").formula = CONNECT_FORMULA
    book.sheets[0].range("A3").value = "楽天 RSS の自動接続用ファイルです（自動記録が使います。消さないでください）"
    app.display_alerts = False
    book.save(str(CONNECT_BOOK))
    book.close()
    app.display_alerts = True
    if not had_excel:
        app.quit()  # プログラムから起動した Excel ではアドインが普通に読み込まれないので、いったん閉じる


def connect_book(wait: int = 90):
    """接続用ファイルを普通に開いて（ダブルクリックと同じ）RSS を自動接続させ、そのブックを返す。
    すでに開いていればそれを使う。開けなければ None。"""
    if not CONNECT_BOOK.exists():
        _make_connect_book()
    b = _find_book(CONNECT_BOOK.name)
    if b is not None:
        return b
    os.startfile(str(CONNECT_BOOK))  # Windows の普通の開き方。動いている Excel があればそこで開く
    deadline = time.time() + wait
    while time.time() < deadline:
        time.sleep(3)
        kick()
        try:
            b = _find_book(CONNECT_BOOK.name)
            if b is not None:
                return b
        except Exception:
            pass
    return None


def reconnect() -> bool:
    """接続用ファイルを閉じて開き直す。自動接続は「ログイン後にファイルを開いたとき」に働くため、
    ログインが記録の開始（8:50）より遅い日は、開き直さないとつながらない。つながれば True。"""
    try:
        b = _find_book(CONNECT_BOOK.name)
        if b is not None:
            app = b.app
            app.display_alerts = False
            b.close()
            app.display_alerts = True
        nb = connect_book()
        return nb is not None and is_connected(nb, wait=20)
    except Exception as e:
        print(f"接続用ファイルの開き直しに失敗: {e}", flush=True)
        return False


def is_connected(book, wait: int = 30) -> bool:
    """接続用ファイルの RssMarket に数字が入っていれば接続中。"""
    cell = book.sheets[0].range("A1")
    deadline = time.time() + wait
    while True:
        try:
            if cell.formula != CONNECT_FORMULA:
                cell.formula = CONNECT_FORMULA
            if isinstance(cell.value, (int, float)):
                return True
        except Exception:
            pass
        if time.time() >= deadline:
            return False
        time.sleep(2)
        kick()


def new_book():
    """RSS を使う新しいブックを返す。

    1) 接続用ファイルを開いて RSS を自動接続させ、その Excel（＝接続済みの Excel）に新しいブックを足す。
    2) それができなければ従来どおり Excel に新しいブックを作り、アドインを読み込む。
    Excel が固まったときに止まり続けないよう、見張り役も動かす（長い処理では kick() を呼ぶこと）。"""
    import xlwings as xw

    start_watchdog()
    cb = None
    try:
        cb = connect_book()
    except Exception as e:
        print(f"接続用ファイルを開けませんでした（{e}）。従来の方法で続けます", flush=True)
    if cb is not None:
        book = cb.app.books.add()
        ensure_rss(cb.app)
        if is_connected(cb):
            print("楽天 RSS: 接続中（自動接続）", flush=True)
        else:
            print("★ 楽天 RSS が「接続中」になっていません。マーケットスピード II にログインし、"
                  "Excel の「マーケットスピード II」タブで「接続」を押してください", flush=True)
    else:
        book = xw.Book()
        ensure_rss(book.app)
    kick()
    time.sleep(2)  # 読み込んだ直後は関数がまだ使えないことがある
    return book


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
        kick()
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

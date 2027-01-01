"""J-Quants の有料プランをやめたあとに、毎日の運用で使うデータを無料で集める（読み取りだけ。発注はしません）。

12/11 Rihito「楽天と無料データに切り替える。利益が安定したらまた契約すればいい」。
  決算発表の予定日:
    - J-Quants 無料プランの /equities/earnings-calendar（3 月・9 月決算の会社、翌営業日の分。19 時ごろ更新）
    - JPX の「決算発表予定日」ページの Excel（それ以外の決算月の会社。月に 1 回ほど更新）
    → data/free/earnings_calendar.csv（Date, Code, source）に足していく。決算の反応日の除外に使う
  大口の空売りの報告:
    - JPX「空売りの残高に関する情報」の毎日の Excel（YYYYMMDD_Short_Positions.xls、17 時ごろ公表）
    → data/free/short_positions/YYYYMMDD.csv（J-Quants と同じ列名に直す）。買わない銘柄リストに使う
  日足・信用残・TOPIX（1306）は、tape_recorder が大引け後に楽天の RSS で記録する（data/eod）。

使い方:
    python free_data.py all          # 上の全部（run_daily が毎日実行）
    python free_data.py probe        # 取ってきたファイルの先頭を表示（列の形を確かめる用）
"""

from __future__ import annotations

import datetime as dt
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import pandas as pd

from rss import DATA_DIR

FREE = DATA_DIR / "free"
CAL = FREE / "earnings_calendar.csv"
UA = {"User-Agent": "Mozilla/5.0 (research script)"}
JPX_EARN = "https://www.jpx.co.jp/listing/event-schedules/financial-announcement/index.html"
JPX_SHORT = "https://www.jpx.co.jp/markets/public/short-selling/index.html"


def _code4(c) -> str:
    c = str(c).strip().split(".")[0]
    return c[:4] if len(c) == 5 and c.endswith("0") else c


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def _links(page: str, pattern: str) -> list[str]:
    html = _get(page).decode("utf-8", "ignore")
    hrefs = re.findall(r'href="([^"]+)"', html)
    return sorted({urllib.parse.urljoin(page, h) for h in hrefs if re.search(pattern, h)})


def _add_calendar(rows: pd.DataFrame, source: str) -> int:
    if rows.empty:
        return 0
    rows = rows.assign(source=source)[["Date", "Code", "source"]]
    rows = rows[rows["Date"].astype(str).str.match(r"\d{4}-\d{2}-\d{2}")]
    old = pd.read_csv(CAL, dtype=str) if CAL.exists() else pd.DataFrame(columns=["Date", "Code", "source"])
    new = pd.concat([old, rows.astype(str)]).drop_duplicates(["Date", "Code"], keep="first")
    FREE.mkdir(parents=True, exist_ok=True)
    new.sort_values(["Date", "Code"]).to_csv(CAL, index=False, encoding="utf-8")
    return len(new) - len(old)


def earnings_jquants_free() -> None:
    """J-Quants 無料プランで取れる、翌営業日の決算発表予定（3 月・9 月決算の会社）。"""
    try:
        import jquants_fetch as jq

        rows = pd.DataFrame(jq.get("/equities/earnings-calendar"))
    except (Exception, SystemExit) as e:
        print(f"★ J-Quants（無料）の決算予定が取れませんでした: {e}")
        return
    if rows.empty:
        print("決算予定（J-Quants 無料）: 翌営業日の予定なし")
        return
    rows = rows.assign(Code=rows["Code"].map(_code4))
    n = _add_calendar(rows[rows["Date"] != ""], "jquants_free")
    print(f"決算予定（J-Quants 無料、3・9 月決算）: {len(rows)} 件を確認、新しく {n} 件")


def _find_header(raw: pd.DataFrame, must: str) -> int | None:
    for i in range(min(30, len(raw))):
        if any(must in str(v) for v in raw.iloc[i].tolist()):
            return i
    return None


def _col(cols: list[str], *keys: str) -> str | None:
    for k in keys:
        for c in cols:
            if k in str(c).replace("\n", "").replace(" ", ""):
                return c
    return None


def earnings_jpx() -> None:
    """JPX の決算発表予定日の Excel（3・9 月以外の決算月の会社）。列名は見出しの行を探して当てる。"""
    try:
        links = _links(JPX_EARN, r"kessan.*\.xlsx?$")
    except Exception as e:
        print(f"★ JPX の決算予定のページが読めませんでした: {e}")
        return
    folder = FREE / "jpx_kessan"
    folder.mkdir(parents=True, exist_ok=True)
    total = 0
    for url in links:
        path = folder / url.rsplit("/", 1)[-1]
        try:
            path.write_bytes(_get(url))
            raw = pd.read_excel(path, header=None, dtype=str)
            h = _find_header(raw, "コード")
            if h is None:
                print(f"★ {path.name}: 見出しの行（コード）が見つかりません。python free_data.py probe で形を確かめてください")
                continue
            df = raw.iloc[h + 1:].copy()
            df.columns = [str(c) for c in raw.iloc[h]]
            cc, dc = _col(list(df.columns), "コード"), _col(list(df.columns), "発表予定日", "予定日", "発表日")
            if not cc or not dc:
                print(f"★ {path.name}: コードか日付の列が見つかりません（列: {list(df.columns)[:8]}）")
                continue
            d = pd.to_datetime(df[dc], errors="coerce")
            rows = pd.DataFrame({"Date": d.dt.strftime("%Y-%m-%d"), "Code": df[cc].map(_code4)}).dropna()
            total += _add_calendar(rows, "jpx_excel")
        except Exception as e:
            print(f"★ {path.name}: 読めませんでした {e}")
    print(f"決算予定（JPX の Excel {len(links)} ファイル）: 新しく {total} 件")


SHORT_COLS = {  # JPX の列名の手がかり → J-Quants と同じ列名
    "CalcDate": ("計算年月日", "計算日"),
    "Code": ("銘柄コード", "コード"),
    "SSName": ("商号・名称・氏名", "空売り者", "氏名又は名称"),
    "DICName": ("委託者", "投資一任"),
    "FundName": ("信託財産", "運用財産", "ファンド"),
    "ShrtPosToSO": ("空売り残高割合", "残高割合"),
    "ShrtPosShares": ("空売り残高数量",),
    "PrevRptDate": ("直近計算年月日",),
    "PrevRptRatio": ("直近空売り残高割合", "直近残高割合"),
}


def short_positions(days: int = 10) -> None:
    """JPX の大口の空売りの報告（毎日の Excel）。新しい日の分だけ取り、J-Quants と同じ列名で保存する。"""
    try:
        links = _links(JPX_SHORT, r"\d{8}_Short_Positions\.xlsx?$")
    except Exception as e:
        print(f"★ JPX の空売りのページが読めませんでした: {e}")
        return
    raw_dir, out_dir = FREE / "jpx_shorts_raw", FREE / "short_positions"
    raw_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)
    got = 0
    for url in sorted(links)[-days:]:
        name = url.rsplit("/", 1)[-1]
        ymd = name[:8]
        out = out_dir / f"{ymd}.csv"
        if out.exists():
            continue
        path = raw_dir / name
        try:
            path.write_bytes(_get(url))
            raw = pd.read_excel(path, header=None, dtype=str)
            h = _find_header(raw, "コード")
            if h is None:
                print(f"★ {name}: 見出しの行が見つかりません。python free_data.py probe で形を確かめてください")
                continue
            # 見出しが 2 行に分かれていることがあるので、すぐ下の行もつなげて列名にする
            head = [f"{a}{'' if str(b) == 'nan' else b}" for a, b in zip(raw.iloc[h].tolist(), raw.iloc[h + 1].tolist())]
            df = raw.iloc[h + 1:].copy()
            df.columns = head
            norm = {}
            for k, keys in SHORT_COLS.items():
                c = _col(head, *keys)
                if k == "PrevRptRatio" and c == _col(head, *SHORT_COLS["ShrtPosToSO"]):
                    c = None
                norm[k] = df[c] if c else ""
            n = pd.DataFrame(norm)
            n = n[n["Code"].astype(str).str.match(r"^\d{3}[0-9A-Z]")]
            n["Code"] = n["Code"].map(_code4)
            n.insert(0, "DiscDate", f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}")
            # 割合は J-Quants と同じ「比率」（0.0052 = 0.52%）にそろえる。% 表記や 0.52 のような値なら 100 で割る
            for k in ("ShrtPosToSO", "PrevRptRatio"):
                v = pd.to_numeric(n[k].astype(str).str.replace("%", "").str.strip(), errors="coerce")
                if v.notna().any() and (n[k].astype(str).str.contains("%").any() or v.median() > 0.05):
                    v = v / 100
                n[k] = v
            for k in ("CalcDate", "PrevRptDate"):
                n[k] = pd.to_datetime(n[k], errors="coerce").dt.strftime("%Y-%m-%d")
            n.to_csv(out, index=False, encoding="utf-8")
            got += 1
            print(f"空売りの報告 {ymd}: {len(n)} 件")
        except Exception as e:
            print(f"★ {name}: 読めませんでした {e}")
    print(f"空売りの報告（JPX）: 新しく {got} 日分")


def _need_excel_parts() -> bool:
    missing = []
    for mod in ("xlrd", "openpyxl"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        print(f"★ Excel を読む部品がありません: {' '.join(missing)}。PowerShell で  python -m pip install {' '.join(missing)}  を実行してください")
    return not missing


def probe() -> None:
    for folder in (FREE / "jpx_kessan", FREE / "jpx_shorts_raw"):
        for p in sorted(folder.glob("*.xls*"))[-2:]:
            print(f"\n===== {p.name} =====")
            print(pd.read_excel(p, header=None, dtype=str).head(12).to_string())
    for p in sorted((FREE / "short_positions").glob("*.csv"))[-1:]:
        print(f"\n===== {p.name}（変換後）=====")
        print(pd.read_csv(p, dtype=str).head(5).to_string())
    if CAL.exists():
        c = pd.read_csv(CAL, dtype=str)
        print(f"\n決算予定の記録: {len(c)} 件（{c['Date'].min()}〜{c['Date'].max()}）")
        print(c.groupby("source").size().to_string())


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"
    print(f"■ 無料データの取得（{dt.datetime.now():%Y-%m-%d %H:%M}）")
    _need_excel_parts()
    if cmd in ("all", "earnings"):
        earnings_jquants_free()
        earnings_jpx()
    if cmd in ("all", "shorts"):
        short_positions()
    if cmd == "probe":
        probe()


if __name__ == "__main__":
    main()

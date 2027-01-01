"""J-Quants（JPX 公式データ）から過去データをまとめて取り込む（読み取り専用。発注とは無関係）。

APIキーは、パソコンの環境変数 JQUANTS_API_KEY からだけ読む（ファイルには絶対に書かない）。
APIキーは J-Quants にログイン → ダッシュボードで発行できる。

取り込むもの（data/jq/ の下。途中で止まっても、もう一度実行すれば続きから再開する）:
    calendar   取引所の営業日カレンダー
    master     銘柄一覧（業種つき）。毎月 1 日時点を取るので、途中で上場廃止になった銘柄も残る（生き残りの偏りを防ぐ）
    daily      全銘柄の日足（分割などを調整した値段）。1 営業日 = 1 回の問い合わせで全銘柄
    fill       Excel が使えない日のつなぎ：data/daily と data/screen の続きを J-Quants の日足で足す
    build      日足を銘柄ごとのファイルに並べ替える → data/jq_daily/<コード>.csv（他のツールと同じ形式）
    minute     1 分足（アドオン契約が必要）。既定は対象銘柄＋選別銘柄だけ。→ data/jq_min1/<コード>.csv
    margin     信用取引残高（Standard 以上）。毎週／毎日の全銘柄 → data/jq/margin/
    extras     まとめ取り（CSV 一括）: 決算発表日・決算の数字（予想含む）・投資部門別売買（海外勢・個人）・
               TOPIX・空売り残高報告・日々の信用・配当・指標 → data/jq/bulk/
    ticks      ティック（約定 1 件ずつ、2 年分）。全銘柄の巨大なファイルを 1 日ずつ落とし、集中銘柄だけ残す
               → data/jq_ticks/<コード>/YYYYMMDD.csv

使い方（PowerShell）:
    $env:JQUANTS_API_KEY = "（ダッシュボードのAPIキー）"   ← その画面の中だけで有効。保存されない
    python jquants_fetch.py calendar
    python jquants_fetch.py master --years 10
    python jquants_fetch.py daily --years 10
    python jquants_fetch.py build
    python jquants_fetch.py minute --years 2
    python jquants_fetch.py margin --years 10
    python jquants_fetch.py all --years 10        # 上を全部順に（minute はアドオンがなければ飛ばす）

その後の検証:
    python daily_lab.py --dir jq_daily
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd

from rss import DATA_DIR

BASE = "https://api.jquants.com/v2"
JQ = DATA_DIR / "jq"
RPM = 55  # 1 分あたりの問い合わせ数（Light 60 / Standard 120。余裕を見て少なめ）
_last = [0.0]


def api_key() -> str:
    k = os.environ.get("JQUANTS_API_KEY", "").strip()
    if not k and sys.platform == "win32":
        # setx で保存した値は、すでに開いている画面には届かないので、Windows の保存場所から直接読む
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as reg:
                k = str(winreg.QueryValueEx(reg, "JQUANTS_API_KEY")[0]).strip()
        except OSError:
            k = ""
    if not k:
        sys.exit("環境変数 JQUANTS_API_KEY が設定されていません。\n"
                 "PowerShell で  $env:JQUANTS_API_KEY = \"（APIキー）\"  を実行してから、同じ画面で動かしてください。")
    return k


def get(path: str, **params) -> list[dict]:
    """1 つの問い合わせを、ページが続く限りすべて取る。"""
    out, key = [], api_key()
    params = {k: v for k, v in params.items() if v is not None}
    while True:
        wait = 60 / RPM - (time.time() - _last[0])
        if wait > 0:
            time.sleep(wait)
        url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
        req = urllib.request.Request(url, headers={"x-api-key": key, "Accept-Encoding": "gzip"})
        for attempt in range(5):
            try:
                _last[0] = time.time()
                with urllib.request.urlopen(req, timeout=120) as r:
                    raw = r.read()
                    if r.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                body = json.loads(raw)
                break
            except urllib.error.HTTPError as e:
                if e.code == 400:
                    msg = e.read().decode("utf-8", "ignore")[:300]
                    raise SystemExit(f"問い合わせの条件が受け付けられませんでした（400）: {msg}")
                if e.code in (401, 403):
                    msg = e.read().decode("utf-8", "ignore")[:300]
                    raise SystemExit(f"使えないデータです（{e.code}）。APIキーかプランを確かめてください: {msg}")
                if e.code == 429 or e.code >= 500:
                    time.sleep(10 * (attempt + 1))
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                time.sleep(10 * (attempt + 1))
        else:
            raise SystemExit(f"何度試しても取得できませんでした: {path} {params}")
        out += body.get("data", [])
        if "pagination_key" not in body:
            return out
        params["pagination_key"] = body["pagination_key"]


def ymd(d) -> str:
    return pd.Timestamp(d).strftime("%Y%m%d")


def code4(c: str) -> str:
    """J-Quants の 5 桁コード（72030、285A0）を、ふだんの 4 桁（7203、285A）にする。"""
    c = str(c)
    return c[:4] if len(c) == 5 and c.endswith("0") else c


def business_days(years: float) -> list[pd.Timestamp]:
    path = JQ / "calendar.csv"
    start = pd.Timestamp.today().normalize() - pd.DateOffset(years=years) + pd.Timedelta(days=1)
    if not path.exists() or pd.to_datetime(pd.read_csv(path, dtype=str)["Date"]).min() > start + pd.Timedelta(days=7):
        cmd_calendar(years)  # ない、または短い期間で作ったものなら作り直す
    cal = pd.read_csv(path, dtype=str)
    # 1=営業日、2=半日立会。3 は「祝日取引（先物だけ）」で株は休み（2022-09 から）
    days = pd.to_datetime(cal.loc[cal["HolDiv"].isin(["1", "2"]), "Date"])
    return [d for d in days if start <= d < pd.Timestamp.today().normalize()]


def cmd_calendar(years: float) -> None:
    JQ.mkdir(parents=True, exist_ok=True)
    # 契約の範囲（Standard なら今日から 10 年前まで）を超えると 400 になるので、1 日内側から
    start = pd.Timestamp.today().normalize() - pd.DateOffset(years=years) + pd.Timedelta(days=1)
    rows = get("/markets/calendar", **{"from": ymd(start), "to": ymd(pd.Timestamp.today() + pd.Timedelta(days=60))})
    pd.DataFrame(rows).to_csv(JQ / "calendar.csv", index=False, encoding="utf-8")
    print(f"営業日カレンダー: {len(rows)} 日")


def cmd_master(years: float) -> None:
    folder = JQ / "master"
    folder.mkdir(parents=True, exist_ok=True)
    months = pd.date_range(pd.Timestamp.today().normalize() - pd.DateOffset(years=years) + pd.Timedelta(days=1),
                           pd.Timestamp.today(), freq="MS")
    for m in list(months) + [pd.Timestamp.today().normalize()]:
        path = folder / f"{ymd(m)}.csv"
        if path.exists():
            continue
        pd.DataFrame(get("/equities/master", date=ymd(m))).to_csv(path, index=False, encoding="utf-8")
        print(f"銘柄一覧 {m:%Y-%m-%d}")
    # 期間中に一度でも上場していた銘柄の一覧（最後に載っていた時点の業種・市場）
    allm = pd.concat([pd.read_csv(p, dtype=str) for p in sorted(folder.glob("*.csv"))], ignore_index=True)
    allm = allm.sort_values("Date").drop_duplicates("Code", keep="last")
    allm["code"] = allm["Code"].map(code4)
    allm.to_csv(JQ / "issues.csv", index=False, encoding="utf-8")
    print(f"期間中の銘柄: {len(allm)}（上場廃止を含む）")


def cmd_daily(years: float) -> None:
    folder = JQ / "daily_by_date"
    folder.mkdir(parents=True, exist_ok=True)
    days = business_days(years)
    todo = [d for d in days if not (folder / f"{ymd(d)}.csv.gz").exists()]
    print(f"日足: {len(days)} 営業日のうち {len(todo)} 日分を取得します（1 日 1 回、約 {len(todo) / RPM:.0f} 分）")
    for i, d in enumerate(todo, 1):
        rows = get("/equities/bars/daily", date=ymd(d))
        pd.DataFrame(rows).to_csv(folder / f"{ymd(d)}.csv.gz", index=False, encoding="utf-8", compression="gzip")
        if i % 50 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)}  {d:%Y-%m-%d}  {len(rows)} 銘柄")


def cmd_daily_bulk(years: float) -> None:
    """日足を月ごとの一括ファイル（全銘柄）で取る。1 日ずつ問い合わせるより何十倍も速い。"""
    files = bulk_files("/equities/bars/daily", years)
    todo = [f for f in files if not ((JQ / "bulk" / f["Key"]).exists()
                                     and (JQ / "bulk" / f["Key"]).stat().st_size == f.get("Size", -1))]
    print(f"日足（一括）: {len(files)} ファイルのうち {len(todo)} を取得")
    for i, f in enumerate(todo, 1):
        dest = JQ / "bulk" / f["Key"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        _download(f["Key"], dest)
        if i % 10 == 0 or i == len(todo):
            print(f"  {i}/{len(todo)} {f['Key'].split('/')[-1]}")


def cmd_build() -> None:
    """日付ごとのファイルを、銘柄ごとのファイル（他のツールと同じ列名）に並べ替える。調整後の値段を使う。"""
    files = sorted((JQ / "daily_by_date").glob("*.csv.gz")) + sorted((JQ / "bulk" / "equities" / "bars" / "daily").rglob("*.csv.gz"))
    if not files:
        sys.exit("先に daily を実行してください")
    cols = ["Date", "Code", "AdjO", "AdjH", "AdjL", "AdjC", "AdjVo"]
    parts = []
    for f in files:
        try:
            parts.append(pd.read_csv(f, dtype=str, usecols=lambda c: c in cols))
        except pd.errors.EmptyDataError:  # 休日などで中身が空のファイルは飛ばす
            continue
    df = pd.concat(parts, ignore_index=True)
    df = df.dropna(subset=["AdjO", "AdjH", "AdjL", "AdjC"])  # 売買のなかった日は除く
    issues = JQ / "issues.csv"
    if issues.exists():  # ETF・REIT など（業種コード 9999）を除き、普通の株だけにする
        iss = pd.read_csv(issues, dtype=str)
        stocks = set(iss.loc[iss["S33"].fillna("9999") != "9999", "Code"])
        df = df[df["Code"].isin(stocks)]
    out = DATA_DIR / "jq_daily"
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for code, g in df.groupby("Code"):
        g = g.sort_values("Date").drop_duplicates("Date", keep="last")
        pd.DataFrame({"日付": g["Date"].str.replace("-", "/"), "時刻": "", "始値": g["AdjO"], "高値": g["AdjH"],
                      "安値": g["AdjL"], "終値": g["AdjC"], "出来高": g["AdjVo"]}).to_csv(
            out / f"{code4(code)}.csv", index=False, encoding="utf-8")
        n += 1
    print(f"銘柄ごとの日足: {n} 銘柄 → data/jq_daily（{df['Date'].min()}〜{df['Date'].max()}）")


def minute_codes(all_codes: bool) -> list[str]:
    if all_codes:
        return sorted(pd.read_csv(JQ / "issues.csv", dtype=str)["code"])
    from config import SCREEN_CSV, SYMBOLS

    codes = {s.split(".")[0] for s in SYMBOLS}
    if SCREEN_CSV.exists():
        codes |= set(pd.read_csv(SCREEN_CSV, dtype=str)["code"].str.strip())
    return sorted(codes)


def cmd_minute(years: float, all_codes: bool) -> None:
    out = DATA_DIR / "jq_min1"
    out.mkdir(parents=True, exist_ok=True)
    start = pd.Timestamp.today() - pd.DateOffset(years=years)
    codes = minute_codes(all_codes)
    print(f"1 分足: {len(codes)} 銘柄（取得済みは飛ばします）")
    for i, c in enumerate(codes, 1):
        path = out / f"{c}.csv"
        if path.exists():
            continue
        try:
            rows = get("/equities/bars/minute", code=c, **{"from": ymd(start), "to": ymd(pd.Timestamp.today())})
        except SystemExit as e:
            print(f"1 分足を取れませんでした（分足のアドオン契約が必要です）: {e}")
            return
        if not rows:
            continue
        m = pd.DataFrame(rows).sort_values(["Date", "Time"]).drop_duplicates(["Date", "Time"], keep="last")
        # 他のツールと同じ形式。注意: 分足は分割の調整がされていない値段
        pd.DataFrame({"日付": m["Date"].str.replace("-", "/"), "時刻": m["Time"], "始値": m["O"], "高値": m["H"],
                      "安値": m["L"], "終値": m["C"], "出来高": m["Vo"]}).to_csv(path, index=False, encoding="utf-8")
        print(f"  {i}/{len(codes)} {c}: {len(m)} 本")


def cmd_margin(years: float) -> None:
    folder = JQ / "margin"
    folder.mkdir(parents=True, exist_ok=True)
    days = business_days(years)
    # 2026-09-25 より前は週 1 回（週の最終営業日）、それ以降は毎営業日
    s = pd.Series(days, index=days)
    weekly = s.groupby(s.index.to_period("W")).max().tolist()
    targets = sorted({d for d in weekly if d < pd.Timestamp("2026-09-25")} | {d for d in days if d >= pd.Timestamp("2026-09-25")})
    todo = [d for d in targets if not (folder / f"{ymd(d)}.csv").exists()]
    print(f"信用残: {len(todo)} 日分を取得します")
    for i, d in enumerate(todo, 1):
        try:
            rows = get("/markets/margin-interest", date=ymd(d))
        except SystemExit as e:
            print(f"信用残を取れませんでした（Standard 以上が必要な可能性）: {e}")
            return
        pd.DataFrame(rows).to_csv(folder / f"{ymd(d)}.csv", index=False, encoding="utf-8")
        if i % 50 == 0:
            print(f"  {i}/{len(todo)} {d:%Y-%m-%d}")


# Standard で使えるのを 12/10 に確認したもの（配当・財務詳細・売買内訳・先物は上のプランが必要）
EXTRAS = ["/fins/earnings-date", "/fins/summary", "/equities/investor-types", "/indices/bars/daily/topix",
          "/indices/bars/daily", "/markets/short-sale-report", "/markets/short-ratio", "/markets/margin-alert",
          "/markets/margin-interest", "/equities/valuation"]


def _download(key: str, dest) -> None:
    """一括ファイルの署名付き URL（5 分で失効）をもらって、すぐ保存する。"""
    url = get_one("/bulk/get", key=key)["url"]
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(url, timeout=600) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    tmp.replace(dest)


def get_one(path: str, **params) -> dict:
    """ページのない問い合わせ（bulk/get など）。"""
    wait = 60 / RPM - (time.time() - _last[0])
    if wait > 0:
        time.sleep(wait)
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"x-api-key": api_key()})
    _last[0] = time.time()
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def bulk_files(endpoint: str, years: float) -> list[dict]:
    start = pd.Timestamp.today() - pd.DateOffset(years=years)
    try:
        return get("/bulk/list", endpoint=endpoint, **{"from": ymd(start), "to": ymd(pd.Timestamp.today())})
    except SystemExit as e:
        print(f"{endpoint}: 使えませんでした（プラン外の可能性）: {e}")
        return []


def cmd_extras(years: float) -> None:
    for ep in EXTRAS:
        files = bulk_files(ep, years)
        n = 0
        for f in files:
            dest = JQ / "bulk" / f["Key"]
            if dest.exists() and dest.stat().st_size == f.get("Size", -1):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            _download(f["Key"], dest)
            n += 1
        print(f"{ep}: {len(files)} ファイル（新しく {n}）")


def cmd_recent(days: int = 30) -> None:
    """毎日の自動実行用：直近の日足・信用残・空売りの報告だけを足す（買わない銘柄リストの材料）。"""
    cal = JQ / "calendar.csv"
    if not cal.exists() or pd.to_datetime(pd.read_csv(cal, dtype=str)["Date"]).max() < pd.Timestamp.today() + pd.Timedelta(days=7):
        cmd_calendar(10)
    bdays = business_days(10)[-days:]
    for name, path, folder, param in [("日足", "/equities/bars/daily", JQ / "daily_by_date", "date"),
                                      ("信用残", "/markets/margin-interest", JQ / "margin", "date"),
                                      ("空売りの報告", "/markets/short-sale-report", JQ / "short_report_by_date", "disc_date")]:
        folder.mkdir(parents=True, exist_ok=True)
        ext = ".csv.gz" if folder.name == "daily_by_date" else ".csv"
        todo = [d for d in bdays if not (folder / f"{ymd(d)}{ext}").exists()]
        for d in todo:
            rows = get(path, **{param: ymd(d)})
            if not rows and folder.name == "daily_by_date":
                print(f"  {name}: {ymd(d)} はまだ空（あとで取り直します）")
                continue  # 空のファイルを残すと二度と取り直さないので保存しない
            pd.DataFrame(rows).to_csv(folder / f"{ymd(d)}{ext}", index=False, encoding="utf-8",
                                      compression="gzip" if ext.endswith(".gz") else None)
        print(f"{name}: {len(todo)} 日分を追加（直近 {days} 営業日）")


def cmd_fill() -> None:
    """Excel（RSS）が使えない日のつなぎ：data/daily と data/screen の日足の続きを J-Quants の日足で足す。

    値段の基準がずれないように、次の 2 つを満たす銘柄だけ足す（満たさない銘柄は ★ を出して足さない）。
      1. 手元の最後の日の終値が、J-Quants の同じ日の「調整前の終値」と 0.3% 以内で一致する
      2. 足す期間に株式分割など（調整係数が 1 以外）がない
    足すのは調整前の値段。あとで Excel が直ると、RSS の直近 10 日分で上書きされる（RSS が優先）。
    """
    from rss import append_csv

    folder = JQ / "daily_by_date"
    files = sorted(folder.glob("*.csv.gz"))[-40:]
    if not files:
        print("★ J-Quants の日付ごとの日足がありません（jquants_fetch.py recent を先に実行）")
        return
    cols = ["Date", "Code", "O", "H", "L", "C", "Vo", "AdjFactor"]
    parts = []
    for f in files:
        try:
            parts.append(pd.read_csv(f, dtype=str, usecols=lambda c: c in cols))
        except pd.errors.EmptyDataError:
            continue
    jq = pd.concat(parts, ignore_index=True)
    jq["code"] = jq["Code"].map(code4)
    jq["Date"] = pd.to_datetime(jq["Date"])
    for c in ["O", "H", "L", "C", "Vo"]:
        jq[c] = pd.to_numeric(jq[c], errors="coerce")
    jq["AdjFactor"] = pd.to_numeric(jq.get("AdjFactor", 1), errors="coerce").fillna(1)
    jq = jq.dropna(subset=["O", "H", "L", "C"]).drop_duplicates(["code", "Date"], keep="last")
    by_code = {c: g.set_index("Date").sort_index() for c, g in jq.groupby("code")}
    last_jq = jq["Date"].max()
    for kind in ("daily", "screen"):
        d = DATA_DIR / kind
        if not d.exists():
            continue
        added = up_to_date = 0
        bad = []
        for path in sorted(d.glob("*.csv")):
            code = path.stem
            old = pd.read_csv(path, dtype=str)
            if "日付" not in old.columns or "終値" not in old.columns or old.empty:
                continue
            dates = pd.to_datetime(old["日付"].astype(str).str.replace("/", "-").str[:10], errors="coerce")
            close = pd.to_numeric(old["終値"], errors="coerce")
            ok = dates.notna() & close.notna()
            if not ok.any():
                continue
            last_date = dates[ok].max()
            last_close = float(close[ok][dates[ok] == last_date].iloc[-1])
            if last_date >= last_jq:
                up_to_date += 1
                continue
            g = by_code.get(code)
            if g is None or last_date not in g.index:
                bad.append(f"{code}(J-Quants に {last_date:%m/%d} の値がない)")
                continue
            ref = float(g.loc[last_date, "C"])
            if abs(ref / last_close - 1) > 0.003:
                bad.append(f"{code}(終値が合わない 手元{last_close:g} / J-Quants{ref:g})")
                continue
            new = g[g.index > last_date]
            if (new["AdjFactor"] != 1).any():
                bad.append(f"{code}(期間中に分割など。Excel が直ってから取り直す)")
                continue
            rows = pd.DataFrame({"日付": new.index.strftime("%Y/%m/%d"), "時刻": "", "始値": new["O"].values,
                                 "高値": new["H"].values, "安値": new["L"].values, "終値": new["C"].values,
                                 "出来高": new["Vo"].values, "出所": "J-Quants"})
            added += append_csv(path, rows, keys=("日付",))
        print(f"{kind}: J-Quants で {added} 本を足しました（最新 {up_to_date} 銘柄はそのまま、最終日 {last_jq:%Y-%m-%d}）")
        for b in bad:
            print(f"★ {kind}: {b}")


def cmd_ticks(years: float, codes: list[str]) -> None:
    """全銘柄のティックファイルを 1 つずつ落とし、指定銘柄だけ残して元は消す（容量を食わないため）。"""
    want = {c if len(c) == 5 else c + "0" for c in codes}
    files = sorted(bulk_files("/equities/trades", min(years, 2)), key=lambda f: f["Key"])
    out = DATA_DIR / "jq_ticks"
    done_path = out / "_done.txt"
    out.mkdir(parents=True, exist_ok=True)
    done = set(done_path.read_text().split()) if done_path.exists() else set()
    todo = [f for f in files if f["Key"] not in done]
    print(f"ティック: {len(files)} ファイルのうち {len(todo)} を処理（{', '.join(sorted(codes))} だけ残す）")
    for i, f in enumerate(todo, 1):
        tmp = JQ / "tmp_trades.csv.gz"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        _download(f["Key"], tmp)
        kept = 0
        for chunk in pd.read_csv(tmp, dtype=str, chunksize=1_000_000):
            sub = chunk[chunk["Code"].isin(want)]
            for (code, day), g in sub.groupby(["Code", "Date"]):
                path = out / code4(code) / f"{day.replace('-', '')}.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                g.to_csv(path, mode="a", header=not path.exists(), index=False, encoding="utf-8")
                kept += len(g)
        tmp.unlink()
        with open(done_path, "a") as fh:
            fh.write(f["Key"] + "\n")
        print(f"  {i}/{len(todo)} {f['Key'].split('/')[-1]}: {kept:,} 件")


def main() -> None:
    global RPM
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["calendar", "master", "daily", "build", "minute", "margin", "extras", "ticks", "recent", "fill", "all"])
    ap.add_argument("--codes", default="8035,6323,5803,9984", help="ticks で残す銘柄（カンマ区切り）")
    ap.add_argument("--years", type=float, default=10)
    ap.add_argument("--all-codes", action="store_true", help="1 分足を全銘柄で取る（量が多い）")
    ap.add_argument("--bulk", action="store_true", help="daily を月ごとの一括ファイルで取る（速い）")
    ap.add_argument("--rpm", type=int, default=RPM, help="1 分あたりの問い合わせ数（Standard なら 110 まで上げてよい）")
    a = ap.parse_args()
    RPM = a.rpm
    c = a.command
    if c == "recent":
        cmd_recent()
        return
    if c == "fill":  # Excel が使えない日のつなぎ
        cmd_recent()
        cmd_fill()
        return
    if c in ("calendar", "all"):
        cmd_calendar(a.years)
    if c in ("master", "all"):
        cmd_master(a.years)
    if c in ("daily", "all"):
        cmd_daily_bulk(a.years) if (a.bulk or c == "all") else cmd_daily(a.years)
    if c in ("build", "all"):
        cmd_build()
    if c in ("margin", "all"):
        cmd_margin(a.years)
    if c == "minute" or (c == "all"):
        cmd_minute(min(a.years, 2), a.all_codes)
    if c in ("extras", "all"):
        cmd_extras(a.years)
    if c == "ticks":  # 量が多いので all には入れない
        cmd_ticks(a.years, a.codes.split(","))


if __name__ == "__main__":
    main()

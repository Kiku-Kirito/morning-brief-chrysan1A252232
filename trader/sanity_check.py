"""検証の計算違いを防ぐための検査（発注はしません）。

儲かる仕組みが入っていないランダムな疑似データで、すべての手法を動かす。
未来の情報が混ざっていなければ、手数料と滑りの分だけ負けるはず（PF は 1 前後か下）。
PF が LIMIT を超えた手法があれば、計算に未来の情報が混ざっている疑いがあるので「不合格」と出す。

新しい手法を足したら、成績を見る前に必ずこれを通す:
    python sanity_check.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

LIMIT = 1.15
MIN_TRADES = 100


def make_data(root: Path, seed: int = 0) -> None:
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2014-01-01", "2026-11-30")
    (root / "us").mkdir(parents=True)
    for n in ["SP500", "NASDAQ", "SOX", "USDJPY", "VIX", "NIKKEI", "NIKKEI_FUT", "US10Y", "COPPER", "OIL", "NVDA", "MU", "BANKS"]:
        base = 20 if n == "VIX" else 1000
        close = base * np.exp(np.cumsum(rng.normal(0, 0.015, len(days))))
        if n == "VIX":
            close = np.clip(18 + np.cumsum(rng.normal(0, 0.8, len(days))) * 0.1, 10, 60)
        pd.DataFrame({"open": close, "high": close, "low": close, "close": close}, index=days.rename("date")).to_csv(root / "us" / f"{n}.csv")
    cols = ["日付", "時刻", "始値", "高値", "安値", "終値", "出来高"]
    for folder, n_codes in (("daily", 12), ("screen", 40)):
        (root / folder).mkdir()
        for k in range(n_codes):
            n = len(days)
            o, c = np.empty(n), np.empty(n)
            p = 3000.0
            for i in range(n):
                o[i] = p * np.exp(rng.normal(0, 0.012))
                c[i] = o[i] * np.exp(rng.normal(0, 0.018))
                p = c[i]
            hi = np.maximum(o, c) * np.exp(abs(rng.normal(0, 0.008, n)))
            lo = np.minimum(o, c) * np.exp(-abs(rng.normal(0, 0.008, n)))
            vol = rng.lognormal(12, 0.7, n).astype(int)
            pd.DataFrame(dict(zip(cols, [days.strftime("%Y/%m/%d"), "", o, hi, lo, c, vol]))).to_csv(root / folder / f"{1000 + k}.csv", index=False)
    (root / "minute").mkdir()
    (root / "min5").mkdir()
    mdays = days[-80:]
    for k in range(8):
        rows, p = [], 3000.0
        for d in mdays:
            times = list(pd.date_range(d + pd.Timedelta("9h"), d + pd.Timedelta("11h29m"), freq="1min")) + \
                list(pd.date_range(d + pd.Timedelta("12h30m"), d + pd.Timedelta("15h29m"), freq="1min"))
            p *= np.exp(rng.normal(0, 0.012))
            for t in times:
                o = p
                p *= np.exp(rng.normal(0, 0.0012))
                rows.append((t, o, max(o, p) * np.exp(abs(rng.normal(0, 0.0004))), min(o, p) * np.exp(-abs(rng.normal(0, 0.0004))), p, int(rng.integers(100, 5000))))
        m = pd.DataFrame(rows, columns=["t", "o", "h", "l", "c", "v"]).set_index("t")
        for folder, rule in (("minute", None), ("min5", "5min")):
            x = m if rule is None else m.resample(rule).agg({"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"}).dropna()
            pd.DataFrame(dict(zip(cols, [x.index.strftime("%Y/%m/%d"), x.index.strftime("%H:%M"), x.o, x.h, x.l, x.c, x.v]))).to_csv(root / folder / f"{1000 + k}.csv", index=False)


def pf(r) -> tuple[float, int]:
    r = pd.Series(r).dropna()
    w, l = r[r > 0].sum(), -r[r <= 0].sum()
    return (w / l if l > 0 else np.inf), len(r)


def main() -> int:
    root = Path(tempfile.mkdtemp()) / "data"
    make_data(root)
    os.environ["TRADER_DATA_DIR"] = str(root)
    sys.path.insert(0, str(Path(__file__).parent))
    import daily_lab
    import daily_strategies as ds
    import intraday_lab
    from loader import codes

    results = {}
    captured = {}
    orig = ds._finish
    for name, fn in (("overnight", ds.overnight), ("panic", ds.panic), ("surprise", ds.gap_surprise)):
        captured[name] = []
        ds._finish = lambda rows, all_r, n=name: (captured[n].extend(all_r), orig(rows, all_r))[1]
        fn(data_dir=root)
    ds._finish = orig
    for name, rs in captured.items():
        results[f"日足:{name}"] = pf(pd.concat(rs)) if rs else (np.nan, 0)
    for kind in ("daily", "screen"):
        for name, fn in daily_lab.STRATEGIES.items():
            rs = [fn(ds.load_daily_any(c, root, kind)) for c in codes(kind, root)]
            rs = [r for r in rs if len(r)]
            results[f"日足ラボ({kind}):{name}"] = pf(pd.concat(rs)) if rs else (np.nan, 0)
    for tf, folder in ((1, "minute"), (5, "min5")):
        intraday_lab.TF, intraday_lab.FOLDER = tf, folder
        df = intraday_lab.run_all()
        for name, g in df.groupby("strategy"):
            results[f"ザラ場{tf}分:{name}"] = pf(g["pnl_pct"])
    bad = 0
    print(f"■ ランダムな疑似データでの PF（{LIMIT} を超えたら未来の情報が混ざっている疑い）")
    for k, (v, n) in results.items():
        flag = "不合格" if n >= MIN_TRADES and v > LIMIT else ("回数不足" if n < MIN_TRADES else "OK")
        bad += flag == "不合格"
        print(f"  {flag:4s} {k}: PF {v:.2f}（{n} 回）")
    print("すべて合格" if not bad else f"{bad} 件が不合格。成績を使う前に計算を見直すこと")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

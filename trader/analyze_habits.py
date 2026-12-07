"""銘柄ごとの「癖」を数字で出し、reports/habits.md に書き出す。

日足だけでも動き、1 分足が貯まっていれば日中の癖も加えます。
使い方: python analyze_habits.py
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from loader import codes, load_daily, load_minute
from rss import DATA_DIR

GAP = 0.01  # 窓とみなす前日終値からの乖離（1%）
REPORT = Path(__file__).parent / "reports" / "habits.md"


def daily_habits(d: pd.DataFrame, lookback_days: int = 750) -> dict:
    """日足から: 売買代金、値幅、窓の埋まり方、寄りから引けの方向、曜日の癖。"""
    d = d.tail(lookback_days).copy()
    prev_close = d["close"].shift(1)
    d["gap"] = d["open"] / prev_close - 1
    d["range"] = (d["high"] - d["low"]) / prev_close
    d["oc"] = d["close"] / d["open"] - 1
    d = d.dropna(subset=["gap", "range", "oc"])

    up, dn = d[d["gap"] >= GAP], d[d["gap"] <= -GAP]
    return {
        "終値": d["close"].iloc[-1],
        "100株代金(万円)": d["close"].iloc[-1] * 100 / 1e4,
        "売買代金中央値(億円)": (d["close"] * d["volume"]).tail(60).median() / 1e8,
        "日中値幅中央値(%)": d["range"].tail(60).median() * 100,
        "窓上げ日数": len(up),
        "窓上げ当日に埋めた率(%)": _pct(up["low"] <= prev_close[up.index]),
        "窓上げ後に陽線で続伸率(%)": _pct(up["oc"] > 0),
        "窓下げ日数": len(dn),
        "窓下げ当日に埋めた率(%)": _pct(dn["high"] >= prev_close[dn.index]),
        "窓下げ後に陰線で続落率(%)": _pct(dn["oc"] < 0),
        "寄り→引け 平均(%)": d["oc"].mean() * 100,
        "曜日別 寄り→引け平均(%)": {
            w: round(v * 100, 3)
            for w, v in d.groupby(d.index.dayofweek)["oc"].mean().rename(dict(enumerate("月火水木金"))).items()
        },
    }


def intraday_habits(m: pd.DataFrame, opening_minutes: int = 30) -> dict:
    """1 分足から: 寄り後の方向の継続率、時間帯別の値幅、VWAP 乖離後の戻り。"""
    out = {}
    days = [g for _, g in m.groupby(m.index.date) if len(g) > 100]
    if not days:
        return out

    cont = []
    for g in days:
        first = g.iloc[:opening_minutes]
        rest = g.iloc[opening_minutes:]
        if rest.empty:
            continue
        a = np.sign(first["close"].iloc[-1] - g["open"].iloc[0])
        b = np.sign(rest["close"].iloc[-1] - rest["open"].iloc[0])
        if a != 0 and b != 0:
            cont.append(a == b)
    out[f"寄り後{opening_minutes}分の方向が引けまで続いた率(%)"] = _pct(pd.Series(cont))
    out["対象日数"] = len(days)

    m = m.copy()
    m["ret"] = m.groupby(m.index.date)["close"].pct_change().abs()  # 日をまたぐ変化は除く
    by_hour = m.groupby(m.index.strftime("%H:00"))["ret"].mean() * 100
    out["時間帯別 1分あたり平均変動(%)"] = {k: round(v, 4) for k, v in by_hour.items()}

    rev, total = 0, 0
    for g in days:
        vwap = (g["close"] * g["volume"]).cumsum() / g["volume"].cumsum().replace(0, np.nan)
        dev = g["close"] / vwap - 1
        thr = dev.abs().quantile(0.95)
        hits = dev[dev.abs() >= thr].index
        for t in hits[::10]:
            after = g.loc[t:].iloc[1:31]
            if after.empty:
                continue
            total += 1
            v = vwap.loc[t]
            if (dev.loc[t] > 0 and after["low"].min() <= v) or (dev.loc[t] < 0 and after["high"].max() >= v):
                rev += 1
    out["VWAP から大きく離れた後 30分以内に戻った率(%)"] = round(rev / total * 100, 1) if total else None
    return out


def _pct(s) -> float | None:
    s = pd.Series(s)
    return round(s.mean() * 100, 1) if len(s) else None


def main(data_dir: Path = DATA_DIR) -> str:
    lines = ["# 銘柄ごとの癖", ""]
    minute_codes = set(codes("minute", data_dir))
    for code in codes("daily", data_dir):
        lines.append(f"## {code}")
        stats = daily_habits(load_daily(code, data_dir))
        if code in minute_codes:
            stats.update(intraday_habits(load_minute(code, data_dir)))
        for k, v in stats.items():
            lines.append(f"- {k}: {round(v, 2) if isinstance(v, float) else v}")
        lines.append("")
    text = "\n".join(lines)
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(text, encoding="utf-8")
    print(text)
    return text


if __name__ == "__main__":
    main()

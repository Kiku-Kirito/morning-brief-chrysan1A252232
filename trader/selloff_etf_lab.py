"""全体が売られた日に、個別株ではなく指数の ETF を寄りで買い、大引けで売ったらどうか（発注はしません）。DESIGNED 2026-12-30。

きっかけ: 「売られた日に買う」2 手法（急落の戻り・窓下げの買い）が勝っている（12/30 時点 10 戦 8 勝）。
出番を増やす・銘柄選びの当たり外れを減らす案として、同じ日に ETF を買う形を確かめる。
入る日（ペーパーと同じ考え方）: 売買の多い銘柄のうち、寄りで -3% 以上の窓下げが 31 以上、または急落の条件が 11 以上
（wake_alert_lab.gate_days と同じ数え方）。前日の TOPIX が -1% より下げた日は見送る（ペーパーと同じ）。
損切り 3%（日足の安値で判定し、触れたら必ず -3%）。往復コスト 0.2% と 0.1% の両方を出す。前半・後半に分ける。

使う日足: data/jq_daily の 1306（TOPIX）・1321（日経 225）・1570（日経レバ）があれば。

使い方:
    python selloff_etf_lab.py
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from late_entry_lab import load_daily, topix_prev
from rss import DATA_DIR
from wake_alert_lab import gate_days

STOP = 0.03


def pf(r: pd.Series):
    w, l = r[r > 0].sum(), -r[r <= 0].sum()
    return round(w / l, 2) if l > 0 else np.inf


def trade(d: pd.DataFrame, days, cost: float) -> pd.Series:
    out = {}
    for day in days:
        if day not in d.index:
            continue
        o, lo, c = d.at[day, "o"], d.at[day, "l"], d.at[day, "c"]
        r = -STOP if lo <= o * (1 - STOP) else c / o - 1
        out[day] = r - cost
    return pd.Series(out, dtype=float).sort_index()


def main() -> None:
    b = gate_days()
    tpx = topix_prev()
    ok_tpx = (tpx.reindex(b.index) > -0.01) if len(tpx) else pd.Series(True, index=b.index)
    sets = {
        "全体が売られた日（今の決まり：TOPIX 前日 -1% 以下は見送り）": b.index[b["gate"] & ok_tpx.fillna(False)],
        "全体が売られた日（TOPIX の条件なし）": b.index[b["gate"]],
        "窓下げの数だけ（31 以上、TOPIX 条件あり）": b.index[(b["gd"] >= 31) & ok_tpx.fillna(False)],
        "急落の数だけ（11 以上、TOPIX 条件あり）": b.index[(b["pn"] >= 11) & ok_tpx.fillna(False)],
        "参考：毎日買う": b.index,
    }
    rows = []
    for etf in ("1306", "1321", "1570"):
        d = load_daily(etf)
        if d is None:
            d = load_daily(etf + "0")
        if d is None:
            print(f"（{etf} の日足が data/jq_daily にありません）")
            continue
        for name, days in sets.items():
            for cost in (0.002, 0.001):
                r = trade(d, days, cost)
                if r.empty:
                    continue
                cut = r.index[len(r) // 2]
                yrs = max(0.5, (r.index[-1] - r.index[0]).days / 365.25)
                rows.append({"ETF": etf, "入る日": name, "往復コスト%": cost * 100, "回数": len(r), "年あたり": round(len(r) / yrs, 1),
                             "勝率%": round((r > 0).mean() * 100, 1), "平均%": round(r.mean() * 100, 3), "PF": pf(r),
                             "前半PF": pf(r[r.index < cut]), "後半PF": pf(r[r.index >= cut]),
                             "最悪の日%": round(r.min() * 100, 2)})
    pd.set_option("display.width", 240)
    print(f"■ 全体が売られた日に指数の ETF を寄りで買い、大引けで売る（{b.index[0]:%Y-%m-%d}〜{b.index[-1]:%Y-%m-%d}）")
    print("  合格の目安: 回数 50 以上、PF 1.2 以上、前半・後半とも 1.1 以上。「毎日買う」より明らかに良いこと")
    print(pd.DataFrame(rows).to_string(index=False) if rows else "ETF の日足がなく検証できませんでした")


if __name__ == "__main__":
    main()

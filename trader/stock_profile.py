"""集中銘柄の「銘柄カルテ」を作る（発注はしません）。

少数の銘柄を深く学ぶための台帳。毎日 16:00 に作り直し、reports/profile_<コード>.md に書く。
どの癖も「古い期間」と「最近の期間」に分けて出し、両方で同じ向きのものだけを「安定した癖」とする。
（1 銘柄だけのデータは数が少なく、まぐれをつかみやすいため）

日足（約 12 年）から:
- 窓の大きさ別に、寄り→引けの平均と、当日に窓を埋めた率
- 前日の値動き別（大陽線・大陰線など）の、翌日の寄り→引け
- 25 日線からの離れ具合別の、翌日の寄り→引け
- 曜日別の寄り→引け
- 前夜の米国の材料（いちばん連動するもの）の動き別の、窓と寄り→引け
分足（5 分足・1 分足、たまった分）から:
- 時間帯別の平均の値動きと値幅
- 寄り後 30 分の向きが引けまで続いた率
- その日の高値・安値をつけやすい時間帯

使い方:
    python stock_profile.py                 # FOCUS の銘柄
    python stock_profile.py 8035 6323       # 指定した銘柄
"""

from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from daily_strategies import US_FACTORS, align_overnight, load_us
from loader import load_daily, load_minute
from rss import DATA_DIR

FOCUS = ["8035", "6323", "5803", "9984"]  # 2026-12-09 に Rihito さんが選んだ集中銘柄（B 案 + A 案の 9984）
REPORTS = Path(__file__).parent / "reports"
MIN_N = 30


def split_stat(x: pd.Series, cut: pd.Timestamp) -> dict:
    """平均（%）と回数を、全体・古い期間・最近の期間で出す。"""
    old, new = x[x.index < cut], x[x.index >= cut]
    return {"回数": len(x), "平均%": round(x.mean() * 100, 3) if len(x) else np.nan,
            "古い期間%": round(old.mean() * 100, 3) if len(old) else np.nan,
            "最近%": round(new.mean() * 100, 3) if len(new) else np.nan}


def table(groups: dict[str, pd.Series], cut) -> pd.DataFrame:
    rows = []
    for name, x in groups.items():
        s = split_stat(x.dropna(), cut)
        stable = s["回数"] >= MIN_N and np.sign(s["古い期間%"]) == np.sign(s["最近%"]) and abs(s["平均%"]) >= 0.15
        rows.append({"条件": name, **s, "安定": "◎" if stable else ""})
    return pd.DataFrame(rows)


def daily_part(code: str) -> tuple[str, list[str]]:
    d = load_daily(code)
    d = d.assign(prev=d["close"].shift(1))
    d["gap"] = d["open"] / d["prev"] - 1
    d["oc"] = d["close"] / d["open"] - 1
    d["prev_chg"] = d["prev"] / d["close"].shift(2) - 1
    d["dev"] = (d["prev"] / d["close"].rolling(25).mean().shift(1) - 1)
    d = d.dropna(subset=["gap", "oc"])
    cut = d.index[int(len(d) * 0.6)]
    out, stable = [], []

    g = d["gap"]
    gaps = {"窓 -3%以下": d.oc[g <= -0.03], "窓 -3〜-1%": d.oc[(g > -0.03) & (g <= -0.01)], "窓 ±1%以内": d.oc[g.abs() < 0.01],
            "窓 +1〜+3%": d.oc[(g >= 0.01) & (g < 0.03)], "窓 +3%以上": d.oc[g >= 0.03]}
    t = table(gaps, cut)
    fill = []
    for name, cond in (("窓上げ +1%以上", g >= 0.01), ("窓下げ -1%以下", g <= -0.01)):
        sub = d[cond]
        filled = (sub["low"] <= sub["prev"]) if "上げ" in name else (sub["high"] >= sub["prev"])
        fill.append(f"- {name}: {len(sub)} 回、当日に窓を埋めた率 {filled.mean() * 100:.0f}%")
    out += ["## 窓の大きさ別の、寄り→引け", t.to_string(index=False), "", *fill, ""]
    stable += [f"窓の大きさ「{r.条件}」のとき寄り→引け 平均 {r._3:+.2f}%" for r in t.itertuples() if r.安定]

    pc = d["prev_chg"]
    prev = {"前日 -5%以下": d.oc[pc <= -0.05], "前日 -5〜-2%": d.oc[(pc > -0.05) & (pc <= -0.02)],
            "前日 ±2%以内": d.oc[pc.abs() < 0.02], "前日 +2〜+5%": d.oc[(pc >= 0.02) & (pc < 0.05)], "前日 +5%以上": d.oc[pc >= 0.05]}
    t = table(prev, cut)
    out += ["## 前日の値動き別の、翌日の寄り→引け", t.to_string(index=False), ""]
    stable += [f"「{r.条件}」の翌日 寄り→引け 平均 {r._3:+.2f}%" for r in t.itertuples() if r.安定]

    dv = d["dev"]
    devs = {"25日線 -10%以下": d.oc[dv <= -0.10], "-10〜-5%": d.oc[(dv > -0.10) & (dv <= -0.05)], "±5%以内": d.oc[dv.abs() < 0.05],
            "+5〜+10%": d.oc[(dv >= 0.05) & (dv < 0.10)], "+10%以上": d.oc[dv >= 0.10]}
    t = table(devs, cut)
    out += ["## 前日終値の 25 日線からの離れ具合別の、寄り→引け", t.to_string(index=False), ""]
    stable += [f"25日線から「{r.条件}」の日 寄り→引け 平均 {r._3:+.2f}%" for r in t.itertuples() if r.安定]

    names = ["月", "火", "水", "木", "金"]
    t = table({names[k]: d.oc[d.index.weekday == k] for k in range(5)}, cut)
    out += ["## 曜日別の寄り→引け", t.to_string(index=False), ""]
    stable += [f"{r.条件}曜日の寄り→引け 平均 {r._3:+.2f}%" for r in t.itertuples() if r.安定]

    us = {n: load_us(n) for n in US_FACTORS if (DATA_DIR / "us" / f"{n}.csv").exists()}
    tr = d.index < cut
    best, best_c = None, 0.0
    for n, s in us.items():
        c = align_overnight(d.index, s)[tr].corr(d["gap"][tr])
        if pd.notna(c) and abs(c) > abs(best_c):
            best, best_c = n, c
    if best:
        x = align_overnight(d.index, us[best])
        t = table({f"前夜{best} -2%以下": d.oc[x <= -0.02], f"前夜{best} ±2%以内": d.oc[x.abs() < 0.02],
                   f"前夜{best} +2%以上": d.oc[x >= 0.02]}, cut)
        out += [f"## 前夜の米国（いちばん窓と連動する {best}、相関 {best_c:+.2f}）の動き別の、寄り→引け",
                "（前夜の動きは窓でほぼ織り込まれる。寄り後に残る動きを見る）", t.to_string(index=False), ""]
        stable += [f"「{r.条件}」の日 寄り→引け 平均 {r._3:+.2f}%" for r in t.itertuples() if r.安定]
    head = f"日足 {len(d)} 日（{d.index[0].date()}〜{d.index[-1].date()}）。古い期間と最近の期間の境目は {cut.date()}"
    return head + "\n\n" + "\n".join(out), stable


def intraday_part(code: str) -> tuple[str, list[str]]:
    for folder, label in (("min5", "5 分足"), ("minute", "1 分足")):
        if (DATA_DIR / folder / f"{code}.csv").exists():
            m = load_minute(code, folder=folder)
            break
    else:
        return "分足がまだありません", []
    days = sorted(set(m.index.date))
    if len(days) < 10:
        return f"{label} が {len(days)} 日分しかなく、まだ判断できません", []
    blocks = [("9:00-9:30", "09:00", "09:30"), ("9:30-10:30", "09:30", "10:30"), ("10:30-11:30", "10:30", "11:30"),
              ("12:30-13:30", "12:30", "13:30"), ("13:30-14:30", "13:30", "14:30"), ("14:30-15:30", "14:30", "15:30")]
    rows, cont, hi_t, lo_t = [], [], [], []
    for day in days:
        b = m[m.index.date == day]
        if len(b) < 20:
            continue
        o, c = b["open"].iloc[0], b["close"].iloc[-1]
        first = b.between_time("09:00", "09:29")
        if len(first):
            f_dir = np.sign(first["close"].iloc[-1] - o)
            rest = np.sign(c - first["close"].iloc[-1])
            if f_dir != 0 and rest != 0:
                cont.append(f_dir == rest)
        hi_t.append(b["high"].idxmax().strftime("%H:%M"))
        lo_t.append(b["low"].idxmin().strftime("%H:%M"))
        r = {"date": day}
        for name, s, e in blocks:
            x = b.between_time(s, e, inclusive="left")
            if len(x):
                r[name] = x["close"].iloc[-1] / x["open"].iloc[0] - 1
                r[name + "_幅"] = (x["high"].max() - x["low"].min()) / x["open"].iloc[0]
        rows.append(r)
    t = pd.DataFrame(rows)
    blk = pd.DataFrame({"時間帯": [n for n, _, _ in blocks],
                        "平均の値動き%": [round(t[n].mean() * 100, 3) for n, _, _ in blocks],
                        "上げた率%": [round((t[n] > 0).mean() * 100, 1) for n, _, _ in blocks],
                        "平均の値幅%": [round(t[n + "_幅"].mean() * 100, 2) for n, _, _ in blocks]})
    def bucket(ts):
        h = pd.Series(ts).str.slice(0, 2).astype(int)
        return (pd.cut(h, [8, 9, 10, 11, 13, 14, 15], labels=["9時台", "10時台", "11時台", "12〜13時台", "14時台", "15時台"], right=True)
                .value_counts(normalize=True).mul(100).round(0).sort_index())
    out = [f"{label} {len(rows)} 日分",
           "## 時間帯別", blk.to_string(index=False), "",
           f"## 寄り後 30 分の向きが引けまで続いた率: {np.mean(cont) * 100:.0f}%（{len(cont)} 日）", "",
           "## 高値・安値をつけた時間帯（%）",
           pd.DataFrame({"高値": bucket(hi_t), "安値": bucket(lo_t)}).to_string(), ""]
    stable = []
    if len(cont) >= MIN_N and abs(np.mean(cont) - 0.5) >= 0.1:
        stable.append(f"寄り後 30 分の向きが引けまで{'続きやすい' if np.mean(cont) > 0.5 else '逆になりやすい'}（{np.mean(cont) * 100:.0f}%）")
    return "\n".join(out), stable


def profile(code: str) -> str:
    try:
        dtext, dstable = daily_part(code)
    except FileNotFoundError:
        return f"{code}: 日足がありません"
    itext, istable = intraday_part(code)
    stable = dstable + istable
    lines = [f"# 銘柄カルテ {code}（{dt.date.today()} 更新、発注はしません）", "",
             "## 安定した癖（回数 30 以上・古い期間と最近の期間で同じ向き・平均 0.15% 以上）",
             *(f"- {s}" for s in stable), *([] if stable else ["- まだ見つかっていません"]), "",
             "※ 安定した癖でも、売買のルールにする前に、ペーパーで確かめる。決算や材料で癖が変わることがある。", "",
             "# 日足", dtext, "", "# 分足", itext]
    return "\n".join(lines) + "\n"


def main() -> None:
    codes = sys.argv[1:] or FOCUS
    REPORTS.mkdir(parents=True, exist_ok=True)
    for code in codes:
        text = profile(code)
        (REPORTS / f"profile_{code}.md").write_text(text, encoding="utf-8")
        first = text.split("## 安定した癖")[1].split("※")[0].strip().splitlines()[1:]
        print(f"■ {code}: 安定した癖 {sum(1 for x in first if x.startswith('- ') and 'まだ' not in x)} 件")
        for x in first:
            print("  " + x)


if __name__ == "__main__":
    main()

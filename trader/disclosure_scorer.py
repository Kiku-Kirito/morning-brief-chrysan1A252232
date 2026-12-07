"""適時開示を集めて Claude で採点し、翌日の値動きと照らし合わせる（発注はしません）。

必要なもの（PC 側）:
- J-Quants の API キー（Light プラン以上 + 「TDnet/適時開示情報アドオン」）→ 環境変数 JQUANTS_API_KEY
- Claude API の認証: `ant auth login`（または環境変数 ANTHROPIC_API_KEY）
    pip install anthropic requests

使い方:
    python disclosure_scorer.py collect 20261204   # その日の開示を採点して data/disclosures/20261204.jsonl に保存
    python disclosure_scorer.py evaluate           # 採点と翌営業日の値動きの関係を集計（日足が要る銘柄のみ）

2 社目の AI での採点（一致した時だけ使う）は second_opinion() に足す前提で、今は Claude のみです。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path

import pandas as pd

from rss import DATA_DIR

JQ = "https://api.jquants.com/v2"
OUT = DATA_DIR / "disclosures"
MODEL = "claude-opus-5-5"

# 値動きにつながりやすい開示だけ採点する（費用を抑えるため）
KEYWORDS = ("決算短信", "業績予想", "修正", "自己株式", "配当", "株式分割", "公開買付", "上場廃止", "特別損失", "特別利益", "月次")

SCHEMA = {
    "type": "object",
    "properties": {
        "score": {"type": "integer", "enum": [-2, -1, 0, 1, 2]},
        "surprise": {"type": "string", "enum": ["上振れ", "想定内", "下振れ", "判断不能"]},
        "category": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["score", "surprise", "category", "reason"],
    "additionalProperties": False,
}

SYSTEM = (
    "あなたは日本株の短期売買を行う経験豊富な投資家です。"
    "渡された適時開示を読み、翌営業日の株価への影響を -2（強い売り材料）〜 +2（強い買い材料）で採点します。"
    "会社予想や前年同期との比較、市場の期待との差（サプライズ）を重視し、見出しだけで判断しないでください。"
    "判断材料が足りなければ score は 0、surprise は「判断不能」にしてください。reason は日本語で 2 文以内。"
)


def jq_get(path: str, **params) -> dict:
    import requests

    r = requests.get(f"{JQ}{path}", headers={"x-api-key": os.environ["JQUANTS_API_KEY"]}, params=params, timeout=30)
    r.raise_for_status()
    return r.json()


def list_disclosures(date: str) -> list[dict]:
    """その日の開示一覧（ページ送りを含む）。"""
    items, key = [], None
    while True:
        res = jq_get("/td/list", date=date, **({"pagination_key": key} if key else {}))
        items += next((v for v in res.values() if isinstance(v, list)), [])
        key = res.get("pagination_key")
        if not key:
            return items


def summary_pdf(disc_no: str) -> bytes | None:
    import requests

    files = jq_get("/td/files", discNo=disc_no, docs="s").get("files") or {}
    url = files.get("summaryPdf") or files.get("pdf")
    if not url:
        return None
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    return r.content


def score_with_claude(client, title: str, pdf: bytes | None) -> dict:
    content = []
    if pdf:
        content.append({
            "type": "document",
            "source": {"type": "base64", "media_type": "application/pdf", "data": base64.standard_b64encode(pdf).decode()},
        })
    content.append({"type": "text", "text": f"開示タイトル: {title}\nこの開示を採点してください。"})
    res = client.beta.messages.create(
        model=MODEL,
        max_tokens=2000,
        system=SYSTEM,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",  # 安全上の理由で断られた時は別モデルで自動再実行
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": content}],
    )
    if res.stop_reason == "refusal":
        return {"score": 0, "surprise": "判断不能", "category": "", "reason": "採点を断られた"}
    text = next(b.text for b in res.content if b.type == "text")
    return json.loads(text)


def second_opinion(title: str, pdf: bytes | None) -> dict | None:
    """2 社目の AI（GPT や Gemini）で採点する場所。未実装の間は None を返し、Claude の採点だけを使う。"""
    return None


def collect(date: str, codes_filter: set[str] | None = None) -> Path:
    import anthropic

    client = anthropic.Anthropic()
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"{date}.jsonl"
    done = {json.loads(l)["DiscNo"] for l in path.read_text(encoding="utf-8").splitlines()} if path.exists() else set()
    items = [
        d for d in list_disclosures(date)
        if any(k in d.get("Title", "") for k in KEYWORDS)
        and d.get("DiscStatus") != "delete"
        and d.get("DiscNo") not in done
        and (not codes_filter or str(d.get("Code", ""))[:4] in codes_filter)
    ]
    print(f"{date}: 採点対象 {len(items)} 件")
    with path.open("a", encoding="utf-8") as f:
        for d in items:
            pdf = summary_pdf(d["DiscNo"])
            s = score_with_claude(client, d["Title"], pdf)
            s2 = second_opinion(d["Title"], pdf)
            rec = {**{k: d.get(k) for k in ("DiscNo", "Code", "Name", "DiscDate", "DiscTime", "Title")}, **s,
                   "score2": s2["score"] if s2 else None}
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            print(f"  {rec['Code']} {rec['Name']} {rec['score']:+d} {rec['Title'][:30]}")
    return path


def evaluate(data_dir: Path = DATA_DIR) -> pd.DataFrame:
    """採点ごとに、翌営業日の窓（寄り / 前日終値）と寄り→引けの平均を出す。"""
    from loader import load_daily

    recs = [json.loads(l) for p in sorted((data_dir / "disclosures").glob("*.jsonl")) for l in p.read_text(encoding="utf-8").splitlines()]
    rows = []
    for r in recs:
        code = str(r["Code"])[:4]
        f = data_dir / "daily" / f"{code}.csv"
        if not f.exists():
            f = data_dir / "screen" / f"{code}.csv"
        if not f.exists():
            continue
        d = load_daily(code, data_dir) if f.parent.name == "daily" else _load(f)
        disc_day = pd.Timestamp(r["DiscDate"])
        # 15:00 以降の開示は翌営業日、場中の開示は当日の引け後から効くとみなし、いずれも翌営業日を見る
        nxt = d[d.index > disc_day]
        prev = d[d.index <= disc_day]
        if nxt.empty or prev.empty:
            continue
        n, p = nxt.iloc[0], prev.iloc[-1]
        rows.append({"score": r["score"], "agree": r.get("score2") in (None, r["score"]),
                     "窓%": (n["open"] / p["close"] - 1) * 100, "寄引%": (n["close"] / n["open"] - 1) * 100})
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    return df.groupby("score").agg(件数=("窓%", "size"), 窓平均=("窓%", "mean"), 寄引平均=("寄引%", "mean")).round(2)


def _load(path: Path) -> pd.DataFrame:
    from loader import _clean

    df = pd.read_csv(path, dtype=str)
    df.index = pd.to_datetime(df["日付"].str.replace("/", "-").str[:10])
    return _clean(df)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["collect", "evaluate"])
    ap.add_argument("date", nargs="?", help="YYYYMMDD（collect のとき）")
    a = ap.parse_args()
    if a.command == "collect":
        if not a.date:
            sys.exit("日付を YYYYMMDD で指定してください")
        collect(a.date)
    else:
        print(evaluate().to_string())

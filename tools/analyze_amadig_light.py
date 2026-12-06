#!/usr/bin/env python3
"""店舗の甘デジ／ライト機だけを全台一覧化し、おすすめ・期待値順をスクリプトで出す（AI不使用）。

攻略MDの「タイプ」列で分類:
  甘デジ … タイプに「甘デジ」
  ライト機 … 「ライトミドル」または「ライト」（甘デジは含めない）

出力（YYYY-MM-DD/<店>/ と 店フォルダ）:
  甘デジ台一覧.csv / ライト機台一覧.csv
  甘デジ台分析.md / ライト機台分析.md（おすすめ・期待値が高い台・全台表）

Pages は publish 時に店舗ハブへ sortable HTML を生成。

例:
  python3 tools/analyze_amadig_light.py --store 中山UNO --day 2026-12-06
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import analyze_store as az  # noqa: E402
import brief  # noqa: E402
from build_html import (  # noqa: E402
    _compute_ev_balls,
    parse_guide_rates,
    table_value,
)
from store_registry import can_collect, require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
GUIDE_DIR = ROOT / "攻略情報"
BAND_AMADIG = "甘デジ"
BAND_LIGHT = "ライト機"
BANDS = (BAND_AMADIG, BAND_LIGHT)


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def default_day() -> str:
    n = now_tokyo()
    if n.hour < 10:
        return (n - timedelta(days=1)).strftime("%Y-%m-%d")
    return n.strftime("%Y-%m-%d")


def guide_type_and_ev(model: str, guides: dict[str, dict]) -> tuple[str, float | None, dict]:
    g = brief.match_guide(model, guides) if model else None
    if not g:
        return "", None, {}
    path = GUIDE_DIR / f"{g['name']}.md"
    if not path.is_file():
        return "", None, g
    text = path.read_text(encoding="utf-8", errors="ignore")
    typ = table_value(text, "タイプ") or ""
    rates = parse_guide_rates(text)
    entry = rates.get("entry_pct")
    cont = rates.get("continue_pct")
    m_odds = re.search(r"## 出玉確率[^\n]*\n(.*?)(\n## |\Z)", text, re.S)
    if m_odds:
        block = m_odds.group(1)
        mm = re.search(r"\|\s*ラッシュ突入率[^\|]*\|\s*([^|]+)\|", block)
        if mm:
            nums = re.findall(r"\d+(?:\.\d+)?", mm.group(1))
            if nums:
                entry = float(nums[0])
    ev = _compute_ev_balls(text, entry, cont)
    meta = dict(g)
    meta["タイプ"] = typ
    meta["ev_balls"] = round(ev) if ev is not None else None
    return typ, meta.get("ev_balls"), meta


def band_of(type_val: str) -> str | None:
    if "甘デジ" in type_val:
        return BAND_AMADIG
    if "ライトミドル" in type_val or re.search(r"(?<!ミドル)ライト(?!ミドル)", type_val):
        # ライトミドル／ライト（甘デジは上で除外済み）
        return BAND_LIGHT
    if "ライト" in type_val:
        return BAND_LIGHT
    return None


def recommend_order(rows: list[dict], model_meta: dict[str, dict]) -> list[dict]:
    ranked = sorted(
        [r for r in rows if r.get("rank") is not None],
        key=lambda r: r["rank"] or 10**9,
    )
    avoid_units = {str(r.get("unit")) for r in ranked[:8]}

    def has_bd(r: dict) -> bool:
        meta = model_meta.get(r["model"] or "—", {})
        return az.parse_float(meta.get("bd28")) is not None or az.parse_float(meta.get("bd_eq")) is not None

    def cold_key(r: dict) -> tuple:
        st = az.st_of(r)
        ht = az.hits_of(r)
        unit = int(r["unit"]) if str(r["unit"]).isdigit() else 0
        return (st if st is not None else 10**9, ht if ht is not None else 0, unit)

    primary: list[dict] = []
    secondary: list[dict] = []
    for r in rows:
        if str(r.get("unit")) in avoid_units:
            continue
        ht = az.hits_of(r)
        if ht is not None and ht > 2:
            continue
        if not has_bd(r):
            continue
        st = az.st_of(r)
        if st is not None:
            if st <= 200:
                primary.append(r)
        else:
            secondary.append(r)

    def secondary_key(r: dict) -> tuple:
        meta = model_meta.get(r["model"] or "—", {})
        bd = az.parse_float(meta.get("bd_eq"))
        if bd is None:
            bd = az.parse_float(meta.get("bd28"))
        ht = az.hits_of(r)
        unit = int(r["unit"]) if str(r["unit"]).isdigit() else 0
        return (ht if ht is not None else 0, bd if bd is not None else 10**9, unit)

    primary.sort(key=cold_key)
    secondary.sort(key=secondary_key)
    order: list[dict] = []
    per_model: dict[str, int] = defaultdict(int)
    seen_units: set[str] = set()

    def take(pool: list[dict], limit_per: int) -> None:
        for r in pool:
            if len(order) >= 12:
                return
            unit = str(r.get("unit") or "")
            if unit in seen_units:
                continue
            model = r.get("model") or "—"
            if per_model[model] >= limit_per:
                continue
            order.append(r)
            seen_units.add(unit)
            per_model[model] += 1

    take(primary, 2)
    take(secondary, 1)
    if len(order) < 12:
        take(primary, 12)
    if len(order) < 12:
        take(secondary, 12)
    return order


def csv_row(r: dict, *, band: str, rec_rank: int | None, ev_rank: int | None, meta: dict) -> dict[str, str]:
    fh = az.first_hit_den(r)
    jp = az.jackpot_den(r)
    return {
        "帯": band,
        "おすすめ順": "" if rec_rank is None else str(rec_rank),
        "期待値順": "" if ev_rank is None else str(ev_rank),
        "台番号": str(r.get("unit") or ""),
        "機種": str(r.get("model") or ""),
        "タイプ": str(meta.get("タイプ") or ""),
        "累計スタート": "" if az.st_of(r) is None else str(az.st_of(r)),
        "大当り回数": "" if az.hits_of(r) is None else str(az.hits_of(r)),
        "初当り回数": "" if az.first_of(r) is None else str(az.first_of(r)),
        "大当り確率": "" if jp is None else (str(int(round(jp))) if jp >= 100 else f"{jp:.2f}".rstrip("0").rstrip(".")),
        "初当り確率": "" if fh is None else (str(int(round(fh))) if fh >= 100 else f"{fh:.2f}".rstrip("0").rstrip(".")),
        "差玉順位": "" if r.get("rank") is None else str(r.get("rank")),
        "期待出玉": "" if meta.get("ev_balls") is None else str(meta.get("ev_balls")),
        "BD等価": str(meta.get("bd_eq") or "—"),
        "BD28玉": str(meta.get("bd28") or "—"),
        "天井": str(meta.get("ceiling") or "—"),
        "遊タイム": str(meta.get("yutime") or "—"),
    }


def write_csv(path: Path, rows: list[dict[str, str]]) -> None:
    fields = [
        "帯",
        "おすすめ順",
        "期待値順",
        "台番号",
        "機種",
        "タイプ",
        "累計スタート",
        "大当り回数",
        "初当り回数",
        "大当り確率",
        "初当り確率",
        "差玉順位",
        "期待出玉",
        "BD等価",
        "BD28玉",
        "天井",
        "遊タイム",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k, "") for k in fields})
    print(f"[ok] {path}")


def md_table(headers: list[str], lines: list[str]) -> str:
    head = "| " + " | ".join(headers) + " |"
    sep = "| " + " | ".join("---" for _ in headers) + " |"
    body = "\n".join(lines) if lines else "| " + " | ".join("—" for _ in headers) + " |"
    return f"{head}\n{sep}\n{body}"


def write_band_md(
    path: Path,
    *,
    store: str,
    day: str,
    stamp: str,
    band: str,
    source: str,
    rate_note: str,
    csv_rows: list[dict[str, str]],
    rec: list[dict],
    ev_top: list[dict],
    model_meta: dict[str, dict],
) -> None:
    rec_lines = []
    for i, r in enumerate(rec, 1):
        meta = model_meta.get(r["model"] or "—", {})
        rec_lines.append(
            f"| {i} | {r['unit']} | {r['model']} | "
            f"ST{az.st_disp(r)}・当{az.hits_of(r) if az.hits_of(r) is not None else '—'}。"
            f"BD {az.bd_pair(meta)} | {az.bd_stop(meta)} |"
        )
    ev_lines = []
    for i, r in enumerate(ev_top, 1):
        meta = model_meta.get(r["model"] or "—", {})
        ev = meta.get("ev_balls")
        ev_lines.append(
            f"| {i} | {r['unit']} | {r['model']} | "
            f"{ev if ev is not None else '—'} | "
            f"ST{az.st_disp(r)}・当{az.hits_of(r) if az.hits_of(r) is not None else '—'}。"
            f"BD {az.bd_pair(meta)} |"
        )
    all_lines = []
    for row in csv_rows:
        all_lines.append(
            f"| {row['おすすめ順'] or '—'} | {row['期待値順'] or '—'} | {row['台番号']} | {row['機種']} | "
            f"{row['累計スタート'] or '—'} | {row['大当り回数'] or '—'} | {row['初当り回数'] or '—'} | "
            f"{('1/' + row['大当り確率']) if row['大当り確率'] else '—'} | "
            f"{('1/' + row['初当り確率']) if row['初当り確率'] else '—'} | "
            f"{row['差玉順位'] or '—'} | {row['期待出玉'] or '—'} | {row['BD等価']} / {row['BD28玉']} |"
        )
    body = f"""# {store} {day} {band}台分析

分析日時: {stamp}（Asia/Tokyo）

**{band}のみ**（攻略タイプで抽出）。4パチ全台分析とは別一覧。  
換金: {rate_note}。ソース: `{source}`  
スクリプト自動生成（`tools/analyze_amadig_light.py`・AI不使用）。  
全台数値CSV: `{band}台一覧_{day}.csv`（Pages は列ソート可）。

## おすすめ（通常測り）

差玉結果台は除外。低ST・低当り優先（機種偏り抑制）。

{md_table(['順', '台番号', '機種', 'やること', 'やめ時'], rec_lines)}

## 期待値が高い台

攻略の初当り1回あたり期待出玉（玉）が高い機種の設置台。当日STが浅い台を同期待値内で優先。

{md_table(['順', '台番号', '機種', '期待出玉', '根拠'], ev_lines)}

## 全台一覧

| おすすめ順 | 期待値順 | 台番号 | 機種 | 累計ST | 大当り | 初当り | 大当り確率 | 初当り確率 | 差玉順位 | 期待出玉 | BD（等価/28玉） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
{chr(10).join(all_lines) if all_lines else '| — | — | — | 該当なし | — | — | — | — | — | — | — | — |'}

## 総評

- {band}だけで見た測り順・期待値。通常の4パチ全台おすすめとは別。
- 確率は累計ST÷回数（分母）。小さいほど当たりやすい。
- 期待出玉は攻略スペックの幾何近似。当日データと合わせて使う。
"""
    path.write_text(body, encoding="utf-8")
    print(f"[ok] {path}")


def analyze_bands(store: str, day: str) -> int:
    stamp = now_tokyo().strftime("%Y-%m-%d %H:%M")
    try:
        rows, source = brief.load_units(store, day)
    except SystemExit as e:
        print(f"[skip] {store}: {e}")
        return 0 if not can_collect(store) else 1
    if not rows:
        print(f"[skip] {store}: 台行0")
        return 0 if not can_collect(store) else 1

    guides = brief.load_guides()
    rate_note = az.exchange_note(store)
    enriched: list[tuple[dict, str, dict]] = []
    for r in rows:
        typ, ev, meta = guide_type_and_ev(r.get("model") or "", guides)
        band = band_of(typ)
        if not band:
            continue
        meta = dict(meta)
        meta["タイプ"] = typ
        meta["ev_balls"] = ev
        # bd from brief guide
        g = brief.match_guide(r.get("model") or "", guides)
        if g:
            meta.setdefault("bd_eq", g.get("border_eq"))
            meta.setdefault("bd28", g.get("border_28"))
            meta.setdefault("ceiling", g.get("ceiling"))
            meta.setdefault("yutime", g.get("yutime"))
        enriched.append((r, band, meta))

    day_dir = ROOT / day / store
    store_dir = ROOT / store
    day_dir.mkdir(parents=True, exist_ok=True)

    for band in BANDS:
        band_rows = [(r, meta) for r, b, meta in enriched if b == band]
        model_meta = {r["model"]: meta for r, meta in band_rows if r.get("model")}
        units = [r for r, _ in band_rows]
        rec = recommend_order(units, model_meta)

        def ev_key(r: dict) -> tuple:
            meta = model_meta.get(r["model"] or "—", {})
            ev = meta.get("ev_balls")
            st = az.st_of(r)
            unit = int(r["unit"]) if str(r["unit"]).isdigit() else 0
            return (
                0 if ev is not None else 1,
                -(ev or 0),
                st if st is not None else 10**9,
                unit,
            )

        ev_sorted = sorted(units, key=ev_key)
        rec_rank = {str(r["unit"]): i for i, r in enumerate(rec, 1)}
        ev_rank = {str(r["unit"]): i for i, r in enumerate(ev_sorted, 1)}
        # CSV: 台番号順（全台）。おすすめ順・期待値順列でソート可能
        csv_rows = [
            csv_row(
                r,
                band=band,
                rec_rank=rec_rank.get(str(r["unit"])),
                ev_rank=ev_rank.get(str(r["unit"])),
                meta=meta,
            )
            for r, meta in sorted(
                band_rows,
                key=lambda x: int(x[0]["unit"]) if str(x[0]["unit"]).isdigit() else 0,
            )
        ]
        csv_name = f"{band}台一覧_{day}.csv"
        write_csv(store_dir / csv_name, csv_rows)
        write_csv(day_dir / csv_name, csv_rows)
        write_band_md(
            day_dir / f"{band}台分析.md",
            store=store,
            day=day,
            stamp=stamp,
            band=band,
            source=source,
            rate_note=rate_note,
            csv_rows=csv_rows,
            rec=rec,
            ev_top=ev_sorted[:12],
            model_meta=model_meta,
        )
        print(f"[done] {store} {band} units={len(units)} rec={len(rec)}")

    if not enriched:
        print(f"[warn] {store}: 甘デジ／ライト機の該当なし（攻略タイプ未設定の可能性）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True)
    ap.add_argument("--day", default="")
    args = ap.parse_args()
    day = args.day or default_day()
    store = require_one_store(args.store)
    try:
        return analyze_bands(store, day)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

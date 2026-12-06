#!/usr/bin/env python3
"""データ取得後に全台の大当り／初当り確率と店舗ランキングをスクリプトだけで更新する。

AI・エージェント判断は使わない。collect / run_pachi から自動呼び出し。

出力（店フォルダ＋当日フォルダ）:
  台確率_YYYY-MM-DD.csv … 全台（算出不可は空欄）
  初当り確率ランキング.md … 算出可能台を分母昇順（全件）
  大当り確率ランキング.md … 同上

既存の判断 MD（台分析／期待値が高い台／重要ポイント）があれば上位10節だけ差し替え。

例:
  python3 tools/update_hit_rates.py --store 楽園町田店
  python3 tools/update_hit_rates.py --store 楽園町田店 --day 2026-12-05
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import analyze_store as az  # noqa: E402
import brief  # noqa: E402
from store_registry import can_collect, require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
RATE_CSV_KIND = "台確率"


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def default_day() -> str:
    n = now_tokyo()
    if n.hour < 10:
        return (n - timedelta(days=1)).strftime("%Y-%m-%d")
    return n.strftime("%Y-%m-%d")


def _cell(v) -> str:
    if v is None or v == "":
        return ""
    return str(v)


def _rate_cell(den: float | None) -> str:
    if den is None:
        return ""
    # CSV は分母数値。Pages/表側で 1/x 表示
    if den >= 100:
        return str(int(round(den)))
    text = f"{den:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def build_all_rate_rows(rows: list[dict]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for r in rows:
        first_den = az.first_hit_den(r)
        jackpot_den = az.jackpot_den(r)
        out.append(
            {
                "台番号": _cell(r.get("unit")),
                "機種": _cell(r.get("model")),
                "累計スタート": _cell(az.st_of(r)),
                "大当り回数": _cell(az.hits_of(r)),
                "初当り回数": _cell(az.first_of(r)),
                "大当り確率": _rate_cell(jackpot_den),
                "初当り確率": _rate_cell(first_den),
                "差玉順位": _cell(r.get("rank")),
                "差玉": _cell(r.get("diff")),
            }
        )
    return out


def write_rate_csv(paths: list[Path], rows: list[dict[str, str]]) -> None:
    fields = [
        "台番号",
        "機種",
        "累計スタート",
        "大当り回数",
        "初当り回数",
        "大当り確率",
        "初当り確率",
        "差玉順位",
        "差玉",
    ]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            w.writeheader()
            for row in rows:
                w.writerow({k: row.get(k, "") for k in fields})
        print(f"[ok] rates-csv -> {path}")


def build_full_rank_md(
    store: str,
    day: str,
    stamp: str,
    *,
    label: str,
    note: str,
    scored: list[tuple[float, dict]],
    source: str,
) -> str:
    rate_col = f"{label}確率"
    count_col = label
    lines = [
        f"# {store} {day} {label}確率ランキング",
        "",
        f"更新日時: {stamp}（Asia/Tokyo）",
        "",
        f"{note}。小さいほど{label}しやすい。結果台も含む。スクリプト自動生成（AI不使用）。",
        f"ソース: `{source}`",
        "",
        f"| 順 | 台番号 | 機種 | {rate_col} | 累計ST | 初当り | 大当り | 差玉順位 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    if not scored:
        lines.append("| — | — | — | 算出不可 | — | — | — | — |")
    else:
        for i, (den, r) in enumerate(scored, 1):
            st_n = az.st_of(r)
            first_n = az.first_of(r)
            hits_n = az.hits_of(r)
            rank_n = r.get("rank")
            lines.append(
                f"| {i} | {r['unit']} | {r['model']} | {az.fmt_rate(den)} | "
                f"{st_n if st_n is not None else '—'} | "
                f"{first_n if first_n is not None else '—'} | "
                f"{hits_n if hits_n is not None else '—'} | "
                f"{rank_n if rank_n is not None else '—'} |"
            )
    lines.append("")
    lines.append(
        f"全台の分母付き表は `台確率_{day}.csv`。"
        " Pages は publish 後に店舗ハブの初当り／大当り確率ランキングへ反映。"
    )
    lines.append("")
    return "\n".join(lines)


def update_hit_rates(store: str, day: str) -> int:
    stamp = now_tokyo().strftime("%Y-%m-%d %H:%M")
    try:
        rows, source = brief.load_units(store, day)
    except SystemExit as e:
        print(f"[skip] {store}: {e}")
        return 0 if not can_collect(store) else 1
    if not rows:
        print(f"[skip] {store}: 台行0")
        return 0 if not can_collect(store) else 1

    rate_rows = build_all_rate_rows(rows)
    store_dir = ROOT / store
    day_dir = ROOT / day / store
    day_dir.mkdir(parents=True, exist_ok=True)
    csv_name = f"{RATE_CSV_KIND}_{day}.csv"
    write_rate_csv([store_dir / csv_name, day_dir / csv_name], rate_rows)

    first_scored: list[tuple[float, dict]] = []
    jackpot_scored: list[tuple[float, dict]] = []
    for r in rows:
        fd = az.first_hit_den(r)
        if fd is not None:
            first_scored.append((fd, r))
        jd = az.jackpot_den(r)
        if jd is not None:
            jackpot_scored.append((jd, r))
    first_scored.sort(key=lambda x: (x[0], int(x[1]["unit"]) if str(x[1]["unit"]).isdigit() else 0))
    jackpot_scored.sort(key=lambda x: (x[0], int(x[1]["unit"]) if str(x[1]["unit"]).isdigit() else 0))

    first_note = (
        f"算出可能 {len(first_scored)}/{len(rows)}台"
        "（累計ST÷初当り。全台表未公開は出玉ランキングで補完。初当り0は除外）"
    )
    jackpot_note = (
        f"算出可能 {len(jackpot_scored)}/{len(rows)}台"
        "（累計ST÷大当り。全台表未公開は出玉ランキングで補完。大当り0は除外）"
    )

    first_md = build_full_rank_md(
        store,
        day,
        stamp,
        label="初当り",
        note=first_note,
        scored=first_scored,
        source=source,
    )
    jackpot_md = build_full_rank_md(
        store,
        day,
        stamp,
        label="大当り",
        note=jackpot_note,
        scored=jackpot_scored,
        source=source,
    )
    for path, body in (
        (day_dir / "初当り確率ランキング.md", first_md),
        (day_dir / "大当り確率ランキング.md", jackpot_md),
    ):
        path.write_text(body, encoding="utf-8")
        print(f"[ok] rates-md -> {path}")

    # 既存判断 MD の上位10節があれば差し替え（無くても失敗にしない）
    patch = az.update_rankings_only(store, day)
    if patch:
        return patch

    print(
        f"[done] {store} hit-rates units={len(rows)} "
        f"first={len(first_scored)} jackpot={len(jackpot_scored)} source={source}"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True, help="正規店名（1店のみ）")
    ap.add_argument("--day", default="", help="YYYY-MM-DD（省略時は JST・10時前は前日）")
    args = ap.parse_args()
    day = args.day or default_day()
    store = require_one_store(args.store)
    try:
        return update_hit_rates(store, day)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

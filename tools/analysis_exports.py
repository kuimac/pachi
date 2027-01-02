#!/usr/bin/env python3
"""取得・分析後の派生CSV（AI不使用）。

出力（店フォルダ＋当日フォルダ）:
  BD付き全台_YYYY-MM-DD.csv
  天井全台_YYYY-MM-DD.csv
  狙い順_YYYY-MM-DD.csv
  1時間おすすめ_YYYY-MM-DD.csv
  スタート多大当り少上位20_YYYY-MM-DD.csv
  台データ履歴.csv … 新規スナップショット差分のみ append（過去行は再追加しない）
                 現行機種と一致しない行は書かない。入れ替え前は archive_irekae が退避

攻略キャッシュ:
  攻略情報/機種スペック.csv … 最新全台を店横断で全行書き込み（攻略BD・天井付き）
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from paths import day_store_dir, guides_dir, store_dir  # noqa: E402

import analyze_store as az  # noqa: E402
import brief  # noqa: E402
from store_registry import load_store_names, require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
SPECS_PATH = guides_dir() / "機種スペック.csv"


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in fieldnames})


def compute_order_and_ceiling(store: str, day: str) -> dict | None:
    """analyze_store と同じ冷台順・天井台を返す。失敗時 None。"""
    try:
        rows, source = brief.load_units(store, day)
    except SystemExit:
        return None
    if not rows:
        return None

    guides = brief.load_guides()
    by_model: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_model[row["model"] or "—"].append(row)

    model_meta: dict[str, dict] = {}
    for model, units in by_model.items():
        g = brief.match_guide(model, guides) if model and model != "—" else None
        model_meta[model] = {
            "guide": g,
            "ceiling": brief.short_flag((g or {}).get("ceiling")),
            "yutime": brief.short_flag((g or {}).get("yutime")),
            "bd28": (g or {}).get("border_28") or "—",
            "bd_eq": (g or {}).get("border_eq") or "—",
            "has_ceil": brief.has_ceiling_or_yutime(g),
            "count": len(units),
        }

    ceiling_units = [r for r in rows if model_meta.get(r["model"] or "—", {}).get("has_ceil")]
    ranked = sorted(
        [r for r in rows if r.get("rank") is not None],
        key=lambda r: r["rank"] or 10**9,
    )
    avoid_units = {str(r.get("unit")) for r in ranked[:8] if r.get("unit") is not None}

    def has_known_bd(r: dict) -> bool:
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
        if not has_known_bd(r):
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

    def take(pool: list[dict], limit_per: int) -> None:
        for r in pool:
            if len(order) >= 8:
                return
            model = r.get("model") or "—"
            if per_model[model] >= limit_per:
                continue
            order.append(r)
            per_model[model] += 1

    take(primary, 2)
    take(secondary, 1)
    if len(order) < 8:
        take(primary, 8)
    if len(order) < 8:
        take(secondary, 8)

    sit_by_model = {
        m: az.sit_criteria_for(m, model_meta[m])
        for m in {r["model"] for r in ceiling_units if r.get("model")}
    }
    return {
        "rows": rows,
        "source": source,
        "order": order,
        "ceiling_units": ceiling_units,
        "model_meta": model_meta,
        "sit_by_model": sit_by_model,
    }


def append_unit_history(store: str, day: str, fetched_at: str, rows: list[dict], model_meta: dict) -> Path:
    """新規 (fetched_at, 台番号) だけ append。過去スナップショットは再追加しない。

    現行機種と一致しない行は書かない。入れ替え前データは archive_irekae が退避する。
    """
    path = store_dir(store) / "台データ履歴.csv"
    try:
        from archive_irekae import history_row_is_current, lineup_for_analysis

        lineup = lineup_for_analysis(store)
    except Exception:  # noqa: BLE001
        lineup = {}
        history_row_is_current = None  # type: ignore[assignment]
    fields = [
        "fetched_at",
        "日付",
        "店",
        "台番号",
        "機種",
        "累計スタート",
        "大当り回数",
        "初当り回数",
        "差玉順位",
        "BD等価",
        "BD28玉",
        "天井",
        "遊タイム",
    ]
    existing: set[tuple[str, str]] = set()
    if path.is_file():
        with path.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                existing.add((str(r.get("fetched_at") or ""), str(r.get("台番号") or "")))

    new_rows: list[dict] = []
    for r in rows:
        unit = str(r.get("unit") or "")
        key = (fetched_at, unit)
        if key in existing:
            continue
        meta = model_meta.get(r.get("model") or "—", {})
        candidate = {
            "fetched_at": fetched_at,
            "日付": day,
            "店": store,
            "台番号": unit,
            "機種": r.get("model") or "",
            "累計スタート": az.st_of(r) if az.st_of(r) is not None else "",
            "大当り回数": az.hits_of(r) if az.hits_of(r) is not None else "",
            "初当り回数": az.first_of(r) if az.first_of(r) is not None else "",
            "差玉順位": r.get("rank") if r.get("rank") is not None else "",
            "BD等価": meta.get("bd_eq") or "",
            "BD28玉": meta.get("bd28") or "",
            "天井": meta.get("ceiling") or "",
            "遊タイム": meta.get("yutime") or "",
        }
        if history_row_is_current is not None and not history_row_is_current(candidate, lineup):
            continue
        new_rows.append(candidate)
        existing.add(key)

    write_header = not path.is_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if write_header:
            w.writeheader()
        for row in new_rows:
            w.writerow(row)
    return path


def write_store_derived(store: str, day: str, fetched_at: str | None = None) -> dict:
    data = compute_order_and_ceiling(store, day)
    if not data:
        return {"ok": False, "store": store, "day": day, "reason": "no units"}

    fetched_at = fetched_at or now_tokyo().strftime("%Y-%m-%d %H:%M")
    rows = data["rows"]
    order = data["order"]
    ceiling_units = data["ceiling_units"]
    model_meta = data["model_meta"]
    sit_by_model = data["sit_by_model"]

    day_dir = day_store_dir(day, store)
    store_dir_path = store_dir(store)
    day_dir.mkdir(parents=True, exist_ok=True)

    bd_rows = []
    for r in rows:
        meta = model_meta.get(r.get("model") or "—", {})
        bd_rows.append(
            {
                "日付": day,
                "店": store,
                "台番号": r.get("unit") or "",
                "機種": r.get("model") or "",
                "累計スタート": az.st_of(r) if az.st_of(r) is not None else "",
                "大当り回数": az.hits_of(r) if az.hits_of(r) is not None else "",
                "初当り回数": az.first_of(r) if az.first_of(r) is not None else "",
                "差玉順位": r.get("rank") if r.get("rank") is not None else "",
                "BD等価": meta.get("bd_eq") or "",
                "BD28玉": meta.get("bd28") or "",
                "天井": meta.get("ceiling") or "",
                "遊タイム": meta.get("yutime") or "",
                "天井遊タイム有": "yes" if meta.get("has_ceil") else "no",
            }
        )
    bd_fields = list(bd_rows[0].keys()) if bd_rows else [
        "日付", "店", "台番号", "機種", "累計スタート", "大当り回数", "初当り回数",
        "差玉順位", "BD等価", "BD28玉", "天井", "遊タイム", "天井遊タイム有",
    ]
    for base in (store_dir_path, day_dir):
        _write_csv(base / f"BD付き全台_{day}.csv", bd_fields, bd_rows)

    ceil_rows = []
    for r in sorted(ceiling_units, key=lambda x: (x.get("model") or "", str(x.get("unit") or ""))):
        meta = model_meta[r["model"]]
        sit = sit_by_model.get(r["model"]) or {}
        ceil_rows.append(
            {
                "日付": day,
                "店": store,
                "台番号": r.get("unit") or "",
                "機種": r.get("model") or "",
                "累計スタート": az.st_of(r) if az.st_of(r) is not None else "",
                "大当り回数": az.hits_of(r) if az.hits_of(r) is not None else "",
                "BD等価": meta.get("bd_eq") or "",
                "BD28玉": meta.get("bd28") or "",
                "天井": meta.get("ceiling") or "",
                "遊タイム": meta.get("yutime") or "",
                "座る基準ST": sit.get("sit_start") if sit.get("sit_start") is not None else "",
                "線メモ": sit.get("line_note") or "",
            }
        )
    ceil_fields = [
        "日付", "店", "台番号", "機種", "累計スタート", "大当り回数",
        "BD等価", "BD28玉", "天井", "遊タイム", "座る基準ST", "線メモ",
    ]
    for base in (store_dir_path, day_dir):
        _write_csv(base / f"天井全台_{day}.csv", ceil_fields, ceil_rows)

    order_rows = []
    for i, r in enumerate(order, 1):
        meta = model_meta.get(r.get("model") or "—", {})
        order_rows.append(
            {
                "順": i,
                "台番号": r.get("unit") or "",
                "機種": r.get("model") or "",
                "累計スタート": az.st_of(r) if az.st_of(r) is not None else "",
                "大当り回数": az.hits_of(r) if az.hits_of(r) is not None else "",
                "BD等価": meta.get("bd_eq") or "",
                "BD28玉": meta.get("bd28") or "",
                "種別": "通常測り",
            }
        )
    order_fields = ["順", "台番号", "機種", "累計スタート", "大当り回数", "BD等価", "BD28玉", "種別"]
    for base in (store_dir_path, day_dir):
        _write_csv(base / f"狙い順_{day}.csv", order_fields, order_rows)
        _write_csv(base / f"1時間おすすめ_{day}.csv", order_fields, order_rows)

    high_st_top, high_st_note, _, _ = az.build_high_st_low_hits_rank(rows)
    high_st_rows = []
    for i, r in enumerate(high_st_top, 1):
        jp = az.jackpot_den(r)
        high_st_rows.append(
            {
                "順": i,
                "台番号": r.get("unit") or "",
                "機種": r.get("model") or "",
                "累計スタート": az.st_of(r) if az.st_of(r) is not None else "",
                "大当り回数": az.hits_of(r) if az.hits_of(r) is not None else "",
                "初当り回数": az.first_of(r) if az.first_of(r) is not None else "",
                "大当り確率": az.fmt_rate(jp) if jp is not None else "",
                "差玉順位": r.get("rank") if r.get("rank") is not None else "",
                "ST÷(大当り+1)": round(az.st_of(r) / (az.hits_of(r) + 1), 1)
                if az.st_of(r) is not None and az.hits_of(r) is not None
                else "",
            }
        )
    high_st_fields = [
        "順", "台番号", "機種", "累計スタート", "大当り回数", "初当り回数",
        "大当り確率", "差玉順位", "ST÷(大当り+1)",
    ]
    for base in (store_dir_path, day_dir):
        _write_csv(base / f"スタート多大当り少上位20_{day}.csv", high_st_fields, high_st_rows)

    hist = append_unit_history(store, day, fetched_at, rows, model_meta)
    return {
        "ok": True,
        "store": store,
        "day": day,
        "units": len(rows),
        "order": len(order),
        "ceiling": len(ceiling_units),
        "history": str(hist.relative_to(ROOT)),
        "fetched_at": fetched_at,
    }


def sync_machine_specs(day: str | None = None) -> dict:
    """攻略情報/機種スペック.csv に、各店の最新（または指定日）全台を全行書き込む。"""
    guides = brief.load_guides()
    day = day or brief.today_tokyo()
    out_rows: list[dict] = []
    for store in load_store_names():
        src = store_dir(store) / f"全台データ_{day}.csv"
        if not src.is_file():
            # 最新の全台CSVを探す
            cands = sorted(store_dir(store).glob("全台データ_*.csv"), reverse=True)
            if not cands:
                continue
            src = cands[0]
            use_day = src.stem.replace("全台データ_", "")
        else:
            use_day = day
        with src.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                model = r.get("機種") or ""
                g = brief.match_guide(model, guides) if model else None
                out_rows.append(
                    {
                        "日付": use_day,
                        "店": store,
                        "台番号": r.get("台番号") or "",
                        "機種": model,
                        "累計スタート": r.get("累計スタート") or "",
                        "大当り回数": r.get("大当り回数") or "",
                        "初当り回数": r.get("初当り回数") or "",
                        "最高出玉": r.get("最高出玉") or "",
                        "レート": r.get("レート") or "",
                        "mdc": r.get("mdc") or "",
                        "設置台数": r.get("設置台数") or "",
                        "BD等価": (g or {}).get("border_eq") or "",
                        "BD28玉": (g or {}).get("border_28") or "",
                        "天井": brief.short_flag((g or {}).get("ceiling")) if g else "",
                        "遊タイム": brief.short_flag((g or {}).get("yutime")) if g else "",
                        "タイプ": (g or {}).get("type") or "",
                        "メーカー": (g or {}).get("maker") or "",
                    }
                )
    fields = [
        "日付", "店", "台番号", "機種", "累計スタート", "大当り回数", "初当り回数",
        "最高出玉", "レート", "mdc", "設置台数", "BD等価", "BD28玉", "天井", "遊タイム",
        "タイプ", "メーカー",
    ]
    _write_csv(SPECS_PATH, fields, out_rows)
    return {"ok": True, "path": str(SPECS_PATH.relative_to(ROOT)), "rows": len(out_rows)}


def export_after_collect(store: str, day: str, fetched_at: str | None = None) -> dict:
    archive_info: dict = {}
    try:
        from archive_irekae import archive_store

        archive_info = archive_store(store)
    except Exception as e:  # noqa: BLE001
        archive_info = {"ok": False, "reason": str(e)}
    derived = write_store_derived(store, day, fetched_at=fetched_at)
    specs = sync_machine_specs(day)
    history_rows = 0
    try:
        from archive_irekae import live_history_rows

        history_rows = len(live_history_rows(store))
    except Exception:  # noqa: BLE001
        history_rows = 0
    return {
        "derived": derived,
        "specs": specs,
        "archive": archive_info,
        "history_rows_current": history_rows,
        "needs_ai": False,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", default="")
    ap.add_argument("--day", default="")
    ap.add_argument("--sync-specs-only", action="store_true")
    args = ap.parse_args()
    day = args.day or brief.today_tokyo()
    if args.sync_specs_only:
        print(json.dumps(sync_machine_specs(day), ensure_ascii=False))
        return 0
    store = require_one_store(args.store)
    print(json.dumps(export_after_collect(store, day), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

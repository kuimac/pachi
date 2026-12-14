#!/usr/bin/env python3
"""店舗比較・電ホ向き比較（AI不使用）。CSVとstdoutのJSON/表だけ。

例:
  python3 tools/compare_stores.py 中山UNO 楽園町田店 --denho
  python3 tools/compare_stores.py --stores 中山UNO,楽園町田店 --denho
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from paths import day_dir  # noqa: E402

import analysis_exports as ax  # noqa: E402
import brief  # noqa: E402
from store_registry import require_one_store  # noqa: E402

HANE_KW = ("ハネ", "はね", "デジハネ", "電音", "シャカ", "ファミスタ", "ポチッ", "おだて", "トキオ", "ニュートキオ")


def store_stats(store: str, day: str) -> dict:
    data = ax.compute_order_and_ceiling(store, day)
    if not data:
        return {"store": store, "ok": False}
    rows = data["rows"]
    ceiling = data["ceiling_units"]
    hane_models: dict[str, int] = {}
    for r in rows:
        m = r.get("model") or ""
        if any(k in m for k in HANE_KW):
            hane_models[m] = hane_models.get(m, 0) + 1
    blocks = brief.load_store_blocks().get(store) or {}
    return {
        "store": store,
        "ok": True,
        "units": len(rows),
        "models": len({r.get("model") for r in rows}),
        "ceiling_units": len(ceiling),
        "hane_units": sum(hane_models.values()),
        "hane_models": hane_models,
        "exchange": (blocks.get("交換") or "").strip(),
        "order": [
            {"順": i, "台番号": r.get("unit"), "機種": r.get("model")}
            for i, r in enumerate(data["order"], 1)
        ],
    }


def denho_recommend(stats: list[dict]) -> dict:
    ok = [s for s in stats if s.get("ok")]
    if not ok:
        return {"recommend": None, "reason": "比較可能な店なし"}
    # 電ホ: ハネ系台数 → 天井台数 → 総台数
    ranked = sorted(
        ok,
        key=lambda s: (s.get("hane_units") or 0, s.get("ceiling_units") or 0, s.get("units") or 0),
        reverse=True,
    )
    best = ranked[0]
    reason_parts = [
        f"ハネ/電サポ寄り {best.get('hane_units')}台",
        f"天井・遊タイム {best.get('ceiling_units')}台",
        f"交換 {best.get('exchange') or '—'}",
    ]
    return {
        "recommend": best["store"],
        "reason": " / ".join(reason_parts),
        "ranking": [s["store"] for s in ranked],
    }


def write_compare_csv(day: str, stats: list[dict], denho: dict) -> Path:
    out = day_dir(day) / f"店舗比較_{day}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = ["店", "台数", "機種数", "天井遊タイム台", "ハネ系台", "交換", "電ホ推奨"]
    with out.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for s in stats:
            if not s.get("ok"):
                continue
            w.writerow(
                {
                    "店": s["store"],
                    "台数": s["units"],
                    "機種数": s["models"],
                    "天井遊タイム台": s["ceiling_units"],
                    "ハネ系台": s["hane_units"],
                    "交換": s.get("exchange") or "",
                    "電ホ推奨": "yes" if denho.get("recommend") == s["store"] else "",
                }
            )
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("stores_pos", nargs="*", help="店名（位置引数。複数可）")
    ap.add_argument("--stores", default="", help="カンマ区切り店名")
    ap.add_argument("--day", default="")
    ap.add_argument("--denho", action="store_true", help="電ホ推奨を出す")
    args = ap.parse_args()
    day = args.day or brief.today_tokyo()
    raw: list[str] = []
    if args.stores:
        raw.extend([s for s in args.stores.split(",") if s.strip()])
    raw.extend([s for s in (args.stores_pos or []) if s.strip()])
    # カンマを含む位置引数も分割
    stores_raw: list[str] = []
    for s in raw:
        stores_raw.extend([p for p in s.split(",") if p.strip()])
    if len(stores_raw) < 2:
        ap.error("比較する店を2店以上指定（例: python3 tools/compare_stores.py 中山UNO 楽園町田店 --denho）")
    stores = [require_one_store(s.strip()) for s in stores_raw]
    stats = [store_stats(s, day) for s in stores]
    denho = denho_recommend(stats) if args.denho or len(stores) >= 2 else {}
    path = write_compare_csv(day, stats, denho)
    print(
        json.dumps(
            {"ok": True, "day": day, "stats": stats, "denho": denho, "csv": str(path.relative_to(ROOT)), "needs_ai": False},
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

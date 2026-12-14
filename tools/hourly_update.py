#!/usr/bin/env python3
"""時間次更新: 出玉ランキング取得＋差分CSV＋狙い順/確率の再計算（全台再取得しない）。

例:
  python3 tools/hourly_update.py --store 中山UNO
  python3 tools/hourly_update.py --store 中山UNO --publish
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import analysis_exports as ax  # noqa: E402
import brief  # noqa: E402
from store_registry import can_collect, require_one_store  # noqa: E402


def run(cmd: list[str]) -> int:
    print("+", " ".join(cmd), flush=True)
    return subprocess.call(cmd, cwd=ROOT)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--store", required=True)
    ap.add_argument("--day", default="")
    ap.add_argument("--sleep", type=float, default=1.5)
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--build-only", action="store_true", help="HTML生成のみ（pushしない）")
    args = ap.parse_args()

    store = require_one_store(args.store)
    day = args.day or brief.today_tokyo()
    if not can_collect(store):
        print(json.dumps({"ok": False, "needs_ai": False, "reason": "not site777", "store": store}, ensure_ascii=False))
        return 1

    # ランキングのみ取得（全台は触らない）
    rc = run(
        [
            sys.executable,
            "tools/prefetch_ranks.py",
            "--store",
            store,
            "--mode",
            "adhoc",
            "--day",
            day,
            "--sleep",
            str(args.sleep),
        ]
    )
    if rc:
        print(json.dumps({"ok": False, "needs_ai": False, "step": "prefetch_ranks", "store": store}, ensure_ascii=False))
        return rc

    # 差分MD（brief）
    run([sys.executable, "tools/brief.py", "diff", store, "--day", day, "--save"])

    # 確率・派生CSV・狙い順（既存全台＋新ランキング）
    run([sys.executable, "tools/update_hit_rates.py", "--store", store, "--day", day])
    derived = ax.export_after_collect(store, day)

    # 判断MDの確率節だけ更新（狙い順全文は触らない＝既存方針）
    run([sys.executable, "tools/analyze_store.py", "--store", store, "--day", day, "--rankings-only"])

    # 狙い順CSVは最新冷台計算で更新済み。MDの通常測りを軽く同期したい場合はフルanalyzeだが
    # 時間次は「ランキング差分＋CSV」優先のため MD 狙い順は触らない。

    if args.publish or args.build_only:
        pub = ["./tools/publish.sh", f"Hourly {store} {day}"]
        if args.build_only:
            pub.append("--build-only")
        else:
            pub.append("--incremental")
        run(pub)

    out = {
        "ok": True,
        "needs_ai": False,
        "store": store,
        "day": day,
        "mode": "hourly",
        "derived": derived,
    }
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

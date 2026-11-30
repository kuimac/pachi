#!/usr/bin/env python3
"""1店舗のスマスロ収集・分析をスクリプトで回す。AIは呼ばない。

複数店は本スクリプトを店ごとに複数回叩く。
分析の終了コード 2 は `スマスロAI依頼.md` があるとき。0 なら会話側はMDを開かない。

例:
  python3 tools/run_slot.py --store 楽園町田店 --collect --analyze
  python3 tools/run_slot.py --store 楽園池袋店 --analyze
  for s in 楽園町田店 楽園池袋店; do
    python3 tools/run_slot.py --store "$s" --collect --analyze
    sleep 45
  done
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from fetch_site777_all_units import STORES  # noqa: E402
from store_registry import require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def default_day() -> str:
    n = now_tokyo()
    if n.hour < 10:
        return (n - timedelta(days=1)).strftime("%Y-%m-%d")
    return n.strftime("%Y-%m-%d")


def run(cmd: list[str]) -> int:
    print("+", " ".join(cmd), flush=True)
    return subprocess.call(cmd, cwd=ROOT)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True, help="正規店名（1店のみ）")
    ap.add_argument("--day", default="")
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--sleep", type=float, default=2.0)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--retry-backoff", type=float, default=45.0)
    ap.add_argument("--limit", type=int, default=0, help="収集の機種上限。確認用。本番は0")
    args = ap.parse_args()
    if not args.collect and not args.analyze and not args.publish:
        ap.error("--collect / --analyze / --publish のどれかを指定")

    store = require_one_store(args.store)
    day = args.day or default_day()
    needs_ai = False
    failures = 0
    skipped = store not in STORES

    if args.collect:
        if skipped:
            print(f"[skip-collect] {store}: Site Seven 未接続", flush=True)
            failures += 1
        else:
            code = run(
                [
                    sys.executable,
                    "tools/fetch_slot_store.py",
                    "--store",
                    store,
                    "--day",
                    day,
                    "--sleep",
                    str(args.sleep),
                    "--retries",
                    str(args.retries),
                    "--retry-backoff",
                    str(args.retry_backoff),
                    "--limit",
                    str(args.limit),
                ]
            )
            if code:
                failures += 1

    if args.analyze:
        code = run(
            [sys.executable, "tools/analyze_slot_store.py", "--store", store, "--day", day]
        )
        if code == 2:
            needs_ai = True
        elif code:
            failures += 1

    if args.publish and failures == 0:
        msg = f"Run slot {store} {day} collect={int(args.collect)} analyze={int(args.analyze)}"
        if run(["./tools/publish.sh", msg]):
            failures += 1

    summary = {
        "ok": failures == 0,
        "needs_ai": needs_ai,
        "store": store,
        "day": day,
        "failures": failures,
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if failures:
        return 1
    return 2 if needs_ai else 0


if __name__ == "__main__":
    raise SystemExit(main())

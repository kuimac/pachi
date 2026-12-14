#!/usr/bin/env python3
"""1店（または複数店）の収集・分析・publish。通常は needs_ai=false で完結。

短い指示例:
  UNO 午後 → --store 中山UNO --collect --analyze --publish
  時間次   → tools/hourly_update.py --store 中山UNO --publish
  両店比較 → tools/compare_stores.py --stores 中山UNO,楽園町田店 --denho

例:
  python3 tools/run_pachi.py --store 中山UNO --collect --analyze --publish
  python3 tools/run_pachi.py --stores 中山UNO,楽園町田店 --collect --analyze --sleep 1.5
  python3 tools/run_pachi.py --list
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from store_registry import (  # noqa: E402
    can_collect,
    info_only_stores,
    load_store_names,
    require_one_store,
    site777_stores,
)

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


def run_one(
    store: str,
    *,
    day: str,
    mode: str,
    do_collect: bool,
    do_analyze: bool,
    do_publish: bool,
    sleep: float,
    retries: int,
    retry_backoff: float,
    no_dmm_uno: bool,
    build_only: bool,
) -> dict:
    failures = 0
    collected = False
    analyzed = False
    skipped_collect = False
    needs_ai = False

    if do_collect:
        if not can_collect(store):
            print(f"[skip-collect] {store}: Site Seven 未接続")
            skipped_collect = True
        else:
            cmd = [
                sys.executable,
                "tools/collect_store.py",
                "--store",
                store,
                "--day",
                day,
                "--mode",
                "morning" if mode == "morning" else "adhoc",
                "--sleep",
                str(sleep),
                "--retries",
                str(retries),
                "--retry-backoff",
                str(retry_backoff),
            ]
            if no_dmm_uno:
                cmd.append("--no-dmm-uno")
            code = run(cmd)
            if code:
                failures += 1
                needs_ai = True  # 取得失敗時のみ AI 確認候補
            else:
                collected = True

    if do_analyze:
        code = run(
            [
                sys.executable,
                "tools/analyze_store.py",
                "--store",
                store,
                "--day",
                day,
                "--mode",
                mode,
            ]
        )
        if code:
            failures += 1
            needs_ai = True
        else:
            analyzed = True

    if do_publish:
        msg = f"Run pachi {store} {day} collect={int(do_collect)} analyze={int(do_analyze)}"
        pub = ["./tools/publish.sh", msg, "--incremental"]
        if build_only:
            pub = ["./tools/publish.sh", msg, "--build-only", "--incremental"]
        if run(pub):
            failures += 1

    summary_csv = f"{day}/{store}/1時間おすすめ_{day}.csv"
    return {
        "ok": failures == 0,
        "failures": failures,
        "store": store,
        "collected": collected,
        "analyzed": analyzed,
        "skipped_collect": skipped_collect,
        "day": day,
        "needs_ai": needs_ai,
        "summary_csv": summary_csv if analyzed or collected else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", default="", help="正規店名（1店）")
    ap.add_argument("--stores", default="", help="カンマ区切り複数店（内部は1店ずつ＋sleep）")
    ap.add_argument("--day", default="")
    ap.add_argument("--mode", choices=["morning", "afternoon", "adhoc"], default="adhoc")
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--analyze", action="store_true")
    ap.add_argument("--publish", action="store_true")
    ap.add_argument("--build-only", action="store_true", help="HTML生成のみ（pushしない）")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--sleep", type=float, default=1.5)
    ap.add_argument("--store-gap", type=float, default=45.0, help="複数店の店間待機秒")
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--retry-backoff", type=float, default=60.0)
    ap.add_argument("--no-dmm-uno", action="store_true")
    args = ap.parse_args()

    if args.list:
        print(
            json.dumps(
                {
                    "all": load_store_names(),
                    "site777": site777_stores(),
                    "info_only": info_only_stores(),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if not args.collect and not args.analyze and not args.publish and not args.build_only:
        ap.error("少なくとも --collect / --analyze / --publish / --build-only のどれかを指定")

    stores: list[str] = []
    if args.stores:
        stores = [require_one_store(s.strip()) for s in args.stores.split(",") if s.strip()]
    elif args.store:
        stores = [require_one_store(args.store)]
    else:
        ap.error("--store または --stores が必要")

    day = args.day or default_day()
    results = []
    for i, store in enumerate(stores):
        if i and args.collect:
            time.sleep(args.store_gap)
        results.append(
            run_one(
                store,
                day=day,
                mode=args.mode,
                do_collect=args.collect,
                do_analyze=args.analyze,
                do_publish=args.publish or args.build_only,
                sleep=args.sleep,
                retries=args.retries,
                retry_backoff=args.retry_backoff,
                no_dmm_uno=args.no_dmm_uno,
                build_only=args.build_only,
            )
        )

    needs_ai = any(r.get("needs_ai") for r in results)
    summary = {
        "ok": all(r.get("ok") for r in results),
        "needs_ai": needs_ai,
        "day": day,
        "mode": args.mode,
        "results": results,
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    # スマスロ同様: needs_ai true → exit 2（AIは例外時だけ）
    if needs_ai:
        return 2
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

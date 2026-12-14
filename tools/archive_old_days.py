#!/usr/bin/env python3
"""古い日付フォルダを data/archive/days/ へ移す（既定: 30日超）。

例:
  python3 tools/archive_old_days.py
  python3 tools/archive_old_days.py --days 45 --dry-run
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from paths import DATA_ARCHIVE_DAYS, DATA_DAYS  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=30, help="この日数より古い日付をアーカイブ")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--git-mv", action="store_true", help="git mv を使う（既定は shutil.move）")
    args = ap.parse_args()

    cutoff = datetime.now(TZ).date() - timedelta(days=args.days)
    DATA_ARCHIVE_DAYS.mkdir(parents=True, exist_ok=True)
    moved = []
    if not DATA_DAYS.is_dir():
        print(f"no {DATA_DAYS}")
        return 0
    for p in sorted(DATA_DAYS.iterdir()):
        if not p.is_dir():
            continue
        try:
            d = date.fromisoformat(p.name)
        except ValueError:
            continue
        if d >= cutoff:
            continue
        dst = DATA_ARCHIVE_DAYS / p.name
        if dst.exists():
            print(f"[skip] exists {dst}")
            continue
        print(f"[archive] {p.name} -> data/archive/days/ (cutoff {cutoff})")
        if args.dry_run:
            moved.append(p.name)
            continue
        if args.git_mv:
            subprocess.check_call(
                ["git", "mv", str(p.relative_to(ROOT)), str(dst.relative_to(ROOT))],
                cwd=ROOT,
            )
        else:
            shutil.move(str(p), str(dst))
        moved.append(p.name)
    print({"ok": True, "cutoff": str(cutoff), "moved": moved, "count": len(moved)})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

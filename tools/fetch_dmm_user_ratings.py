#!/usr/bin/env python3
"""DMMぱちタウンのユーザー評価を攻略機種ぶん取得する。

使い方:
  python3 tools/fetch_dmm_user_ratings.py --dry-run
  python3 tools/fetch_dmm_user_ratings.py
  python3 tools/fetch_dmm_user_ratings.py --only "電音部" --limit 5
  python3 tools/fetch_dmm_user_ratings.py --refresh   # 既存キャッシュも再取得

出力:
  content/攻略情報/ユーザー評価.json
  content/攻略情報/ユーザー評価.csv
  tools/prefetch_snapshots/dmm_user_ratings_last.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import fetch_dmm_jackpot_images as dmm
from paths import guides_dir

ROOT = Path(__file__).resolve().parents[1]
GUIDE_DIR = guides_dir()
OUT_JSON = GUIDE_DIR / "ユーザー評価.json"
OUT_CSV = GUIDE_DIR / "ユーザー評価.csv"
REPORT_PATH = ROOT / "tools" / "prefetch_snapshots" / "dmm_user_ratings_last.json"
SKIP = {
    "パチンコ用語一覧.md",
    "オカルトパチンコ動作一覧.md",
    "スペック一覧.csv",
    "ユーザー評価.json",
    "ユーザー評価.csv",
}
TOKYO = ZoneInfo("Asia/Tokyo")


def parse_user_rating(html: str) -> tuple[float | None, int | None]:
    """Return (rating 0-5, review_count)."""
    block_m = re.search(
        r'class="machine-userreview"(.*?)</div>\s*</div>\s*<div class="contents-right"',
        html,
        flags=re.S,
    )
    block = block_m.group(1) if block_m else html
    rating = None
    count = None
    pm = re.search(r'class="point"[^>]*>\s*([0-9]+(?:\.[0-9]+)?)\s*<', block)
    if pm:
        rating = float(pm.group(1))
    cm = re.search(r'ユーザー評価<span class="count">[（(]\s*([0-9,]+)\s*件\s*[）)]</span>', block)
    if not cm:
        cm = re.search(r'class="count">[（(]\s*([0-9,]+)\s*件', block)
    if cm:
        count = int(cm.group(1).replace(",", ""))
    return rating, count


def load_existing() -> dict[str, dict]:
    if not OUT_JSON.is_file():
        return {}
    try:
        data = json.loads(OUT_JSON.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {}
    out: dict[str, dict] = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        stem = str(row.get("stem") or "")
        if stem:
            out[stem] = row
    return out


def guide_files() -> list[Path]:
    return sorted(
        p
        for p in GUIDE_DIR.glob("*.md")
        if p.name not in SKIP and not p.name.startswith(".")
    )


def write_outputs(items: list[dict], fetched_at: str) -> None:
    items_sorted = sorted(
        items,
        key=lambda r: (
            0 if r.get("rating") is not None else 1,
            -(float(r["rating"]) if r.get("rating") is not None else 0.0),
            -(int(r["review_count"]) if r.get("review_count") is not None else -1),
            str(r.get("name") or ""),
        ),
    )
    for i, row in enumerate(items_sorted, start=1):
        row["rank"] = i if row.get("rating") is not None else None

    payload = {
        "source": "DMMぱちタウン ユーザー評価",
        "source_url_template": "https://p-town.dmm.com/machines/{machine_id}",
        "fetched_at": fetched_at,
        "count": len(items_sorted),
        "rated_count": sum(1 for r in items_sorted if r.get("rating") is not None),
        "items": items_sorted,
    }
    OUT_JSON.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    with OUT_CSV.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "rank",
                "name",
                "stem",
                "machine_id",
                "rating",
                "review_count",
                "dmm_title",
                "machine_url",
            ],
        )
        w.writeheader()
        for row in items_sorted:
            w.writerow({k: row.get(k) for k in w.fieldnames})

    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.7)
    ap.add_argument("--refresh", action="store_true", help="既存評価も再取得")
    args = ap.parse_args()

    existing = {} if args.refresh else load_existing()
    only = (args.only or "").strip()
    fetched_at = datetime.now(TOKYO).strftime("%Y-%m-%d %H:%M（Asia/Tokyo）")

    targets: list[Path] = []
    for path in guide_files():
        if only and only not in path.stem:
            continue
        targets.append(path)
    if args.limit > 0:
        targets = targets[: args.limit]

    results: dict[str, dict] = dict(existing)
    errors: list[str] = []
    fetched = 0
    skipped = 0

    for path in targets:
        stem = path.stem
        text = path.read_text(encoding="utf-8")
        title_m = re.search(r"^#\s+(.+)$", text, re.M)
        name = title_m.group(1).strip() if title_m else stem

        cached = existing.get(stem)
        if (
            cached
            and cached.get("rating") is not None
            and not args.refresh
            and (not only)  # --only のときは対象を取り直す
        ):
            skipped += 1
            results[stem] = cached
            continue

        mid = dmm.existing_machine_id(text)
        method = "guide_link"
        dmm_title = ""
        if not mid:
            try:
                mid, method, dmm_title = dmm.resolve_machine(stem, text)
            except Exception as e:  # noqa: BLE001
                errors.append(f"{stem}: resolve failed: {e}")
                results[stem] = {
                    "stem": stem,
                    "name": name,
                    "machine_id": None,
                    "rating": None,
                    "review_count": None,
                    "dmm_title": None,
                    "machine_url": None,
                    "error": str(e),
                }
                continue

        if not mid:
            results[stem] = {
                "stem": stem,
                "name": name,
                "machine_id": None,
                "rating": None,
                "review_count": None,
                "dmm_title": None,
                "machine_url": None,
                "error": "machine_id not found",
            }
            errors.append(f"{stem}: no machine_id")
            continue

        url = f"https://p-town.dmm.com/machines/{mid}"
        if args.dry_run:
            print(f"[dry] {stem} -> {url} ({method})")
            results[stem] = {
                "stem": stem,
                "name": name,
                "machine_id": mid,
                "rating": None,
                "review_count": None,
                "dmm_title": dmm_title or None,
                "machine_url": url,
                "dry_run": True,
            }
            continue

        try:
            code, body, _ = dmm.fetch(url, referer="https://p-town.dmm.com/")
            if isinstance(body, bytes):
                body = body.decode("utf-8", "replace")
            if dmm.is_cloudflare_block(code, body):
                raise RuntimeError(f"Cloudflare/block http={code}")
            if code != 200:
                raise RuntimeError(f"http={code}")
            rating, count = parse_user_rating(body)
            title_tag = re.search(r"<title>([^|<]+)", body)
            page_title = title_tag.group(1).strip() if title_tag else ""
            results[stem] = {
                "stem": stem,
                "name": name,
                "machine_id": mid,
                "rating": rating,
                "review_count": count,
                "dmm_title": dmm_title or page_title or None,
                "machine_url": url,
                "match_method": method,
            }
            fetched += 1
            print(
                f"[ok] {stem}: rating={rating} count={count} id={mid}",
                flush=True,
            )
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            errors.append(f"{stem}: {msg}")
            results[stem] = {
                "stem": stem,
                "name": name,
                "machine_id": mid,
                "rating": None,
                "review_count": None,
                "dmm_title": dmm_title or None,
                "machine_url": url,
                "error": msg,
            }
            print(f"[fail] {stem}: {msg}", flush=True)
            if "Cloudflare" in msg or "block" in msg:
                print("[stop] blocked; writing partial results", flush=True)
                break

        time.sleep(max(0.0, args.sleep))

    items = list(results.values())
    # keep only known guides if --only wasn't a partial experiment that should merge
    known = {p.stem for p in guide_files()}
    items = [r for r in items if r.get("stem") in known]

    if not args.dry_run:
        write_outputs(items, fetched_at)

    summary = {
        "fetched_at": fetched_at,
        "targets": len(targets),
        "fetched": fetched,
        "skipped_cached": skipped,
        "rated": sum(1 for r in items if r.get("rating") is not None),
        "errors": len(errors),
        "out_json": str(OUT_JSON.relative_to(ROOT)),
        "out_csv": str(OUT_CSV.relative_to(ROOT)),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if errors:
        print("errors:", *errors[:20], sep="\n  ")
    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())

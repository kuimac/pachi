#!/usr/bin/env python3
"""DMM P-town の機種メイン写真を取得し、攻略MDへ『機種写真』セクションを付ける。

保存先: content/攻略情報/images/machines/<stem>.jpg
画像URL: https://cdn.p-town.dmm.com/machines/<id>/image.jpg

使い方:
  python3 tools/fetch_dmm_machine_photos.py --dry-run
  python3 tools/fetch_dmm_machine_photos.py
  python3 tools/fetch_dmm_machine_photos.py --only "ドラムde電音部"
  python3 tools/fetch_dmm_machine_photos.py --limit 20 --sleep 0.8
"""

from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from paths import guides_dir
import fetch_dmm_jackpot_images as dmm

GUIDE_DIR = guides_dir()
IMG_DIR = GUIDE_DIR / "images" / "machines"
REPORT_PATH = ROOT / "tools" / "prefetch_snapshots" / "dmm_machine_photos_last.json"
SKIP = {
    "パチンコ用語一覧.md",
    "オカルトパチンコ動作一覧.md",
    "スペック一覧.md",
}
MIN_JPEG = 12_000


def has_h2(text: str, title: str) -> bool:
    return bool(re.search(rf"^##\s*{re.escape(title)}\s*$", text, re.M))


def replace_or_insert_photo(text: str, stem: str, machine_id: str, have_image: bool) -> str:
    if have_image:
        body = (
            f"![機種写真](images/machines/{stem}.jpg)\n\n"
            f"出典: [DMM P-town {stem}](https://p-town.dmm.com/machines/{machine_id})\n"
        )
    else:
        body = (
            "機種写真は未取得（DMM非掲載または一致機種なし）。"
            "大当り詳細・ゲームフロー画像がある場合は各セクションを参照。\n"
        )
    block = f"## 機種写真\n\n{body}"
    if has_h2(text, "機種写真"):
        return re.sub(
            rf"^##\s*機種写真\s*\n.*?(?=\n## |\Z)",
            block.rstrip() + "\n",
            text,
            count=1,
            flags=re.S | re.M,
        )
    # 基本情報の直後
    m = re.search(r"(## 基本情報\n.*?)(\n## )", text, flags=re.S)
    if m:
        return text[: m.end(1)] + "\n" + block.rstrip() + "\n" + text[m.start(2) + 1 :]
    m2 = re.search(r"(^#[^\n]*\n+)", text)
    if m2:
        return text[: m2.end(1)] + block.rstrip() + "\n\n" + text[m2.end(1) :]
    return block.rstrip() + "\n\n" + text


def already_has_photo_file(stem: str) -> Path | None:
    for name in (
        f"{stem}.jpg",
        f"{stem}.jpeg",
        f"{stem}.webp",
        f"{stem}.png",
    ):
        p = IMG_DIR / name
        if p.is_file() and p.stat().st_size >= MIN_JPEG:
            return p
    return None


def download_main(machine_id: str, dest: Path, *, dry_run: bool) -> bool:
    url = f"https://cdn.p-town.dmm.com/machines/{machine_id}/image.jpg"
    if dry_run:
        return True
    code, raw, _ = dmm.fetch(url, referer="https://p-town.dmm.com/", binary=True)
    if isinstance(raw, str):
        raw = raw.encode("utf-8", "replace")
    if dmm.is_cloudflare_block(code, raw):
        raise RuntimeError(f"Cloudflare/block on machine photo http={code} id={machine_id}")
    if code != 200 or len(raw) < MIN_JPEG or raw[:2] != b"\xff\xd8":
        # try filtered jpeg
        url2 = (
            f"https://cdn.p-town.dmm.com/machines/{machine_id}/"
            f"filters:format(jpeg):no_upscale()/image.jpg"
        )
        code, raw, _ = dmm.fetch(url2, referer="https://p-town.dmm.com/", binary=True)
        if isinstance(raw, str):
            raw = raw.encode("utf-8", "replace")
        if code != 200 or len(raw) < MIN_JPEG or raw[:2] != b"\xff\xd8":
            return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return True


def process_one(path: Path, *, dry_run: bool, sleep_s: float) -> dict:
    stem = path.stem
    text = path.read_text(encoding="utf-8")
    result = {
        "guide": path.name,
        "stem": stem,
        "machine_id": None,
        "fetched": False,
        "linked": False,
        "skipped_existing": False,
        "failed": False,
        "error": "",
    }
    existing = already_has_photo_file(stem)
    try:
        mid, method, title = dmm.resolve_machine(stem, text)
        result["machine_id"] = mid
        result["match"] = method
        result["dmm_title"] = title
    except Exception as e:  # noqa: BLE001
        result["failed"] = True
        result["error"] = str(e)
        if not dry_run:
            # still insert placeholder section if missing
            if not has_h2(text, "機種写真"):
                path.write_text(replace_or_insert_photo(text, stem, "", False), encoding="utf-8")
                result["linked"] = True
        return result

    dest = IMG_DIR / f"{stem}.jpg"
    if existing:
        result["skipped_existing"] = True
        have = True
    else:
        try:
            have = download_main(mid, dest, dry_run=dry_run)
            result["fetched"] = have
            if not have:
                result["failed"] = True
                result["error"] = "image download failed"
        except Exception as e:  # noqa: BLE001
            result["failed"] = True
            result["error"] = str(e)
            have = False

    if not dry_run:
        have_file = bool(existing) or dest.is_file()
        path.write_text(
            replace_or_insert_photo(text, stem, mid, have and have_file),
            encoding="utf-8",
        )
        result["linked"] = True

    time.sleep(sleep_s)
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.6)
    args = ap.parse_args()

    files = sorted(GUIDE_DIR.glob("*.md"))
    results = []
    for path in files:
        if path.name in SKIP:
            continue
        if args.only and args.only not in path.stem:
            continue
        results.append(process_one(path, dry_run=args.dry_run, sleep_s=args.sleep))
        if args.limit and len(results) >= args.limit:
            break

    fetched = sum(1 for r in results if r.get("fetched"))
    linked = sum(1 for r in results if r.get("linked"))
    failed = [r for r in results if r.get("failed")]
    report = {
        "ok": not failed or fetched > 0,
        "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "guides": len(results),
        "fetched": fetched,
        "linked": linked,
        "failed": failed,
        "results": results,
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not args.dry_run:
        REPORT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"done guides={len(results)} fetched={fetched} linked={linked} "
        f"failed={len(failed)} dry_run={args.dry_run}"
    )
    for r in failed[:20]:
        print(f"  FAIL {r['guide']}: {r.get('error')}")
    return 0 if len(failed) < len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())

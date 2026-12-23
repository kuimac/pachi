#!/usr/bin/env python3
"""台入れ替え前データを data/archive/irekae/ へ移す。

分析・おすすめ・履歴集計は店フォルダの現行データだけを使う。
アーカイブ済みファイルは削除せず、ライブ側から外す。

例:
  python3 tools/archive_irekae.py --store 中山UNO
  python3 tools/archive_irekae.py --store 楽園町田店 --dry-run
  python3 tools/archive_irekae.py --stores 中山UNO,楽園町田店
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from paths import (  # noqa: E402
    DATA_ARCHIVE_IREKAE,
    current_lineup_path,
    irekae_archive_dir,
    store_dir,
)
from store_irekae import (  # noqa: E402
    current_lineup_state,
    detect_unit_replacements,
)
from store_registry import load_store_names, require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
SKIP_DIR_NAMES = {"dmm_ptown", "archive"}
HISTORY_NAME = "台データ履歴.csv"
MANIFEST_NAME = "入れ替え現行.json"
DATED_KINDS = (
    "全台データ",
    "出玉ランキング",
    "設置機種_4パチ",
    "BD付き全台",
    "天井全台",
    "狙い順",
    "1時間おすすめ",
    "台確率",
    "ライト機台一覧",
    "甘デジ台一覧",
)


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def now_tokyo() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")


def _read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fields = list(reader.fieldnames or [])
        rows = list(reader)
    return fields, rows


def _write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fields})


def _append_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.is_file()
    existing_fields = fields
    if path.is_file():
        old_fields, old_rows = _read_csv(path)
        existing_fields = old_fields or fields
        # 既存行は維持したまま追記
        _ = old_rows
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=existing_fields, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in existing_fields})


def _unit_since(state: dict[str, dict[str, str]], unit: str) -> str:
    return (state.get(unit) or {}).get("since") or ""


def _current_model(state: dict[str, dict[str, str]], unit: str) -> str:
    return (state.get(unit) or {}).get("model") or ""


def _row_day(row: dict[str, str]) -> str:
    for key in ("日付", "date", "日時"):
        raw = (row.get(key) or "").strip()
        if raw:
            return raw[:10]
    return ""


def write_manifest(store: str, state: dict[str, dict[str, str]]) -> Path:
    path = current_lineup_path(store)
    as_of = ""
    units = {}
    for unit, info in sorted(state.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 0):
        as_of = info.get("as_of") or as_of
        units[unit] = {
            "model": info.get("display") or info.get("model") or "",
            "model_key": info.get("model") or "",
            "since": info.get("since") or "",
            "previous": info.get("previous_display") or info.get("previous") or "",
            "replaced": bool(info.get("replaced") or info.get("previous")),
        }
    payload = {
        "store": store,
        "as_of": as_of,
        "updated_at": now_tokyo(),
        "archive": str(irekae_archive_dir(store).relative_to(ROOT)),
        "units": units,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def load_manifest(store: str) -> dict:
    path = current_lineup_path(store)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def lineup_for_analysis(store: str) -> dict[str, dict[str, str]]:
    """分析用の現行台帳。マニフェストが無ければ全台CSVから作る。"""
    data = load_manifest(store)
    units = data.get("units") if data else None
    if isinstance(units, dict) and units:
        out: dict[str, dict[str, str]] = {}
        for unit, info in units.items():
            if not isinstance(info, dict):
                continue
            replaced = info.get("replaced")
            if isinstance(replaced, str):
                replaced = replaced.lower() in {"1", "true", "yes"}
            out[str(unit)] = {
                "model": nfkc(str(info.get("model_key") or info.get("model") or "")),
                "display": str(info.get("model") or ""),
                "since": str(info.get("since") or ""),
                "replaced": bool(replaced or info.get("previous")),
            }
        return out
    state = current_lineup_state(store)
    return {
        unit: {
            "model": info.get("model") or "",
            "display": info.get("display") or "",
            "since": info.get("since") or "",
            "replaced": bool(info.get("replaced") or info.get("previous")),
        }
        for unit, info in state.items()
    }


def folder_matches_current(store: str, unit: str, folder: Path, lineup: dict[str, dict[str, str]] | None = None) -> bool:
    """台フォルダが現行機種のものか。アーカイブ配下は不可。"""
    try:
        folder.resolve().relative_to(DATA_ARCHIVE_IREKAE.resolve())
        return False
    except (OSError, ValueError):
        pass
    lineup = lineup if lineup is not None else lineup_for_analysis(store)
    info = lineup.get(str(unit))
    if not info:
        return True
    current = info.get("model") or ""
    if not current:
        return True
    return nfkc(folder.parent.name) == current


def history_row_is_current(row: dict[str, str], lineup: dict[str, dict[str, str]]) -> bool:
    unit = str(row.get("台番号") or "").strip()
    info = lineup.get(unit)
    if not info:
        return True
    model = nfkc(row.get("機種") or "")
    current = info.get("model") or ""
    if current and model and model != current:
        return False
    if not info.get("replaced"):
        return True
    since = info.get("since") or ""
    day = _row_day(row)
    if since and day and day < since:
        return False
    return True


def _archive_history(store: str, state: dict[str, dict[str, str]], *, dry_run: bool) -> dict:
    live = store_dir(store) / HISTORY_NAME
    if not live.is_file():
        return {"moved": 0, "kept": 0}
    fields, rows = _read_csv(live)
    keep: list[dict[str, str]] = []
    moved_by_day: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        if history_row_is_current(row, state):
            keep.append(row)
            continue
        unit = str(row.get("台番号") or "").strip()
        since = _unit_since(state, unit) or _row_day(row) or "unknown"
        moved_by_day.setdefault(since, []).append(row)
    moved = sum(len(v) for v in moved_by_day.values())
    if dry_run or moved == 0:
        return {"moved": moved, "kept": len(keep)}
    for day, chunk in moved_by_day.items():
        dest = irekae_archive_dir(store) / day / HISTORY_NAME
        _append_csv(dest, fields, chunk)
    _write_csv(live, fields, keep)
    return {"moved": moved, "kept": len(keep)}


def _split_unit_csvs(folder: Path, since: str, archive_folder: Path, *, dry_run: bool) -> int:
    """since より前の行をアーカイブし、現行フォルダには since 以降だけ残す。"""
    moved = 0
    if not folder.is_dir() or not since:
        return 0
    for path in sorted(folder.glob("*.csv")):
        fields, rows = _read_csv(path)
        if not fields or "日付" not in fields:
            continue
        keep = []
        old = []
        for row in rows:
            day = _row_day(row)
            if day and day < since:
                old.append(row)
            else:
                keep.append(row)
        if not old:
            continue
        moved += len(old)
        if dry_run:
            continue
        _append_csv(archive_folder / path.name, fields, old)
        if keep:
            _write_csv(path, fields, keep)
        else:
            path.unlink()
    return moved


def _move_dir(src: Path, dest: Path, *, dry_run: bool) -> None:
    if dry_run:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        for child in src.iterdir():
            target = dest / child.name
            if child.is_dir():
                _move_dir(child, target, dry_run=False)
            elif target.exists():
                # 同名CSVは追記マージ
                if child.suffix == ".csv" and target.suffix == ".csv":
                    fields, rows = _read_csv(child)
                    _append_csv(target, fields, rows)
                    child.unlink()
                else:
                    stamp = datetime.now(TZ).strftime("%H%M%S")
                    shutil.move(str(child), str(dest / f"{child.stem}_{stamp}{child.suffix}"))
            else:
                shutil.move(str(child), str(target))
        src.rmdir()
    else:
        shutil.move(str(src), str(dest))


def _archive_unit_dirs(store: str, state: dict[str, dict[str, str]], *, dry_run: bool) -> dict:
    base = store_dir(store)
    moved_dirs = 0
    split_rows = 0
    if not base.is_dir():
        return {"moved_dirs": 0, "split_rows": 0}
    for model_dir in list(base.iterdir()):
        if not model_dir.is_dir() or model_dir.name in SKIP_DIR_NAMES or model_dir.name.startswith("_"):
            continue
        for unit_dir in list(model_dir.iterdir()):
            if not (unit_dir.is_dir() and unit_dir.name.isdigit()):
                continue
            unit = unit_dir.name
            info = state.get(unit)
            if not info:
                continue
            current = info.get("model") or ""
            since = info.get("since") or ""
            folder_model = nfkc(model_dir.name)
            if current and folder_model != current:
                day = since or info.get("as_of") or "unknown"
                dest = irekae_archive_dir(store) / day / model_dir.name / unit
                moved_dirs += 1
                _move_dir(unit_dir, dest, dry_run=dry_run)
                continue
            if info.get("replaced") and since:
                archive_folder = irekae_archive_dir(store) / since / model_dir.name / unit
                split_rows += _split_unit_csvs(unit_dir, since, archive_folder, dry_run=dry_run)
        if not dry_run and model_dir.is_dir() and not any(model_dir.iterdir()):
            model_dir.rmdir()
    return {"moved_dirs": moved_dirs, "split_rows": split_rows}


def _copy_dated_extracts(store: str, state: dict[str, dict[str, str]], *, dry_run: bool) -> int:
    """過去日スナップショットは残し、現行と機種が違う行だけアーカイブへ複製する。"""
    base = store_dir(store)
    copied = 0
    if not base.is_dir():
        return 0
    for path in sorted(base.glob("*_????-??-??.csv")):
        kind_day = path.stem
        day = kind_day[-10:]
        kind = kind_day[:-11]
        if kind not in DATED_KINDS:
            continue
        fields, rows = _read_csv(path)
        if not rows or "台番号" not in fields:
            continue
        extract: list[dict[str, str]] = []
        for row in rows:
            unit = str(row.get("台番号") or "").strip()
            info = state.get(unit)
            if not info or not info.get("replaced"):
                continue
            since = info.get("since") or ""
            current = info.get("model") or ""
            model = nfkc(row.get("機種") or "")
            mismatch_model = bool(current and model and model != current)
            before_since = bool(since and day < since)
            if mismatch_model or before_since:
                extract.append(row)
        if not extract:
            continue
        copied += len(extract)
        if dry_run:
            continue
        dest = irekae_archive_dir(store) / "snapshots" / path.name
        # 同じ過去日の再実行で重複しないよう上書き
        _write_csv(dest, fields, extract)
    return copied


def format_report_table(store: str, replacements: list) -> str:
    lines = [
        f"## {store} 台入れ替え",
        "",
        "| 台番号 | 旧機種 | 新機種 | 入れ替え日 |",
        "| --- | --- | --- | --- |",
    ]
    if not replacements:
        lines.append("| — | — | — | 入れ替えなし |")
        return "\n".join(lines)
    for item in replacements:
        lines.append(
            f"| {item.unit} | {item.old_display} | {item.new_display} | {item.day} |"
        )
    return "\n".join(lines)


def archive_store(store: str, *, dry_run: bool = False) -> dict:
    state = current_lineup_state(store)
    replacements = detect_unit_replacements(store)
    if not state:
        return {
            "ok": False,
            "store": store,
            "reason": "no complete 全台データ",
            "needs_ai": False,
        }
    history = _archive_history(store, state, dry_run=dry_run)
    units = _archive_unit_dirs(store, state, dry_run=dry_run)
    extracts = _copy_dated_extracts(store, state, dry_run=dry_run)
    manifest = None
    if not dry_run:
        DATA_ARCHIVE_IREKAE.mkdir(parents=True, exist_ok=True)
        irekae_archive_dir(store).mkdir(parents=True, exist_ok=True)
        manifest = str(write_manifest(store, state).relative_to(ROOT))
        readme = irekae_archive_dir(store) / "README.md"
        if not readme.is_file():
            readme.write_text(
                "# 入れ替え前データ\n\n"
                "このフォルダは台入れ替え前の履歴です。"
                "分析・おすすめ・履歴集計は読みません。\n",
                encoding="utf-8",
            )
    replaced_units = sorted(
        {item.unit for item in replacements},
        key=lambda u: int(u) if u.isdigit() else 0,
    )
    return {
        "ok": True,
        "store": store,
        "as_of": next(iter(state.values())).get("as_of") if state else "",
        "replaced_units": replaced_units,
        "replacements": len(replacements),
        "history": history,
        "unit_dirs": units,
        "snapshot_extract_rows": extracts,
        "manifest": manifest,
        "archive": str(irekae_archive_dir(store).relative_to(ROOT)),
        "dry_run": dry_run,
        "needs_ai": False,
        "report": format_report_table(store, replacements),
    }


def live_history_rows(store: str) -> list[dict[str, str]]:
    """現行機種の台データ履歴だけ返す。アーカイブは読まない。"""
    path = store_dir(store) / HISTORY_NAME
    if not path.is_file():
        return []
    _fields, rows = _read_csv(path)
    lineup = lineup_for_analysis(store)
    return [row for row in rows if history_row_is_current(row, lineup)]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", default="", help="正規店名（1店）")
    ap.add_argument("--stores", default="", help="カンマ区切り複数店")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    names: list[str] = []
    if args.store:
        names.append(require_one_store(args.store))
    if args.stores:
        for raw in args.stores.split(","):
            raw = raw.strip()
            if raw:
                names.append(require_one_store(raw))
    if not names:
        names = [s for s in load_store_names() if store_dir(s).is_dir()]
    results = []
    for store in names:
        result = archive_store(store, dry_run=args.dry_run)
        results.append(result)
        print(result.get("report") or "")
        print()
        payload = {k: v for k, v in result.items() if k != "report"}
        print(json.dumps(payload, ensure_ascii=False))
    ok = all(item.get("ok") for item in results)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

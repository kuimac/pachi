#!/usr/bin/env python3
"""店舗の新台入れ替えを全台データ CSV から検知する。

判定:
  1. 店フォルダ（と日付フォルダ配下）の `全台データ_YYYY-MM-DD.csv` を日付昇順で読む
  2. 直前の十分日より台数が 95% 未満の日は欠測取得とみなしスキップ（基準日は維持）
  3. 十分日どうしの機種名集合差（NFKC）を取り、以前のどの日にも出ていない機種だけを「入ってきた機種」とする
  4. 消えただけの日や、欠測からの再登場は入れ替え表示しない

Pages の店舗ハブは最新の入れ替えから機種を新しい順に最大 6 件出す。

使い方:
  python3 tools/store_irekae.py
  python3 tools/store_irekae.py --store 楽園町田店
  python3 tools/store_irekae.py --store 楽園町田店 --limit 6
"""

from __future__ import annotations

import argparse
import csv
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALL_UNITS_KIND = "全台データ"
DAY_RE = re.compile(r"_(\d{4}-\d{2}-\d{2})\.csv$")
COMPLETE_RATIO = 0.95
DEFAULT_LIMIT = 6


def _store_data_dir(store: str, root: Path = ROOT) -> Path:
    preferred = root / "data" / "stores" / store
    if preferred.is_dir():
        return preferred
    return root / store


def _day_bases(root: Path = ROOT) -> list[Path]:
    bases: list[Path] = []
    for path in (root / "data" / "days", root / "data" / "archive" / "days", root):
        if path.is_dir():
            bases.append(path)
    return bases


@dataclass(frozen=True)
class IncomingMachine:
    day: str
    model: str
    count: int
    display_model: str


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def csv_day(path: Path) -> str:
    match = DAY_RE.search(path.name)
    return match.group(1) if match else ""


def all_unit_csv_paths(store: str, root: Path = ROOT) -> list[tuple[str, Path]]:
    """店の全台CSVを日付昇順で返す（同日は店フォルダ優先）。

    `data/stores` と `data/days` を読む。`data/archive/irekae` は見ない。
    """
    by_day: dict[str, Path] = {}
    store_dir = _store_data_dir(store, root)
    if store_dir.is_dir():
        for path in store_dir.glob(f"{ALL_UNITS_KIND}_*.csv"):
            day = csv_day(path)
            if day:
                by_day[day] = path
    seen_days: set[str] = set()
    for base in _day_bases(root):
        for day_dir in base.glob("20??-??-??"):
            if base == root and day_dir.name in seen_days:
                continue
            nested = day_dir / store
            if not nested.is_dir():
                continue
            seen_days.add(day_dir.name)
            for path in nested.glob(f"{ALL_UNITS_KIND}_*.csv"):
                day = csv_day(path)
                if not day:
                    continue
                # 店フォルダ側が既にある日はそちらを優先
                if day not in by_day or by_day[day].parent.name.startswith("20"):
                    by_day[day] = path
    return sorted(by_day.items())


def load_models(path: Path) -> tuple[dict[str, int], dict[str, str], int]:
    """正規化名 → 台数、正規化名 → 表示名、行数。"""
    counts: dict[str, int] = {}
    display: dict[str, str] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        raw = (row.get("機種") or "").strip()
        if not raw:
            continue
        key = nfkc(raw)
        counts[key] = counts.get(key, 0) + 1
        # 先に出た表記を表示名に残す
        display.setdefault(key, raw)
    return counts, display, len(rows)


def load_store_snapshots(
    store: str,
    root: Path = ROOT,
) -> list[tuple[str, dict[str, int], dict[str, str], int]]:
    """(day, counts, display, nrows) を日付昇順で全部返す。"""
    items = all_unit_csv_paths(store, root)
    out: list[tuple[str, dict[str, int], dict[str, str], int]] = []
    for day, path in items:
        counts, display, nrows = load_models(path)
        out.append((day, counts, display, nrows))
    return out


def complete_snapshots(
    store: str,
    root: Path = ROOT,
    *,
    ratio: float = COMPLETE_RATIO,
) -> list[tuple[str, dict[str, int], dict[str, str], int]]:
    """検知に使う「十分な」スナップショット（欠測日を飛ばしたもの）。"""
    return [row for row, _ok in _iter_comparable_snapshots(store, root, ratio=ratio)]


def _iter_comparable_snapshots(
    store: str,
    root: Path = ROOT,
    *,
    ratio: float = COMPLETE_RATIO,
) -> list[tuple[tuple[str, dict[str, int], dict[str, str], int], set[str]]]:
    """(snapshot, keys_seen_before_this_day) を比較対象日だけ返す。"""
    loaded = load_store_snapshots(store, root)
    if not loaded:
        return []
    out: list[tuple[tuple[str, dict[str, int], dict[str, str], int], set[str]]] = []
    prev: tuple[str, dict[str, int], dict[str, str], int] | None = None
    seen_before_prev: set[str] = set()
    gap_seen: set[str] = set()
    for day, counts, display, nrows in loaded:
        keys = set(counts)
        if prev is None:
            out.append(((day, counts, display, nrows), set()))
            prev = (day, counts, display, nrows)
            seen_before_prev = set()
            gap_seen = set()
            continue
        prev_nrows = prev[3]
        # 欠測（台数が大きく減った日）は飛ばし、直前の十分日を基準のまま残す
        if prev_nrows > 0 and nrows < prev_nrows * ratio:
            gap_seen |= keys
            continue
        seen_before = seen_before_prev | set(prev[1]) | gap_seen
        out.append(((day, counts, display, nrows), seen_before))
        seen_before_prev = seen_before
        prev = (day, counts, display, nrows)
        gap_seen = set()
    return out


def detect_irekae_events(
    store: str,
    root: Path = ROOT,
    *,
    ratio: float = COMPLETE_RATIO,
) -> list[tuple[str, list[IncomingMachine]]]:
    """新しい機種が増えた日だけのイベント（古い→新しい）。

    欠測取得（直前の十分日より台数が ratio 未満）はスキップする。
    欠測のあいだに一瞬だけ見えた機種の再登場や、十分日同士の再登場は
    「入ってきた機種」に含めない（以前に一度でも見えていれば除外）。
    """
    comparable = _iter_comparable_snapshots(store, root, ratio=ratio)
    if len(comparable) < 2:
        return []
    events: list[tuple[str, list[IncomingMachine]]] = []
    prev_keys: set[str] | None = None
    for (day, counts, display, _nrows), seen_before in comparable:
        keys = set(counts)
        if prev_keys is not None:
            added = {key for key in (keys - prev_keys) if key not in seen_before}
            if added:
                machines = [
                    IncomingMachine(
                        day=day,
                        model=key,
                        count=counts[key],
                        display_model=display.get(key, key),
                    )
                    for key in sorted(added, key=lambda k: display.get(k, k))
                ]
                events.append((day, machines))
        prev_keys = keys
    return events


def latest_incoming(
    store: str,
    root: Path = ROOT,
    *,
    limit: int = DEFAULT_LIMIT,
    ratio: float = COMPLETE_RATIO,
) -> list[IncomingMachine]:
    """最新の入れ替えから新しい日付優先で最大 limit 件。"""
    events = detect_irekae_events(store, root, ratio=ratio)
    if not events:
        return []
    out: list[IncomingMachine] = []
    for _day, machines in reversed(events):
        for machine in machines:
            out.append(machine)
            if len(out) >= limit:
                return out
    return out


@dataclass(frozen=True)
class UnitReplacement:
    day: str
    unit: str
    old_model: str
    new_model: str
    old_display: str
    new_display: str


def load_unit_models(path: Path) -> tuple[dict[str, str], dict[str, str], int]:
    """台番号 → 正規化機種、台番号 → 表示名、行数。"""
    models: dict[str, str] = {}
    display: dict[str, str] = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        unit = (row.get("台番号") or "").strip()
        raw = (row.get("機種") or "").strip()
        if not unit or not raw:
            continue
        models[unit] = nfkc(raw)
        display[unit] = raw
    return models, display, len(rows)


def complete_unit_snapshots(
    store: str,
    root: Path = ROOT,
    *,
    ratio: float = COMPLETE_RATIO,
) -> list[tuple[str, dict[str, str], dict[str, str], int]]:
    """欠測日を飛ばした (day, models, display, nrows)。"""
    loaded: list[tuple[str, dict[str, str], dict[str, str], int]] = []
    for day, path in all_unit_csv_paths(store, root):
        models, display, nrows = load_unit_models(path)
        loaded.append((day, models, display, nrows))
    if not loaded:
        return []
    out: list[tuple[str, dict[str, str], dict[str, str], int]] = []
    prev_nrows: int | None = None
    for day, models, display, nrows in loaded:
        if prev_nrows is not None and prev_nrows > 0 and nrows < prev_nrows * ratio:
            continue
        out.append((day, models, display, nrows))
        prev_nrows = nrows
    return out


def detect_unit_replacements(
    store: str,
    root: Path = ROOT,
    *,
    ratio: float = COMPLETE_RATIO,
) -> list[UnitReplacement]:
    """同じ台番号の機種が変わった入れ替え（古い→新しい）。欠測日は飛ばす。"""
    snaps = complete_unit_snapshots(store, root, ratio=ratio)
    events: list[UnitReplacement] = []
    prev: tuple[str, dict[str, str], dict[str, str], int] | None = None
    for snap in snaps:
        day, models, display, _nrows = snap
        if prev is not None:
            _prev_day, prev_models, prev_display, _prev_n = prev
            for unit, new_key in models.items():
                old_key = prev_models.get(unit)
                if not old_key or old_key == new_key:
                    continue
                events.append(
                    UnitReplacement(
                        day=day,
                        unit=unit,
                        old_model=old_key,
                        new_model=new_key,
                        old_display=prev_display.get(unit, old_key),
                        new_display=display.get(unit, new_key),
                    )
                )
        prev = snap
    events.sort(key=lambda item: (item.day, int(item.unit) if item.unit.isdigit() else 0, item.unit))
    return events


def current_lineup_state(
    store: str,
    root: Path = ROOT,
    *,
    ratio: float = COMPLETE_RATIO,
) -> dict[str, dict[str, str]]:
    """台番号 → 現行機種・開始日・直前機種。開始日は現行機種が連続している最初の十分日。"""
    snaps = complete_unit_snapshots(store, root, ratio=ratio)
    if not snaps:
        return {}
    latest_day, latest_models, latest_display, _n = snaps[-1]
    state: dict[str, dict[str, str]] = {}
    for unit, model in latest_models.items():
        since = latest_day
        previous = ""
        previous_display = ""
        for day, models, display, _nrows in reversed(snaps):
            key = models.get(unit)
            if not key:
                break
            if key != model:
                previous = key
                previous_display = display.get(unit, key)
                break
            since = day
        state[unit] = {
            "model": model,
            "display": latest_display.get(unit, model),
            "since": since,
            "previous": previous,
            "previous_display": previous_display,
            "replaced": "yes" if previous else "",
            "as_of": latest_day,
        }
    return state


def stores_with_all_units(root: Path = ROOT) -> list[str]:
    names: set[str] = set()
    stores_root = root / "data" / "stores"
    search_store_roots = [stores_root] if stores_root.is_dir() else []
    search_store_roots.append(root)
    for store_root in search_store_roots:
        if not store_root.is_dir():
            continue
        for path in store_root.glob(f"*/{ALL_UNITS_KIND}_*.csv"):
            if path.parent.name.startswith("20"):
                continue
            if path.parent.name in {"data", "HTML", "tools", "content"}:
                continue
            names.add(path.parent.name)
    for base in _day_bases(root):
        for day_dir in base.glob("20??-??-??"):
            for path in day_dir.glob(f"*/{ALL_UNITS_KIND}_*.csv"):
                names.add(path.parent.name)
    return sorted(names)


def main() -> int:
    ap = argparse.ArgumentParser(description="Detect 新台入れ替え from 全台データ CSVs")
    ap.add_argument("--store", default="", help="正規店名（省略時は全店）")
    ap.add_argument("--limit", type=int, default=DEFAULT_LIMIT, help="表示件数上限")
    ap.add_argument(
        "--ratio",
        type=float,
        default=COMPLETE_RATIO,
        help="欠測判定の行数比（ベースライン比）",
    )
    args = ap.parse_args()
    stores = [args.store] if args.store else stores_with_all_units()
    shown = 0
    for store in stores:
        events = detect_irekae_events(store, ratio=args.ratio)
        incoming = latest_incoming(store, limit=args.limit, ratio=args.ratio)
        unit_events = detect_unit_replacements(store, ratio=args.ratio)
        if not events and not unit_events:
            continue
        shown += 1
        print(f"## {store}")
        for day, machines in events:
            names = ", ".join(m.display_model for m in machines)
            print(f"- {day}: +{len(machines)} {names}")
        if incoming:
            print(f"  pages(limit={args.limit}):")
            for machine in incoming:
                print(
                    f"    - {machine.day} / {machine.display_model} "
                    f"(台数 {machine.count})"
                )
        if unit_events:
            print("  台入れ替え:")
            print("  | 台番号 | 旧機種 | 新機種 | 入れ替え日 |")
            print("  | --- | --- | --- | --- |")
            for item in unit_events:
                print(
                    f"  | {item.unit} | {item.old_display} | {item.new_display} | {item.day} |"
                )
        print()
    if shown == 0:
        print("新台入れ替え（機種追加）は検知できませんでした。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

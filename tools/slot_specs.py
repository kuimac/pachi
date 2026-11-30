#!/usr/bin/env python3
"""スマスロ機種スペック（CSV）の読み込みと店のスロレート抽出。分析バッチ専用。"""

from __future__ import annotations

import csv
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC_CSV = ROOT / "スマスロ" / "機種スペック.csv"


def norm_name(name: str) -> str:
    text = unicodedata.normalize("NFKC", name or "")
    text = text.replace(" ", "").replace("　", "")
    text = text.replace("スマスロ", "").replace("パチスロ", "")
    text = re.sub(r"^L", "", text)
    text = text.replace("Ⅱ", "II")
    text = text.replace(":", "：")
    return text.casefold()


def _num(raw: str) -> float | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def load_specs(path: Path | None = None) -> list[dict]:
    path = path or SPEC_CSV
    if not path.is_file():
        return []
    rows: list[dict] = []
    with path.open(encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            aliases = [norm_name(row.get("表示名") or "")]
            for part in (row.get("照合") or "").split("|"):
                part = part.strip()
                if part:
                    aliases.append(norm_name(part))
            aliases = [a for a in dict.fromkeys(aliases) if a]
            rows.append(
                {
                    "name": (row.get("表示名") or "").strip(),
                    "aliases": aliases,
                    "low": _num(row.get("機械割低") or ""),
                    "high": _num(row.get("機械割高") or ""),
                    "ceiling_g": _num(row.get("天井G") or ""),
                    "short_g": _num(row.get("短縮天井G") or ""),
                    "sit_g": _num(row.get("狙い開始G") or ""),
                    "line": (row.get("拾い線") or "").strip(),
                    "note": (row.get("メモ") or "").strip(),
                }
            )
    return rows


def match_spec(machine: str, specs: list[dict]) -> dict | None:
    key = norm_name(machine)
    if not key:
        return None
    for spec in specs:
        if key in spec["aliases"]:
            return spec
    # 長い照合名が台名に含まれるときだけ（短い断片での誤爆を避ける）
    best: dict | None = None
    best_len = 0
    for spec in specs:
        for alias in spec["aliases"]:
            if len(alias) < 6:
                continue
            if alias in key:
                if len(alias) > best_len:
                    best = spec
                    best_len = len(alias)
    return best


def parse_lend_yen(label: str) -> float | None:
    """1000円/46枚 → 1枚あたりの貸出円。20円貸し（50枚）も同じ式。"""
    text = unicodedata.normalize("NFKC", label or "")
    match = re.search(r"1000円\s*/\s*(\d+(?:\.\d+)?)枚", text)
    if not match:
        return None
    medals = float(match.group(1))
    if medals <= 0:
        return None
    return 1000.0 / medals


def parse_exchange_per_100(label: str) -> float | None:
    """5.2枚・5.6枚交換。1000円/46枚の46は貸出なので除外。"""
    text = unicodedata.normalize("NFKC", label or "")
    text = re.sub(r"1000円\s*/\s*\d+(?:\.\d+)?枚", "", text)
    match = re.search(r"(\d+(?:\.\d+)?)\s*枚", text)
    if not match:
        return None
    value = float(match.group(1))
    if value <= 0 or value > 30:
        return None
    return value


def load_store_slot_notes() -> dict[str, str]:
    path = ROOT / "店舗一覧.md"
    if not path.is_file():
        return {}
    notes: dict[str, str] = {}
    name = ""
    buf: list[str] = []

    def flush() -> None:
        if not name:
            return
        body = "\n".join(buf)
        found = []
        for line in body.splitlines():
            if "スロ" in line and ("枚" in line or "円" in line):
                found.append(line.strip().lstrip("- ").strip())
        notes[name] = " / ".join(found)

    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^##\s+(.+)$", line.strip())
        if match:
            flush()
            name = match.group(1).strip()
            buf = []
        else:
            buf.append(line)
    flush()
    return notes


def border_pct(lend_yen: float | None, exchange_per_100: float | None) -> float | None:
    if lend_yen is None or exchange_per_100 is None:
        return None
    if lend_yen <= 0 or exchange_per_100 <= 0:
        return None
    return lend_yen * exchange_per_100

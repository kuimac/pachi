#!/usr/bin/env python3
"""攻略から、引き戻し・CZ・ラッシュ後の打ち方を店舗分析向けに抜き出す。"""

from __future__ import annotations

import re
from pathlib import Path

import brief
from paths import guides_dir

HEADING = "引き戻し・CZ・ラッシュ後の打ち方"

# 店舗分析で必ず書く対象。攻略の公開表記を短く固定する。
KNOWN: dict[str, list[dict[str, str]]] = {
    "eゴジラvsエヴァンゲリオン WIND BURST": [
        {
            "name": "暴風ZONE",
            "spins": "ラッシュ後40回転",
            "hand": "左打ち",
            "hyena": "不可。他人の残りZONEはハイエナしない",
            "quit": "ZONE消化後。通常に戻り回転率が線未満ならやめる",
            "detail": "引き戻しあり。図柄揃い約1/249、RUSH突入約69%。ZONE再セットなら再度40回転",
        }
    ],
    "e牙狼13-ハガネを継ぐ者-": [
        {
            "name": "玖千ノ宴",
            "spins": "当り後とLT後のCZ 40回転",
            "hand": "左打ち",
            "hyena": "不可。通常ハマりの代わりにしない",
            "quit": "玖千ノ宴消化後。通常に戻り回転率が線未満ならやめる",
            "detail": "CZ。リセット後に表示があれば朝イチで消化。通常測りとは分ける",
        }
    ],
    "eとある魔術の禁書目録3": [
        {
            "name": "LIMIT BREAK CHANCE／最強激突",
            "spins": "前半 LIMIT BREAK CHANCE 30回・引き戻し約27%。後半 最強激突 100回・引き戻し約54%",
            "hand": "ST中は右打ち",
            "hyena": "不可。通常ハマりの対象ではない",
            "quit": "ST終了後。通常に戻り回転率が線未満ならやめる",
            "detail": "ST中の右打ち引き戻し",
        }
    ],
    "e Re:ゼロから始める異世界生活 鬼がかり2": [
        {
            "name": "c時短",
            "spins": "ST144の振り直し",
            "hand": "ラッシュ中は右打ち",
            "hyena": "不可。通常ハマりの対象ではない",
            "quit": "RUSH終了表示のあと通常へ戻ってから。回転率が線未満ならやめる",
            "detail": "ラッシュ中の右打ち。出玉なしでもSTが再開したら右打ち継続",
        }
    ],
    "Pフィーバー戦姫絶唱シンフォギア4 199ver.": [
        {
            "name": "キャロルステージ（引き戻しキャロル）",
            "spins": "右打ち終了後などに移行。残り回転数の公開値なし",
            "hand": "液晶の右打ち指示が消えたら左打ち",
            "hyena": "不可。通常ハマりの代わりにしない",
            "quit": "ステージ表示が終わり通常の左打ちに戻ったら、28玉17.6未満ならやめる",
            "detail": "引き戻しあり。CZという名称のモードは公開解析にない。c時短は超絶唱RUSH中の実質確率に含まれる",
        }
    ],
    "e Re：ゼロから始める異世界生活 鬼がかり2": [
        {
            "name": "c時短",
            "spins": "ST144の振り直し",
            "hand": "ラッシュ中は右打ち",
            "hyena": "不可。通常ハマりの対象ではない",
            "quit": "RUSH終了表示のあと通常へ戻ってから。回転率が線未満ならやめる",
            "detail": "ラッシュ中の右打ち。出玉なしでもSTが再開したら右打ち継続",
        }
    ],
}

NEG = (
    "引き戻しゾーンはない",
    "引き戻しはない",
    "CZはない",
    "チャンスゾーンはない",
)


def _norm(name: str) -> str:
    return re.sub(r"\s+", "", (name or "").replace("☆", "").replace("★", "")).rstrip(".")


def _guide_path(model: str) -> Path | None:
    folder = guides_dir()
    direct = folder / f"{model}.md"
    if direct.is_file():
        return direct
    guides = brief.load_guides()
    meta = brief.match_guide(model, guides)
    if meta and meta.get("name"):
        matched = folder / f"{meta['name']}.md"
        if matched.is_file():
            return matched
    want = _norm(model)
    for path in folder.glob("*.md"):
        if _norm(path.stem) == want:
            return path
    return None


def _cell(text: str, label: str) -> str:
    m = re.search(rf"\|\s*{re.escape(label)}\s*\|\s*([^|]+)\|", text)
    return (m.group(1).strip() if m else "")


def _quit_line(text: str) -> str:
    m = re.search(r"## やめ時\s*\n+(.+)", text)
    if not m:
        return "通常に戻り、回転率が線未満ならやめる"
    line = m.group(1).strip()
    return line[:120]


def _hand(text: str, name: str) -> str:
    window = text
    idx = text.find(name)
    if idx >= 0:
        window = text[max(0, idx - 80) : idx + 160]
    if "左打ち" in window and "右打ち" not in window:
        return "左打ち"
    if "右打ち" in window and "左打ち" not in window:
        return "右打ち"
    if re.search(r"ST中は右打ち|ラッシュ中は右打ち|RUSH.*右打ち", text):
        return "右打ち"
    if "左打ち" in window:
        return "左打ち"
    return "液晶の打ち方表示に従う"


def extract_from_guide(model: str, text: str) -> list[dict[str, str]]:
    if model in KNOWN:
        return [dict(row, model=model) for row in KNOWN[model]]
    compact = _norm(model)
    for key, rows in KNOWN.items():
        if _norm(key) == compact:
            return [dict(row, model=model) for row in rows]

    if any(neg in text for neg in NEG) and "引き戻し 約" not in text and "| CZ |" not in text:
        # 否定文だけの機種は載せない。CZ行や引き戻し％があるときは続ける。
        if "| 引き戻し |" not in text and "| c時短 |" not in text and "チャンスゾーン" not in text:
            return []

    rows: list[dict[str, str]] = []
    pull = _cell(text, "引き戻し")
    if pull and "なし" not in pull and "非搭載" not in pull:
        rows.append(
            {
                "model": model,
                "name": "引き戻し",
                "spins": pull,
                "hand": _hand(text, "引き戻し"),
                "hyena": "不可。通常ハマりの対象ではない",
                "quit": _quit_line(text),
                "detail": pull,
            }
        )
    cz = _cell(text, "CZ") or _cell(text, "チャンスゾーン")
    if cz and "なし" not in cz and "非搭載" not in cz:
        rows.append(
            {
                "model": model,
                "name": "CZ",
                "spins": cz,
                "hand": _hand(text, "CZ"),
                "hyena": "不可。通常ハマりの代わりにしない",
                "quit": _quit_line(text),
                "detail": cz,
            }
        )
    cj = _cell(text, "c時短")
    if cj and "なし" not in cj and "非搭載" not in cj:
        rows.append(
            {
                "model": model,
                "name": "c時短",
                "spins": cj,
                "hand": "ラッシュ中は右打ち" if "右打ち" in text else _hand(text, "c時短"),
                "hyena": "不可。通常ハマりの対象ではない",
                "quit": _quit_line(text),
                "detail": cj,
            }
        )

    seen_names = {r["name"] for r in rows}
    for m in re.finditer(
        r"\|\s*([^|]+?)\s*\|\s*([^|\n]*引き戻し[^|\n]*)\|",
        text,
    ):
        label = m.group(1).strip()
        body = m.group(2).strip()
        if label in {"項目", "内容", "引き戻し", "トータル継続", "ラッキートリガー", "継続率"}:
            continue
        if "引き戻し込み" in body and "引き戻し 約" not in body and "引き戻し約" not in body:
            continue
        if label in seen_names:
            continue
        spins = body
        pct = re.search(r"引き戻し\s*約?\s*([0-9.]+)\s*%", body)
        rot = re.search(r"(\d+)\s*回", body)
        bits = []
        if rot:
            bits.append(f"{rot.group(1)}回転")
        if pct:
            bits.append(f"引き戻し約{pct.group(1)}%")
        rows.append(
            {
                "model": model,
                "name": label,
                "spins": "・".join(bits) if bits else spins,
                "hand": _hand(text, label),
                "hyena": "不可。通常ハマりの対象ではない",
                "quit": _quit_line(text),
                "detail": body,
            }
        )
        seen_names.add(label)
    return rows


def notes_for_models(models: list[str]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for model in models:
        if not model or model in seen:
            continue
        seen.add(model)
        path = _guide_path(model)
        text = path.read_text(encoding="utf-8", errors="ignore") if path else ""
        out.extend(extract_from_guide(model, text))
    return out


def section_markdown(models: list[str]) -> str:
    rows = notes_for_models(models)
    lines = [
        f"## {HEADING}",
        "",
        "引き戻し、ラッシュ終了後の左打ち、CZ／チャンスゾーンがある設置機種。名称・回転数・打ち方・ハイエナ可否・やめ時。",
        "",
        "| 機種 | 名称 | 回転数 | 打ち方 | ハイエナ | やめ時 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    if not rows:
        lines.append("| — | 該当なし | — | — | — | — |")
        return "\n".join(lines) + "\n"
    for row in rows:
        detail = row.get("detail") or ""
        name = row["name"]
        if detail and detail not in name and detail not in row["spins"]:
            name = f"{name}（{detail}）"
        lines.append(
            f"| {row['model']} | {name} | {row['spins']} | {row['hand']} | {row['hyena']} | {row['quit']} |"
        )
    return "\n".join(lines) + "\n"


def upsert_section(text: str, section: str) -> str:
    block = section.strip() + "\n"
    pattern = re.compile(rf"^## {re.escape(HEADING)}\n.*?(?=^## |\Z)", re.M | re.S)
    if pattern.search(text):
        return pattern.sub(block + "\n", text, count=1)
    return text.rstrip() + "\n\n" + block


def write_day_notes(day_dir: Path, store: str, day: str, models: list[str]) -> Path:
    path = day_dir / "引き戻しとCZ.md"
    body = f"# {store} {day} {HEADING}\n\n" + section_markdown(models)
    path.write_text(body, encoding="utf-8")
    return path

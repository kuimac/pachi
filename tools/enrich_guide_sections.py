#!/usr/bin/env python3
"""攻略MDに不足しやすい見出しを揃える。

対象セクション:
  大当り詳細 / ゲームフロー / 出玉確率 / 期待出玉 / ボーダー /
  おすすめカスタム / 総評

既存の『出玉確率／期待出玉』は『出玉確率』＋『期待出玉』に分割する。
画像があれば images/jackpots/ からリンクする。無い場合は調査中プレースホルダ。

使い方:
  python3 tools/enrich_guide_sections.py
  python3 tools/enrich_guide_sections.py --dry-run
  python3 tools/enrich_guide_sections.py --only "e東京喰種"
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDE_DIR = ROOT / "攻略情報"
IMG_DIR = GUIDE_DIR / "images" / "jackpots"

SKIP = {
    "パチンコ用語一覧.md",
    "オカルトパチンコ動作一覧.md",
}

REQUIRED = (
    "大当り詳細",
    "ゲームフロー",
    "出玉確率",
    "期待出玉",
    "ボーダー",
    "おすすめカスタム",
    "総評",
)


def has_h2(text: str, title: str) -> bool:
    return bool(re.search(rf"^##\s*{re.escape(title)}\s*$", text, re.M))


def has_any_h2(text: str, *titles: str) -> bool:
    return any(has_h2(text, t) for t in titles)


def section_body(text: str, title: str) -> str | None:
    m = re.search(
        rf"^##\s*{re.escape(title)}\s*\n(.*?)(?=\n## |\Z)",
        text,
        flags=re.S | re.M,
    )
    return m.group(1) if m else None


def replace_section(text: str, title: str, body: str) -> str:
    block = f"## {title}\n\n{body.rstrip()}\n"
    if has_h2(text, title):
        return re.sub(
            rf"^##\s*{re.escape(title)}\s*\n.*?(?=\n## |\Z)",
            block.rstrip() + "\n",
            text,
            count=1,
            flags=re.S | re.M,
        )
    return insert_after_anchor(text, title, block)


def insert_after_anchor(text: str, title: str, block: str) -> str:
    """Canonical order に近い位置へ挿入。"""
    anchors = {
        "大当り詳細": ["## スペック"],
        "ゲームフロー": ["## 大当り詳細", "## スペック"],
        "出玉確率": ["## ゲームフロー", "## 大当り詳細", "## スペック"],
        "期待出玉": ["## 出玉確率", "## ゲームフロー", "## 大当り詳細", "## スペック"],
        "ボーダー": ["## 天井・遊タイム・LT", "## 期待出玉", "## 出玉確率", "## スペック"],
        "おすすめカスタム": ["## 盤面の場所", "## 朝イチ", "## やめ時", "## 狙い目", "## ボーダー"],
        "総評": ["## 打ち方", "## 主なモード・演出の見方", "## おすすめカスタム", "## 朝イチ"],
    }
    for anchor in anchors.get(title, []):
        m = re.search(
            rf"({re.escape(anchor)}\n.*?)(\n## )",
            text,
            flags=re.S,
        )
        if m:
            return text[: m.end(1)] + "\n" + block.rstrip() + "\n" + text[m.start(2) + 1 :]
    # before 設置店舗 / 注意 / EOF
    for stop in ("## 設置店舗", "## 注意"):
        idx = text.find("\n" + stop)
        if idx >= 0:
            return text[:idx] + "\n\n" + block.rstrip() + "\n" + text[idx:]
    return text.rstrip() + "\n\n" + block.rstrip() + "\n"


def find_image(stem: str, kind: str) -> Path | None:
    """kind: 大当り詳細 | ゲームフロー"""
    candidates = [
        IMG_DIR / f"{stem}-{kind}.jpg",
        IMG_DIR / f"{stem.replace('〜', '～')}-{kind}.jpg",
        IMG_DIR / f"{stem.replace('～', '〜')}-{kind}.jpg",
    ]
    for path in candidates:
        if path.is_file():
            return path
    # loose: any file that startswith stem-ish
    if not IMG_DIR.is_dir():
        return None
    for path in IMG_DIR.glob(f"*-{kind}.jpg"):
        base = path.name[: -len(f"-{kind}.jpg")]
        if base == stem or base.replace("〜", "～") == stem.replace("〜", "～"):
            return path
    return None


def extract_spec_bullets(text: str) -> list[str]:
    body = section_body(text, "スペック") or ""
    bullets: list[str] = []
    for line in body.splitlines():
        m = re.match(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|$", line.strip())
        if not m:
            continue
        key, val = m.group(1).strip(), m.group(2).strip()
        if key in {"項目", "---"} or set(key) <= {"-", "—"}:
            continue
        if key in {"図柄揃い", "大当り確率", "大当り確率（RUSH中）", "賞球", "出玉", "ラウンド", "電サポ", "確変", "時短"}:
            bullets.append(f"- {key}: {val}")
        elif any(k in key for k in ("RUSH", "ラッシュ", "継続", "LT", "遊タイム", "天井")):
            bullets.append(f"- {key}: {val}")
    # trailing prose lines (non-table)
    prose = []
    for line in body.splitlines():
        s = line.strip()
        if not s or s.startswith("|") or s.startswith("#") or s.startswith("!"):
            continue
        if s.startswith("- "):
            prose.append(s)
        elif len(s) >= 8:
            prose.append(f"- {s}")
    # keep short
    out = bullets[:8]
    for p in prose[:4]:
        if p not in out:
            out.append(p)
    return out[:10]


def build_jackpot_detail(stem: str, text: str) -> str:
    img = find_image(stem, "大当り詳細")
    bullets = extract_spec_bullets(text)
    lines = [
        "振り分け・出玉の拡大図（DMM P-town 等の公開解析の概数）。",
        "",
    ]
    if img:
        rel = img.relative_to(GUIDE_DIR).as_posix()
        lines += [f"![大当り詳細]({rel})", ""]
    else:
        lines += ["（画像未取得・調査中）", ""]
    if bullets:
        lines.extend(bullets)
    else:
        lines.append("- 振り分け詳細は調査中。スペック表を優先。")
    lines.append("")
    return "\n".join(lines)


def build_game_flow(stem: str, text: str) -> str:
    img = find_image(stem, "ゲームフロー")
    lines: list[str] = []
    if img:
        rel = img.relative_to(GUIDE_DIR).as_posix()
        lines += [f"![ゲームフロー]({rel})", ""]
    else:
        lines += [
            "調査中。一般的な流れは次のとおり（機種差あり）。",
            "",
            "1. 通常時（左打ち）",
            "2. 初当り → 出玉消化",
            "3. RUSH / 電サポ / 時短（右打ち指示に従う）",
            "4. 終了後は通常復帰。回転率を見て継続かやめを決める",
            "",
            "天井・遊タイムがある機種は液晶の残り表示を優先。",
            "",
        ]
    return "\n".join(lines)


def split_odds_section(text: str) -> str:
    """『出玉確率／期待出玉』を『出玉確率』＋『期待出玉』へ分割。"""
    if has_h2(text, "出玉確率") and has_h2(text, "期待出玉"):
        # remove combined if leftover
        if "出玉確率／期待出玉" in text:
            text = re.sub(
                r"^##\s*出玉確率／期待出玉\s*\n.*?(?=\n## |\Z)",
                "",
                text,
                count=1,
                flags=re.S | re.M,
            )
        return text

    m = re.search(
        r"^##\s*出玉確率／期待出玉\s*\n(.*?)(?=\n## |\Z)",
        text,
        flags=re.S | re.M,
    )
    if not m:
        return text

    body = m.group(1).strip("\n")
    # table → 出玉確率、前提・状態 → 期待出玉
    table_lines: list[str] = []
    note_lines: list[str] = []
    intro: list[str] = []
    in_table = False
    for line in body.splitlines():
        if line.strip().startswith("|"):
            in_table = True
            table_lines.append(line)
            continue
        if in_table and not line.strip():
            in_table = False
            continue
        if in_table:
            table_lines.append(line)
            continue
        if line.strip().startswith("- "):
            note_lines.append(line)
        elif line.strip():
            intro.append(line)

    odds_parts = []
    if intro:
        odds_parts.extend(intro)
        odds_parts.append("")
    if table_lines:
        odds_parts.extend(table_lines)
        odds_parts.append("")
    else:
        odds_parts.extend(
            [
                "| 項目 | 値 |",
                "| --- | --- |",
                "| ラッシュ突入率 | — |",
                "| 3万発出る確率 | — |",
                "| 5万発出る確率 | — |",
                "",
            ]
        )
    expect_parts = []
    if note_lines:
        expect_parts.extend(note_lines)
    else:
        expect_parts.append("- 状態: スペック記載ベース。詳細は出玉確率表を参照。")
    expect_parts.append("")

    odds_block = "## 出玉確率\n\n" + "\n".join(odds_parts).rstrip() + "\n\n"
    expect_block = "## 期待出玉\n\n" + "\n".join(expect_parts).rstrip() + "\n"

    return (
        text[: m.start()]
        + odds_block
        + expect_block
        + text[m.end() :]
    )


def ensure_border(text: str) -> str:
    if has_h2(text, "ボーダー"):
        return text
    body = (
        "現金・削りなし。1000円あたりの回転数。\n\n"
        "| 交換 | ボーダー |\n"
        "| --- | --- |\n"
        "| 4.00円（等価） | 調査中 |\n"
        "| 3.57円（28玉） | 調査中 |\n"
    )
    return replace_section(text, "ボーダー", body)


def ensure_custom(text: str) -> str:
    if has_h2(text, "おすすめカスタム"):
        return text
    body = (
        "- カスタムは演出の出方だけが変わる。抽選は変わらない。\n"
        "- 機種別の推奨設定は調査中。先読み・音量・演出カットは打ちやすさ優先で選ぶ。\n"
    )
    return replace_section(text, "おすすめカスタム", body)


def ensure_summary(text: str, stem: str) -> str:
    if has_h2(text, "総評"):
        return text
    bd = ""
    m = re.search(r"\|\s*4\.00円（等価）\s*\|\s*([^|]+)\|", text)
    if m:
        bd = m.group(1).strip()
    body = (
        f"{stem} の総評は調査中。\n\n"
        f"- 等価ボーダー目安: {bd or '調査中'}\n"
        "- 天井・遊タイムの有無は上記セクションを参照。\n"
        "- 台選びは通常時の回転率を優先（ハマりだけでは座らない機種が多い）。\n"
    )
    return replace_section(text, "総評", body)


def promote_game_flow_subheading(text: str) -> str:
    """### ゲームフロー → ## ゲームフロー（大当り詳細の外へ）。"""
    if has_h2(text, "ゲームフロー"):
        # still drop nested ### if present
        return re.sub(r"\n###\s*ゲームフロー\s*\n.*?(?=\n## |\Z)", "\n", text, count=1, flags=re.S)

    m = re.search(
        r"\n###\s*ゲームフロー\s*\n(.*?)(?=\n## |\Z)",
        text,
        flags=re.S,
    )
    if not m:
        return text
    body = m.group(1).strip("\n")
    text = text[: m.start()] + "\n" + text[m.end() :]
    block = f"## ゲームフロー\n\n{body.rstrip()}\n"
    return insert_after_anchor(text, "ゲームフロー", block)


def enrich_one(path: Path) -> tuple[bool, list[str], str]:
    raw = path.read_text(encoding="utf-8")
    text = raw.replace("\r\n", "\n")
    if not text.endswith("\n"):
        text += "\n"
    stem = path.stem
    changes: list[str] = []

    text2 = promote_game_flow_subheading(text)
    if text2 != text:
        changes.append("promote-ゲームフロー")
        text = text2

    text2 = split_odds_section(text)
    if text2 != text:
        changes.append("split-出玉確率/期待出玉")
        text = text2

    if not has_h2(text, "大当り詳細"):
        text = replace_section(text, "大当り詳細", build_jackpot_detail(stem, text))
        changes.append("add-大当り詳細")
    elif find_image(stem, "大当り詳細") and "![" not in (section_body(text, "大当り詳細") or ""):
        # keep existing prose, prepend image if missing
        body = (section_body(text, "大当り詳細") or "").strip("\n")
        img = find_image(stem, "大当り詳細")
        assert img is not None
        rel = img.relative_to(GUIDE_DIR).as_posix()
        text = replace_section(text, "大当り詳細", f"![大当り詳細]({rel})\n\n{body}\n")
        changes.append("img-大当り詳細")

    if not has_h2(text, "ゲームフロー"):
        text = replace_section(text, "ゲームフロー", build_game_flow(stem, text))
        changes.append("add-ゲームフロー")

    if not has_h2(text, "出玉確率"):
        # create minimal from any combined leftover or blank
        text = replace_section(
            text,
            "出玉確率",
            "\n".join(
                [
                    "初当り1回あたりの目安（スペックからの**近似**）。",
                    "",
                    "| 項目 | 値 |",
                    "| --- | --- |",
                    "| ラッシュ突入率 | — |",
                    "| 3万発出る確率 | — |",
                    "| 5万発出る確率 | — |",
                    "",
                ]
            ),
        )
        changes.append("add-出玉確率")

    if not has_h2(text, "期待出玉"):
        text = replace_section(
            text,
            "期待出玉",
            "- 状態: 調査中。出玉確率表とスペックの代表出玉から近似する。\n",
        )
        changes.append("add-期待出玉")

    before = text
    text = ensure_border(text)
    if text != before:
        changes.append("add-ボーダー")

    before = text
    text = ensure_custom(text)
    if text != before:
        changes.append("add-おすすめカスタム")

    before = text
    text = ensure_summary(text, stem)
    if text != before:
        changes.append("add-総評")

    # normalize: H2 の直前は空行、過剰な空行は畳む
    text = re.sub(r"([^\n])\n(## )", r"\1\n\n\2", text)
    text = re.sub(r"\n{4,}", "\n\n\n", text)
    if not text.endswith("\n"):
        text += "\n"

    return text != raw, changes, text


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only", default="", help="機種名（ファイル名 stem）の部分一致")
    args = ap.parse_args()

    paths = sorted(
        p for p in GUIDE_DIR.glob("*.md") if p.name not in SKIP and p.is_file()
    )
    if args.only:
        paths = [p for p in paths if args.only in p.stem]

    updated = 0
    change_count: dict[str, int] = {}
    for path in paths:
        changed, changes, new_text = enrich_one(path)
        if not changed:
            continue
        updated += 1
        for c in changes:
            change_count[c] = change_count.get(c, 0) + 1
        print(f"{'[dry]' if args.dry_run else '[ok]'} {path.name}: {', '.join(changes)}")
        if not args.dry_run:
            path.write_text(new_text, encoding="utf-8")

    # verify
    missing_after: dict[str, int] = {k: 0 for k in REQUIRED}
    if not args.dry_run:
        for path in paths:
            t = path.read_text(encoding="utf-8")
            for k in REQUIRED:
                if k in {"出玉確率", "期待出玉"}:
                    ok = has_h2(t, k) or has_h2(t, "出玉確率／期待出玉")
                else:
                    ok = has_h2(t, k) or (
                        k == "ゲームフロー"
                        and bool(re.search(r"^###\s*ゲームフロー", t, re.M))
                    )
                if not ok:
                    missing_after[k] += 1

    print(
        f"{'would update' if args.dry_run else 'updated'} {updated}/{len(paths)} "
        f"changes={change_count} missing_after={missing_after}"
    )
    return 0


if __name__ == "__main__":
    # fix enrich_one return typing for runtime
    raise SystemExit(main())

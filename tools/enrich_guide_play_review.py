#!/usr/bin/env python3
"""攻略MDの『打ち方』『総評』を、既存セクションからドラムde電音部並みの詳細度へ拡充する。

既存の詳細テキスト（ドラム級）は触らない。短い／プレースホルダ／欠落だけ書き換え。

使い方:
  python3 tools/enrich_guide_play_review.py --dry-run
  python3 tools/enrich_guide_play_review.py
  python3 tools/enrich_guide_play_review.py --only "e花の慶次"
  python3 tools/enrich_guide_play_review.py --force   # 閾値以下でも全件上書き（ドラム級は除外）
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from paths import guides_dir

GUIDE_DIR = guides_dir()
SKIP = {
    "パチンコ用語一覧.md",
    "オカルトパチンコ動作一覧.md",
    "スペック一覧.md",
}
# 品質基準の手本。上書きしない
KEEP_STEMS = {
    "Pドラムde電音部 超ドラ熱4500Ver",
}
MIN_UCHI = 280  # ドラムは約496。280未満を拡充対象
MIN_SO = 180  # ドラムは約329


def has_h2(text: str, title: str) -> bool:
    return bool(re.search(rf"^##\s*{re.escape(title)}\s*$", text, re.M))


def section_body(text: str, title: str) -> str:
    m = re.search(
        rf"^##\s*{re.escape(title)}\s*\n(.*?)(?=\n## |\Z)",
        text,
        flags=re.S | re.M,
    )
    return m.group(1).strip() if m else ""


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
    # 総評の前、または設置店舗の前へ
    for stop in ("## 総評", "## 設置店舗", "## 注意"):
        idx = text.find("\n" + stop)
        if idx >= 0:
            return text[:idx] + "\n\n" + block.rstrip() + "\n" + text[idx:]
    return text.rstrip() + "\n\n" + block.rstrip() + "\n"


def parse_md_table(section: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in section.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        if set(cells[0]) <= {"-", ":"} or cells[0] in {"項目", "交換"}:
            continue
        key, val = cells[0], cells[1]
        if key and val:
            out[key] = val
    return out


def first_numbers(text: str, n: int = 6) -> list[str]:
    return re.findall(r"\d+(?:\.\d+)?", text)[:n]


def pick(table: dict[str, str], *keys: str) -> str:
    for key in keys:
        for k, v in table.items():
            if key in k:
                return v
    return ""


def extract_border(text: str) -> tuple[str, str]:
    """等価 / 28玉ボーダー文字列（表の行だけ見る）。"""
    body = section_body(text, "ボーダー")
    eq = twenty = ""
    for line in body.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 2 or cells[0] in {"交換", "項目"} or set(cells[0]) <= {"-", ":"}:
            continue
        label, val = cells[0], cells[1]
        nums = first_numbers(val)
        if not nums:
            continue
        border = nums[0]
        if "4.00" in label or "等価" in label:
            eq = border
        if "28玉" in label or "3.57" in label or "3.75" in label:
            twenty = border
    return eq, twenty


def extract_cite(sohyo: str) -> str:
    m = re.search(r"出典\s*[:：]\s*(.+)", sohyo)
    if m:
        return m.group(1).strip()
    return "P-WORLD、なな徹、パチンコスペック解析、メーカー公式"


def is_placeholder(body: str) -> bool:
    if not body.strip():
        return True
    bad = ("調査中", "要確認", "の総評は調査中", "立ち回りは調査中")
    return any(b in body for b in bad) or len(body.strip()) < 40


def needs_uchi(body: str, force: bool) -> bool:
    if force and not is_keep_quality(body):
        return True
    return is_placeholder(body) or len(body.strip()) < MIN_UCHI


def needs_so(body: str, force: bool) -> bool:
    if force and not is_keep_quality(body):
        return True
    return is_placeholder(body) or len(body.strip()) < MIN_SO


def is_keep_quality(body: str) -> bool:
    """すでにドラム級（複数箇条・具体数字・やめ時）なら守る。"""
    if len(body) >= 450 and body.count("- ") >= 5:
        return True
    if len(body) >= 300 and "やめ時" in body and body.count("約") >= 3:
        return True
    return False


def mode_names(spec: dict[str, str], text: str) -> list[str]:
    names: list[str] = []
    for k, v in spec.items():
        if any(x in k for x in ("RUSH", "Rush", "ラッシュ", "MODE", "モード", "ATTACK", "チャレンジ", "時短", "ST", "LT")):
            names.append(k)
        for token in re.findall(
            r"[A-Za-zァ-ヴー一-龥]{2,}(?:RUSH|Rush|MODE|モード|ATTACK|ラッシュ|チャレンジ)",
            k + " " + v,
        ):
            if token not in names:
                names.append(token)
    # from やめ時
    yame = section_body(text, "やめ時")
    for token in re.findall(
        r"[A-Za-zァ-ヴー一-龥]{2,}(?:RUSH|MODE|ラッシュ|ATTACK|チャレンジ|時短)",
        yame,
    ):
        if token not in names:
            names.append(token)
    return names[:6]


def build_uchi(stem: str, text: str) -> str:
    spec = parse_md_table(section_body(text, "スペック"))
    ceil = parse_md_table(section_body(text, "天井・遊タイム・LT"))
    yame = section_body(text, "やめ時")
    nerai = section_body(text, "狙い目")
    asahi = section_body(text, "朝イチ")
    kitai = section_body(text, "期待出玉")
    dema = section_body(text, "出玉確率")
    modes = mode_names(spec, text)
    eq, b28 = extract_border(text)
    prob = pick(spec, "大当り確率", "図柄揃い", "大当り（")
    rush = ""
    for k, v in spec.items():
        if any(x in k for x in ("RUSH", "ラッシュ", "ATTACK", "MODE", "チャレンジ")):
            rush = f"{k}は{v}"
            break
    balls = pick(spec, "出玉", "賞球")
    yt = pick(ceil, "遊タイム")
    tenjo = pick(ceil, "天井")
    lt = pick(ceil, "ラッキートリガー", "LT")
    mode_label = "・".join(modes[:3]) if modes else "電サポ・RUSH"

    bullets: list[str] = []
    # 1 通常
    if prob:
        bullets.append(
            f"通常時は左打ち。大当り確率の目安は{prob}。"
            "液晶やランプで右打ち指示が出たら従い、指示が消えたら左に戻す。"
        )
    else:
        bullets.append(
            "通常時は左打ち。右打ち指示（液晶・ランプ）が出たら従い、指示終了で左に戻す。"
        )

    # 2 初当り〜モード
    if rush:
        bullets.append(
            f"初当り後の分岐が勝敗の本体。{rush}。"
            f"{mode_label}中は右打ちで打ち切り、途中で止めない。"
        )
    elif modes:
        bullets.append(
            f"初当り後は{mode_label}など右打ち区間へ入ることが多い。"
            "右打ち中は打ち切り、通常復帰まで席を外さない。"
        )
    else:
        bullets.append(
            "初当り後の電サポ・ラッシュ中は右打ちで打ち切る。"
            "出玉の取りこぼしより、消化完了を優先する。"
        )

    # 3 出玉感
    if balls:
        bullets.append(
            f"出玉の目安はスペック上「{balls}」。"
            "ラウンド途中の停止やオーバー入賞狙いはせず、表示どおり消化する。"
        )
    elif kitai:
        first = next((ln.strip("- ").strip() for ln in kitai.splitlines() if ln.strip()), "")
        if first:
            bullets.append(f"期待出玉の前提は「{first}」。取りこぼし・モード分岐で実測は前後する。")

    # 4 突入/継続の数字
    dema_bits = []
    for line in dema.splitlines():
        if "|" in line and not set(line.replace("|", "").strip()) <= {"-", ":"}:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2 and cells[0] not in {"項目"} and "---" not in cells[0]:
                dema_bits.append(f"{cells[0]} {cells[1]}")
    if dema_bits:
        bullets.append(
            "初当り1回あたりの目安は "
            + "／".join(dema_bits[:3])
            + "。連チャン期待は継続率の幾何分布で粗く見積もる。"
        )

    # 5 天井・遊タイム
    if yt and "非搭載" not in yt:
        bullets.append(
            f"遊タイムは「{yt}」。"
            + (f"天井は「{tenjo}」。" if tenjo and "非搭載" not in tenjo else "")
            + "残りが見える台だけ、恩恵と回転単価を見て座るか決める。"
            "深いハマりだけで拾わない。"
        )
    elif tenjo and "非搭載" not in tenjo:
        bullets.append(
            f"天井は「{tenjo}」。到達前の残りが短いときだけ検討する。"
            "通常時の回転率が悪い台を天井目的で粘らない。"
        )
    else:
        ceil_note = "遊タイム・天井は非搭載。"
        if lt and "非搭載" not in lt:
            ceil_note = f"遊タイム・天井は非搭載。ラッキートリガーは「{lt}」。"
        bullets.append(
            ceil_note
            + "ハマり深さだけでは期待値が出ないので、通常時の回転率だけで拾う。"
        )

    # 6 ボーダー・狙い
    border_bits = []
    if eq:
        border_bits.append(f"等価およそ{eq}回転/1000円")
    if b28:
        border_bits.append(f"28玉およそ{b28}回転/1000円")
    if nerai:
        nerai_one = " ".join(nerai.splitlines())[:120]
        bullets.append(
            ("ボーダー目安は" + "、".join(border_bits) + "。" if border_bits else "")
            + f"狙い目は「{nerai_one}」。"
            "現金区間は交換の悪い側、持玉区間は等価側で見る。"
        )
    elif border_bits:
        bullets.append(
            "ボーダー目安は"
            + "、".join(border_bits)
            + "。通常時1000円実測が届かない台は切る。"
        )

    # 7 やめ時
    if yame:
        bullets.append(f"やめ時は「{yame}」。".replace("\n", " "))
    else:
        bullets.append(
            f"やめ時は、{mode_label}が終わって通常に戻った直後。"
            "その時点の1000円実測がボーダー未満なら即やめ、以上なら継続候補。"
        )

    if asahi and len(bullets) < 7:
        bullets.append(f"朝イチは「{asahi}」。".replace("\n", " "))

    return "\n".join(f"- {b}" for b in bullets[:8]) + "\n"


def build_sohyo(stem: str, text: str) -> str:
    spec = parse_md_table(section_body(text, "スペック"))
    ceil = parse_md_table(section_body(text, "天井・遊タイム・LT"))
    basic = parse_md_table(section_body(text, "基本情報"))
    dema = section_body(text, "出玉確率")
    kitai = section_body(text, "期待出玉")
    old = section_body(text, "総評")
    cite = extract_cite(old)
    eq, b28 = extract_border(text)
    mtype = basic.get("タイプ", "")
    maker = basic.get("メーカー", "")
    prob = pick(spec, "大当り確率", "図柄揃い", "大当り（")
    rush_line = ""
    for k, v in spec.items():
        if any(x in k for x in ("RUSH", "ラッシュ", "ATTACK", "MODE", "チャレンジ", "継続")):
            rush_line = f"{k}（{v}）"
            break
    yt = pick(ceil, "遊タイム")
    tenjo = pick(ceil, "天井")
    lt = pick(ceil, "ラッキートリガー", "LT")
    balls = pick(spec, "出玉")

    p1_bits = [f"{stem}は"]
    if mtype:
        p1_bits.append(f"{mtype}の台。")
    elif maker:
        p1_bits.append(f"{maker}の台。")
    else:
        p1_bits.append("スペック表の数字より、初当り後の分岐が勝敗を決める台。")
    if prob:
        p1_bits.append(f"通常の当たりやすさは{prob}。")
    if rush_line:
        p1_bits.append(f"勝負所は{rush_line}で、ここに入れた回の連チャンが収支を伸ばす。")
    if balls:
        p1_bits.append(f"出玉目安は{balls}。")
    # demama summary
    for line in dema.splitlines():
        if "ラッシュ突入" in line or "突入率" in line:
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) >= 2:
                p1_bits.append(f"初当りからのラッシュ感は{cells[0]}が{cells[1]}程度。")
                break
    if kitai:
        prem = next((ln.strip("- ").strip() for ln in kitai.splitlines() if "前提" in ln), "")
        if prem:
            p1_bits.append(prem + "。")
    p1_bits.append(
        "逆に、短い出玉で通常へ戻る回が続くと、初当り確率ぶんの投資だけが残る。"
    )
    p1 = "".join(p1_bits)

    p2_bits: list[str] = []
    if yt and "非搭載" not in yt:
        p2_bits.append(
            f"遊タイムは{yt}。"
            "到達すれば恩恵は大きいが、深い位置からの狙いは回転単価が合わないと厳しい。"
            "残りが見える台に限ったほうがよい。"
        )
    elif tenjo and "非搭載" not in tenjo:
        p2_bits.append(
            f"天井は{tenjo}。到達直前だけを拾う立ち回り向きで、深いハマりの粘り打ち向きではない。"
        )
    else:
        msg = "遊タイム・天井によるハマり救済はない。"
        if lt and "非搭載" not in lt:
            msg = f"遊タイム・天井によるハマり救済はなく、ラッキートリガー（{lt}）が別枠の伸ばし要素になる。"
        p2_bits.append(msg + "台選びは通常時の1000円実測だけを見る。")
    if eq or b28:
        border = []
        if eq:
            border.append(f"等価およそ{eq}")
        if b28:
            border.append(f"28玉およそ{b28}")
        p2_bits.append(
            "ボーダー目安は"
            + "／".join(border)
            + "回転。現金は厳しい側、持玉は等価側。"
        )
    p2_bits.append(
        "長時間の通常消化より、右打ちの勝負所を集中して見る打ち方に合う。"
    )
    p2 = "".join(p2_bits)

    return f"{p1}\n\n{p2}\n\n出典: {cite}\n"


def process_file(path: Path, *, dry_run: bool, force: bool) -> list[str]:
    stem = path.stem
    if stem in KEEP_STEMS:
        return []
    text = path.read_text(encoding="utf-8")
    changes: list[str] = []

    # 立ち回りだけある場合は打ち方へ寄せる材料に使う
    uchi = section_body(text, "打ち方")
    if not uchi:
        tachi = section_body(text, "立ち回り")
        if tachi and not is_placeholder(tachi):
            uchi = tachi

    if needs_uchi(uchi, force):
        new_uchi = build_uchi(stem, text)
        if not dry_run:
            text = replace_section(text, "打ち方", new_uchi)
        changes.append(f"打ち方({len(uchi)}→{len(new_uchi.strip())})")

    so = section_body(text if changes else path.read_text(encoding="utf-8"), "総評")
    # re-read so from updated text
    so = section_body(text, "総評")
    if needs_so(so, force):
        new_so = build_sohyo(stem, text)
        if not dry_run:
            text = replace_section(text, "総評", new_so)
        changes.append(f"総評({len(so)}→{len(new_so.strip())})")

    if changes and not dry_run:
        path.write_text(text, encoding="utf-8")
    return changes


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--only", default="")
    args = ap.parse_args()

    files = sorted(GUIDE_DIR.glob("*.md"))
    updated = 0
    for path in files:
        if path.name in SKIP:
            continue
        if args.only and args.only not in path.stem:
            continue
        changes = process_file(path, dry_run=args.dry_run, force=args.force)
        if changes:
            updated += 1
            print(f"{'[dry] ' if args.dry_run else ''}{path.name}: " + ", ".join(changes))
    print(f"done updated={updated} dry_run={args.dry_run}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

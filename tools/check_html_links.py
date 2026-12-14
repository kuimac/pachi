#!/usr/bin/env python3
"""HTML/ 内の相対リンク切れを検出（必要なら簡易修正）。

例:
  python3 tools/check_html_links.py
  python3 tools/check_html_links.py --fix
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import unquote, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from paths import html_out  # noqa: E402

HREF_RE = re.compile(r'''(?:href|src)=["']([^"']+)["']''', re.I)
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SKIP_ROOTS = {
    "店舗",
    "攻略情報",
    "解説",
    "スマスロ",
    "プレイ結果",
    "店舗別収支",
    "tools",
    "images",
}


def resolve(base: Path, href: str, root: Path) -> Path | None:
    href = href.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    parsed = urlparse(href)
    if parsed.scheme in {"http", "https"}:
        return None
    path = unquote(parsed.path or "")
    if not path or path == "/":
        return root / "index.html"
    if path.startswith("/"):
        target = root / path.lstrip("/")
    else:
        target = (base.parent / path).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return target
    if target.is_dir():
        return target / "index.html"
    return target


def _rel_href(from_file: Path, target: Path) -> str:
    return Path(os.path.relpath(target, from_file.parent)).as_posix()


def fix_html_tree(root: Path) -> dict[str, int]:
    """壊れている相対リンクを可能な範囲で直す。"""
    stats: Counter[str] = Counter()
    top = root / "index.html"
    play = root / "プレイ結果" / "index.html"
    a_re = re.compile(
        r'<a\b[^>]*\bhref=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        re.I | re.S,
    )

    for html in root.rglob("*.html"):
        text = html.read_text(encoding="utf-8", errors="ignore")
        original = text
        try:
            rel = html.relative_to(root)
        except ValueError:
            rel = Path()
        parts = rel.parts

        # 台ページ: ../index.html（機種 index 無し）→ 店舗ハブ
        if parts and parts[0] not in SKIP_ROOTS and not DATE_RE.fullmatch(parts[0]):
            hub = root / "店舗" / parts[0] / "index.html"
            needs_hub = hub.is_file() and (
                (
                    html.name != "index.html"
                    and not (html.parent / "index.html").is_file()
                )
                or (
                    html.name == "index.html"
                    and len(parts) >= 3
                    and not (root / parts[0] / "index.html").is_file()
                )
            )
            if needs_hub and (
                'href="../index.html"' in text or "href='../index.html'" in text
            ):
                new_href = _rel_href(html, hub)
                n = text.count('href="../index.html"') + text.count(
                    "href='../index.html'"
                )
                text = text.replace('href="../index.html"', f'href="{new_href}"')
                text = text.replace("href='../index.html'", f"href='{new_href}'")
                stats["unit_side_parent"] += n

        # 店舗ハブ: ../index.html（店舗/index 無し）→ Top
        if (
            len(parts) >= 2
            and parts[0] == "店舗"
            and html.name == "index.html"
            and top.is_file()
            and not (root / "店舗" / "index.html").is_file()
        ):
            if 'href="../index.html"' in text:
                new_href = _rel_href(html, top)
                n = text.count('href="../index.html"')
                text = text.replace('href="../index.html"', f'href="{new_href}"')
                stats["store_hub_parent"] += n

        # プレイ履歴.html → プレイ結果/
        if play.is_file() and (
            "プレイ履歴.html" in text
            or "%E3%83%97%E3%83%AC%E3%82%A4%E5%B1%A5%E6%AD%B4.html" in text
        ):
            new_href = _rel_href(html, play)

            def repl_play(m: re.Match[str]) -> str:
                href = m.group(1)
                raw = unquote(urlparse(href).path)
                if raw.endswith("プレイ履歴.html"):
                    stats["play_history"] += 1
                    return f'href="{new_href}"'
                return m.group(0)

            text = re.sub(r'''href=["']([^"']+)["']''', repl_play, text)

        # 存在しないリンクはアンカー解除（テキスト残す）
        def unwrap(m: re.Match[str]) -> str:
            href, inner = m.group(1), m.group(2)
            target = resolve(html, href, root)
            if target is None or target.exists():
                return m.group(0)
            stats["unwrapped"] += 1
            return inner

        text = a_re.sub(unwrap, text)

        if text != original:
            html.write_text(text, encoding="utf-8")
            stats["files"] += 1

    return dict(stats)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", default="", help="HTML root (default paths.html_out)")
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument(
        "--fix",
        action="store_true",
        help="壊れている相対リンクを可能な範囲で修正する",
    )
    args = ap.parse_args()
    root = Path(args.root) if args.root else html_out()
    if not root.is_dir():
        print(f"missing {root}", file=sys.stderr)
        return 2

    if args.fix:
        stats = fix_html_tree(root)
        print("fix:", stats)

    broken: list[tuple[str, str, str]] = []
    checked = 0
    for html in root.rglob("*.html"):
        text = html.read_text(encoding="utf-8", errors="ignore")
        for href in HREF_RE.findall(text):
            target = resolve(html, href, root)
            if target is None:
                continue
            checked += 1
            if target.exists():
                continue
            if target.suffix == "" and (target / "index.html").exists():
                continue
            try:
                dest = str(target.relative_to(root))
            except ValueError:
                dest = str(target)
            broken.append((str(html.relative_to(root)), href, dest))

    by_href = Counter(h for _, h, _ in broken)
    print(
        f"checked_links={checked} broken={len(broken)} "
        f"files_with_breaks={len({f for f, _, _ in broken})}"
    )
    for src, href, dest in broken[: args.limit]:
        print(f"BROKEN {src} -> {href} ({dest})")
    if len(broken) > args.limit:
        print(f"... and {len(broken) - args.limit} more")
    if by_href:
        print("top missing hrefs:")
        for href, n in by_href.most_common(15):
            print(f"  {n}x {href}")
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())

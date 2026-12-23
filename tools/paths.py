#!/usr/bin/env python3
"""リポジトリ内パスの単一ソース。

レイアウト:
  HTML/                 … Pages 生成物（旧 docs/）
  data/stores/<店>/     … 台・全台CSV（旧 root/<店>/）
  data/days/YYYY-MM-DD/ … 判断MD・日次CSV（旧 root/YYYY-MM-DD/）
  data/archive/days/    … 古い日付
  data/archive/irekae/  … 台入れ替え前データ（分析は読まない）
  content/              … 攻略・解説・templates・スマスロ・店舗画像
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HTML_DIR = ROOT / "HTML"
DATA_DIR = ROOT / "data"
DATA_STORES = DATA_DIR / "stores"
DATA_DAYS = DATA_DIR / "days"
DATA_ARCHIVE_DAYS = DATA_DIR / "archive" / "days"
DATA_ARCHIVE_IREKAE = DATA_DIR / "archive" / "irekae"
CONTENT_DIR = ROOT / "content"

# content 配下（なければ旧 root をフォールバック）
def _content(*parts: str) -> Path:
    preferred = CONTENT_DIR.joinpath(*parts)
    if preferred.exists():
        return preferred
    legacy = ROOT.joinpath(*parts)
    if legacy.exists():
        return legacy
    return preferred


def guides_dir() -> Path:
    return _content("攻略情報")


def explain_dir() -> Path:
    return _content("解説")


def templates_dir() -> Path:
    return _content("templates")


def slot_dir() -> Path:
    return _content("スマスロ")


def store_images_dir() -> Path:
    return _content("店舗画像")


def stores_file() -> Path:
    for p in (CONTENT_DIR / "店舗一覧.md", ROOT / "店舗一覧.md"):
        if p.is_file():
            return p
    return CONTENT_DIR / "店舗一覧.md"


def plays_file() -> Path:
    for p in (CONTENT_DIR / "プレイ履歴.md", ROOT / "プレイ履歴.md"):
        if p.is_file():
            return p
    return CONTENT_DIR / "プレイ履歴.md"


def store_dir(store: str) -> Path:
    """店舗データディレクトリ。"""
    preferred = DATA_STORES / store
    if preferred.is_dir() or preferred.exists():
        return preferred
    legacy = ROOT / store
    if legacy.is_dir():
        return legacy
    return preferred


def irekae_archive_dir(store: str) -> Path:
    """入れ替え前データのアーカイブ。分析・おすすめ・履歴集計はここを読まない。"""
    return DATA_ARCHIVE_IREKAE / store


def current_lineup_path(store: str) -> Path:
    """現行機種と入れ替え日のマニフェスト（店フォルダ）。"""
    return store_dir(store) / "入れ替え現行.json"


def is_irekae_archive_path(path: Path) -> bool:
    try:
        path.resolve().relative_to(DATA_ARCHIVE_IREKAE.resolve())
        return True
    except (OSError, ValueError):
        return False


def day_dir(day: str) -> Path:
    preferred = DATA_DAYS / day
    if preferred.is_dir():
        return preferred
    archived = DATA_ARCHIVE_DAYS / day
    if archived.is_dir():
        return archived
    legacy = ROOT / day
    if legacy.is_dir():
        return legacy
    return preferred


def day_store_dir(day: str, store: str) -> Path:
    return day_dir(day) / store


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def iter_day_dirs(*, include_archive: bool = True) -> list[Path]:
    found: list[Path] = []
    for base in (DATA_DAYS, DATA_ARCHIVE_DAYS if include_archive else None, ROOT):
        if base is None or not base.is_dir():
            continue
        if base == ROOT:
            for p in base.iterdir():
                if p.is_dir() and _DATE_RE.match(p.name):
                    # data/ へ移済みならスキップ
                    if (DATA_DAYS / p.name).is_dir() or (DATA_ARCHIVE_DAYS / p.name).is_dir():
                        continue
                    found.append(p)
        else:
            for p in base.iterdir():
                if p.is_dir() and _DATE_RE.match(p.name):
                    found.append(p)
    # 日付降順・重複排除
    by_name: dict[str, Path] = {}
    for p in found:
        by_name.setdefault(p.name, p)
    return [by_name[k] for k in sorted(by_name.keys(), reverse=True)]


def html_out() -> Path:
    if HTML_DIR.is_dir():
        return HTML_DIR
    docs = ROOT / "docs"
    if docs.is_dir():
        return docs
    return HTML_DIR

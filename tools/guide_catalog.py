#!/usr/bin/env python3
"""攻略情報の機種一覧を JSON で管理し、未登録機種を stub 追加する。

管理ファイル: 攻略情報/一覧.json
  - 既存 攻略情報/*.md の目録（スペック詳細は MD が本体）
  - データ取得で出てきた機種が未登録なら stub MD を作り、一覧へ追記

使い方:
  python3 tools/guide_catalog.py rebuild
  python3 tools/guide_catalog.py ensure --store 楽園町田店 --day 2026-03-08
  python3 tools/guide_catalog.py ensure --csv 楽園町田店/設置機種_4パチ_2026-03-08.csv
  python3 tools/guide_catalog.py list --status stub
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
GUIDE_DIR = ROOT / "攻略情報"
CATALOG_PATH = GUIDE_DIR / "一覧.json"
TZ = ZoneInfo("Asia/Tokyo")

SKIP_STEMS = {
    "パチンコ用語一覧",
    "オカルトパチンコ動作一覧",
}

# brief と同じ正規化・別名（循環 import を避けるため複製）
GUIDE_ALIASES = {
    "鬼がかり2": "e Re:ゼロから始める異世界生活 鬼がかり2",
    "鬼がかり": "e Re:ゼロから始める異世界生活 鬼がかり2",
    "電音部": "Pドラムde電音部 超ドラ熱4500Ver",
    "リコリコm3": "eリコリス・リコイルM3",
    "はじまりの記憶": "e 新世紀エヴァンゲリオン ～はじまりの記憶～",
    "アグネスプレミア": "PA大海物語Withアグネス・ラム Premium Edition",
    "大海物語アグネスプレミア": "PA大海物語Withアグネス・ラム Premium Edition",
    "大海物語5 hcl": "P大海物語５ HCL",
    "大海物語５ hcl": "P大海物語５ HCL",
    "ニュートキオv1": "PニュートキオV1",
    "大海物語5 arbc": "PA大海物語５ ARBC",
    "大海物語５ arbc": "PA大海物語５ ARBC",
}


def now_tokyo() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M")


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "")
    for a, b in (
        ("：", ":"),
        ("～", "〜"),
        ("－", "-"),
        ("　", " "),
        ("／", "/"),
        ("ｅ", "e"),
        ("Ｐ", "P"),
        ("Ａ", "A"),
        ("ｖｅｒ", "ver"),
        ("Ｖｅｒ", "Ver"),
        ("．", "."),
    ):
        s = s.replace(a, b)
    return re.sub(r"\s+", " ", s).strip().lower()


def compact(name: str) -> str:
    """空白除去＋NFKC の照合キー（末尾の句点も落とす）。"""
    return re.sub(r"[\s.。．]+$", "", re.sub(r"\s+", "", norm(name)))


def safe_filename(name: str) -> str:
    """機種名を MD ファイル名に使える形へ。"""
    s = re.sub(r'[/\\:*?"<>|]', " ", name)
    s = re.sub(r"\s+", " ", s).strip().rstrip(".")
    return s or "unnamed"


def _cell(text: str, pattern: str) -> str:
    m = re.search(pattern, text)
    return m.group(1).strip() if m else ""


def parse_guide_md(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="ignore")
    formal = _cell(text, r"\|\s*型式名\s*\|\s*([^|]+)\|")
    maker = _cell(text, r"\|\s*メーカー\s*\|\s*([^|]+)\|")
    gtype = _cell(text, r"\|\s*タイプ\s*\|\s*([^|]+)\|")
    ceiling = _cell(text, r"\|\s*天井\s*\|\s*([^|]+)\|")
    yutime = _cell(text, r"\|\s*遊タイム\s*\|\s*([^|]+)\|")
    border_eq = _cell(text, r"\|\s*4\.00円（等価）\s*\|\s*([^|]+)\|")
    border_28 = _cell(text, r"\|\s*3\.57円（28玉）\s*\|\s*([^|]+)\|")
    if "<!-- guide-catalog: stub -->" in text:
        status = "stub"
    elif border_eq and re.search(r"[0-9]", border_eq) and "調査中" not in border_eq:
        status = "ready"
    elif border_eq in {"", "調査中", "—", "-"} or "調査中" in (border_eq or maker or formal):
        status = "stub"
    else:
        status = "ready"
    return {
        "name": path.stem,
        "file": path.name,
        "formal": formal,
        "maker": maker,
        "type": gtype,
        "border_eq": border_eq or None,
        "border_28": border_28 or None,
        "ceiling": ceiling or None,
        "yutime": yutime or None,
        "status": status,
        "source": "auto" if "<!-- guide-catalog: stub -->" in text else "md",
    }


def empty_catalog() -> dict:
    return {
        "version": 1,
        "updated_at": f"{now_tokyo()}（Asia/Tokyo）",
        "guides": [],
    }


def load_catalog() -> dict:
    if not CATALOG_PATH.is_file():
        return empty_catalog()
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty_catalog()
    if not isinstance(data, dict):
        return empty_catalog()
    data.setdefault("version", 1)
    data.setdefault("guides", [])
    return data


def save_catalog(data: dict) -> None:
    data = dict(data)
    data["version"] = int(data.get("version") or 1)
    data["updated_at"] = f"{now_tokyo()}（Asia/Tokyo）"
    guides = list(data.get("guides") or [])
    guides.sort(key=lambda g: norm(str(g.get("name") or "")))
    data["guides"] = guides
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CATALOG_PATH.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def iter_guide_mds() -> list[Path]:
    if not GUIDE_DIR.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(GUIDE_DIR.glob("*.md")):
        if path.stem in SKIP_STEMS:
            continue
        out.append(path)
    return out


def rebuild_catalog(*, dry_run: bool = False) -> dict:
    prev = {str(g.get("name") or ""): g for g in (load_catalog().get("guides") or [])}
    guides = []
    for p in iter_guide_mds():
        entry = parse_guide_md(p)
        old = prev.get(entry["name"]) or {}
        # MD 再読込でも aliases / first_seen を落とさない
        if old.get("aliases"):
            entry["aliases"] = list(old["aliases"])
        for key in ("first_seen_store", "first_seen_day", "mdc"):
            if old.get(key) and not entry.get(key):
                entry[key] = old[key]
        if old.get("source") == "auto" and entry.get("status") == "stub":
            entry["source"] = "auto"
        guides.append(entry)
    data = {
        "version": 1,
        "updated_at": f"{now_tokyo()}（Asia/Tokyo）",
        "guides": guides,
    }
    if not dry_run:
        save_catalog(data)
    return data


def catalog_index(data: dict | None = None) -> dict[str, dict]:
    """name/norm/formal → guide entry（brief 互換の照合用）。"""
    data = data or load_catalog()
    index: dict[str, dict] = {}
    for g in data.get("guides") or []:
        name = str(g.get("name") or "").strip()
        if not name:
            continue
        index[name] = g
        index[norm(name)] = g
        formal = str(g.get("formal") or "").strip()
        if formal:
            index[formal] = g
            index[norm(formal)] = g
        for alias in g.get("aliases") or []:
            a = str(alias).strip()
            if a:
                index[a] = g
                index[norm(a)] = g
    return index


def match_in_catalog(model: str, index: dict[str, dict] | None = None) -> dict | None:
    index = index if index is not None else catalog_index()
    if model in index:
        return index[model]
    n = norm(model)
    if n in index:
        return index[n]
    nc = compact(model)
    if nc:
        for key, meta in index.items():
            if key != meta.get("name"):
                continue
            if compact(str(meta.get("name") or "")) == nc:
                return meta
            formal = str(meta.get("formal") or "")
            if formal and compact(formal) == nc:
                return meta
            for alias in meta.get("aliases") or []:
                if compact(str(alias)) == nc:
                    return meta
    best = None
    best_score = 0
    seen: set[int] = set()
    for key, meta in index.items():
        if id(meta) in seen:
            continue
        if key != meta.get("name"):
            continue
        seen.add(id(meta))
        kn = norm(str(meta["name"]))
        kc = compact(str(meta["name"]))
        if len(kc) < 6:
            continue
        if kc in nc or nc in kc or kn in n or n in kn:
            score = min(len(kc), len(nc)) if nc and kc else min(len(kn), len(n))
            if score > best_score:
                best_score = score
                best = meta
    if best_score >= 12:
        return best
    for alias, full in GUIDE_ALIASES.items():
        if alias in n and (full in index or norm(full) in index):
            return index.get(full) or index.get(norm(full))
    return None


def stub_markdown(name: str, *, mdc: str = "", store: str = "", day: str = "") -> str:
    fetched = f"{now_tokyo()}（Asia/Tokyo）"
    install_rows = ""
    if store:
        install_rows = f"| {store} | （取得時） | {fetched} |\n"
    else:
        install_rows = "| — | — | — |\n"
    note = ""
    if mdc:
        note = f"\nSite Seven mdc: `{mdc}`\n"
    if day:
        note += f"\n初回検出日: {day}\n"
    return f"""# {name}

<!-- guide-catalog: stub -->

## 基本情報

| 項目 | 内容 |
| --- | --- |
| メーカー | 調査中 |
| 型式名 | {name}（調査中） |
| タイプ | 調査中 |
| 導入日 | 調査中 |

## スペック

| 項目 | 内容 |
| --- | --- |
| 図柄揃い | 調査中 |
| 賞球 | 調査中 |

データ取得で検出。スペック未調査の stub。{note}

## 出玉確率／期待出玉

初当り1回あたりの目安（スペックからの**近似**）。

| 項目 | 値 |
| --- | --- |
| ラッシュ突入率 | — |
| 3万発出る確率 | — |
| 5万発出る確率 | — |

- 状態: 算出不可。スペック未調査。

## 天井・遊タイム・LT

| 項目 | 内容 |
| --- | --- |
| 天井 | 調査中 |
| 遊タイム | 調査中 |
| カウントのリセット | 液晶優先 |

## ボーダー

| 交換 | ボーダー |
| --- | --- |
| 4.00円（等価） | 調査中 |
| 3.57円（28玉） | 調査中 |

## 狙い目

調査中。通常時の回転率のみで判断しない。

## やめ時

調査中。

## 朝イチ

調査中。

## 設置店舗

台入れ替えがあるため、各店の**全台データ取得時点**の設置。取得日時は Asia/Tokyo。

| 店舗 | 台数 | データ取得日時 |
| --- | --- | --- |
{install_rows}"""


def upsert_guide_entry(data: dict, entry: dict) -> None:
    name = entry["name"]
    guides = list(data.get("guides") or [])
    for i, g in enumerate(guides):
        if g.get("name") == name:
            merged = dict(g)
            merged.update(entry)
            guides[i] = merged
            data["guides"] = guides
            return
    guides.append(entry)
    data["guides"] = guides


def ensure_guide(
    name: str,
    *,
    mdc: str = "",
    store: str = "",
    day: str = "",
    dry_run: bool = False,
    catalog: dict | None = None,
) -> dict:
    """未登録機種なら stub MD＋一覧追記。既存照合なら何もしない。"""
    name = (name or "").strip()
    if not name:
        return {"action": "skip", "reason": "empty"}
    data = catalog if catalog is not None else load_catalog()
    index = catalog_index(data)
    hit = match_in_catalog(name, index)
    if hit:
        canon = str(hit.get("name") or "")
        # CSV 表記ゆれを aliases に残す
        if (
            not dry_run
            and name
            and name != canon
            and compact(name) != compact(canon)
        ):
            aliases = list(hit.get("aliases") or [])
            if name not in aliases and compact(name) not in {compact(a) for a in aliases}:
                aliases.append(name)
                hit["aliases"] = aliases
                upsert_guide_entry(data, hit)
                if catalog is None:
                    save_catalog(data)
        return {"action": "exists", "name": hit.get("name"), "file": hit.get("file")}

    fname = safe_filename(name)
    path = GUIDE_DIR / f"{fname}.md"
    if path.is_file():
        # MD はあるが一覧に無い → 一覧へ取り込む
        entry = parse_guide_md(path)
        if not dry_run:
            upsert_guide_entry(data, entry)
            if catalog is None:
                save_catalog(data)
        return {"action": "indexed", "name": entry["name"], "file": entry["file"]}

    entry = {
        "name": fname,
        "file": f"{fname}.md",
        "formal": f"{fname}（調査中）",
        "maker": "調査中",
        "type": "調査中",
        "border_eq": "調査中",
        "border_28": "調査中",
        "ceiling": "調査中",
        "yutime": "調査中",
        "status": "stub",
        "source": "auto",
        "aliases": [] if fname == name else [name],
        "first_seen_store": store or None,
        "first_seen_day": day or None,
        "mdc": mdc or None,
    }
    if dry_run:
        return {"action": "would_create", "name": fname, "file": entry["file"]}

    GUIDE_DIR.mkdir(parents=True, exist_ok=True)
    path.write_text(stub_markdown(fname, mdc=mdc, store=store, day=day), encoding="utf-8")
    upsert_guide_entry(data, entry)
    if catalog is None:
        save_catalog(data)
    return {"action": "created", "name": fname, "file": entry["file"]}


def models_from_csv(path: Path) -> list[tuple[str, str]]:
    """(機種名, mdc) のリスト。設置機種CSV・全台CSVどちらも可。"""
    if not path.is_file():
        return []
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for row in rows:
        name = (row.get("機種") or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        out.append((name, (row.get("mdc") or "").strip()))
    return out


def resolve_models_csv(store: str, day: str) -> Path | None:
    candidates = [
        ROOT / store / f"設置機種_4パチ_{day}.csv",
        ROOT / day / store / f"設置機種_4パチ_{day}.csv",
        ROOT / store / f"全台データ_{day}.csv",
        ROOT / day / store / f"全台データ_{day}.csv",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def ensure_from_models(
    models: list[tuple[str, str]],
    *,
    store: str = "",
    day: str = "",
    dry_run: bool = False,
) -> dict:
    data = load_catalog()
    # MD が先行している場合に備え、先に rebuild 相当の欠損取り込み
    if not data.get("guides") and iter_guide_mds():
        data = rebuild_catalog(dry_run=dry_run) if not dry_run else rebuild_catalog(dry_run=True)

    created: list[str] = []
    indexed: list[str] = []
    exists: list[str] = []
    for name, mdc in models:
        result = ensure_guide(
            name,
            mdc=mdc,
            store=store,
            day=day,
            dry_run=dry_run,
            catalog=data,
        )
        action = result.get("action")
        label = str(result.get("name") or name)
        if action == "created" or action == "would_create":
            created.append(label)
        elif action == "indexed":
            indexed.append(label)
        elif action == "exists":
            exists.append(label)
    if not dry_run:
        save_catalog(data)
    return {
        "store": store,
        "day": day,
        "checked": len(models),
        "created": created,
        "indexed": indexed,
        "exists": len(exists),
        "ok": True,
    }


def ensure_store(store: str, day: str, *, dry_run: bool = False) -> dict:
    path = resolve_models_csv(store, day)
    if path is None:
        return {
            "store": store,
            "day": day,
            "ok": False,
            "error": "models csv not found",
            "created": [],
        }
    models = models_from_csv(path)
    result = ensure_from_models(models, store=store, day=day, dry_run=dry_run)
    result["csv"] = str(path.relative_to(ROOT))
    return result


def cmd_rebuild(args: argparse.Namespace) -> int:
    data = rebuild_catalog(dry_run=args.dry_run)
    n = len(data.get("guides") or [])
    stubs = sum(1 for g in data.get("guides") or [] if g.get("status") == "stub")
    print(
        json.dumps(
            {
                "action": "rebuild",
                "path": str(CATALOG_PATH.relative_to(ROOT)),
                "guides": n,
                "stubs": stubs,
                "dry_run": args.dry_run,
            },
            ensure_ascii=False,
        )
    )
    return 0


def cmd_ensure(args: argparse.Namespace) -> int:
    if args.csv:
        path = Path(args.csv)
        if not path.is_absolute():
            path = ROOT / path
        models = models_from_csv(path)
        result = ensure_from_models(
            models,
            store=args.store or "",
            day=args.day or "",
            dry_run=args.dry_run,
        )
        result["csv"] = str(path.relative_to(ROOT) if path.is_relative_to(ROOT) else path)
    else:
        if not args.store or not args.day:
            print("--store と --day、または --csv が必要", file=sys.stderr)
            return 2
        result = ensure_store(args.store, args.day, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result.get("ok") else 1


def cmd_list(args: argparse.Namespace) -> int:
    data = load_catalog()
    guides = data.get("guides") or []
    if args.status:
        guides = [g for g in guides if g.get("status") == args.status]
    for g in guides:
        print(f"{g.get('status', '?'):5}  {g.get('name')}")
    print(f"# {len(guides)} guides", file=sys.stderr)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_rebuild = sub.add_parser("rebuild", help="攻略情報/*.md から 一覧.json を再生成")
    p_rebuild.set_defaults(func=cmd_rebuild)

    p_ensure = sub.add_parser("ensure", help="CSV の機種が未登録なら stub 追加")
    p_ensure.add_argument("--store", default="")
    p_ensure.add_argument("--day", default="")
    p_ensure.add_argument("--csv", default="", help="設置機種 or 全台 CSV")
    p_ensure.set_defaults(func=cmd_ensure)

    p_list = sub.add_parser("list", help="一覧を表示")
    p_list.add_argument("--status", choices=["ready", "stub"], default="")
    p_list.set_defaults(func=cmd_list)

    args = ap.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

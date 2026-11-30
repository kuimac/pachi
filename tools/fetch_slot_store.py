#!/usr/bin/env python3
"""1店舗のスマスロ全台と出玉ランキングを Site Seven 無料枠から CSV にする。分析はしない。

パチンコの全台データ_*.csv とは別名で保存する。clc=03 / D3310。
複数店は本スクリプトを店ごとに複数回叩く。

例:
  python3 tools/fetch_slot_store.py --store 楽園町田店
  python3 tools/fetch_slot_store.py --store 楽園池袋店 --sleep 1.5
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
import urllib.parse
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from fetch_site777_all_units import (  # noqa: E402
    STORES,
    Session,
    decode_html,
    fetch,
    html_to_lines,
    is_junk_model_name,
)
from store_registry import require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
UNIT_FIELDS = ["日付", "台番号", "機種", "BB回数", "RB回数", "ART回数", "最高出玉", "当日ゲーム数", "レート", "mdc", "設置台数"]
RANK_FIELDS = ["日付", "順位", "台番号", "機種", "ゲーム数", "BB回数", "RB回数", "ART回数", "レート", "差枚"]


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def default_day() -> str:
    n = now_tokyo()
    if n.hour < 10:
        return (n - timedelta(days=1)).strftime("%Y-%m-%d")
    return n.strftime("%Y-%m-%d")


def parse_slot_models(html: str) -> list[tuple[str, str, int]]:
    out: list[tuple[str, str, int]] = []
    for match in re.finditer(
        r'D3310\.do\?([^"\']*?mdc=(\d+)[^"\']*)"[^>]*>[\s\S]*?([^<>]+?)\s*\[(\d+)\]',
        html,
        re.I,
    ):
        mdc = match.group(2)
        name = re.sub(r"\s+", " ", unescape(match.group(3))).strip()
        out.append((mdc, name, int(match.group(4))))
    if not out:
        return []
    seen: set[str] = set()
    uniq = []
    for row in out:
        if row[0] in seen or is_junk_model_name(row[1]):
            continue
        seen.add(row[0])
        uniq.append(row)
    return uniq


def rate_label(html: str) -> str:
    text = "\n".join(html_to_lines(html))
    match = re.search(r"【?\s*(1000円\s*/\s*\d+(?:\.\d+)?枚)\s*】?\s*スロ", text)
    if match:
        return re.sub(r"\s+", "", match.group(1)) + "スロ"
    match = re.search(r"(1000円/\d+枚スロ)", text)
    return match.group(1) if match else ""


def list_models(session: Session, pmc: str, sleep_s: float, errors: list[str]) -> tuple[list[tuple[str, str, int]], str]:
    models: list[tuple[str, str, int]] = []
    label = ""
    pan = 1
    while pan <= 8:
        url = f"https://m.site777.jp/f/D0300.do?pmc={pmc}&clc=03&urt=-1&pan={pan}"
        code, html, err = fetch(session, url, sleep_s)
        if code != 200 or not html:
            errors.append(f"D0300 pan={pan}: http={code} {err}")
            break
        if not label:
            label = rate_label(html)
        chunk = parse_slot_models(html)
        existing = {row[0] for row in models}
        added = [row for row in chunk if row[0] not in existing]
        if not added:
            break
        models.extend(added)
        pan += 1
    return models, label


def blank_count(raw: str) -> str:
    text = (raw or "").replace(",", "").strip()
    if text in {"", "--", "-", "—"}:
        return ""
    return text


def parse_d3310(html: str) -> tuple[str, list[dict[str, str]]]:
    machine = ""
    match = re.search(r"出玉情報｜[^｜]+｜([^｜]+)｜", html)
    if match:
        machine = unescape(match.group(1)).strip()
    headers: list[str] = []
    rows: list[dict[str, str]] = []
    for tr in re.findall(r"<tr[\s\S]*?</tr>", html, re.I):
        cells = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", tr, re.I)
        cells = [re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", unescape(c))).strip() for c in cells]
        if not cells:
            continue
        if cells[0] in {"台番", "台番号"}:
            headers = cells
            continue
        if not headers or not cells[0].isdigit():
            continue
        rows.append({headers[i]: cells[i] if i < len(cells) else "" for i in range(len(headers))})
    return machine, rows


def fetch_model_units(
    session: Session,
    *,
    pmc: str,
    day: str,
    mdc: str,
    machine: str,
    expected: int,
    rate: str,
    sleep_s: float,
) -> tuple[list[dict[str, str]], str | None]:
    url = (
        "https://m.site777.jp/f/D3310.do?"
        + urllib.parse.urlencode(
            {"pmc": pmc, "soc": "1", "sw": "1", "pan": "1", "urt": "-1", "dtdd": "0", "mdc": mdc, "bn": "1"}
        )
    )
    code, html, err = fetch(session, url, sleep_s)
    if code != 200 or not html:
        return [], f"{machine or mdc}: http={code} {err}"
    if "有料コンテンツです" in html and "台番" not in html and "台番号" not in html:
        return [], f"{machine or mdc}: paywall"
    parsed_name, rows = parse_d3310(html)
    machine_name = parsed_name or machine or f"mdc_{mdc}"
    if not rows:
        return [], f"{machine_name}: no free unit rows"
    out: list[dict[str, str]] = []
    for row in rows:
        dai = row.get("台番") or row.get("台番号") or ""
        games = blank_count(row.get("累計スタート") or row.get("ゲーム数") or row.get("G数") or "")
        out.append(
            {
                "日付": day,
                "台番号": dai,
                "機種": machine_name,
                "BB回数": blank_count(row.get("BB回数") or ""),
                "RB回数": blank_count(row.get("RB回数") or ""),
                "ART回数": blank_count(row.get("ART回数") or ""),
                "最高出玉": blank_count(row.get("最高出玉") or ""),
                "当日ゲーム数": games,
                "レート": rate or rate_label(html),
                "mdc": mdc,
                "設置台数": str(expected),
            }
        )
    return out, None


def parse_slot_rank(html: str, day: str) -> tuple[list[dict[str, str]], str]:
    lines = html_to_lines(html)
    joined = "\n".join(lines)
    if any(k in joined for k in ("有料会員", "有料メニューログイン", "reCAPTCHA")) and "集計期間" not in joined:
        return [], "paywall"
    pat = re.compile(
        r"(?m)^(\d{1,3})\n"
        r"([\d,]+)G\n"
        r"\d{4}/\d{1,2}/\d{1,2}\n"
        r"(\d+)\s*\n?番台\n"
        r"(.+?)\n"
        r"BB\n?([\d,\-]+)\n"
        r"RB\n?([\d,\-]+)\n"
        r"(?:ART|合算)\n?([\d,\-]+)\n"
        r"(.+?)\n"
        r"([+\-−]?[\d,]+)"
    )
    rows: list[dict[str, str]] = []
    for match in pat.finditer(joined):
        rank, games, dai, name, bb, rb, art, rate, diff = match.groups()
        rows.append(
            {
                "日付": day,
                "順位": rank,
                "台番号": dai,
                "機種": name.strip(),
                "ゲーム数": games.replace(",", ""),
                "BB回数": blank_count(bb),
                "RB回数": blank_count(rb),
                "ART回数": blank_count(art),
                "レート": rate.strip(),
                "差枚": diff.replace(",", "").replace("−", "-"),
            }
        )
    return rows, ""


def read_existing_units(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def write_csv(path: Path, fields: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def process_store(
    name: str,
    day: str,
    sleep_s: float,
    *,
    retries: int,
    retry_backoff_s: float,
    limit: int,
) -> dict[str, object]:
    cfg = STORES[name]
    pmc = cfg["pmc"]
    session = Session()
    errors: list[str] = []
    models, label = list_models(session, pmc, sleep_s, errors)
    catalog = len(models)
    if limit > 0:
        models = models[:limit]
    existing_rows = read_existing_units(ROOT / name / f"スマスロ全台_{day}.csv")
    have_mdc = {row.get("mdc") or "" for row in existing_rows if row.get("mdc")}
    if have_mdc:
        before = len(models)
        models = [row for row in models if row[0] not in have_mdc]
        print(f"[resume] {name}: skip {before - len(models)} models already in csv", flush=True)
    by_mdc: dict[str, list[dict[str, str]]] = {}
    pending = list(models)
    attempt = 0
    max_attempts = max(1, retries)
    while pending and attempt < max_attempts:
        if attempt:
            wait = retry_backoff_s * attempt
            print(f"[retry] {name}: wait {wait:.0f}s then retry {len(pending)} models", flush=True)
            time.sleep(wait)
        next_pending: list[tuple[str, str, int]] = []
        for mdc, machine, expected in pending:
            rows, err = fetch_model_units(
                session,
                pmc=pmc,
                day=day,
                mdc=mdc,
                machine=machine,
                expected=expected,
                rate=label,
                sleep_s=sleep_s,
            )
            if err:
                next_pending.append((mdc, machine, expected))
                print(f"[defer] {name} {machine or mdc}: {err}", flush=True)
                if attempt == max_attempts - 1:
                    errors.append(err)
                continue
            by_mdc[mdc] = rows
            print(f"[ok] {name} {rows[0]['機種']}: {len(rows)} units", flush=True)
        pending = next_pending
        attempt += 1

    rank_url = f"https://m.site777.jp/f/D0900.do?pmc={pmc}&clc=03"
    code, rank_html, err = fetch(session, rank_url, sleep_s)
    rank_rows: list[dict[str, str]] = []
    if code != 200 or not rank_html:
        errors.append(f"D0900: http={code} {err}")
        rank_rows = read_existing_units(ROOT / name / f"スマスロランキング_{day}.csv")
        if rank_rows:
            print(f"[resume] {name}: keep existing rank rows {len(rank_rows)}", flush=True)
    else:
        rank_rows, rank_err = parse_slot_rank(rank_html, day)
        if rank_err:
            errors.append(f"D0900: {rank_err}")
        if not rank_rows:
            kept = read_existing_units(ROOT / name / f"スマスロランキング_{day}.csv")
            if kept:
                rank_rows = kept
                print(f"[resume] {name}: keep existing rank rows {len(rank_rows)}", flush=True)
        if not label and rank_rows:
            label = rank_rows[0].get("レート") or ""

    games_by_unit = {row["台番号"]: row.get("ゲーム数") or "" for row in rank_rows}
    all_rows: list[dict[str, str]] = [row for row in existing_rows if (row.get("mdc") or "") not in by_mdc]
    for rows in by_mdc.values():
        for row in rows:
            if not row.get("当日ゲーム数"):
                row["当日ゲーム数"] = games_by_unit.get(row["台番号"], "")
            if not row.get("レート"):
                row["レート"] = label
            all_rows.append(row)
    all_rows.sort(key=lambda row: (row["機種"], int(row["台番号"] or 0)))

    store_dir = ROOT / name
    units_path = store_dir / f"スマスロ全台_{day}.csv"
    rank_path = store_dir / f"スマスロランキング_{day}.csv"
    write_csv(units_path, UNIT_FIELDS, all_rows)
    write_csv(rank_path, RANK_FIELDS, rank_rows)
    day_dir = ROOT / day / name
    day_dir.mkdir(parents=True, exist_ok=True)
    write_csv(day_dir / units_path.name, UNIT_FIELDS, all_rows)
    write_csv(day_dir / rank_path.name, RANK_FIELDS, rank_rows)

    partial = bool(limit) or bool(pending)
    result: dict[str, object] = {
        "store": name,
        "ok": bool(all_rows),
        "partial": partial,
        "fetched_at": now_tokyo().strftime("%Y-%m-%d %H:%M"),
        "day": day,
        "catalog_models": catalog,
        "models": len({row["機種"] for row in all_rows}),
        "units": len(all_rows),
        "rank_rows": len(rank_rows),
        "rate": label,
        "errors": errors,
        "missing_models": [row[1] for row in pending],
        "csv": str(units_path.relative_to(ROOT)),
        "rank_csv": str(rank_path.relative_to(ROOT)),
    }
    return result


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True)
    ap.add_argument("--day", default="")
    ap.add_argument("--sleep", type=float, default=2.0)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--retry-backoff", type=float, default=45.0)
    ap.add_argument("--limit", type=int, default=0, help="機種数の上限。指定時は partial として保存する")
    args = ap.parse_args()
    store = require_one_store(args.store)
    if store not in STORES:
        print(f"[skip] {store}: Site Seven 未接続", file=sys.stderr)
        return 1
    day = args.day or default_day()
    result = process_store(
        store,
        day,
        args.sleep,
        retries=args.retries,
        retry_backoff_s=args.retry_backoff,
        limit=args.limit,
    )
    snap = ROOT / "tools" / "prefetch_snapshots" / store
    snap.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    (snap / "slot_last_attempt.json").write_text(payload, encoding="utf-8")
    if result.get("ok") and not result.get("partial"):
        (snap / "slot_last.json").write_text(payload, encoding="utf-8")
    else:
        print(f"[snap] {store}: keep slot_last.json (attempt incomplete)")
    summary = {k: result[k] for k in ("store", "ok", "partial", "units", "models", "rank_rows", "rate", "csv")}
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    if not result.get("ok"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

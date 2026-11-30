#!/usr/bin/env python3
"""スマスロ全台CSVから判断MDを書く。パチンコの台分析とは別ファイル。

無料の全台表に天井ゲーム数は無い。差枚上位の見送り、交換ボーダー、
スペック登録済み機種の液晶条件までをここで完結させる。
未登録でランキング上位の機種だけ `スマスロAI依頼.md` を出す。

例:
  python3 tools/analyze_slot_store.py --store 楽園町田店
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

from slot_specs import (  # noqa: E402
    border_pct,
    load_specs,
    load_store_slot_notes,
    match_spec,
    parse_exchange_per_100,
    parse_lend_yen,
)
from store_registry import require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")
AI_SKIP = (
    "ジャグラー",
    "ジャグ",
    "ハナハナ",
    "沖ドキ",
    "沖スロ",
    "アイム",
    "ファンキー",
    "マイジャグ",
    "ハッピー",
    "ゴーゴージャグ",
    "ケロット",
    "サンダー",
    "クレア",
    "ディスクアップ",
    "ミリオンゴッド",
)


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def default_day() -> str:
    n = now_tokyo()
    if n.hour < 10:
        return (n - timedelta(days=1)).strftime("%Y-%m-%d")
    return n.strftime("%Y-%m-%d")


def find_csv(store: str, day: str, kind: str) -> Path | None:
    for path in (ROOT / store / f"{kind}_{day}.csv", ROOT / day / store / f"{kind}_{day}.csv"):
        if path.is_file():
            return path
    return None


def read_rows(path: Path | None) -> list[dict[str, str]]:
    if path is None:
        return []
    with path.open(encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def as_int(raw: str) -> int | None:
    text = (raw or "").replace(",", "").strip()
    if text in {"", "--", "-", "—"}:
        return None
    try:
        return int(float(text))
    except ValueError:
        return None


def load_attempt(store: str) -> dict:
    path = ROOT / "tools" / "prefetch_snapshots" / store / "slot_last_attempt.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def money_line(store: str, rows: list[dict[str, str]], ranks: list[dict[str, str]]) -> dict:
    note = load_store_slot_notes().get(store, "")
    rate = ""
    for row in rows:
        if row.get("レート"):
            rate = row["レート"]
            break
    if not rate and ranks:
        rate = ranks[0].get("レート") or ""
    lend = parse_lend_yen(rate) or parse_lend_yen(note)
    exchange = parse_exchange_per_100(note)
    border = border_pct(lend, exchange)
    return {
        "note": note,
        "rate": rate,
        "lend": lend,
        "exchange": exchange,
        "border": border,
    }


def gtext(value: float | None) -> str:
    if value is None:
        return "—"
    if float(value).is_integer():
        return str(int(value))
    return str(value)


def fmt_pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.1f}%"


def fmt_yen(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}円/枚"


def hits(row: dict[str, str]) -> int | None:
    """BB/RB/ART の合計。全部空なら不明。0 は回数の記載がある未当り。"""
    values: list[int] = []
    for key in ("BB回数", "RB回数", "ART回数"):
        value = as_int(row.get(key) or "")
        if value is not None:
            values.append(value)
    if not values:
        return None
    return sum(values)


def is_setting_only(name: str) -> bool:
    return any(token in name for token in AI_SKIP)


def analyze_one(store: str, day: str) -> int:
    now = now_tokyo().strftime("%Y-%m-%d %H:%M")
    out = ROOT / day / store
    out.mkdir(parents=True, exist_ok=True)
    units_path = find_csv(store, day, "スマスロ全台")
    rank_path = find_csv(store, day, "スマスロランキング")
    rows = read_rows(units_path)
    ranks = read_rows(rank_path)
    attempt = load_attempt(store)
    missing = list(attempt.get("missing_models") or []) if attempt.get("day") == day else []
    partial = bool(attempt.get("partial")) and attempt.get("day") == day

    if not rows and not ranks:
        text = f"""# {store} {day} スマスロ分析不可

分析日時: {now}（Asia/Tokyo）

## 理由

スマスロ全台CSVが無い。パチンコの全台データでは代替しない。

## 次の一手

```bash
python3 tools/fetch_slot_store.py --store {store} --day {day}
python3 tools/analyze_slot_store.py --store {store} --day {day}
```
"""
        (out / "スマスロ分析不可.md").write_text(text, encoding="utf-8")
        ai = out / "スマスロAI依頼.md"
        if ai.exists():
            ai.unlink()
        print(json.dumps({"store": store, "ok": False, "needs_ai": False, "reason": "no csv"}, ensure_ascii=False))
        return 1

    specs = load_specs()
    money = money_line(store, rows, ranks)
    by_model: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        by_model[row.get("機種") or "—"].append(row)

    rank_by_unit = {row.get("台番号") or "": row for row in ranks}
    avoid = sorted(ranks, key=lambda row: as_int(row.get("順位") or "") or 10**9)[:8]

    watch: list[tuple[int, dict[str, str], dict]] = []
    spec_models: list[tuple[str, dict, int]] = []
    border_ok: list[str] = []
    border_ng: list[str] = []
    for model, units in sorted(by_model.items()):
        spec = match_spec(model, specs)
        if not spec:
            continue
        spec_models.append((model, spec, len(units)))
        high = spec.get("high")
        border = money["border"]
        if high is not None and border is not None:
            (border_ok if high + 1e-9 >= border else border_ng).append(
                f"{spec['name']}（公表上限{fmt_pct(high)} / ボーダー{fmt_pct(border)}）"
            )
        sit = spec.get("sit_g")
        ceiling = spec.get("ceiling_g")
        line = sit if sit is not None else ceiling
        if line is None:
            continue
        for unit in units:
            if hits(unit) != 0:
                continue
            rank = rank_by_unit.get(unit.get("台番号") or "")
            games = as_int((rank or {}).get("ゲーム数") or unit.get("当日ゲーム数") or "")
            if games is None or games < line:
                continue
            watch.append((games, unit, spec))
    watch.sort(key=lambda item: -item[0])

    ai_rows: list[dict[str, str]] = []
    if not partial:
        for row in avoid:
            name = row.get("機種") or ""
            if match_spec(name, specs) or is_setting_only(name):
                continue
            ai_rows.append(row)
            if len(ai_rows) >= 8:
                break

    def unit_sort(row: dict[str, str]) -> int:
        return as_int(row.get("台番号") or "") or 0

    sections = []
    for model in sorted(by_model):
        spec = match_spec(model, specs)
        if spec:
            line = spec.get("line") or "液晶の残りが拾い線に入ったときだけ"
            head = (
                f"スペック登録: {spec['name']} / 機械割{fmt_pct(spec.get('low'))}〜{fmt_pct(spec.get('high'))} / "
                f"天井{gtext(spec.get('ceiling_g'))}G / 短縮{gtext(spec.get('short_g'))}G。拾い線: {line}"
            )
        elif is_setting_only(model):
            line = "拾い線なし。見送り"
            head = "スペック未登録の設定狙い系。天井の座る順は出さない。見送り。"
        else:
            line = "拾い線なし。見送り"
            head = "スペック未登録。天井条件が無いので見送り。ランキング上位ならAI依頼に回す。"
        lines = []
        for row in sorted(by_model[model], key=unit_sort):
            games = row.get("当日ゲーム数") or "—"
            lines.append(
                f"| {row.get('台番号') or '—'} | {row.get('BB回数') or '—'} | {row.get('RB回数') or '—'} | "
                f"{row.get('ART回数') or '—'} | {row.get('最高出玉') or '—'} | {games or '—'} | {line} |"
            )
        sections.append(
            f"### {model}\n\n{head}\n\n"
            "| 台番号 | BB | RB | ART | 最高出玉 | 当日ゲーム数 | 拾い線 |\n"
            "| --- | --- | --- | --- | --- | --- | --- |\n"
            + "\n".join(lines)
        )

    avoid_lines = []
    for row in avoid:
        avoid_lines.append(
            f"| {row.get('順位') or '—'} | {row.get('台番号') or '—'} | {row.get('機種') or '—'} | "
            f"{row.get('ゲーム数') or '—'} | {row.get('差枚') or '—'} | 結果台。通常では座らない |"
        )
    if not avoid_lines:
        avoid_lines = ["| — | — | — | — | — | ランキングなし |"]

    watch_lines = []
    for games, unit, spec in watch[:12]:
        watch_lines.append(
            f"| {unit.get('台番号') or '—'} | {unit.get('機種') or '—'} | {games} | "
            f"拾い線{int(spec.get('sit_g') or spec.get('ceiling_g') or 0)}G | "
            f"当日総Gであり天井カウンタではない。液晶が拾い線のときだけ |"
        )
    if not watch_lines:
        watch_lines = ["| — | — | — | — | 天井ゲーム数が無料データに無いので、座る順は空 |"]

    cond_lines = []
    for model, spec, count in spec_models:
        cond_lines.append(
            f"| {model} | {count} | {spec.get('line') or '—'} |"
        )
    if not cond_lines:
        cond_lines = ["| — | — | 登録スペックに一致する設置なし |"]

    border_text = (
        f"貸出{fmt_yen(money['lend'])} / 交換{str(money['exchange']) + '枚/100円' if money['exchange'] else '未記載'} / "
        f"ボーダー{fmt_pct(money['border'])}。データ上のレート: {money['rate'] or '—'}。"
        f"店舗メモ: {money['note'] or '—'}"
    )
    source = str(units_path.relative_to(ROOT)) if units_path else "—"
    partial_note = ""
    if partial or missing:
        joined = "、".join(missing[:12]) or "あり"
        partial_note = f"\n\n取得が途中（欠測: {joined}）。欠測機種は判断しない。先に fetch をやり直す。"

    files = {
        "スマスロ台分析.md": f"""# {store} {day} スマスロ台分析

分析日時: {now}（Asia/Tokyo）

パチンコの台分析とは別。対象 **{len(rows)}台 / {len(by_model)}機種**。ソース `{source}`。  
{border_text}  
当日ゲーム数は出玉ランキングに出た台だけ。天井到達ゲーム数ではない。  
自動生成（`tools/analyze_slot_store.py`）。{partial_note}

## 機種別

{chr(10).join(sections)}
""",
        "スマスロ狙い目.md": f"""# {store} {day} スマスロ狙い目

分析日時: {now}（Asia/Tokyo）

数値の全表は [スマスロ台分析](スマスロ台分析.md)。ここはバッチで言い切れる順だけ。  
{border_text}{partial_note}

## 触らない

| 順位 | 台番号 | 機種 | 当日G | 差枚 | 扱い |
| --- | --- | --- | --- | --- | --- |
{chr(10).join(avoid_lines)}

## 液晶で見る条件

座る順は天井ゲーム数がデータに無いので空。条件に入った台だけ現地の液晶を見る。

| 機種 | 台数 | 拾い線 |
| --- | --- | --- |
{chr(10).join(cond_lines)}

## 当日ゲーム数が多い未当り

| 台番号 | 機種 | 当日G | 拾い線 | やること |
| --- | --- | --- | --- | --- |
{chr(10).join(watch_lines)}

## 設定の余地

公表上限が交換ボーダー以上: {('、'.join(border_ok)) or 'なし（交換が取れていないか、上限が届かない）'}

公表上限でもボーダー未満: {('、'.join(border_ng)) or 'なし'}

設定番号はデータに無い。示唆だけで設定6扱いしない。
""",
        "スマスロ重要ポイント.md": f"""# {store} {day} スマスロ重要ポイント

分析日時: {now}（Asia/Tokyo）

パチンコの重要ポイントとは別。{border_text}{partial_note}

## 先に切る台

差枚ランキングの上位。詳細は [スマスロ狙い目](スマスロ狙い目.md)。

| 順位 | 台番号 | 機種 | 当日G | 差枚 | 扱い |
| --- | --- | --- | --- | --- | --- |
{chr(10).join(avoid_lines)}

## バッチで言い切れること

- 差枚上位は結果台。通常からは座らない。
- スペック登録済みの機種は、液晶の天井・短縮が条件表に入ったときだけ候補。
- ジャグラー等の設定狙い系は、天井スペックが無いのでこのバッチでは見送り。
- 天井の残りゲーム数は無料全台表に無い。当日Gを天井カウンタとして座らない。
""",
    }
    for name, body in files.items():
        (out / name).write_text(body, encoding="utf-8")
        print(f"[ok] {store}: {out / name}", flush=True)

    ai_path = out / "スマスロAI依頼.md"
    needs_ai = bool(ai_rows) or bool(missing)
    if needs_ai:
        spec_lines = []
        for row in ai_rows:
            spec_lines.append(
                f"| {row.get('台番号') or '—'} | {row.get('機種') or '—'} | {row.get('ゲーム数') or '—'} | "
                f"{row.get('ART回数') or '—'} | {row.get('差枚') or '—'} | スペック未登録のランキング上位 |"
            )
        if not spec_lines:
            spec_lines = ["| — | — | — | — | — | 該当なし |"]
        miss = "、".join(missing) or "なし"
        kind = "refetch" if missing and not ai_rows else ("spec" if ai_rows and not missing else "both")
        ai_path.write_text(
            f"""# {store} {day} スマスロAI依頼

分析日時: {now}（Asia/Tokyo）

kind: {kind}

バッチで判断できない部分だけ。台CSVと攻略本文は開かない。

## 再取得

欠測機種: {miss}

欠測があるときは攻略を書かず、`python3 tools/fetch_slot_store.py --store {store} --day {day}` をやり直す。

## スペックが無いランキング上位

| 台番号 | 機種 | 当日G | ART | 差枚 | 理由 |
| --- | --- | --- | --- | --- | --- |
{chr(10).join(spec_lines)}

ここに行があるときだけ、その機種の公開スペック要約を `スマスロ/機種スペック.csv` に足す。全台の狙い順は書かない。
""",
            encoding="utf-8",
        )
        print(f"[ai] {store}: {ai_path}", flush=True)
    elif ai_path.exists():
        ai_path.unlink()

    summary = {
        "store": store,
        "ok": True,
        "needs_ai": needs_ai,
        "partial": partial or bool(missing),
        "units": len(rows),
        "models": len(by_model),
        "watch": len(watch),
        "ai_machines": [row.get("機種") for row in ai_rows],
        "day": day,
    }
    print(json.dumps(summary, ensure_ascii=False), flush=True)
    return 2 if needs_ai else 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True)
    ap.add_argument("--day", default="")
    args = ap.parse_args()
    store = require_one_store(args.store)
    try:
        return analyze_one(store, args.day or default_day())
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

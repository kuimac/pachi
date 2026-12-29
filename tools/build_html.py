#!/usr/bin/env python3
"""Markdown と CSV を HTML/ 以下の閲覧用ページに変換する。GitHub Pages は HTML/ を公開する。"""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import sys
import unicodedata
from collections import defaultdict
from datetime import datetime
from html import escape, unescape
from pathlib import Path
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import markdown

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brief import (  # noqa: E402
    has_ceiling_or_yutime,
    load_guides as load_guide_meta,
    match_guide,
    short_flag,
)
from enrich_payout_odds import pick_avg_payout, strip_section  # noqa: E402
from store_irekae import DEFAULT_LIMIT as IREKAE_LIMIT  # noqa: E402
from store_irekae import latest_incoming  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
import sys as _sys
if str(ROOT / "tools") not in _sys.path:
    _sys.path.insert(0, str(ROOT / "tools"))
import paths as _paths  # noqa: E402
OUT = _paths.html_out()
STORES_FILE = _paths.stores_file()
SLOT_DIR = _paths.slot_dir()
SLOT_SKIP = {"index.md", "選び方.md", "用語一覧.md", "遊び方.md"}
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
TZ_TOKYO = ZoneInfo("Asia/Tokyo")
# build_html 1回分の最終更新（navbar 表示）。main() 開始時に更新する。
PAGES_BUILT_AT = datetime.now(TZ_TOKYO).strftime("%Y-%m-%d %H:%M")

PROB_COLS = {"大当り確率", "初当り確率", "チャンス中大当り確率", "確率"}
COUNT_COLS = {
    "スタート",
    "累計スタート",
    "大当り回数",
    "初当り回数",
    "最高出玉",
    "回数",
    "差玉",
    "順位",
    "順",
    "おすすめ順",
    "期待値順",
    "期待出玉",
    "設置台数",
}
CHART_COLS = ["スタート", "大当り回数", "初当り回数", "最高出玉"]
MEASURE_CSV = "実測回転"
PLAY_FILE = _paths.plays_file()
SNAP_DIR = ROOT / "tools" / "prefetch_snapshots"
ALL_UNITS_KIND = "全台データ"
RANK_KIND = "出玉ランキング"
ALL_UNITS_COLS = [
    "日付",
    "台番号",
    "機種",
    "累計スタート",
    "大当り回数",
    "初当り回数",
    "大当り確率",
    "初当り確率",
    "最高出玉",
    "レート",
    "mdc",
    "設置台数",
]
RANK_COLS = [
    "日付",
    "順位",
    "台番号",
    "機種",
    "累計スタート",
    "大当り回数",
    "初当り回数",
    "大当り確率",
    "初当り確率",
    "差玉",
    "レート",
]
_PLAY_CACHE: list[dict[str, object]] | None = None


def _parse_money(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("円", "").replace("発", "")
    text = text.replace("＋", "+").replace("−", "-").replace("—", "").replace("－", "-")
    if not text or text in {"-", "—", "--"}:
        return None
    if re.fullmatch(r"[+-]?\d+", text):
        return int(text)
    return None


def resolve_unit_machine(store: str, number: str) -> str:
    """店舗フォルダから台番号の機種名を探す。"""
    root = _paths.store_dir(store)
    if not root.is_dir():
        return ""
    for machine_dir in sorted(root.iterdir()):
        if machine_dir.is_dir() and (machine_dir / number).is_dir():
            return machine_dir.name
    return ""


_LOAN_BALL_RE = re.compile(
    r"(?:使用|貸出|投資)?\s*[\d,]+\s*(?:玉|発)\s*[=＝]\s*(?:投資\s*)?[\d,]+"
)
_RETURN_BALL_RE = re.compile(
    r"[\d,]+\s*(?:玉|発)\s*(?:返却|戻り|出玉)|"
    r"出玉\s*[\d,]+\s*(?:玉|発)|"
    r"[\d,]+\s*玉を交換|"
    r"交換して"
)
_MOCHI_WORD_RE = re.compile(r"持玉|持ち玉|もち玉")


def _ball_count(raw: str) -> int:
    return int(raw.replace(",", ""))


def parse_mochidama_spend(note: str, invest: object) -> dict[str, object]:
    """メモから持ち玉消費の玉数と、申告がある場合の円を取り出す。玉から円は作らない。"""
    text = note or ""
    cleaned = _LOAN_BALL_RE.sub(" ", text)
    cleaned = _RETURN_BALL_RE.sub(" ", cleaned)
    found: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()

    def add(count: int, unit: str) -> None:
        key = (count, unit)
        if count <= 0 or key in seen:
            return
        seen.add(key)
        found.append(key)

    for match in re.finditer(r"([\d,]+)\s*(玉|発)使用", cleaned):
        add(_ball_count(match.group(1)), match.group(2))
    for match in re.finditer(r"使用\s*([\d,]+)\s*(玉|発)", cleaned):
        add(_ball_count(match.group(1)), match.group(2))
    if _MOCHI_WORD_RE.search(text):
        for match in re.finditer(r"([\d,]+)\s*(玉|発)は持玉", cleaned):
            add(_ball_count(match.group(1)), match.group(2))
        for match in re.finditer(r"[＋+]\s*([\d,]+)\s*(玉|発)", cleaned):
            add(_ball_count(match.group(1)), match.group(2))

    if not found:
        return {
            "spend_balls": None,
            "spend_unit": "",
            "spend_parts": [],
            "spend_yen": None,
            "spend_yen_known": False,
        }

    units = {unit for _, unit in found}
    unit = found[0][1] if len(units) == 1 else "玉"
    total = sum(count for count, _ in found)
    mixed_cash = bool(_MOCHI_WORD_RE.search(text)) and (
        "現金" in text or (isinstance(invest, int) and invest > 0)
    )
    # 投資欄の円は現金使用のことがある。玉使用の申告円だとメモが残している行だけ消費金額に使う。
    ball_yen_declared = bool(
        re.search(r"(?:玉|発)から(?:使用額|円)を再計算していない", text)
    )
    yen_known = (
        isinstance(invest, int)
        and invest > 0
        and ball_yen_declared
        and not mixed_cash
        and "円の使用額は未記載" not in text
    )
    return {
        "spend_balls": total,
        "spend_unit": unit,
        "spend_parts": found,
        "spend_yen": invest if yen_known else None,
        "spend_yen_known": yen_known,
    }


def format_mochidama_spend(row: dict[str, object]) -> tuple[str, str]:
    parts = row.get("spend_parts")
    if not isinstance(parts, list) or not parts:
        return "—", "—"
    labels = []
    for item in parts:
        if not isinstance(item, tuple) or len(item) != 2:
            continue
        count, unit = item
        if isinstance(count, int):
            labels.append(f"{count:,}{unit}")
    balls_text = "・".join(labels) if labels else "—"
    if row.get("spend_yen_known") and isinstance(row.get("spend_yen"), int):
        yen_text = f"{int(row['spend_yen']):,}円"
    else:
        yen_text = "未記載"
    return balls_text, yen_text


def play_spend_summary(rows: list[dict[str, object]]) -> dict[str, object]:
    """機種などグループの持ち玉消費合計。円が未記載の行があれば金額合計も未記載。"""
    unit_totals: dict[str, int] = {}
    unit_order: list[str] = []
    yen_sum = 0
    yen_unknown = False
    has_spend = False
    for row in rows:
        parts = row.get("spend_parts")
        if not isinstance(parts, list) or not parts:
            continue
        has_spend = True
        for item in parts:
            if not isinstance(item, tuple) or len(item) != 2:
                continue
            count, unit = item
            if not isinstance(count, int):
                continue
            unit_key = str(unit) or "玉"
            if unit_key not in unit_totals:
                unit_order.append(unit_key)
                unit_totals[unit_key] = 0
            unit_totals[unit_key] += count
        if row.get("spend_yen_known") and isinstance(row.get("spend_yen"), int):
            yen_sum += int(row["spend_yen"])
        else:
            yen_unknown = True
    if not has_spend:
        return {
            "spend_balls_text": "—",
            "spend_yen_text": "—",
            "spend_has": False,
            "spend_yen_known": False,
            "spend_yen": None,
        }
    balls_text = "・".join(f"{unit_totals[unit]:,}{unit}" for unit in unit_order) or "—"
    if yen_unknown:
        yen_text = "未記載"
        yen_known = False
        yen_value = None
    else:
        yen_text = f"{yen_sum:,}円"
        yen_known = True
        yen_value = yen_sum
    return {
        "spend_balls_text": balls_text,
        "spend_yen_text": yen_text,
        "spend_has": True,
        "spend_yen_known": yen_known,
        "spend_yen": yen_value,
    }


def spend_parts_attr(row: dict[str, object]) -> str:
    parts = row.get("spend_parts")
    if not isinstance(parts, list) or not parts:
        return ""
    bits = []
    for item in parts:
        if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], int):
            bits.append(f"{item[0]}:{item[1]}")
    return ",".join(bits)


def _play_from_row(cells: list[str]) -> dict[str, object] | None:
    if len(cells) < 3:
        return None
    day = cells[0].strip()
    if not DATE_RE.fullmatch(day):
        return None
    store = cells[1].strip()
    number = cells[2].strip()
    machine = cells[3].strip() if len(cells) > 3 else ""
    invest = _parse_money(cells[4] if len(cells) > 4 else None)
    balls = _parse_money(cells[5] if len(cells) > 5 else None)
    cashout = _parse_money(cells[6] if len(cells) > 6 else None)
    profit = _parse_money(cells[7] if len(cells) > 7 else None)
    note = cells[8].strip() if len(cells) > 8 else ""
    if number in {"", "-", "—", "－", "不明"}:
        number = "—"
    if machine in {"-", "—", "－", "不明"}:
        machine = ""
    if not machine and store and number not in {"", "—"}:
        machine = resolve_unit_machine(store, number)
    if not store:
        return None
    return {
        "date": day,
        "store": store,
        "number": number,
        "machine": machine,
        "invest": invest,
        "balls": balls,
        "cashout": cashout,
        "profit": profit,
        "note": note,
        "source": "プレイ履歴",
    }


def _parse_result_line(day: str, store: str, line: str) -> dict[str, object] | None:
    """『1265: 投資20,500 → 7,000発 → 換金26,250 → +5,750円』形式。"""
    text = re.sub(r"[*_`]", "", line).strip()
    if not text:
        return None
    match = re.match(r"^(\d+)\s*[:：]\s*(.+)$", text)
    if not match:
        return None
    number = match.group(1)
    body = match.group(2)
    invest = None
    balls = None
    cashout = None
    profit = None
    m = re.search(r"投資\s*([+\-−＋]?\d[\d,]*)", body)
    if m:
        invest = _parse_money(m.group(1))
    m = re.search(r"([+\-−＋]?\d[\d,]*)\s*発", body)
    if m:
        balls = _parse_money(m.group(1))
    m = re.search(r"換金\s*([+\-−＋]?\d[\d,]*)", body)
    if m:
        cashout = _parse_money(m.group(1))
    m = re.search(r"([+\-−＋]\d[\d,]*)\s*円", body)
    if m:
        profit = _parse_money(m.group(1))
    if profit is None:
        m = re.search(r"(→|⇒)\s*([+\-−＋]\d[\d,]*)", body)
        if m:
            profit = _parse_money(m.group(2))
    machine = resolve_unit_machine(store, number)
    return {
        "date": day,
        "store": store,
        "number": number,
        "machine": machine,
        "invest": invest,
        "balls": balls,
        "cashout": cashout,
        "profit": profit,
        "note": "朝の結果",
        "source": "朝の結果",
    }


def _plays_from_morning_results() -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for day_dir in _paths.iter_day_dirs(include_archive=True):
        if not day_dir.is_dir() or not DATE_RE.fullmatch(day_dir.name):
            continue
        day = day_dir.name
        for store_dir in sorted(day_dir.iterdir()):
            if not store_dir.is_dir():
                continue
            store = store_dir.name
            for path in sorted(store_dir.glob("*.md")):
                text = path.read_text(encoding="utf-8")
                if "## 朝の結果" not in text:
                    continue
                section = text.split("## 朝の結果", 1)[1]
                section = re.split(r"\n##\s+", section, maxsplit=1)[0]
                for raw in section.splitlines():
                    line = raw.strip()
                    if not line or line.startswith("#") or line.startswith("|"):
                        continue
                    parsed = _parse_result_line(day, store, line)
                    if parsed:
                        records.append(parsed)
    return records


def load_play_records() -> list[dict[str, object]]:
    """プレイ履歴.md と分析MDの『朝の結果』をまとめる。"""
    global _PLAY_CACHE
    if _PLAY_CACHE is not None:
        return _PLAY_CACHE
    records: list[dict[str, object]] = []
    if PLAY_FILE.exists():
        for line in PLAY_FILE.read_text(encoding="utf-8").splitlines():
            if not line.strip().startswith("|"):
                continue
            cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
            if not cells or cells[0] in {"日付", "---"} or cells[0].startswith("-"):
                continue
            if all(set(cell) <= {"-", "—", " "} for cell in cells):
                continue
            parsed = _play_from_row(cells)
            if parsed:
                records.append(parsed)
    records.extend(_plays_from_morning_results())

    deduped: dict[tuple[str, str, str, str], dict[str, object]] = {}
    for row in records:
        number = str(row["number"]) or "—"
        machine = str(row.get("machine") or "")
        # 台番号不明は機種もキーに入れて同日同店の別プレイを潰さない
        key = (str(row["date"]), str(row["store"]), number, machine if number == "—" else "")
        prev = deduped.get(key)
        if prev is None:
            deduped[key] = row
            continue
        # 収支がある方・機種名がある方を優先してマージ
        merged = dict(prev)
        for field in ("machine", "note", "source"):
            if not merged.get(field) and row.get(field):
                merged[field] = row[field]
        for field in ("invest", "balls", "cashout", "profit"):
            if merged.get(field) is None and row.get(field) is not None:
                merged[field] = row[field]
            elif row.get("source") == "プレイ履歴" and row.get(field) is not None:
                merged[field] = row[field]
        if row.get("source") == "プレイ履歴":
            if row.get("machine"):
                merged["machine"] = row["machine"]
            if row.get("note"):
                merged["note"] = row["note"]
        deduped[key] = merged

    for row in deduped.values():
        row.update(parse_mochidama_spend(str(row.get("note") or ""), row.get("invest")))

    ordered = sorted(
        deduped.values(),
        key=lambda row: (str(row["date"]), str(row["store"]), str(row["number"])),
        reverse=True,
    )
    _PLAY_CACHE = ordered
    return ordered


def play_summary_by_unit(store: str | None = None) -> dict[tuple[str, str], dict[str, object]]:
    """(store, number) → 最終プレイ要約。"""
    summary: dict[tuple[str, str], dict[str, object]] = {}
    for row in load_play_records():
        key = (str(row["store"]), str(row["number"]))
        if store and key[0] != store:
            continue
        prev = summary.get(key)
        if prev is None or str(row["date"]) > str(prev["date"]):
            summary[key] = row
    return summary


def play_summary_by_machine() -> dict[str, dict[str, object]]:
    """site_name(機種) → 最終プレイ要約。"""
    summary: dict[str, dict[str, object]] = {}
    for row in load_play_records():
        machine = str(row.get("machine") or "")
        if not machine:
            continue
        key = site_name(machine)
        prev = summary.get(key)
        if prev is None or str(row["date"]) > str(prev["date"]):
            summary[key] = row
        # 全角コロン差も拾う
        alt = site_name(machine.replace("：", ":").replace(":", "："))
        if alt != key:
            prev_alt = summary.get(alt)
            if prev_alt is None or str(row["date"]) > str(prev_alt["date"]):
                summary[alt] = row
    return summary


def play_badge_html(last_date: str, *, compact: bool = False) -> str:
    label = fmt_date(last_date)
    text = f"打った · {label}" if not compact else f"打った {label}"
    return f'<span class="play-badge" title="最終プレイ {escape(label)}">{escape(text)}</span>'


def play_tag_html(last_date: str) -> str:
    label = fmt_date(last_date)
    return (
        f'<span class="tag tag-played" title="最終プレイ {escape(label)}">'
        f"打った · 最終 {escape(label)}</span>"
    )



def fmt_signed_yen(value: int | None) -> str:
    if value is None:
        return "—"
    sign = "+" if value > 0 else ""
    return f"{sign}{value:,}円"


def play_roi_placeholder(pnl: int, invest: int) -> str:
    """収支率の置き場。%本体は HTML/JS が累計損益÷投資で埋める（ビルド時は計算しない）。"""
    return (
        f'<span data-roi data-pnl="{int(pnl)}" data-invest="{int(invest)}">—</span>'
    )


def play_profit_total_html(profit: int, invest: int) -> str:
    """収支合計セル。累計投資を出し、%はフロントが累計損益から計算。"""
    cls = "pos" if profit > 0 else "neg" if profit < 0 else ""
    return (
        f'<td class="{cls} play-profit-cell">'
        f'<span class="play-profit-main">{escape(fmt_signed_yen(profit))}</span>'
        f'<span class="play-profit-meta">投資 {invest:,}円 · {play_roi_placeholder(profit, invest)}</span>'
        f"</td>"
    )


def play_roi_script() -> str:
    """累計損益÷累計投資の%をフロントだけで埋める。"""
    return """
<script>
(() => {
  // 収支率% = 累計損益 ÷ 累計投資（フロントのみ）
  const fmtRoiFromPnl = (pnl, invest) => {
    const p = Number(pnl);
    const inv = Number(invest);
    if (!Number.isFinite(p) || !Number.isFinite(inv) || inv <= 0) return '—';
    const pct = p * 100 / inv;
    const sign = pct > 0 ? '+' : '';
    return `${sign}${pct.toFixed(1)}%`;
  };
  const fillPlayRoi = (root) => {
    (root || document).querySelectorAll('[data-roi][data-pnl][data-invest]').forEach((el) => {
      el.textContent = fmtRoiFromPnl(el.dataset.pnl, el.dataset.invest);
    });
  };
  fillPlayRoi();
  window.__pachiFmtPlayRoi = fmtRoiFromPnl;
  window.__pachiFillPlayRoi = fillPlayRoi;
})();
</script>
"""


def play_result_rows() -> list[dict[str, object]]:
    """収支・投資・換金のいずれかがある行を明細対象にする。累計収支は収支がある行だけ。"""
    return [
        row
        for row in load_play_records()
        if row.get("profit") is not None
        or row.get("invest") is not None
        or row.get("cashout") is not None
        or row.get("spend_balls") is not None
    ]


def play_totals(rows: list[dict[str, object]] | None = None) -> dict[str, int]:
    rows = rows if rows is not None else play_result_rows()
    invest = sum(v for row in rows if isinstance((v := row.get("invest")), int))
    cashout = sum(v for row in rows if isinstance((v := row.get("cashout")), int))
    profit = sum(v for row in rows if isinstance((v := row.get("profit")), int))
    wins = sum(1 for row in rows if isinstance((v := row.get("profit")), int) and v > 0)
    losses = sum(1 for row in rows if isinstance((v := row.get("profit")), int) and v < 0)
    even = sum(1 for row in rows if isinstance((v := row.get("profit")), int) and v == 0)
    scored = sum(1 for row in rows if isinstance(row.get("profit"), int))
    return {
        "count": len(rows),
        "scored": scored,
        "invest": invest,
        "cashout": cashout,
        "profit": profit,
        "wins": wins,
        "losses": losses,
        "even": even,
    }


def play_totals_html(totals: dict[str, int]) -> str:
    profit = totals["profit"]
    invest = totals["invest"]
    cls = " win" if profit > 0 else " lose" if profit < 0 else ""
    return (
        f'<div class="stats play-totals{cls}" data-pnl="{profit}" data-invest="{invest}">'
        f'<div class="stat"><span>累計収支</span><b class="play-profit">{escape(fmt_signed_yen(profit))}</b>'
        f'<small class="play-roi">投資 {invest:,}円 · {play_roi_placeholder(profit, invest)}</small></div>'
        f'<div class="stat"><span>累計投資</span><b>{invest:,}円</b></div>'
        f'<div class="stat"><span>累計換金</span><b>{totals["cashout"]:,}円</b></div>'
        f'<div class="stat"><span>件数</span><b>{totals["count"]}回'
        f'（収支判明 {totals.get("scored", totals["wins"] + totals["losses"] + totals["even"])} · '
        f'勝{totals["wins"]} / 負{totals["losses"]}）</b></div>'
        f"</div>"
    )


def play_result_card_html(dest: Path, row: dict[str, object]) -> str:
    profit = row.get("profit")
    has_profit = isinstance(profit, int)
    cls = ""
    if has_profit:
        cls = " win" if profit > 0 else " lose" if profit < 0 else ""
    day = str(row["date"])
    store = str(row["store"])
    number = str(row["number"])
    machine = str(row.get("machine") or "")
    note = str(row.get("note") or "")
    invest = row.get("invest")
    balls = row.get("balls")
    cashout = row.get("cashout")
    detail_bits = []
    if isinstance(invest, int):
        detail_bits.append(f"投資 {invest:,}円")
    if isinstance(balls, int):
        detail_bits.append(f"出玉 {balls:,}発")
    if isinstance(cashout, int):
        detail_bits.append(f"換金 {cashout:,}円")
    if not has_profit:
        detail_bits.append("収支不明")
    spend_balls_text, spend_yen_text = format_mochidama_spend(row)
    detail = " · ".join(detail_bits)
    mochi_line = f"消費玉 {spend_balls_text} · 消費金額 {spend_yen_text}"
    machine_label = machine or "機種不明"
    number_label = number if number not in {"", "—"} else "台不明"
    profit_text = fmt_signed_yen(profit) if has_profit else "収支不明"
    find = (
        f"{day} {store} {number_label} {machine_label} {note} {profit_text} "
        f"消費玉 {spend_balls_text} 消費金額 {spend_yen_text}"
    )
    store_page = OUT / "店舗" / store / "index.html"
    unit_page = None
    if machine and number not in {"", "—"} and (_paths.store_dir(store) / machine / number).is_dir():
        unit_page = OUT / store / site_name(machine) / number / "index.html"
    href_target = unit_page if unit_page else store_page
    note_html = f"<p>{escape(note)}</p>" if note else ""
    invest_v = invest if isinstance(invest, int) else ""
    cashout_v = cashout if isinstance(cashout, int) else ""
    profit_attr = str(profit) if has_profit else ""
    note_hours = parse_play_hours(note)
    hours_attr = f"{note_hours:.2f}" if isinstance(note_hours, float) else ""
    return (
        f'<a class="card play-result{cls}" data-find="{escape(find)}" '
        f'data-store="{escape(store)}" data-machine="{escape(machine_label)}" '
        f'data-date="{escape(day)}" data-profit="{profit_attr}" '
        f'data-invest="{invest_v}" data-cashout="{cashout_v}" '
        f'data-hours="{hours_attr}" '
        f'data-spend-parts="{escape(spend_parts_attr(row))}" '
        f'data-spend-yen="{row["spend_yen"] if row.get("spend_yen_known") and isinstance(row.get("spend_yen"), int) else ""}" '
        f'data-spend-known="{"1" if row.get("spend_yen_known") else "0"}" '
        f'href="{href(dest, href_target)}">'
        f'<span class="kicker">{escape(date_label(day))} · {escape(store)}</span>'
        f"<h3>{escape(number_label)} {escape(machine_label)}</h3>"
        f'<p class="play-profit">{escape(profit_text)}</p>'
        f"<p>{escape(detail)}</p>"
        f'<p class="play-mochi">{escape(mochi_line)}</p>'
        f"{note_html}</a>"
    )


def play_day_totals(rows: list[dict[str, object]]) -> list[tuple[str, dict[str, int]]]:
    by_day: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        by_day.setdefault(str(row["date"]), []).append(row)
    return [(day, play_totals(items)) for day, items in sorted(by_day.items(), reverse=True)]


def play_group_totals(
    rows: list[dict[str, object]], key: str
) -> list[tuple[str, dict[str, object]]]:
    groups: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        if key == "store":
            label = str(row["store"])
        else:
            label = str(row.get("machine") or "") or "機種不明"
        groups.setdefault(label, []).append(row)
    ordered = sorted(
        groups.items(),
        key=lambda item: (-play_totals(item[1])["profit"], item[0]),
    )
    grouped = []
    for label, items in ordered:
        total = play_totals(items)
        total.update(play_spend_summary(items))
        grouped.append((label, total))
    return grouped


def play_group_table_html(
    title: str,
    table_id: str,
    rows: list[tuple[str, dict[str, object]]],
    label_header: str,
    *,
    with_total: bool = False,
    with_spend: bool = False,
) -> str:
    if not rows:
        return ""
    body_rows = []
    sum_count = sum_invest = sum_cashout = sum_profit = 0
    for label, total in rows:
        cls = "pos" if total["profit"] > 0 else "neg" if total["profit"] < 0 else ""
        spend_cells = ""
        if with_spend:
            spend_cells = (
                f"<td>{escape(str(total.get('spend_balls_text') or '—'))}</td>"
                f"<td>{escape(str(total.get('spend_yen_text') or '—'))}</td>"
            )
        body_rows.append(
            "<tr>"
            f"<td>{escape(label)}</td>"
            f"<td>{total['count']}</td>"
            f"<td>{total['invest']:,}</td>"
            f"<td>{total['cashout']:,}</td>"
            f'<td class="{cls}">{escape(fmt_signed_yen(total["profit"]))}</td>'
            f'<td class="num {cls}">{play_roi_placeholder(total["profit"], total["invest"])}</td>'
            f"{spend_cells}"
            "</tr>"
        )
        sum_count += total["count"]
        sum_invest += total["invest"]
        sum_cashout += total["cashout"]
        sum_profit += total["profit"]
    foot = ""
    if with_total:
        foot_cls = "pos" if sum_profit > 0 else "neg" if sum_profit < 0 else ""
        foot = (
            "<tfoot><tr class=\"play-total-row\">"
            "<td>合計</td>"
            f"<td>{sum_count}</td>"
            f"<td>{sum_invest:,}</td>"
            f"<td>{sum_cashout:,}</td>"
            f"{play_profit_total_html(sum_profit, sum_invest)}"
            f'<td class="num {foot_cls}">{play_roi_placeholder(sum_profit, sum_invest)}</td>'
            "</tr></tfoot>"
        )
    return (
        f'<p class="section-label">{escape(title)}</p>'
        f'<div class="table-wrap"><table class="data play-day-table" id="{escape(table_id)}">'
        f"<thead><tr><th>{escape(label_header)}</th><th>件数</th><th>投資</th>"
        "<th>換金</th><th>収支</th><th>収支率</th>"
        f"{'<th>消費玉</th><th>消費金額</th>' if with_spend else ''}"
        "</tr></thead>"
        f"<tbody>{''.join(body_rows)}</tbody>{foot}</table></div>"
    )


# 家計簿アプリの「店舗未登録」と履歴の「店舗不明」を同一バケットにする
_UNKNOWN_STORE_NAMES = {"", "店舗不明", "店舗未登録", "未登録", "不明", "—", "-"}
_STORE_DISPLAY_NAMES = {
    "店舗不明": "店舗未登録",
    "店舗未登録": "店舗未登録",
    "未登録": "店舗未登録",
}


def normalize_play_store(store: str | None) -> str:
    text = str(store or "").strip()
    if text in _UNKNOWN_STORE_NAMES:
        return "店舗不明"
    return text


def play_store_display_name(store: str | None) -> str:
    key = normalize_play_store(store)
    return _STORE_DISPLAY_NAMES.get(key, key)


def parse_play_hours(text: str | None) -> float | None:
    """メモや日次サマリの時間表記から時間(h)を取る。無ければ None。"""
    if not text:
        return None
    raw = str(text).strip()
    if not raw or raw in {"—", "-", "－"}:
        return None
    m = re.search(r"(\d+(?:\.\d+)?)\s*h\b", raw, re.I)
    if m:
        return float(m.group(1))
    m = re.search(
        r"(\d{1,2})\s*[:：]\s*(\d{2})\s*[–\-〜~－]\s*(\d{1,2})\s*[:：]\s*(\d{2})",
        raw,
    )
    if m:
        h1, m1, h2, m2 = (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))
        mins = (h2 * 60 + m2) - (h1 * 60 + m1)
        if mins < 0:
            mins += 24 * 60
        if mins <= 0:
            return None
        return round(mins / 60.0, 2)
    return None


def load_day_store_hours() -> dict[tuple[str, str], float]:
    """日次サマリの『時間』行を (日付, 正規店舗) → 時間(h) で返す。"""
    out: dict[tuple[str, str], float] = {}
    if not PLAY_FILE.exists():
        return out
    text = PLAY_FILE.read_text(encoding="utf-8")
    for match in re.finditer(
        r"##\s*日次サマリ（(\d{4}-\d{2}-\d{2})\s+([^）]+)）([\s\S]*?)(?=\n##\s|\n\| 日付 \|)",
        text,
    ):
        day = match.group(1)
        store = normalize_play_store(match.group(2))
        body = match.group(3)
        time_m = re.search(r"\|\s*時間\s*\|\s*([^|]+)\|", body)
        if not time_m:
            continue
        hours = parse_play_hours(time_m.group(1))
        if hours is not None:
            out[(day, store)] = hours
    return out


def play_day_store_sessions(
    rows: list[dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    """カレンダー日 × 店舗を1セッションとする。勝敗はセッション収支の符号。"""
    rows = rows if rows is not None else play_result_rows()
    day_hours = load_day_store_hours()
    buckets: dict[tuple[str, str], dict[str, object]] = {}
    for row in rows:
        day = str(row["date"])
        store = normalize_play_store(str(row.get("store") or ""))
        key = (day, store)
        bucket = buckets.get(key)
        if bucket is None:
            bucket = {
                "date": day,
                "store": store,
                "display_store": play_store_display_name(store),
                "invest": 0,
                "cashout": 0,
                "profit": 0,
                "has_profit": False,
                "hours": None,
                "machine_hours": 0.0,
            }
            buckets[key] = bucket
        if isinstance((v := row.get("invest")), int):
            bucket["invest"] = int(bucket["invest"]) + v
        if isinstance((v := row.get("cashout")), int):
            bucket["cashout"] = int(bucket["cashout"]) + v
        if isinstance((v := row.get("profit")), int):
            bucket["profit"] = int(bucket["profit"]) + v
            bucket["has_profit"] = True
        note_hours = parse_play_hours(str(row.get("note") or ""))
        if note_hours is not None:
            bucket["machine_hours"] = float(bucket["machine_hours"]) + note_hours

    sessions: list[dict[str, object]] = []
    for (day, store), bucket in buckets.items():
        hours = day_hours.get((day, store))
        if hours is None:
            mh = float(bucket["machine_hours"])
            hours = mh if mh > 0 else None
        sessions.append(
            {
                "date": day,
                "store": store,
                "display_store": bucket["display_store"],
                "invest": int(bucket["invest"]),
                "cashout": int(bucket["cashout"]),
                "profit": int(bucket["profit"]) if bucket["has_profit"] else None,
                "hours": hours,
            }
        )
    sessions.sort(key=lambda s: (str(s["date"]), str(s["store"])), reverse=True)
    return sessions


def play_store_session_summaries(
    rows: list[dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    """店舗ごとのセッション集計（家計簿アプリの店舗カード相当）。"""
    sessions = play_day_store_sessions(rows)
    by_store: dict[str, list[dict[str, object]]] = {}
    for session in sessions:
        by_store.setdefault(str(session["store"]), []).append(session)

    summaries: list[dict[str, object]] = []
    for store, items in by_store.items():
        scored = [s for s in items if isinstance(s.get("profit"), int)]
        wins = sum(1 for s in scored if int(s["profit"]) > 0)
        losses = sum(1 for s in scored if int(s["profit"]) < 0)
        draws = sum(1 for s in scored if int(s["profit"]) == 0)
        invest = sum(int(s["invest"]) for s in items)
        cashout = sum(int(s["cashout"]) for s in items)
        profit = sum(int(s["profit"]) for s in scored)
        max_invest = max((int(s["invest"]) for s in items), default=0)
        max_cashout = max((int(s["cashout"]) for s in items), default=0)
        timed = [s for s in items if isinstance(s.get("hours"), (int, float))]
        hours = sum(float(s["hours"]) for s in timed) if timed else None
        wage = None
        if hours and hours > 0 and scored:
            wage = int(round(profit / hours))
        avg = int(round(profit / len(scored))) if scored else None
        rate = None
        decided = wins + losses + draws
        if decided:
            rate = round(100.0 * wins / decided, 1)
        summaries.append(
            {
                "store": store,
                "display_store": play_store_display_name(store),
                "sessions": len(items),
                "wins": wins,
                "losses": losses,
                "draws": draws,
                "win_rate": rate,
                "hours": round(hours, 2) if hours is not None else None,
                "invest": invest,
                "cashout": cashout,
                "avg": avg,
                "max_invest": max_invest,
                "max_cashout": max_cashout,
                "wage": wage,
                "profit": profit,
            }
        )
    summaries.sort(key=lambda s: (-int(s["profit"]), str(s["display_store"])))
    return summaries


def _fmt_hours(value: float | None) -> str:
    if value is None:
        return "—"
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return f"{text}h"


def _fmt_plain_yen(value: int | None) -> str:
    if value is None:
        return "—"
    return f"{value:,}円"


def play_store_pnl_cards_html(summaries: list[dict[str, object]] | None = None) -> str:
    summaries = summaries if summaries is not None else play_store_session_summaries()
    if not summaries:
        return ""
    cards: list[str] = []
    for row in summaries:
        profit = int(row["profit"])
        cls = "win" if profit > 0 else "lose" if profit < 0 else ""
        rate = row.get("win_rate")
        rate_text = f"{rate}%" if isinstance(rate, (int, float)) else "—"
        hours = row.get("hours")
        wage = row.get("wage")
        # 時間が無い店は家計簿アプリ同様に時間・時給を出さない
        time_block = ""
        if isinstance(hours, (int, float)):
            wage_text = f"{int(wage):+,}/h" if isinstance(wage, int) else "—"
            time_block = (
                f'<div class="store-pnl-metric"><span>時間</span><b>{escape(_fmt_hours(float(hours)))}</b></div>'
                f'<div class="store-pnl-metric"><span>時給</span><b class="play-profit">{escape(wage_text)}</b></div>'
            )
        cards.append(
            f'<article class="store-pnl-card {cls}" data-store="{escape(str(row["store"]))}">'
            f'<header><h3>{escape(str(row["display_store"]))}</h3>'
            f'<p class="play-profit store-pnl-total">{escape(fmt_signed_yen(profit))}</p></header>'
            f'<div class="store-pnl-grid">'
            f'<div class="store-pnl-metric"><span>回数</span><b>{int(row["sessions"])}</b></div>'
            f'<div class="store-pnl-metric"><span>勝数</span><b>{int(row["wins"])}</b></div>'
            f'<div class="store-pnl-metric"><span>負数</span><b>{int(row["losses"])}</b></div>'
            f'<div class="store-pnl-metric"><span>引分</span><b>{int(row["draws"])}</b></div>'
            f'<div class="store-pnl-metric"><span>勝率</span><b>{escape(rate_text)}</b></div>'
            f"{time_block}"
            f'<div class="store-pnl-metric"><span>投資合計</span><b>{escape(_fmt_plain_yen(int(row["invest"])))}</b></div>'
            f'<div class="store-pnl-metric"><span>回収合計</span><b>{escape(_fmt_plain_yen(int(row["cashout"])))}</b></div>'
            f'<div class="store-pnl-metric"><span>平均額</span><b class="play-profit">{escape(fmt_signed_yen(row.get("avg") if isinstance(row.get("avg"), int) else None))}</b></div>'
            f'<div class="store-pnl-metric"><span>最高投資</span><b>{escape(_fmt_plain_yen(int(row["max_invest"])))}</b></div>'
            f'<div class="store-pnl-metric"><span>最高回収</span><b>{escape(_fmt_plain_yen(int(row["max_cashout"])))}</b></div>'
            f'<div class="store-pnl-metric store-pnl-metric-wide" data-pnl="{profit}" data-invest="{int(row["invest"])}">'
            f'<span>収支合計</span>'
            f'<b class="play-profit">{escape(fmt_signed_yen(profit))}</b>'
            f'<small class="play-roi">投資 {int(row["invest"]):,}円 · {play_roi_placeholder(profit, int(row["invest"]))}</small>'
            f"</div>"
            f"</div></article>"
        )
    return (
        '<p class="section-label" id="store-pnl-label">店舗別収支</p>'
        '<p class="section-note" id="store-pnl-note">セッションは <strong>カレンダー日 × 店舗</strong>。'
        "勝敗はその日その店の収支符号。時間・時給は記録がある店だけ表示。"
        "収支合計の%は画面側で累計損益÷投資から計算。"
        "店舗不明は「店舗未登録」として合算。元データは <code>プレイ履歴.md</code> の現金投資・回収（換金率で再計算しない）。</p>"
        f'<div class="store-pnl-grid-wrap" id="store-pnl-cards">{"".join(cards)}</div>'
        f"{play_roi_script()}"
    )


def play_filter_script() -> str:
    return """
<script>
(() => {
  const storeEl = document.getElementById('play-filter-store');
  const machineEl = document.getElementById('play-filter-machine');
  const cardsRoot = document.getElementById('play-cards');
  const totalsRoot = document.getElementById('play-totals');
  const empty = document.getElementById('empty');
  const dayBody = document.querySelector('#play-day-table tbody');
  const storeBody = document.querySelector('#play-store-table tbody');
  const machineBody = document.querySelector('#play-machine-table tbody');
  if (!storeEl || !machineEl || !cardsRoot || !totalsRoot) return;

  const yen = (n) => {
    const sign = n > 0 ? '+' : '';
    return sign + n.toLocaleString('ja-JP') + '円';
  };
  // 収支率% = 累計損益 ÷ 累計投資（フロントのみ。ビルド／AIでは算出しない）
  const roiFromPnl = (pnl, invest) => {
    if (typeof window.__pachiFmtPlayRoi === 'function') {
      return window.__pachiFmtPlayRoi(pnl, invest);
    }
    const p = Number(pnl);
    const inv = Number(invest);
    if (!Number.isFinite(p) || !Number.isFinite(inv) || inv <= 0) return '—';
    const pct = p * 100 / inv;
    const sign = pct > 0 ? '+' : '';
    return `${sign}${pct.toFixed(1)}%`;
  };
  const roiCell = (pnl, invest, cls) =>
    `<td class="num ${cls}"><span data-roi data-pnl="${pnl}" data-invest="${invest}">${roiFromPnl(pnl, invest)}</span></td>`;
  const dateLabel = (iso) => {
    const m = String(iso).match(/^(\\d{4})-(\\d{2})-(\\d{2})$/);
    if (!m) return iso;
    return `${m[1].slice(2)}-${m[2]}-${m[3]}`;
  };
  const cards = () => [...cardsRoot.querySelectorAll('.play-result')];
  const storeCardsRoot = document.getElementById('store-pnl-cards');
  const storePnlLabel = document.getElementById('store-pnl-label');
  const storePnlNote = document.getElementById('store-pnl-note');
  const storeCardState = storeCardsRoot
    ? [...storeCardsRoot.querySelectorAll('.store-pnl-card')].map((card) => ({
        card,
        store: card.dataset.store || '',
        html: card.innerHTML,
        cls: card.className,
      }))
    : [];
  const plainYen = (n) => `${Number(n || 0).toLocaleString('ja-JP')}円`;
  const signedYen = (n) => {
    if (n === null || n === undefined || !Number.isFinite(Number(n))) return '—';
    const v = Number(n);
    return `${v > 0 ? '+' : ''}${v.toLocaleString('ja-JP')}円`;
  };
  const fmtHours = (value) => {
    const text = Number(value).toFixed(2).replace(/0+$/, '').replace(/\.$/, '');
    return `${text}h`;
  };
  const summarizeVisibleStore = (visibleCards) => {
    const sessions = {};
    visibleCards.forEach((card) => {
      const day = card.dataset.date || '';
      if (!sessions[day]) {
        sessions[day] = { invest: 0, cashout: 0, profit: 0, hasProfit: false, hours: 0 };
      }
      const session = sessions[day];
      const inv = Number(card.dataset.invest || 0);
      const cas = Number(card.dataset.cashout || 0);
      if (card.dataset.invest !== undefined && card.dataset.invest !== '' && Number.isFinite(inv)) {
        session.invest += inv;
      }
      if (card.dataset.cashout !== undefined && card.dataset.cashout !== '' && Number.isFinite(cas)) {
        session.cashout += cas;
      }
      if (card.dataset.profit !== undefined && card.dataset.profit !== '') {
        const p = Number(card.dataset.profit);
        if (Number.isFinite(p)) {
          session.profit += p;
          session.hasProfit = true;
        }
      }
      const hours = Number(card.dataset.hours || '');
      if (Number.isFinite(hours) && hours > 0) session.hours += hours;
    });
    const items = Object.values(sessions);
    const scored = items.filter((s) => s.hasProfit);
    const wins = scored.filter((s) => s.profit > 0).length;
    const losses = scored.filter((s) => s.profit < 0).length;
    const draws = scored.filter((s) => s.profit === 0).length;
    const invest = items.reduce((sum, s) => sum + s.invest, 0);
    const cashout = items.reduce((sum, s) => sum + s.cashout, 0);
    const profit = scored.reduce((sum, s) => sum + s.profit, 0);
    const maxInvest = items.reduce((max, s) => Math.max(max, s.invest), 0);
    const maxCashout = items.reduce((max, s) => Math.max(max, s.cashout), 0);
    const timed = items.filter((s) => s.hours > 0);
    const hours = timed.length ? timed.reduce((sum, s) => sum + s.hours, 0) : null;
    const wage = hours && hours > 0 && scored.length ? Math.round(profit / hours) : null;
    const avg = scored.length ? Math.round(profit / scored.length) : null;
    const decided = wins + losses + draws;
    const rate = decided ? Math.round((wins * 1000) / decided) / 10 : null;
    return {
      sessions: items.length,
      wins,
      losses,
      draws,
      rate,
      hours,
      invest,
      cashout,
      avg,
      maxInvest,
      maxCashout,
      wage,
      profit,
    };
  };
  const renderStoreCard = (card, summary) => {
    const title = card.querySelector('h3')?.textContent || card.dataset.store || '';
    const cls = summary.profit > 0 ? 'win' : summary.profit < 0 ? 'lose' : '';
    card.className = `store-pnl-card ${cls}`.trim();
    const rateText = summary.rate === null ? '—' : `${summary.rate}%`;
    const timeBlock = summary.hours === null
      ? ''
      : `<div class="store-pnl-metric"><span>時間</span><b>${fmtHours(summary.hours)}</b></div>`
        + `<div class="store-pnl-metric"><span>時給</span><b class="play-profit">${
            summary.wage === null ? '—' : `${summary.wage > 0 ? '+' : ''}${summary.wage.toLocaleString('ja-JP')}/h`
          }</b></div>`;
    card.innerHTML = `
      <header><h3>${title}</h3>
      <p class="play-profit store-pnl-total">${signedYen(summary.profit)}</p></header>
      <div class="store-pnl-grid">
        <div class="store-pnl-metric"><span>回数</span><b>${summary.sessions}</b></div>
        <div class="store-pnl-metric"><span>勝数</span><b>${summary.wins}</b></div>
        <div class="store-pnl-metric"><span>負数</span><b>${summary.losses}</b></div>
        <div class="store-pnl-metric"><span>引分</span><b>${summary.draws}</b></div>
        <div class="store-pnl-metric"><span>勝率</span><b>${rateText}</b></div>
        ${timeBlock}
        <div class="store-pnl-metric"><span>投資合計</span><b>${plainYen(summary.invest)}</b></div>
        <div class="store-pnl-metric"><span>回収合計</span><b>${plainYen(summary.cashout)}</b></div>
        <div class="store-pnl-metric"><span>平均額</span><b class="play-profit">${signedYen(summary.avg)}</b></div>
        <div class="store-pnl-metric"><span>最高投資</span><b>${plainYen(summary.maxInvest)}</b></div>
        <div class="store-pnl-metric"><span>最高回収</span><b>${plainYen(summary.maxCashout)}</b></div>
        <div class="store-pnl-metric store-pnl-metric-wide" data-pnl="${summary.profit}" data-invest="${summary.invest}">
          <span>収支合計</span>
          <b class="play-profit">${signedYen(summary.profit)}</b>
          <small class="play-roi">投資 ${summary.invest.toLocaleString('ja-JP')}円 · <span data-roi data-pnl="${summary.profit}" data-invest="${summary.invest}">${roiFromPnl(summary.profit, summary.invest)}</span></small>
        </div>
      </div>`;
  };
  const applyStoreCards = (visibleByStore, allByStore, filtersActive) => {
    if (!storeCardsRoot || !storeCardState.length) return;
    let shownStores = 0;
    const ranked = [];
    storeCardState.forEach((state) => {
      const visible = visibleByStore[state.store] || [];
      const all = allByStore[state.store] || [];
      if (!filtersActive) {
        state.card.hidden = false;
        state.card.className = state.cls;
        state.card.innerHTML = state.html;
        ranked.push({ card: state.card, profit: Number(state.card.querySelector('.store-pnl-metric-wide')?.dataset.pnl || 0), name: state.card.querySelector('h3')?.textContent || state.store });
        shownStores += 1;
        return;
      }
      if (!visible.length) {
        state.card.hidden = true;
        return;
      }
      state.card.hidden = false;
      shownStores += 1;
      if (visible.length === all.length) {
        state.card.className = state.cls;
        state.card.innerHTML = state.html;
        ranked.push({ card: state.card, profit: Number(state.card.querySelector('.store-pnl-metric-wide')?.dataset.pnl || 0), name: state.card.querySelector('h3')?.textContent || state.store });
        return;
      }
      const summary = summarizeVisibleStore(visible);
      renderStoreCard(state.card, summary);
      ranked.push({ card: state.card, profit: summary.profit, name: state.card.querySelector('h3')?.textContent || state.store });
    });
    ranked.sort((a, b) => b.profit - a.profit || a.name.localeCompare(b.name, 'ja'));
    ranked.forEach((item) => storeCardsRoot.appendChild(item.card));
    const hideSection = filtersActive && shownStores === 0;
    storeCardsRoot.hidden = hideSection;
    if (storePnlLabel) storePnlLabel.hidden = hideSection;
    if (storePnlNote) storePnlNote.hidden = hideSection;
    if (typeof window.__pachiFillPlayRoi === 'function') window.__pachiFillPlayRoi(storeCardsRoot);
  };

  // day: ISO日付の新しい順。store/machine: 収支の高い順
  const spendBallsText = (g) => {
    if (!g || !g.spendHas) return '—';
    const units = g.spendUnits || [];
    if (!units.length) return '—';
    return units.map((unit) => `${Number(g.spendCounts[unit] || 0).toLocaleString('ja-JP')}${unit}`).join('・');
  };
  const spendYenText = (g) => {
    if (!g || !g.spendHas) return '—';
    if (g.spendYenUnknown) return '未記載';
    return `${Number(g.spendYen || 0).toLocaleString('ja-JP')}円`;
  };
  const fillTable = (tbody, groups, labelFn, { sortMode = 'profit', withTotal = false, withSpend = false } = {}) => {
    if (!tbody) return;
    const table = tbody.closest('table');
    const entries = Object.entries(groups).sort((a, b) => {
      if (sortMode === 'date') {
        return b[0].localeCompare(a[0]);
      }
      return b[1].profit - a[1].profit || a[0].localeCompare(b[0], 'ja');
    });
    let sumCount = 0, sumInvest = 0, sumCashout = 0, sumPnl = 0;
    tbody.innerHTML = entries.map(([label, g]) => {
      const cls = g.profit > 0 ? 'pos' : g.profit < 0 ? 'neg' : '';
      sumCount += g.count;
      sumInvest += g.invest;
      sumCashout += g.cashout;
      sumPnl += g.profit;
      const spendCells = withSpend
        ? `<td>${spendBallsText(g)}</td><td>${spendYenText(g)}</td>`
        : '';
      return `<tr><td>${labelFn(label)}</td><td>${g.count}</td><td>${g.invest.toLocaleString('ja-JP')}</td><td>${g.cashout.toLocaleString('ja-JP')}</td><td class="${cls}">${yen(g.profit)}</td>${roiCell(g.profit, g.invest, cls)}${spendCells}</tr>`;
    }).join('');
    if (table) {
      let foot = table.querySelector('tfoot');
      if (withTotal) {
        if (!foot) {
          foot = document.createElement('tfoot');
          table.appendChild(foot);
        }
        const cls = sumPnl > 0 ? 'pos' : sumPnl < 0 ? 'neg' : '';
        const roi = roiFromPnl(sumPnl, sumInvest);
        foot.innerHTML = `<tr class="play-total-row"><td>合計</td><td>${sumCount}</td><td>${sumInvest.toLocaleString('ja-JP')}</td><td>${sumCashout.toLocaleString('ja-JP')}</td><td class="${cls} play-profit-cell"><span class="play-profit-main">${yen(sumPnl)}</span><span class="play-profit-meta">投資 ${sumInvest.toLocaleString('ja-JP')}円 · <span data-roi data-pnl="${sumPnl}" data-invest="${sumInvest}">${roi}</span></span></td>${roiCell(sumPnl, sumInvest, cls)}</tr>`;
      } else if (foot) {
        foot.remove();
      }
    }
  };

  const apply = () => {
    const store = storeEl.value;
    const machine = machineEl.value;
    const q = (document.getElementById('q')?.value || '').trim().toLowerCase();
    let shown = 0;
    const dayGroups = {};
    const storeGroups = {};
    const machineGroups = {};
    const visibleByStore = {};
    const allByStore = {};
    let invest = 0, cashout = 0, pnl = 0, wins = 0, losses = 0, count = 0, scored = 0;
    const filtersActive = store !== 'all' || machine !== 'all' || Boolean(q);

    cards().forEach((card) => {
      const cardStore = card.dataset.store || '';
      if (!allByStore[cardStore]) allByStore[cardStore] = [];
      allByStore[cardStore].push(card);
      const okStore = store === 'all' || card.dataset.store === store;
      const okMachine = machine === 'all' || card.dataset.machine === machine;
      const find = (card.dataset.find || card.textContent || '').toLowerCase();
      const okSearch = !q || find.includes(q);
      const show = okStore && okMachine && okSearch;
      card.hidden = !show;
      if (!show) return;
      if (!visibleByStore[cardStore]) visibleByStore[cardStore] = [];
      visibleByStore[cardStore].push(card);
      shown += 1;
      const hasProfit = card.dataset.profit !== undefined && card.dataset.profit !== '';
      const p = hasProfit ? Number(card.dataset.profit) : 0;
      const inv = Number(card.dataset.invest || 0);
      const cas = Number(card.dataset.cashout || 0);
      if (hasProfit) {
        pnl += p;
        scored += 1;
        if (p > 0) wins += 1;
        if (p < 0) losses += 1;
      }
      invest += inv;
      cashout += cas;
      count += 1;
      const day = card.dataset.date || '';
      const st = card.dataset.store || '';
      const mc = card.dataset.machine || '機種不明';
      for (const [bucket, key] of [[dayGroups, day], [storeGroups, st], [machineGroups, mc]]) {
        if (!bucket[key]) bucket[key] = {count:0, invest:0, cashout:0, profit:0, spendHas:false, spendYen:0, spendYenUnknown:false, spendUnits:[], spendCounts:{}};
        bucket[key].count += 1;
        bucket[key].invest += inv;
        bucket[key].cashout += cas;
        if (hasProfit) bucket[key].profit += p;
      }
      const parts = (card.dataset.spendParts || '').split(',').filter(Boolean);
      if (parts.length) {
        const g = machineGroups[mc];
        g.spendHas = true;
        parts.forEach((part) => {
          const sep = part.lastIndexOf(':');
          const count = Number(sep >= 0 ? part.slice(0, sep) : part);
          const unit = sep >= 0 ? part.slice(sep + 1) : '玉';
          if (!Number.isFinite(count) || count <= 0) return;
          if (!g.spendCounts[unit]) {
            g.spendUnits.push(unit);
            g.spendCounts[unit] = 0;
          }
          g.spendCounts[unit] += count;
        });
        if (card.dataset.spendKnown === '1' && card.dataset.spendYen !== '') {
          g.spendYen += Number(card.dataset.spendYen || 0);
        } else {
          g.spendYenUnknown = true;
        }
      }
    });

    // 累計損益（表示中カードの収支合計）から%をフロント計算
    const cumulativePnl = pnl;
    const cls = cumulativePnl > 0 ? 'win' : cumulativePnl < 0 ? 'lose' : '';
    const roi = roiFromPnl(cumulativePnl, invest);
    totalsRoot.className = `stats play-totals ${cls}`.trim();
    totalsRoot.dataset.pnl = String(cumulativePnl);
    totalsRoot.dataset.invest = String(invest);
    totalsRoot.innerHTML = `
      <div class="stat"><span>累計収支</span><b class="play-profit">${yen(cumulativePnl)}</b><small class="play-roi">投資 ${invest.toLocaleString('ja-JP')}円 · <span data-roi data-pnl="${cumulativePnl}" data-invest="${invest}">${roi}</span></small></div>
      <div class="stat"><span>累計投資</span><b>${invest.toLocaleString('ja-JP')}円</b></div>
      <div class="stat"><span>累計換金</span><b>${cashout.toLocaleString('ja-JP')}円</b></div>
      <div class="stat"><span>件数</span><b>${count}回（収支判明 ${scored} · 勝${wins} / 負${losses}）</b></div>`;

    fillTable(dayBody, dayGroups, dateLabel, { sortMode: 'date' });
    fillTable(storeBody, storeGroups, (v) => v, { sortMode: 'profit', withTotal: true });
    fillTable(machineBody, machineGroups, (v) => v, { sortMode: 'profit', withSpend: true });
    applyStoreCards(visibleByStore, allByStore, filtersActive);
    if (empty) empty.hidden = shown > 0;
  };

  storeEl.addEventListener('change', apply);
  machineEl.addEventListener('change', apply);
  const q = document.getElementById('q');
  if (q) q.addEventListener('input', apply);
  apply();
})();
</script>
"""


def build_store_pnl_page() -> Path:
    """家計簿アプリ風の店舗別収支サマリ専用ページ。"""
    dest = OUT / "店舗別収支" / "index.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    summaries = play_store_session_summaries()
    cards = play_store_pnl_cards_html(summaries)
    play_page = OUT / "プレイ結果" / "index.html"
    if not cards:
        cards = (
            '<p class="intro">店舗別の収支はまだありません。'
            '<code>プレイ履歴.md</code> に追記するとここに出ます。</p>'
        )
    body = f"""
<h1>店舗別収支</h1>
<p class="intro">家計簿アプリの店舗カードに合わせた集計です。セッションはカレンダー日×店舗。
現金の投資・回収をそのまま合算し、交換率では再計算しません。明細は
<a href="{href(dest, play_page)}">プレイ結果</a> を参照。</p>
{cards}
<p class="foot">表示を作り直すときは <code>python3 tools/build_html.py</code></p>
"""
    page = shell(
        dest,
        "店舗別収支",
        crumb(dest, [("Top", OUT / "index.html", ""), ("店舗別収支", None)]),
        body,
        wide=True,
    )
    write(dest, page)
    return dest


def build_plays_page() -> Path:
    dest = OUT / "プレイ結果" / "index.html"
    dest.parent.mkdir(parents=True, exist_ok=True)
    rows = play_result_rows()
    totals = play_totals(rows)
    cards = "".join(play_result_card_html(dest, row) for row in rows)
    stores = sorted({str(row["store"]) for row in rows})
    machines = sorted(
        {str(row.get("machine") or "") or "機種不明" for row in rows},
        key=lambda name: (name == "機種不明", name),
    )
    store_opts = ['<option value="all" selected>全店舗</option>'] + [
        f'<option value="{escape(name)}">{escape(name)}</option>' for name in stores
    ]
    machine_opts = ['<option value="all" selected>全機種</option>'] + [
        f'<option value="{escape(name)}">{escape(name)}</option>' for name in machines
    ]
    day_rows = []
    for day, day_total in play_day_totals(rows):
        cls = "pos" if day_total["profit"] > 0 else "neg" if day_total["profit"] < 0 else ""
        day_rows.append(
            "<tr>"
            f"<td>{escape(date_label(day))}</td>"
            f"<td>{day_total['count']}</td>"
            f"<td>{day_total['invest']:,}</td>"
            f"<td>{day_total['cashout']:,}</td>"
            f'<td class="{cls}">{escape(fmt_signed_yen(day_total["profit"]))}</td>'
            f'<td class="num {cls}">{play_roi_placeholder(day_total["profit"], day_total["invest"])}</td>'
            "</tr>"
        )
    day_table = ""
    if day_rows:
        day_table = (
            '<p class="section-label">日別収支</p>'
            '<div class="table-wrap"><table class="data play-day-table" id="play-day-table">'
            "<thead><tr><th>日付</th><th>件数</th><th>投資</th><th>換金</th><th>収支</th><th>収支率</th></tr></thead>"
            f"<tbody>{''.join(day_rows)}</tbody></table></div>"
        )
    store_cards = play_store_pnl_cards_html(play_store_session_summaries(rows))
    # 絞り込み用の簡易店舗表は残す（件数は台明細ベース）
    store_table = play_group_table_html(
        "店舗別（台明細件数）",
        "play-store-table",
        play_group_totals(rows, "store"),
        "店舗",
        with_total=True,
    )
    machine_table = play_group_table_html(
        "機種別収支",
        "play-machine-table",
        play_group_totals(rows, "machine"),
        "機種",
        with_spend=True,
    )
    filter_bar = (
        '<div class="play-filters" role="group" aria-label="プレイ結果の絞り込み">'
        '<label>店舗 <select id="play-filter-store">'
        f"{''.join(store_opts)}</select></label>"
        '<label>機種 <select id="play-filter-machine">'
        f"{''.join(machine_opts)}</select></label>"
        '<label>検索 <input class="search" id="q" type="search" '
        'placeholder="日付、店舗、台番号、機種名" autocomplete="off"></label>'
        "</div>"
    )
    if cards:
        list_block = (
            '<p class="section-label">明細</p>'
            f'<div class="doc-grid" id="play-cards">{cards}</div>'
        )
        scripts = play_roi_script() + play_filter_script()
    else:
        list_block = (
            '<p class="intro">収支が入ったプレイはまだありません。'
            '<code>プレイ履歴.md</code> に追記するとここに出ます。</p>'
        )
        scripts = play_roi_script()
    totals_block = play_totals_html(totals).replace(
        'class="stats play-totals', 'id="play-totals" class="stats play-totals', 1
    )
    store_pnl_page = OUT / "店舗別収支" / "index.html"
    body = f"""
<h1>プレイ結果</h1>
<p class="intro">自分が打った台の収支一覧と累計です。店舗・機種と検索で絞り込めます。初期表示は全店舗・全機種。元データは <code>プレイ履歴.md</code>。店舗カードだけ見る場合は <a href="{href(dest, store_pnl_page)}">店舗別収支</a>。</p>
{filter_bar}
{totals_block}
{store_cards}
{day_table}
{store_table}
{machine_table}
{list_block}
<p id="empty" class="empty" hidden>一致する結果がありません。</p>
<p class="foot">表示を作り直すときは <code>python3 tools/build_html.py</code></p>
{scripts}
"""
    page = shell(
        dest,
        "プレイ結果",
        crumb(dest, [("Top", OUT / "index.html", ""), ("プレイ結果", None)]),
        body,
        wide=True,
    )
    write(dest, page)
    return dest


def latest_measure(folder: Path) -> dict[str, str] | None:
    """台フォルダの実測回転.csv の最終行。無ければ None。"""
    path = folder / f"{MEASURE_CSV}.csv"
    if not path.exists():
        return None
    _, rows = read_csv(path)
    if not rows:
        return None
    return rows[-1]


def _truthy_flag(value: str | None) -> bool:
    text = (value or "").strip().lower()
    return text in {"1", "y", "yes", "true", "はい", "移転後", "移転あり"}


def measure_rate_text(row: dict[str, str] | None) -> str:
    """表示用の『回転/250玉』数値のみ。換算列が無ければ回転数から計算。"""
    if not row:
        return "—"
    for key in ("回転/250玉", "換算250玉あたり", "回転per250"):
        value = (row.get(key) or "").strip()
        if value:
            return value
    spins = (row.get("回転数") or "").strip()
    balls = (row.get("玉数") or "").strip()
    if spins and balls:
        try:
            rate = float(spins) * (250.0 / float(balls))
            text = f"{rate:.1f}".rstrip("0").rstrip(".")
            return text
        except ValueError:
            pass
    return spins or "—"


def measure_confidence_label(balls: str | None) -> str:
    """玉数ごとの信頼度ラベル。250玉は低く、1000玉は中、それ以上は高め。"""
    raw = (balls or "").strip()
    if not raw:
        return ""
    try:
        count = float(raw)
    except ValueError:
        return ""
    if count <= 250:
        return "信頼低"
    if count < 1000:
        return "信頼低〜中"
    if count < 2000:
        return "信頼中"
    return "信頼高"


def measure_display_text(row: dict[str, str] | None) -> str:
    """分析表・チップ用。例: 19（250玉・信頼低・移転後）。"""
    if not row:
        return "—"
    rate = measure_rate_text(row)
    if rate == "—":
        return "—"
    balls = (row.get("玉数") or "").strip()
    tags: list[str] = []
    if balls:
        try:
            ball_text = f"{float(balls):.0f}" if float(balls).is_integer() else balls
        except ValueError:
            ball_text = balls
        tags.append(f"{ball_text}玉")
    confidence = measure_confidence_label(balls)
    if confidence:
        tags.append(confidence)
    relocated = row.get("移転後") or row.get("移転") or ""
    if _truthy_flag(relocated):
        tags.append("移転後")
    # 移転後でないときはラベル省略（数値＋玉数・信頼度だけで十分）
    if not tags:
        return rate
    return f"{rate}（{'・'.join(tags)}）"


def _parse_hit_minutes(value: str | None) -> int | None:
    text = (value or "").strip()
    if not text or text in {"--", "-", "—"}:
        return None
    try:
        if len(text) == 3:
            hour, minute = int(text[0]), int(text[1:])
        elif len(text) >= 4:
            hour, minute = int(text[:2]), int(text[2:4])
        else:
            return None
        if hour > 23 or minute > 59:
            return None
        return hour * 60 + minute
    except ValueError:
        return None


def estimate_rate_from_history(folder: Path, last_n: int = 6) -> dict[str, object] | None:
    """大当り履歴から通常時区間の推定回転/250玉を出す（実測とは別）。

    連チャン（5分以内 or スタート≤40）を塊にし、塊と塊のあいだの
    スタート÷経過分×2.5 を区間値とする。直近 last_n 区間の中央値。
    """
    path = folder / "大当り履歴データ.csv"
    if not path.exists():
        return None
    _, rows = read_csv(path)
    if not rows:
        return None
    by_day: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        day = (row.get("日付") or "").strip()
        if day:
            by_day.setdefault(day, []).append(row)
    segments: list[float] = []
    for day in sorted(by_day):
        hits: list[tuple[int, int]] = []
        for row in by_day[day]:
            count = (row.get("回数") or "").strip()
            if count in {"", "-", "—"}:
                continue
            minutes = _parse_hit_minutes(row.get("時間"))
            try:
                starts = int(float((row.get("スタート") or "").strip()))
            except ValueError:
                continue
            if minutes is None:
                continue
            hits.append((minutes, starts))
        hits.sort()
        chains: list[list[tuple[int, int]]] = []
        for minutes, starts in hits:
            if not chains:
                chains.append([(minutes, starts)])
                continue
            prev_m, _prev_s = chains[-1][-1]
            if minutes - prev_m <= 5 or starts <= 40:
                chains[-1].append((minutes, starts))
            else:
                chains.append([(minutes, starts)])
        for index in range(1, len(chains)):
            prev_end = chains[index - 1][-1][0]
            first_m, first_s = chains[index][0]
            elapsed = first_m - prev_end
            if first_s < 80 or elapsed < 12 or elapsed > 120:
                continue
            rate = first_s / elapsed * 2.5
            if rate < 8 or rate > 30:
                continue
            segments.append(rate)
    if not segments:
        return None
    use = segments[-last_n:]
    ordered = sorted(use)
    mid = ordered[len(ordered) // 2]
    raw = f"{mid:.1f}".rstrip("0").rstrip(".")
    return {
        "rate": mid,
        "n": len(use),
        "raw": raw,
        "text": f"{raw}（推定・{len(use)}区間）",
    }


def estimate_display_text(folder: Path) -> str:
    """分析表・チップ用の推定表示。無ければ —。"""
    estimated = estimate_rate_from_history(folder)
    if not estimated:
        return "—"
    return str(estimated["text"])


def measure_stat_html(folder: Path) -> str:
    """台ページ用。推定（取得）と実測があれば stat を返す。"""
    parts: list[str] = []
    estimated = estimate_rate_from_history(folder)
    if estimated:
        parts.append(
            '<div class="stat"><span>推定回転/250玉（取得）</span>'
            f"<b>{escape(str(estimated['text']))}</b></div>"
        )
    row = latest_measure(folder)
    if row:
        display = measure_display_text(row)
        when = (row.get("日時") or row.get("日付") or "").strip()
        label = "実測回転/250玉"
        if when:
            label = f"実測回転/250玉（{when}）"
        parts.append(
            f'<div class="stat"><span>{escape(label)}</span>'
            f"<b>{escape(display)}</b></div>"
        )
    return "".join(parts)

KINDS = [
    ("やってはいけない", "caution"),
    ("触らない", "stop"),
    ("やめ時", "stop"),
    ("注意", "caution"),
    ("狙い目", "target"),
    ("測り方", "morning"),
    ("朝に測る", "morning"),
    ("朝イチ", "morning"),
    ("最初に見る", "important"),
    ("日中", "target"),
    ("ボーダー", "border"),
    ("基本情報", "spec"),
    ("スペック", "spec"),
    ("機種ごと", "spec"),
    ("天井", "caution"),
    ("モード", "spec"),
    ("カスタム", "target"),
    ("盤面", "spec"),
    ("打ち方", "target"),
    ("結論", "conclusion"),
    ("総評", "conclusion"),
    ("重要", "important"),
]

ALIASES = (
    ("鬼がかり", ("鬼がかり", "鬼がかり2")),
    ("リコリス", ("リコリコ", "リコリス")),
    ("電音部", ("電音部",)),
    ("ひぐらし", ("ひぐらし",)),
    ("カバネリ", ("カバネリ",)),
    ("異世界", ("リゼロ", "リゼロ2")),
    ("冴えない", ("冴えカノ",)),
    ("シンフォギア", ("シンフォギア",)),
    ("プリンセス", ("プリプリ",)),
    ("なのは", ("なのは",)),
    ("ドラム", ("電音部",)),
    ("アズール", ("アズレン", "アズレン2")),
    ("わんわん", ("わんわん",)),
    ("華牌", ("華牌RR", "華牌")),
    ("牙狼12", ("牙狼12", "牙狼")),
)

DETAIL_ORDER = [
    "重要ポイント.md",
    "朝イチ狙い目.md",
    "午後狙い目.md",
    "期待値が高い台.md",
    "天井ある台.md",
    "天井狙い目.md",
    "台分析.md",
    "引き戻しとCZ.md",
]
# 当日フォルダを追っかけ更新する判断。過去日に残るスナップショットもこれ。
JUDGMENT_STEMS = {Path(name).stem for name in DETAIL_ORDER} | {"分析不可"}


def load_store_names() -> list[str]:
    """店舗一覧.md の ## 見出しを正規店名として読む。"""
    if not STORES_FILE.exists():
        return []
    names = []
    for line in STORES_FILE.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^##\s+(.+)$", line.strip())
        if match:
            names.append(match.group(1).strip())
    return names


def load_store_aliases() -> dict[str, str]:
    """別名 → 正規店名。正規店名自身もキーに含める。"""
    if not STORES_FILE.exists():
        return {}
    aliases: dict[str, str] = {}
    current = ""
    for line in STORES_FILE.read_text(encoding="utf-8").splitlines():
        heading = re.match(r"^##\s+(.+)$", line.strip())
        if heading:
            current = heading.group(1).strip()
            aliases[current] = current
            aliases[current.replace("店", "")] = current
            continue
        if not current:
            continue
        alias_line = re.match(r"^-\s*別名:\s*(.+)$", line.strip())
        if alias_line:
            for alias in re.split(r"[,、]", alias_line.group(1)):
                name = alias.strip()
                if name:
                    aliases[name] = current
    return aliases


def guess_region(store: str) -> str:
    if "町田" in store:
        return "町田"
    if "中山" in store:
        return "中山"
    if "池袋" in store:
        return "池袋"
    if "新宿" in store or "カレイド" in store or "東宝" in store:
        return "新宿"
    return "その他"


def guess_station(store: str) -> str:
    if "町田" in store:
        return "町田駅"
    if "中山" in store:
        return "中山駅"
    if "池袋" in store:
        return "池袋駅"
    if "新宿" in store or "カレイド" in store or "東宝" in store:
        return "西武新宿駅"
    return "未設定"


def load_store_field(label: str, fallback) -> dict[str, str]:
    """店舗一覧の `- {label}:` を正規店名 → 値で読む。未記載は fallback(店名)。"""
    values: dict[str, str] = {}
    if not STORES_FILE.exists():
        return values
    current = ""
    pattern = re.compile(rf"^-\s*{re.escape(label)}:\s*(.+)$")
    for line in STORES_FILE.read_text(encoding="utf-8").splitlines():
        heading = re.match(r"^##\s+(.+)$", line.strip())
        if heading:
            current = heading.group(1).strip()
            values[current] = fallback(current)
            continue
        if not current:
            continue
        match = pattern.match(line.strip())
        if match:
            values[current] = match.group(1).strip()
    return values


def load_store_regions() -> dict[str, str]:
    return load_store_field("地域", guess_region)


def load_store_stations() -> dict[str, str]:
    return load_store_field("最寄り駅", guess_station)


def load_store_profile(store: str) -> dict[str, str]:
    """店舗一覧.md の1店舗分を {項目: 値} で返す。"""
    profile: dict[str, str] = {}
    if not STORES_FILE.exists():
        return profile
    current = ""
    for line in STORES_FILE.read_text(encoding="utf-8").splitlines():
        heading = re.match(r"^##\s+(.+)$", line.strip())
        if heading:
            current = heading.group(1).strip()
            continue
        if current != store:
            continue
        match = re.match(r"^-\s*([^:：]+)\s*[:：]\s*(.+)$", line.strip())
        if match:
            profile[match.group(1).strip()] = match.group(2).strip()
    return profile


def store_floor_map_dir(store: str) -> Path:
    """店舗画像/<店名>/ に置いたフロアマップ画像の元フォルダ。"""
    return _paths.store_images_dir() / store


def store_floor_map_files(store: str) -> list[Path]:
    """表示用フロアマップ画像（jpg/png/webp）。ファイル名順。"""
    folder = store_floor_map_dir(store)
    if not folder.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            files.append(path)
    return files


def floor_map_label(path: Path) -> str:
    """フロアマップ-1F.jpg → 1F などの短い見出し。"""
    stem = path.stem
    for prefix in ("フロアマップ-", "フロアマップ_", "floor-map-", "floormap-"):
        if stem.startswith(prefix):
            return stem[len(prefix) :]
    if stem.startswith("フロアマップ"):
        return stem.replace("フロアマップ", "", 1).lstrip("-_ ") or stem
    return stem


def store_info_html(store: str, from_file: Path, stores_page: Path | None = None) -> str:
    """店舗ページ用の基本情報ブロック。"""
    profile = load_store_profile(store)
    if not profile:
        return ""
    order = [
        "地域",
        "最寄り駅",
        "住所",
        "交通",
        "電話",
        "営業時間",
        "朝の入場",
        "交換",
        "交換所",
        "貸出",
        "台数",
        "駐車場",
        "イベント日",
        "イベント日公開日",
        "日次集計リセット",
        "台スタートリセット",
        "データ更新目安",
        "無料取得範囲",
        "右打ち持ち越し",
        "店舗URL",
        "分析URL",
    ]
    rows = []
    for key in order:
        value = profile.get(key)
        if not value:
            continue
        if key.endswith("URL") and value.startswith("http"):
            cell = f'<a href="{escape(value, quote=True)}" rel="noopener" target="_blank">{escape(value)}</a>'
        else:
            cell = escape(value)
        rows.append(f"<tr><th>{escape(key)}</th><td>{cell}</td></tr>")
    if not rows:
        return ""
    more = ""
    if stores_page is not None:
        more = (
            f'<p class="calc-note"><a href="{href(from_file, stores_page)}">'
            "店舗一覧（別名・レート注記）</a></p>"
        )
    map_html = ""
    map_files = store_floor_map_files(store)
    map_link = profile.get("フロアマップ", "").strip()
    updated = profile.get("フロアマップ更新日", "").strip()
    updated_note = (
        f'<p class="calc-note">フロアマップ更新日: {escape(updated)}</p>' if updated else ""
    )
    if map_files:
        figs = []
        for path in map_files:
            dest_img = OUT / "店舗" / store / path.name
            rel = href(from_file, dest_img)
            label = floor_map_label(path)
            figs.append(
                '<figure class="panel-fig floor-map">'
                f"<figcaption>{escape(label)}</figcaption>"
                f'<a href="{escape(rel, quote=True)}">'
                f'<img src="{escape(rel, quote=True)}" alt="{escape(store)} フロアマップ {escape(label)}" loading="lazy">'
                "</a></figure>"
            )
        link_note = ""
        if map_link.startswith("http"):
            link_note = (
                f'<p class="calc-note"><a href="{escape(map_link, quote=True)}" '
                'rel="noopener" target="_blank">P-WORLD スマフロ（拡大・台検索）</a></p>'
            )
        map_html = (
            '<div class="floor-map-grid">'
            f'{"".join(figs)}'
            "</div>"
            f"{updated_note}{link_note}"
        )
    elif map_link.startswith("http"):
        map_html = (
            f'<p class="calc-note"><a href="{escape(map_link, quote=True)}" '
            'rel="noopener" target="_blank">P-WORLD スマフロ（拡大・台検索）</a></p>'
            f"{updated_note}"
        )
    elif map_link:
        map_html = f'<p class="calc-note">フロアマップ: {escape(map_link)}</p>'
    return (
        '<section class="block spec"><h2>店舗情報</h2>'
        f'<div class="table-wrap"><table>{"".join(rows)}</table></div>'
        f"{map_html}{more}</section>"
    )


def parse_lend_yen(value: str) -> float:
    """『100円/25玉』『4円』『500円/115玉』→ 1玉あたり円。"""
    ratio = re.search(r"(\d+(?:\.\d+)?)\s*円\s*/\s*(\d+)\s*玉", value)
    if ratio:
        yen = float(ratio.group(1))
        balls = float(ratio.group(2))
        if balls > 0:
            return round(yen / balls, 4)
    single = re.search(r"(\d+(?:\.\d+)?)\s*円", value)
    if single:
        return float(single.group(1))
    return 4.0


def load_store_exchanges() -> list[dict[str, object]]:
    """店舗一覧の交換玉・換金単価・貸出単価。未記載は28玉・100/28円・4円。"""
    raw_exchange = load_store_field("交換", lambda _store: "28玉")
    raw_lend = load_store_field("貸出", lambda _store: "100円/25玉")
    raw_cash = load_store_field("換金単価", lambda _store: "")
    stores: list[dict[str, object]] = []
    for name, value in raw_exchange.items():
        # プレゴ等の 25.6玉 も拾う（整数のみだと 28 に落ちる）
        match = re.search(r"(\d+(?:\.\d+)?)\s*玉", value)
        balls_f = float(match.group(1)) if match else 28.0
        balls = int(round(balls_f))
        table_balls = balls
        if balls not in (40, 33, 30, 28, 25):
            # 期待収支表に無い玉数はいちばん近い列へ寄せる
            table_balls = min((40, 33, 30, 28, 25), key=lambda n: abs(n - balls_f))
        lend_raw = raw_lend.get(name, "100円/25玉")
        lend_yen = parse_lend_yen(lend_raw)
        cash_raw = (raw_cash.get(name) or "").strip()
        yen_override = None
        cash_match = re.search(r"(\d+(?:\.\d+)?)\s*円", cash_raw)
        if cash_match:
            yen_override = float(cash_match.group(1))
        # 換金ツール用。換金単価が無ければ 100÷交換玉数（小数玉もそのまま）
        yen_per_ball = (
            yen_override
            if yen_override is not None
            else round(100 / balls_f, 4)
        )
        label = f"{balls_f:g}玉"
        stores.append(
            {
                "name": name,
                "balls": table_balls,
                "exchange_balls": balls_f,
                "yen_per_ball": yen_per_ball,
                "yen_override": yen_override is not None,
                "label": label,
                "lend": lend_yen,
                "lend_label": lend_raw.strip(),
            }
        )
    stores.sort(key=lambda row: str(row["name"]))
    return stores


def date_label(iso: str) -> str:
    """表示用日付。年またぎ集計向けに YY-MM-DD（例: 26-12-06）。"""
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", iso)
    if not match:
        return iso
    return f"{match.group(1)[2:]}-{match.group(2)}-{match.group(3)}"


def today_iso() -> str:
    return datetime.now(TZ_TOKYO).strftime("%Y-%m-%d")


def refresh_pages_built_at() -> str:
    """Pages 再生成時刻を JST で固定（この build 内の全ページ共通）。"""
    global PAGES_BUILT_AT
    PAGES_BUILT_AT = datetime.now(TZ_TOKYO).strftime("%Y-%m-%d %H:%M")
    return PAGES_BUILT_AT


def judgment_labels(summary: str) -> list[str]:
    """日次カードの要約から判断MD名だけを残す。"""
    return [part.strip() for part in summary.split("·") if part.strip() in JUDGMENT_STEMS]


def analysis_datetime(text: str) -> str | None:
    """本文先頭の『分析日時: …』を返す。無ければ None。"""
    match = re.search(r"^分析日時:\s*(.+)$", text, re.M)
    if not match:
        return None
    return match.group(1).strip()


def analysis_time_label(text: str, day: str) -> str:
    """カード等に出す日時。分析日時があればそれを使い、なければ日付だけ。"""
    stamped = analysis_datetime(text)
    if stamped:
        # 「2026-11-07 01:33（Asia/Tokyo）」→「26-11-07 01:33」
        match = re.match(
            r"(\d{4})-(\d{2})-(\d{2})\s+(\d{1,2}:\d{2})",
            stamped,
        )
        if match:
            return f"{match.group(1)[2:]}-{match.group(2)}-{match.group(3)} {match.group(4)}"
        return stamped
    return date_label(day)


def discover_day_stores() -> list[tuple[str, str, Path]]:
    """(日付, 店舗, フォルダ) を新しい日付順で返す。同一日内は店舗名昇順。"""
    by_date: dict[str, list[tuple[str, str, Path]]] = {}
    for day_path in _paths.iter_day_dirs(include_archive=True):
        if not day_path.is_dir() or not DATE_RE.fullmatch(day_path.name):
            continue
        for store_path in day_path.iterdir():
            if store_path.is_dir() and any(store_path.glob("*.md")):
                by_date.setdefault(day_path.name, []).append((day_path.name, store_path.name, store_path))
    ordered: list[tuple[str, str, Path]] = []
    for day in sorted(by_date, reverse=True):
        ordered.extend(sorted(by_date[day], key=lambda item: item[1]))
    return ordered


def list_machines(store: str) -> list[tuple[str, list[tuple[str, Path]]]]:
    store_path = _paths.store_dir(store)
    if not store_path.is_dir():
        return []
    try:
        from archive_irekae import folder_matches_current, lineup_for_analysis

        lineup = lineup_for_analysis(store)
    except Exception:  # noqa: BLE001
        lineup = {}
        folder_matches_current = None  # type: ignore[assignment]
    machines: list[tuple[str, list[tuple[str, Path]]]] = []
    for machine_dir in store_path.iterdir():
        if not machine_dir.is_dir() or DATE_RE.fullmatch(machine_dir.name):
            continue
        if _paths.is_irekae_archive_path(machine_dir):
            continue
        units = []
        for unit_dir in machine_dir.iterdir():
            if not (unit_dir.is_dir() and unit_dir.name.isdigit()):
                continue
            if folder_matches_current is not None and not folder_matches_current(
                store, unit_dir.name, unit_dir, lineup
            ):
                continue
            units.append((unit_dir.name, unit_dir))
        units.sort(key=lambda item: int(item[0]))
        if units:
            machines.append((machine_dir.name, units))
    machines.sort(key=lambda item: int(item[1][0][0]))
    return machines


def site_name(name: str) -> str:
    """GitHub Pages が配信できるパスにする。末尾の . と全角英字を避ける。"""
    chars = []
    for ch in name.rstrip("."):
        code = ord(ch)
        if 0xFF21 <= code <= 0xFF3A or 0xFF41 <= code <= 0xFF5A:
            chars.append(chr(code - 0xFEE0))
        else:
            chars.append(ch)
    cleaned = "".join(chars)
    return cleaned or name


def url_path(rel: str) -> str:
    parts = []
    for part in rel.split("/"):
        if part in ("", ".", ".."):
            parts.append(part)
        else:
            parts.append(quote(part, safe=""))
    return "/".join(parts)


def href(from_file: Path, to_file: Path, anchor: str = "") -> str:
    rel = os.path.relpath(to_file, from_file.parent)
    return url_path(rel) + anchor


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = [name.strip() for name in (reader.fieldnames or [])]
        rows = []
        for raw in reader:
            row = {}
            for key, value in raw.items():
                if key is None:
                    continue
                row[key.strip()] = (value or "").strip()
            rows.append(row)
    return fieldnames, rows


def to_int(value: str | None) -> int | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return None


def fmt_int(value: int) -> str:
    return f"{value:,}"


def fmt_date(value: str) -> str:
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", value)
    if not match:
        return value
    return f"{int(match.group(2))}/{int(match.group(3))}"


def fmt_time(value: str) -> str:
    if value in ("", "--", "—"):
        return "—"
    if re.fullmatch(r"\d{3,4}", value):
        text = value.zfill(4)
        return f"{text[:2]}:{text[2:]}"
    return value


def fmt_cell(column: str, value: str) -> str:
    if value in ("", "--"):
        return "—"
    if column in PROB_COLS:
        if re.fullmatch(r"\d+", value):
            return f"1/{int(value):,}"
        if re.fullmatch(r"\d+\.\d+", value):
            num = float(value)
            if num >= 100:
                return f"1/{num:.0f}"
            if num >= 10:
                return f"1/{num:.1f}"
            return f"1/{num:.2f}"
        if value.startswith("1/"):
            return value
    if column in COUNT_COLS and re.fullmatch(r"-?\d+", value):
        return f"{int(value):,}"
    if column == "時間":
        return fmt_time(value)
    if column == "日付":
        return fmt_date(value)
    return value


def rate_den_value(st: int | None, count: int | None) -> str:
    """確率分母を CSV/表用の文字列で返す（空＝算出不可）。"""
    if st is None or count is None or count <= 0 or st < 0:
        return ""
    den = st / count
    if den >= 100:
        return str(int(round(den)))
    text = f"{den:.2f}".rstrip("0").rstrip(".")
    return text or "0"


def format_rate_display(den: float | None) -> str:
    if den is None:
        return "—"
    if den >= 100:
        return f"1/{den:.0f}"
    if den >= 10:
        return f"1/{den:.1f}"
    return f"1/{den:.2f}"


def fill_metrics_from_rank(
    row: dict[str, str], rank: dict[str, str] | None
) -> tuple[int | None, int | None, int | None]:
    """全台表の欠落を出玉ランキングで補完した ST / 大当り / 初当り。"""
    st = to_int(row.get("累計スタート"))
    hits = to_int(row.get("大当り回数"))
    first = to_int(row.get("初当り回数"))
    if rank:
        if st is None:
            st = to_int(rank.get("累計スタート"))
        if hits is None:
            hits = to_int(rank.get("大当り回数"))
        if first is None:
            first = to_int(rank.get("初当り回数"))
    return st, hits, first


def enrich_rows_with_hit_rates(
    rows: list[dict[str, str]],
    *,
    rank_rows: list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """各行に大当り確率・初当り確率（分母）を付与。元行は壊さない。"""
    ranks: dict[str, dict[str, str]] = {}
    for item in rank_rows or []:
        unit = (item.get("台番号") or "").strip()
        if unit:
            ranks[unit] = item
    out: list[dict[str, str]] = []
    for row in rows:
        copied = dict(row)
        unit = (copied.get("台番号") or "").strip()
        st, hits, first = fill_metrics_from_rank(copied, ranks.get(unit))
        # 表示用にも補完（未公開のまま確率だけ出ると分かりにくい）
        if copied.get("累計スタート") in ("", "--", None) and st is not None:
            copied["累計スタート"] = str(st)
        if copied.get("大当り回数") in ("", "--", None) and hits is not None:
            copied["大当り回数"] = str(hits)
        if copied.get("初当り回数") in ("", "--", None) and first is not None:
            copied["初当り回数"] = str(first)
        copied["大当り確率"] = rate_den_value(st, hits)
        copied["初当り確率"] = rate_den_value(st, first)
        out.append(copied)
    return out


def aggregate_machine_hit_rates(
    rows: list[dict[str, str]],
    *,
    rank_rows: list[dict[str, str]] | None = None,
) -> list[dict[str, object]]:
    """機種別に加重（ΣST÷Σ回数）した大当り／初当り確率。"""
    ranks: dict[str, dict[str, str]] = {}
    for item in rank_rows or []:
        unit = (item.get("台番号") or "").strip()
        if unit:
            ranks[unit] = item
    buckets: dict[str, dict[str, object]] = {}
    for row in rows:
        model = (row.get("機種") or "").strip() or "—"
        unit = (row.get("台番号") or "").strip()
        st, hits, first = fill_metrics_from_rank(row, ranks.get(unit))
        bucket = buckets.setdefault(
            model,
            {
                "model": model,
                "count": 0,
                "st_sum": 0,
                "hits_sum": 0,
                "first_sum": 0,
                "st_known": 0,
            },
        )
        bucket["count"] = int(bucket["count"]) + 1
        if st is not None:
            bucket["st_sum"] = int(bucket["st_sum"]) + st
            bucket["st_known"] = int(bucket["st_known"]) + 1
        if hits is not None:
            bucket["hits_sum"] = int(bucket["hits_sum"]) + hits
        if first is not None:
            bucket["first_sum"] = int(bucket["first_sum"]) + first
    result: list[dict[str, object]] = []
    for model in sorted(buckets):
        bucket = buckets[model]
        st_sum = int(bucket["st_sum"])
        hits_sum = int(bucket["hits_sum"])
        first_sum = int(bucket["first_sum"])
        jackpot = (st_sum / hits_sum) if hits_sum > 0 and st_sum >= 0 else None
        first_hit = (st_sum / first_sum) if first_sum > 0 and st_sum >= 0 else None
        result.append(
            {
                "model": model,
                "count": int(bucket["count"]),
                "st_sum": st_sum,
                "hits_sum": hits_sum,
                "first_sum": first_sum,
                "st_known": int(bucket["st_known"]),
                "jackpot_den": jackpot,
                "first_den": first_hit,
            }
        )
    return result


def aliases_for(name: str) -> str:
    words = [name]
    for key, extra in ALIASES:
        if key == "異世界" and "鬼がかり" in name:
            continue
        if key in name:
            words.extend(extra)
    return " ".join(dict.fromkeys(words))


def machine_letter_kind(name: str) -> str:
    """機種名の先頭で P / e / その他 に分ける（全角は NFKC）。"""
    text = unicodedata.normalize("NFKC", name or "").lstrip()
    if not text:
        return "その他"
    head = text[0]
    if head in "Pp":
        return "P"
    if head in "Ee":
        return "e"
    return "その他"


def section_kind(title: str) -> str:
    for key, kind in KINDS:
        if key in title:
            return kind
    return "plain"


def section_prose(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\n+(.+?)(?=\n## |\Z)", text, re.S | re.M)
    if not match:
        return ""
    lines = []
    for line in match.group(1).splitlines():
        if not line.strip() or line.startswith("|") or line.startswith("- "):
            if lines:
                break
            continue
        lines.append(line.strip())
    return " ".join(lines)


def table_value(text: str, label: str) -> str:
    """Markdown 表の `| label | value |` から value を取る。"""
    pattern = re.compile(
        rf"^\|\s*{re.escape(label)}\s*\|\s*([^|]+?)\s*\|",
        re.MULTILINE,
    )
    match = pattern.search(text)
    return match.group(1).strip() if match else ""


TAG_CLASS = {
    "スマパチ": "sumapachi",
    "甘デジ": "amadig",
    "ライト": "light",
    "ライトミドル": "light-middle",
    "ミドル": "middle",
    "ハイミドル": "high-middle",
    "ハイレンジ": "high-range",
    "遊タイム": "yu-time",
    "ジンベェタイム": "jinbe",
    "LT": "lt",
    "V-ST": "vst",
    "ST": "st",
    "確変ループ": "kakuhen",
    "c時短": "c-jitan",
    "天井": "tenjo",
}


def tag_class(tag: str) -> str:
    slug = TAG_CLASS.get(tag)
    return f"tag tag-{slug}" if slug else "tag"


def spec_tags(text: str) -> list[str]:
    """攻略 MD からカード用の属性ラベルを抽出する（互換用）。"""
    type_val = table_value(text, "タイプ")
    yu_val = table_value(text, "遊タイム")
    lt_val = table_value(text, "ラッキートリガー") or table_value(text, "LT")
    ceiling_val = table_value(text, "天井")

    tags: list[str] = []

    def add(tag: str) -> None:
        if tag and tag not in tags:
            tags.append(tag)

    if "スマパチ" in type_val:
        add("スマパチ")

    for label in ("甘デジ", "ライトミドル", "ハイミドル", "ハイレンジ", "ミドル", "ライト"):
        if label == "ライト" and any(t in tags for t in ("ライトミドル", "甘デジ")):
            continue
        if label == "ミドル" and any(
            t in tags for t in ("ライトミドル", "ハイミドル", "ハイレンジ")
        ):
            continue
        if label in type_val:
            add(label)
            break

    def is_absent(val: str) -> bool:
        return bool(re.search(r"非搭載|なし|無し|^[-—]$", val.strip()))

    if "遊タイム" in type_val:
        add("遊タイム")
    elif yu_val and not is_absent(yu_val):
        add("遊タイム")
    if "ジンベェタイム" in type_val:
        add("ジンベェタイム")

    if lt_val and is_absent(lt_val):
        pass
    elif lt_val:
        add("LT")
    elif re.search(r"ラッキートリガー|(?<![A-Za-z])LT(?![A-Za-z])|LT\d", type_val):
        add("LT")

    if re.search(r"V-?ST", type_val):
        add("V-ST")
    elif re.search(r"(?<![A-Za-z])ST(?![A-Za-z])|ST機|ST（", type_val):
        add("ST")
    elif "確変ループ" in type_val:
        add("確変ループ")

    if re.search(r"c時短|ｃ時短", type_val):
        add("c時短")

    if ceiling_val and not is_absent(ceiling_val):
        add("天井")
    elif "天井" in type_val and "非搭載" not in type_val:
        add("天井")

    return tags[:6]


def blurb(text: str, limit: int = 150) -> str:
    lines = []
    for line in text.splitlines():
        if line.startswith("##"):
            break
        if (
            line.startswith("#")
            or line.startswith("|")
            or line.startswith("- ")
            or line.startswith("分析日時:")
            or line.startswith("更新日時:")
            or not line.strip()
        ):
            continue
        lines.append(line.strip())
    summary = " ".join(lines) or section_prose(text, "総評")
    summary = re.sub(r"\s+", " ", summary)
    summary = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", summary)
    summary = summary.replace("**", "")
    if len(summary) > limit:
        return summary[: limit - 1] + "…"
    return summary


def title_of(text: str, fallback: str) -> str:
    match = re.search(r"^#\s+(.+)$", text, re.M)
    return match.group(1).strip() if match else fallback


def parse_guide_rates(text: str) -> dict[str, float | None]:
    """攻略MDから RUSH継続率(%)・初当り分母(1/x の x) を抜く。"""
    continue_pct: float | None = None
    for pat in (
        r"継続率\s*[：:／/]?\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"/\s*継続率?\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"継続\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"RUSH[^%\n]{0,40}?継続[^%\n]{0,12}?約?\s*(\d+(?:\.\d+)?)\s*%",
    ):
        match = re.search(pat, text)
        if match:
            continue_pct = float(match.group(1))
            break

    first_hit_den: float | None = None
    for pat in (
        r"\|\s*(?:大当り確率|図柄揃い|合算大当り)\s*\|\s*[^|\n]*?1\s*/\s*(\d+(?:\.\d+)?)",
        r"(?:通常|図柄揃い)\s*約?\s*1\s*/\s*(\d+(?:\.\d+)?)",
        r"大当り確率[^|\n]{0,20}?1\s*/\s*(\d+(?:\.\d+)?)",
        r"初当り確率[^|\n]{0,20}?1\s*/\s*(\d+(?:\.\d+)?)",
    ):
        match = re.search(pat, text)
        if match:
            first_hit_den = float(match.group(1))
            break

    entry_pct: float | None = None
    for pat in (
        r"突入率\s*[：:／/]?\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"\|\s*RUSH突入\s*\|\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"RUSH突入\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"/\s*突入率?\s*約?\s*(\d+(?:\.\d+)?)\s*%",
        r"初当り[^。\n]{0,20}?(\d+(?:\.\d+)?)\s*%\s*が\s*RUSH",
        r"突入\s*約?\s*(\d+(?:\.\d+)?)\s*%",
    ):
        match = re.search(pat, text)
        if match:
            entry_pct = float(match.group(1))
            break

    return {
        "continue_pct": continue_pct,
        "first_hit_den": first_hit_den,
        "entry_pct": entry_pct,
    }


def _parse_border_cell(raw: str) -> float | None:
    """攻略のボーダー欄。数値と範囲平均だけ採り、調査中などは None。"""
    text = (raw or "").strip()
    nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", text)]
    if not nums:
        return None
    if len(nums) >= 2 and re.search(r"[〜～~\-－]", text):
        return round((nums[0] + nums[1]) / 2, 1)
    return nums[0]


def _tama_tanka_lookup_key(name: str) -> str:
    return re.sub(r"[:：]", ":", site_name(name)).casefold()


def _plausible_tama_tanka_yen(value: float) -> bool:
    """売上÷アウト玉の玉単価（Re.design 等）。貸出4円・換金単価とは別レンジ。"""
    return 0.2 <= value <= 5.0


def load_tama_tanka_catalog() -> dict[str, dict[str, object]]:
    """攻略情報/玉単価.json（Re.design 等の参照値）を stem・機種名で引ける形にする。"""
    path = _paths.guides_dir() / "玉単価.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return {}
    out: dict[str, dict[str, object]] = {}
    for row in items:
        if not isinstance(row, dict):
            continue
        yen = row.get("yen")
        if yen is None:
            continue
        try:
            yen_f = float(yen)
        except (TypeError, ValueError):
            continue
        if not _plausible_tama_tanka_yen(yen_f):
            continue
        payload = {**row, "yen": yen_f}
        for field in ("stem", "name"):
            raw = row.get(field)
            if not raw:
                continue
            out[_tama_tanka_lookup_key(str(raw))] = payload
        for alias in row.get("aliases") or []:
            if alias:
                out[_tama_tanka_lookup_key(str(alias))] = payload
    return out


def parse_guide_tama_tanka(
    text: str, *, stem: str, title: str, catalog: dict[str, dict[str, object]]
) -> dict[str, object]:
    """玉単価＝売上÷アウト玉（1玉あたり売上・円）。攻略表 or 玉単価.json から。"""
    yen: float | None = None
    label = ""
    source = ""

    explicit = table_value(text, "玉単価")
    if explicit and not re.search(r"調査|要現地|未記載|幅あり", explicit):
        nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", explicit)]
        if nums and _plausible_tama_tanka_yen(nums[0]):
            yen = nums[0]
            label = explicit.strip()
            source = "攻略MD"

    if yen is None:
        for key in (_tama_tanka_lookup_key(stem), _tama_tanka_lookup_key(title)):
            hit = catalog.get(key)
            if hit:
                yen = float(hit["yen"])  # type: ignore[arg-type]
                label = str(hit.get("note") or hit.get("name") or "玉単価.json")
                source = str(hit.get("source") or "玉単価.json")
                break

    return {
        "tama_tanka_yen": yen,
        "tama_tanka_label": label or "—",
        "tama_tanka_source": source or "—",
    }


def parse_guide_prize_ball_max(text: str) -> dict[str, object]:
    """攻略スペックの賞球から最大玉数（ソート・一覧用）を抜く。"""
    raw = table_value(text, "賞球")
    if not raw or re.search(r"公開値|調査中|要現地|幅あり|未記載", raw):
        return {"prize_balls_raw": raw or "", "prize_ball_max": None}

    cleaned = re.sub(r"\d+\s*カウント", "", raw)
    cleaned = re.sub(r"大当り出玉|○?カウント", "", cleaned)

    nums: list[int] = []
    for part in re.split(r"[＆&／/、,]|(?:\s+or\s+)", cleaned, flags=re.I):
        part = part.strip()
        if not part:
            continue
        m_att = re.search(r"(?:アタッカー|電チュー|ヘソ)?\s*(\d+)\s*(?:個|玉)?", part)
        if m_att:
            nums.append(int(m_att.group(1)))
            continue
        for n in re.findall(r"\d+", part):
            val = int(n)
            if val <= 30:
                nums.append(val)

    if not nums:
        return {"prize_balls_raw": raw, "prize_ball_max": None}
    return {"prize_balls_raw": raw, "prize_ball_max": max(nums)}


def load_machine_borders() -> list[dict[str, object]]:
    """攻略情報の交換率別ボーダー。機種名サジェストと期待収支ツール用。"""
    guide_dir = _paths.guides_dir()
    if not guide_dir.is_dir():
        return []
    rate_rows = (
        ("border", r"4\.00円（等価）"),
        ("border_28", r"3\.57円（28玉）"),
        ("border_30", r"3\.33円（30玉）"),
        ("border_33", r"3\.03円（33玉）"),
        ("border_40", r"2\.50円（40玉）"),
    )
    items: list[dict[str, object]] = []
    seen: set[str] = set()
    for path in sorted(guide_dir.glob("*.md")):
        text = path.read_text(encoding="utf-8")
        match = re.search(r"\|\s*4\.00円（等価）\s*\|\s*([^|]+)\|", text)
        if not match:
            continue
        border = _parse_border_cell(match.group(1))
        if border is None:
            continue
        title = title_of(text, path.stem)
        key = re.sub(r"[:：]", ":", site_name(path.stem)).casefold()
        if key in seen:
            continue
        seen.add(key)
        row: dict[str, object] = {
            "name": title,
            "border": border,
            "find": aliases_for(title),
            # 表示名ではなく攻略ファイルの stem。HTML 化は site_name(stem)。
            "stem": path.stem,
        }
        for field, label in rate_rows:
            if field == "border":
                continue
            found = re.search(rf"\|\s*{label}\s*\|\s*([^|]+)\|", text)
            if not found:
                continue
            value = _parse_border_cell(found.group(1))
            if value is not None:
                row[field] = value
        items.append(row)
    items.sort(key=lambda row: str(row["name"]))
    return items


def load_slot_machines() -> list[dict[str, object]]:
    """スマスロ攻略の公表機械割（最低〜最高）。パチンコのボーダー一覧とは別。"""
    if not SLOT_DIR.is_dir():
        return []
    items: list[dict[str, object]] = []
    for path in sorted(SLOT_DIR.glob("*.md")):
        if path.name in SLOT_SKIP:
            continue
        text = path.read_text(encoding="utf-8")
        match = re.search(
            r"機械割\s*\|\s*([0-9]+(?:\.[0-9]+)?)\s*%\s*[〜～~\-－]+\s*([0-9]+(?:\.[0-9]+)?)\s*%",
            text,
        )
        if not match:
            continue
        rank_m = re.search(r"人気順\s*\|\s*(\d+)", text)
        items.append(
            {
                "name": title_of(text, path.stem),
                "low": float(match.group(1)),
                "high": float(match.group(2)),
                "rank": int(rank_m.group(1)) if rank_m else 99,
                "stem": path.stem,
            }
        )
    items.sort(key=lambda row: (int(row["rank"]), str(row["name"])))
    return items


def machines_with_guide_hrefs(
    machines: list[dict[str, object]],
    dest: Path,
    *,
    slot: bool = False,
) -> list[dict[str, object]]:
    """機種行に、既存の攻略／スマスロ HTML への相対パスを付ける。無いときは空文字。"""
    folder = "スマスロ" if slot else "攻略情報"
    source_dir = SLOT_DIR if slot else _paths.guides_dir()
    rows: list[dict[str, object]] = []
    for row in machines:
        item = {key: value for key, value in row.items() if key != "stem"}
        stem = str(row.get("stem") or "")
        guide_href = ""
        if stem:
            source = source_dir / f"{stem}.md"
            page = OUT / folder / f"{site_name(stem)}.html"
            # 推測のファイル名は作らない。元 MD があるときだけ既存 HTML パスを出す。
            if source.is_file():
                guide_href = href(dest, page)
        item["guide"] = guide_href
        rows.append(item)
    return rows


def _parse_pct_cell(raw: str) -> float | None:
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", raw.replace(",", ""))
    if not m:
        m = re.search(r"(\d+(?:\.\d+)?)", raw.replace(",", ""))
        if not m:
            return None
    return float(m.group(1))


def _compute_ev_balls(
    text: str,
    entry_pct: float | None,
    continue_pct: float | None,
    avg_payout: float | None = None,
) -> float | None:
    """初当り1回あたり期待出玉（玉）の近似。

    突入率 × 代表出玉 ÷ (1−継続率)。攻略の「出玉確率／期待出玉」と同じ幾何近似。
    算出不能は None。
    """
    avg = avg_payout
    if avg is None:
        avg = pick_avg_payout(strip_section(text))
    if entry_pct is None or continue_pct is None or avg is None:
        return None
    c = continue_pct / 100.0
    if c >= 1.0:
        c = 0.999
    if c < 0.0 or avg <= 0:
        return None
    return (entry_pct / 100.0) * avg / (1.0 - c)


def _compute_ev_per_spin(
    numerator: float | None, first_hit_den: float | None
) -> float | None:
    """初当り確率で割った1回転あたり指標。

    numerator ÷ 初当り分母。期待値または代表出玉を渡す。
    """
    if numerator is None or first_hit_den is None:
        return None
    den = float(first_hit_den)
    if den <= 0:
        return None
    return float(numerator) / den


def collect_guide_spec_rows() -> list[dict[str, object]]:
    """全攻略MDからスペック一覧用の行を集める。"""
    skip = {"パチンコ用語一覧.md", "オカルトパチンコ動作一覧.md"}
    rows: list[dict[str, object]] = []
    seen: set[str] = set()
    guide_dir = _paths.guides_dir()
    tama_catalog = load_tama_tanka_catalog()
    for path in sorted(guide_dir.glob("*.md")):
        if path.name in skip:
            continue
        text = path.read_text(encoding="utf-8")
        title = title_of(text, path.stem)
        key = re.sub(r"[:：]", ":", site_name(path.stem)).casefold()
        if key in seen:
            continue
        seen.add(key)
        rates = parse_guide_rates(text)
        type_val = table_value(text, "タイプ") or "—"
        maker = table_value(text, "メーカー") or "—"
        ceiling = table_value(text, "天井") or "—"
        yutime = table_value(text, "遊タイム") or "—"
        lt = table_value(text, "ラッキートリガー") or table_value(text, "LT") or "—"

        eq = re.search(r"\|\s*4\.00円（等価）\s*\|\s*([^|]+)\|", text)
        b28 = re.search(r"\|\s*3\.57円（28玉）\s*\|\s*([^|]+)\|", text)

        def border_num(m: re.Match[str] | None) -> float | None:
            if not m:
                return None
            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", m.group(1))]
            return nums[0] if nums else None

        # 出玉確率セクション優先
        odds_block = ""
        m_odds = re.search(r"## 出玉確率[^\n]*\n(.*?)(\n## |\Z)", text, re.S)
        if m_odds:
            odds_block = m_odds.group(1)

        def odds_pct(label: str) -> float | None:
            mm = re.search(
                rf"\|\s*{re.escape(label)}[^\|]*\|\s*([^|]+)\|",
                odds_block or text,
            )
            if not mm:
                return None
            return _parse_pct_cell(mm.group(1))

        entry = odds_pct("ラッシュ突入率")
        if entry is None:
            entry = rates.get("entry_pct")
        cont = rates.get("continue_pct")
        p10 = odds_pct("1万発出る確率")
        p30 = odds_pct("3万発出る確率")
        p50 = odds_pct("5万発出る確率")
        first_hit_den = rates.get("first_hit_den")
        avg_payout = pick_avg_payout(strip_section(text))
        ev = _compute_ev_balls(text, entry, cont, avg_payout)
        ev_spin = _compute_ev_per_spin(ev, first_hit_den)
        avg_spin = _compute_ev_per_spin(avg_payout, first_hit_den)
        tama = parse_guide_tama_tanka(
            text, stem=path.stem, title=title, catalog=tama_catalog
        )
        prize = parse_guide_prize_ball_max(text)

        rows.append(
            {
                "name": title,
                "stem": path.stem,
                "maker": maker,
                "type": type_val,
                "tama_tanka_yen": tama.get("tama_tanka_yen"),
                "tama_tanka_label": tama.get("tama_tanka_label"),
                "tama_tanka_source": tama.get("tama_tanka_source"),
                "prize_balls_raw": prize.get("prize_balls_raw"),
                "prize_ball_max": prize.get("prize_ball_max"),
                "first_hit_den": first_hit_den,
                "entry_pct": entry,
                "continue_pct": cont,
                "border_eq": border_num(eq),
                "border_28": border_num(b28),
                "avg_payout": round(avg_payout) if avg_payout is not None else None,
                "ev_balls": round(ev) if ev is not None else None,
                "ev_per_spin": round(ev_spin, 2) if ev_spin is not None else None,
                "avg_per_spin": round(avg_spin, 2) if avg_spin is not None else None,
                "p10": p10,
                "p30": p30,
                "p50": p50,
                "ceiling": ceiling,
                "yutime": yutime,
                "lt": lt,
                "tags": ", ".join(spec_tags(text)) or "—",
            }
        )
    # デフォルト: 期待値（初当り1回）が高い順（空欄は末尾）
    rows.sort(
        key=lambda r: (
            0 if r.get("ev_balls") is not None else 1,
            -(float(r["ev_balls"]) if r.get("ev_balls") is not None else 0.0),
            str(r["name"]),
        )
    )
    return rows


def load_user_ratings() -> dict[str, object]:
    """攻略情報/ユーザー評価.json を読む。無ければ空。"""
    path = _paths.guides_dir() / "ユーザー評価.json"
    if not path.is_file():
        return {"items": [], "fetched_at": "", "rated_count": 0, "count": 0}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"items": [], "fetched_at": "", "rated_count": 0, "count": 0}
    if not isinstance(data, dict):
        return {"items": [], "fetched_at": "", "rated_count": 0, "count": 0}
    items = data.get("items")
    if not isinstance(items, list):
        data["items"] = []
    return data


def build_user_ratings_page(guide_out: dict[str, Path]) -> Path | None:
    """DMMユーザー評価が高い順の機種一覧ページ。"""
    data = load_user_ratings()
    items = [r for r in data.get("items", []) if isinstance(r, dict)]
    if not items:
        return None

    dest = OUT / "攻略情報" / "ユーザー評価一覧.html"
    # 評価ありを高い順、同点は件数多い順。未評価は末尾。
    items = sorted(
        items,
        key=lambda r: (
            0 if r.get("rating") is not None else 1,
            -(float(r["rating"]) if r.get("rating") is not None else 0.0),
            -(int(r["review_count"]) if r.get("review_count") is not None else -1),
            str(r.get("name") or ""),
        ),
    )
    rated = [r for r in items if r.get("rating") is not None]
    for i, row in enumerate(rated, start=1):
        row["rank"] = i
    for row in items:
        if row.get("rating") is None:
            row["rank"] = None

    # メーカー・タイプは攻略MDから補完
    meta_by_stem: dict[str, dict[str, str]] = {}
    skip = {"パチンコ用語一覧.md", "オカルトパチンコ動作一覧.md"}
    for path in sorted(_paths.guides_dir().glob("*.md")):
        if path.name in skip:
            continue
        text = path.read_text(encoding="utf-8")
        meta_by_stem[path.stem] = {
            "maker": table_value(text, "メーカー") or "—",
            "type": table_value(text, "タイプ") or "—",
        }

    def cell(text: str, n: str = "") -> str:
        if n:
            return f'<td data-n="{escape(n, quote=True)}">{escape(text)}</td>'
        return f"<td>{escape(text)}</td>"

    body_rows: list[str] = []
    for row in items:
        stem = str(row.get("stem") or "")
        name = str(row.get("name") or stem)
        key = site_name(stem)
        guide = guide_out.get(key)
        if guide:
            name_html = f'<a class="machine-link" href="{href(dest, guide)}">{escape(name)}</a>'
        else:
            name_html = escape(name)

        rating = row.get("rating")
        count = row.get("review_count")
        rank = row.get("rank")
        mid = row.get("machine_id")
        machine_url = row.get("machine_url") or (
            f"https://p-town.dmm.com/machines/{mid}" if mid else ""
        )
        meta = meta_by_stem.get(stem, {})
        maker = meta.get("maker", "—")
        type_val = meta.get("type", "—")

        if rating is None:
            rating_t, rating_n = "—", ""
        else:
            rating_t, rating_n = f"{float(rating):.2f}", f"{float(rating):g}"
        if count is None:
            count_t, count_n = "—", ""
        else:
            count_t, count_n = f"{int(count):,}", str(int(count))
        if rank is None:
            rank_t, rank_n = "—", ""
        else:
            rank_t, rank_n = str(int(rank)), str(int(rank))

        if machine_url:
            dmm_html = (
                f'<a href="{escape(str(machine_url), quote=True)}" '
                f'rel="noopener noreferrer" target="_blank">DMM</a>'
            )
        else:
            dmm_html = "—"

        find = aliases_for(name)
        body_rows.append(
            "<tr "
            f'data-name="{escape(name, quote=True)}" '
            f'data-find="{escape(find, quote=True)}" '
            f'data-type="{escape(type_val, quote=True)}">'
            f"{cell(rank_t, rank_n)}"
            f"<td>{name_html}</td>"
            f"{cell(rating_t, rating_n)}"
            f"{cell(count_t, count_n)}"
            f"{cell(maker)}"
            f"{cell(type_val)}"
            f"<td>{dmm_html}</td>"
            "</tr>"
        )

    fetched_at = str(data.get("fetched_at") or "—")
    rated_n = len(rated)
    total_n = len(items)

    filter_script = """
<script>
(() => {
  const input = document.getElementById('rating-filter');
  const body = document.querySelector('#ratings-table tbody');
  const count = document.getElementById('rating-count');
  if (!input || !body) return;
  const rows = [...body.rows];
  const update = () => {
    const q = (input.value || '').trim().toLowerCase();
    let shown = 0;
    rows.forEach((row) => {
      const hay = [
        row.dataset.name || '',
        row.dataset.find || '',
        row.dataset.type || '',
        row.innerText || '',
      ].join(' ').toLowerCase();
      const ok = !q || hay.includes(q);
      row.hidden = !ok;
      if (ok) shown += 1;
    });
    if (count) count.textContent = String(shown);
  };
  input.addEventListener('input', update);
  update();
})();
</script>
"""

    body = f"""
<p class="kicker">攻略情報</p>
<h1>ユーザー評価一覧</h1>
<p class="section-note">DMMぱちタウンのユーザー評価（5点満点）が高い順。攻略のある機種のみ。取得日時: {escape(fetched_at)}。評価あり {rated_n}/{total_n} 機種。</p>
<p class="section-note">同点は口コミ件数が多い順。列見出しクリックで再ソート可。</p>
<div class="section-tools" style="margin:0.75rem 0 1rem; display:flex; flex-wrap:wrap; gap:0.75rem; align-items:center">
  <input class="section-filter" id="rating-filter" type="search" placeholder="機種名・タイプで絞り込み" autocomplete="off" aria-label="ユーザー評価一覧を絞り込み">
  <p class="section-note" style="margin:0">表示 <span id="rating-count">{total_n}</span> / {total_n} 機種</p>
</div>
<div class="related">
  <a href="{href(dest, OUT / "index.html")}#guide">攻略カード一覧</a>
  <a href="{href(dest, OUT / "攻略情報" / "スペック一覧.html")}">スペック一覧</a>
</div>
<div class="table-wrap">
<table class="sheet sortable" id="ratings-table">
<thead>
<tr>
<th data-sort-pref="asc" title="評価が高い順の順位">順位</th>
<th>機種</th>
<th data-sort-pref="desc" data-default-sort="desc" title="DMMユーザー評価（5点満点）">評価↓</th>
<th data-sort-pref="desc" title="口コミ件数">件数</th>
<th>メーカー</th>
<th>タイプ</th>
<th>出典</th>
</tr>
</thead>
<tbody>
{''.join(body_rows)}
</tbody>
</table>
</div>
<p class="foot">データ源: DMMぱちタウン。更新は <code>./tools/pachi --ratings</code>（<code>攻略情報/ユーザー評価.json</code>）。</p>
{filter_script}
"""
    page = shell(dest, "ユーザー評価一覧", "", body, wide=True)
    write(dest, page)
    return dest


def build_specs_list_page(guide_out: dict[str, Path]) -> Path:
    """ソート可能な全機種スペック一覧ページを docs に出す。"""
    dest = OUT / "攻略情報" / "スペック一覧.html"
    rows = collect_guide_spec_rows()

    def fmt_num(v: object, suffix: str = "") -> tuple[str, str]:
        if v is None or v == "":
            return "—", ""
        try:
            n = float(v)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return "—", ""
        if suffix == "%":
            text = f"{n:g}%"
        elif suffix == "1/":
            text = f"1/{n:g}"
        else:
            text = f"{n:g}"
        return text, f'{n:g}'

    def cell(text: str, n: str = "", cls: str = "") -> str:
        attrs = []
        if n:
            attrs.append(f'data-n="{escape(n, quote=True)}"')
        if cls:
            attrs.append(f'class="{cls}"')
        attr = (" " + " ".join(attrs)) if attrs else ""
        return f"<td{attr}>{escape(text)}</td>"

    body_rows: list[str] = []
    for row in rows:
        key = site_name(str(row["stem"]))
        guide = guide_out.get(key)
        name = str(row["name"])
        if guide:
            name_html = f'<a class="machine-link" href="{href(dest, guide)}">{escape(name)}</a>'
        else:
            name_html = escape(name)

        fh_t, fh_n = fmt_num(row["first_hit_den"], "1/")
        en_t, en_n = fmt_num(row["entry_pct"], "%")
        co_t, co_n = fmt_num(row["continue_pct"], "%")
        eq_t, eq_n = fmt_num(row["border_eq"])
        b28_t, b28_n = fmt_num(row["border_28"])
        def fmt_spin(v: object) -> tuple[str, str]:
            if v is None:
                return "—", ""
            return f"{float(v):.2f}", f"{float(v):.2f}"

        ev_t, ev_n = fmt_num(row["ev_balls"])
        avg_t, avg_n = fmt_num(row.get("avg_payout"))
        evs_t, evs_n = fmt_spin(row.get("ev_per_spin"))
        avs_t, avs_n = fmt_spin(row.get("avg_per_spin"))
        tt = row.get("tama_tanka_yen")
        if tt is None:
            tt_t, tt_n = "—", ""
        else:
            tt_t = f"{float(tt):.2f}".rstrip("0").rstrip(".") + "円"
            tt_n = f"{float(tt):g}"
        p10_t, p10_n = fmt_num(row["p10"], "%")
        p30_t, p30_n = fmt_num(row["p30"], "%")
        p50_t, p50_n = fmt_num(row["p50"], "%")

        find = aliases_for(name)
        body_rows.append(
            "<tr "
            f'data-name="{escape(name, quote=True)}" '
            f'data-find="{escape(find, quote=True)}" '
            f'data-type="{escape(str(row["type"]), quote=True)}" '
            f'data-tags="{escape(str(row["tags"]), quote=True)}">'
            f"<td>{name_html}</td>"
            f"{cell(str(row['maker']))}"
            f"{cell(str(row['type']))}"
            f"{cell(str(row['tags']))}"
            f"{cell(fh_t, fh_n)}"
            f"{cell(en_t, en_n)}"
            f"{cell(co_t, co_n)}"
            f"{cell(tt_t, tt_n)}"
            f"{cell(eq_t, eq_n)}"
            f"{cell(b28_t, b28_n)}"
            f"{cell(avg_t, avg_n)}"
            f"{cell(ev_t, ev_n)}"
            f"{cell(evs_t, evs_n)}"
            f"{cell(avs_t, avs_n)}"
            f"{cell(p10_t, p10_n)}"
            f"{cell(p30_t, p30_n)}"
            f"{cell(p50_t, p50_n)}"
            f"{cell(str(row['ceiling']))}"
            f"{cell(str(row['yutime']))}"
            f"{cell(str(row['lt']))}"
            "</tr>"
        )

    # CSV sidecar for reuse
    csv_path = _paths.guides_dir() / "スペック一覧.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=[
                "name",
                "maker",
                "type",
                "tags",
                "first_hit_den",
                "entry_pct",
                "continue_pct",
                "tama_tanka_yen",
                "tama_tanka_label",
                "tama_tanka_source",
                "prize_balls_raw",
                "prize_ball_max",
                "border_eq",
                "border_28",
                "avg_payout",
                "ev_balls",
                "ev_per_spin",
                "avg_per_spin",
                "p10",
                "p30",
                "p50",
                "ceiling",
                "yutime",
                "lt",
            ],
        )
        w.writeheader()
        for row in rows:
            w.writerow({k: row.get(k) for k in w.fieldnames})

    filter_script = """
<script>
(() => {
  const input = document.getElementById('spec-filter');
  const body = document.querySelector('#specs-table tbody');
  const count = document.getElementById('spec-count');
  const btn = document.getElementById('spec-sort-ev');
  const btnSpin = document.getElementById('spec-sort-ev-spin');
  const btnAvg = document.getElementById('spec-sort-avg-spin');
  if (!input || !body) return;
  const rows = [...body.rows];
  const update = () => {
    const q = (input.value || '').trim().toLowerCase();
    let shown = 0;
    rows.forEach((row) => {
      const hay = [
        row.dataset.name || '',
        row.dataset.find || '',
        row.dataset.type || '',
        row.dataset.tags || '',
        row.innerText || '',
      ].join(' ').toLowerCase();
      const ok = !q || hay.includes(q);
      row.hidden = !ok;
      if (ok) shown += 1;
    });
    if (count) count.textContent = String(shown);
  };
  const sortDesc = (thId) => {
    const th = document.getElementById(thId);
    if (!th) return;
    delete th.dataset.sort;
    th.dataset.sortPref = 'desc';
    th.click();
    if (th.dataset.sort !== 'desc') th.click();
  };
  input.addEventListener('input', update);
  if (btn) btn.addEventListener('click', () => sortDesc('spec-ev-th'));
  if (btnSpin) btnSpin.addEventListener('click', () => sortDesc('spec-ev-spin-th'));
  if (btnAvg) btnAvg.addEventListener('click', () => sortDesc('spec-avg-spin-th'));
  update();
})();
</script>
"""

    with_ev = sum(1 for r in rows if r.get("ev_balls") is not None)
    with_spin = sum(1 for r in rows if r.get("ev_per_spin") is not None)
    with_avg_spin = sum(1 for r in rows if r.get("avg_per_spin") is not None)

    def top_rows_html(
        key_field: str, *, extra_cols: list[str]
    ) -> list[str]:
        ranked = sorted(
            [r for r in rows if r.get(key_field) is not None],
            key=lambda r: (
                -float(r[key_field]),  # type: ignore[arg-type]
                -(float(r["ev_balls"]) if r.get("ev_balls") is not None else 0.0),
                str(r["name"]),
            ),
        )[:10]
        out: list[str] = []
        for i, row in enumerate(ranked, start=1):
            gkey = site_name(str(row["stem"]))
            guide = guide_out.get(gkey)
            name = str(row["name"])
            if guide:
                name_html = f'<a class="machine-link" href="{href(dest, guide)}">{escape(name)}</a>'
            else:
                name_html = escape(name)
            fh = row.get("first_hit_den")
            fh_s = f"1/{float(fh):g}" if fh is not None else "—"
            main_s = f"{float(row[key_field]):.2f}"  # type: ignore[arg-type]
            cells = [
                f"<td>{i}</td>",
                f"<td>{name_html}</td>",
                f'<td data-n="{escape(main_s, quote=True)}">{escape(main_s)}</td>',
                f"<td>{escape(fh_s)}</td>",
            ]
            for col in extra_cols:
                val = row.get(col)
                if val is None:
                    cells.append("<td>—</td>")
                elif col in {"ev_per_spin", "avg_per_spin"}:
                    cells.append(f"<td>{float(val):.2f}</td>")
                else:
                    cells.append(f"<td>{escape(str(int(val) if isinstance(val, float) and val == int(val) else val))}</td>")
            cells.append(f"<td>{escape(str(row.get('type') or '—'))}</td>")
            out.append("<tr>" + "".join(cells) + "</tr>")
        return out

    top_spin_rows = top_rows_html(
        "ev_per_spin", extra_cols=["avg_payout", "ev_balls"]
    )
    top_avg_rows = top_rows_html(
        "avg_per_spin", extra_cols=["avg_payout", "ev_balls"]
    )

    body = f"""
<p class="kicker">攻略情報</p>
<h1>スペック一覧</h1>
<p class="section-note">全機種の攻略MDから抽出。列見出しクリックでソート。公開解析の概数。</p>
<p class="section-note"><strong>期待値（既存）</strong>＝初当り1回あたりの期待出玉（玉）。代表出玉を含む。<br>
<code>期待値 ≒ 突入率 × 代表出玉 ÷ (1 − 継続率)</code><br>
例: 突入 50%・代表 1500個・継続 70% → <code>0.50 × 1500 ÷ 0.30 ≒ 2500</code> 玉／初当り。現在 {with_ev}/{len(rows)} 機種。</p>
<p class="section-note"><strong>新規① 初当込期待値</strong>＝期待値 ÷ 初当り分母（初当り確率＋代表出玉＋突入・継続をすべて加味した1回転あたり）。<br>
<code>初当込 ≒ 期待値 ÷ 初当り分母</code><br>
<code>　≒ (突入率 × 代表出玉 ÷ (1 − 継続率)) ÷ 初当り分母</code><br>
例: 期待値 2500・初当り 1/319 → <code>2500 ÷ 319 ≒ 7.84</code> 玉／回転。現在 {with_spin}/{len(rows)} 機種。</p>
<p class="section-note"><strong>新規② 代表込</strong>＝代表出玉 ÷ 初当り分母（代表出玉と初当り確率だけ。突入・継続は入れない素の出玉密度）。<br>
<code>代表込 ≒ 代表出玉 ÷ 初当り分母</code><br>
例: 代表 1500・初当り 1/319 → <code>1500 ÷ 319 ≒ 4.70</code> 玉／回転。現在 {with_avg_spin}/{len(rows)} 機種。<br>
等価BD・ユーザー評価・差玉実績は使わない。空欄はソート末尾。</p>
<p class="section-note"><strong>各入力</strong>: 突入率＝出玉確率表のラッシュ突入率（なければ攻略文）／継続率＝RUSH・ST継続率／代表出玉＝大当り詳細・スペックのRUSH中出玉平均／初当り＝攻略の通常初当り分母。</p>
<p class="section-note"><strong>玉単価</strong>＝客が弾いた玉1個あたりの売上（円）。<code>売上÷アウト玉</code>（例: 3万5,000円÷33,250玉＝1.05円）。ホール分析・Re.design 等の機種別参考値を <code>攻略情報/玉単価.json</code> または各攻略の <code>| 玉単価 |</code> から載せる。貸出4円・換金単価とは別。<a href="https://psumma.jp/pachinko/71108/" rel="noopener noreferrer" target="_blank">解説（P-Summa）</a></p>
<div class="section-tools" style="margin:0.75rem 0 1rem; display:flex; flex-wrap:wrap; gap:0.75rem; align-items:center">
  <input class="section-filter" id="spec-filter" type="search" placeholder="機種名・タグで絞り込み" autocomplete="off" aria-label="スペック一覧を絞り込み">
  <button type="button" class="calc-mode-btn" id="spec-sort-ev">期待値が高い順</button>
  <button type="button" class="calc-mode-btn" id="spec-sort-ev-spin">初当込が高い順</button>
  <button type="button" class="calc-mode-btn" id="spec-sort-avg-spin">代表込が高い順</button>
  <p class="section-note" style="margin:0">表示 <span id="spec-count">{len(rows)}</span> / {len(rows)} 機種</p>
</div>
<div class="related">
  <a href="{href(dest, OUT / "index.html")}#guide">攻略カード一覧</a>
  <a href="{href(dest, OUT / "攻略情報" / "ユーザー評価一覧.html")}">ユーザー評価が高い順</a>
</div>
<section class="block plain">
<h2 id="ev-spin-top">初当込期待値が高い台（上位10）</h2>
<p class="section-note">期待値÷初当り分母。代表出玉・突入・継続・初当りをすべて加味。</p>
<div class="table-wrap">
<table class="sheet">
<thead>
<tr><th>順</th><th>機種</th><th>初当込</th><th>初当り</th><th>代表出玉</th><th>期待値</th><th>タイプ</th></tr>
</thead>
<tbody>
{''.join(top_spin_rows) if top_spin_rows else '<tr><td colspan="7">算出できる機種がありません</td></tr>'}
</tbody>
</table>
</div>
</section>
<section class="block plain">
<h2 id="avg-spin-top">代表込が高い台（上位10）</h2>
<p class="section-note">代表出玉÷初当り分母。一撃の大きさと当たりやすさだけを見た密度。</p>
<div class="table-wrap">
<table class="sheet">
<thead>
<tr><th>順</th><th>機種</th><th>代表込</th><th>初当り</th><th>代表出玉</th><th>期待値</th><th>タイプ</th></tr>
</thead>
<tbody>
{''.join(top_avg_rows) if top_avg_rows else '<tr><td colspan="7">算出できる機種がありません</td></tr>'}
</tbody>
</table>
</div>
</section>
<div class="table-wrap">
<table class="sheet sortable" id="specs-table">
<thead>
<tr>
<th>機種</th><th>メーカー</th><th>タイプ</th><th>タグ</th>
<th>初当り</th><th>突入率</th><th>継続率</th>
<th id="spec-tanka-th" data-sort-pref="desc" title="売上÷アウト玉（1玉あたり売上・円）。高いほど荒い目安">玉単価</th>
<th>等価BD</th><th>28玉BD</th>
<th id="spec-avg-th" data-sort-pref="desc" title="RUSH中の代表出玉（玉）">代表出玉</th>
<th id="spec-ev-th" data-sort-pref="desc" data-default-sort="desc" title="初当り1回あたり期待出玉（玉）≒ 突入率×代表出玉÷(1−継続率)">期待値↓</th>
<th id="spec-ev-spin-th" data-sort-pref="desc" title="1回転あたり≒ 期待値÷初当り分母（代表出玉・突入・継続込み）">初当込</th>
<th id="spec-avg-spin-th" data-sort-pref="desc" title="1回転あたり≒ 代表出玉÷初当り分母">代表込</th>
<th>1万発</th><th>3万発</th><th>5万発</th>
<th>天井</th><th>遊タイム</th><th>LT</th>
</tr>
</thead>
<tbody>
{''.join(body_rows)}
</tbody>
</table>
</div>
<p class="foot">データ源: <code>攻略情報/*.md</code> → 再生成は <code>python3 tools/build_html.py</code>。CSV: <code>攻略情報/スペック一覧.csv</code></p>
{filter_script}
"""
    page = shell(dest, "スペック一覧", "", body, wide=True)
    # shell already injects table_sort_script
    write(dest, page)
    return dest


def table_sort_script() -> str:
    return """
<script>
(() => {
  const parse = (td) => {
    if (!td) return { n: null, s: '' };
    if (td.dataset && td.dataset.n != null && td.dataset.n !== '') {
      const n = Number(td.dataset.n);
      if (!Number.isNaN(n)) return { n, s: (td.innerText || td.textContent || '').trim() };
    }
    const raw = (td.innerText || td.textContent || '').replace(/\\s+/g, ' ').trim();
    if (!raw || raw === '—' || raw === '-' || raw === '－') return { n: null, s: '' };
    const oneOver = raw.match(/1\\s*\\/\\s*(\\d+(?:\\.\\d+)?)/);
    if (oneOver) return { n: Number(oneOver[1]), s: raw };
    const cleaned = raw
      .replace(/,/g, '')
      .replace(/[＋]/g, '+')
      .replace(/[−－]/g, '-')
      .replace(/^約/u, '')
      .replace(/円(\\/千円|\\/朝)?$/u, '')
      .replace(/%$/u, '')
      .replace(/個$/u, '')
      .replace(/回$/u, '')
      .replace(/G$/iu, '');
    if (/^[+-]?\\d+(\\.\\d+)?$/.test(cleaned)) return { n: Number(cleaned), s: raw };
    return { n: null, s: raw.toLowerCase() };
  };
  document.querySelectorAll('table').forEach((table) => {
    const headRow = table.tHead && table.tHead.rows[0];
    const body = table.tBodies[0];
    if (!headRow || !body || body.rows.length < 2) return;
    table.classList.add('sortable');
    const activators = [];
    [...headRow.cells].forEach((th, col) => {
      if (th.colSpan > 1) return;
      th.tabIndex = 0;
      th.setAttribute('role', 'button');
      th.setAttribute('aria-sort', 'none');
      const activate = (forceAsc) => {
        let asc;
        if (typeof forceAsc === 'boolean') {
          asc = forceAsc;
        } else if (!th.dataset.sort) {
          // 初回: data-sort-pref="desc" なら高い順から
          asc = th.dataset.sortPref !== 'desc';
        } else {
          asc = th.dataset.sort !== 'asc';
        }
        [...headRow.cells].forEach((cell) => {
          delete cell.dataset.sort;
          cell.setAttribute('aria-sort', 'none');
        });
        th.dataset.sort = asc ? 'asc' : 'desc';
        th.setAttribute('aria-sort', asc ? 'ascending' : 'descending');
        const rows = [...body.rows].map((row, index) => {
          const value = parse(row.cells[col]);
          return { row, index, value };
        });
        rows.sort((a, b) => {
          const an = a.value.n;
          const bn = b.value.n;
          // 数値欠落（空欄）は昇順・降順どちらでも末尾
          if (an == null && bn == null) {
            let cmp = a.value.s.localeCompare(b.value.s, 'ja');
            if (cmp === 0) cmp = a.index - b.index;
            return cmp;
          }
          if (an == null) return 1;
          if (bn == null) return -1;
          let cmp = an - bn;
          if (cmp === 0) cmp = a.index - b.index;
          return asc ? cmp : -cmp;
        });
        rows.forEach(({ row }) => body.appendChild(row));
      };
      th.addEventListener('click', () => activate());
      th.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          activate();
        }
      });
      activators.push({ th, activate });
    });
    const def = activators.find((x) => x.th.dataset.defaultSort);
    if (def) {
      const wantAsc = def.th.dataset.defaultSort === 'asc';
      def.activate(wantAsc);
    }
  });
})();
</script>
"""


def rotation_calc_markup(compact: bool = False) -> str:
    """回転率の入力 UI。compact=True はトップ埋め込み用。

    玉単位は切替: 250（通常1000円）/ 230（中貸1000円）/ 115（中貸500円）。
    """
    note = (
        '<p class="calc-note" id="calc-note">通常時だけ数える。電サポ中は入れない。'
        "単位を切り替えて、通常貸・中貸のどちらでも同じ式で出す。</p>"
        if not compact
        else '<p class="calc-note" id="calc-note">通常時のみ。(現在−初期) ÷ (玉数÷単位)。単位は下で切替。</p>'
    )
    return f"""
<section class="calc" id="rotation-calc" aria-labelledby="calc-title">
  <div class="calc-head">
    <h2 id="calc-title">回転率計算</h2>
    <p class="calc-formula" id="calc-formula"><code>(現在スタート − 初期スタート) ÷ (玉数 ÷ 250)</code></p>
  </div>
  <div class="calc-mode" role="group" aria-label="玉数の単位">
    <button type="button" class="calc-mode-btn is-active" data-unit-balls="250" data-unit-yen="1000" title="通常貸 100円/25玉 → 250玉＝1000円">250玉（通常・1000円）</button>
    <button type="button" class="calc-mode-btn" data-unit-balls="230" data-unit-yen="1000" title="中貸 500円/115玉 → 230玉＝1000円">230玉（中貸・1000円）</button>
    <button type="button" class="calc-mode-btn" data-unit-balls="115" data-unit-yen="500" title="中貸 500円/115玉">115玉（中貸・500円）</button>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>初期スタート</span>
      <input id="calc-initial" type="number" inputmode="decimal" step="1" min="0" placeholder="例 120" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>使った玉数</span>
      <div class="calc-row">
        <input id="calc-balls" type="number" inputmode="decimal" step="1" min="0" placeholder="例 250" autocomplete="off">
        <button type="button" class="calc-btn" data-add-balls="115" title="115玉を足す（500円/115玉）">+115</button>
        <button type="button" class="calc-btn" data-add-balls="125" title="125玉を足す">+125</button>
        <button type="button" class="calc-btn" data-add-balls="250" title="250玉を足す（通常1000円）">+250</button>
        <button type="button" class="calc-btn" data-add-balls="230" title="230玉を足す（中貸1000円）" hidden>+230</button>
        <button type="button" class="calc-btn" data-reset-rotation title="入力をリセット">リセット</button>
      </div>
    </label>
    <label class="calc-field">
      <span>現在スタート</span>
      <input id="calc-current" type="number" inputmode="decimal" step="1" min="0" placeholder="例 138" autocomplete="off">
    </label>
  </div>
  <div class="calc-result" aria-live="polite">
    <div class="stat">
      <b id="calc-rate">—</b>
      <span id="calc-rate-label">1000円あたり回転数</span>
    </div>
    <div class="stat">
      <b id="calc-diff">—</b>
      <span>増えたスタート</span>
    </div>
    <div class="stat">
      <b id="calc-units">—</b>
      <span id="calc-units-label">使った1000円単位</span>
    </div>
  </div>
  {note}
</section>
<script>
(() => {{
  const initial = document.getElementById('calc-initial');
  const balls = document.getElementById('calc-balls');
  const current = document.getElementById('calc-current');
  const rateEl = document.getElementById('calc-rate');
  const diffEl = document.getElementById('calc-diff');
  const unitsEl = document.getElementById('calc-units');
  const rateLabel = document.getElementById('calc-rate-label');
  const unitsLabel = document.getElementById('calc-units-label');
  const formulaEl = document.getElementById('calc-formula');
  const modeBtns = [...document.querySelectorAll('#rotation-calc [data-unit-balls]')];
  if (!initial || !balls || !current || !rateEl || !modeBtns.length) return;

  const STORAGE_KEY = 'pachi-rotation-unit';
  let unitBalls = 250;
  let unitYen = 1000;

  const num = (el) => {{
    const v = el.value.trim();
    if (v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }};

  const fmt = (n, digits = 1) => {{
    if (!Number.isFinite(n)) return '—';
    const fixed = n.toFixed(digits);
    return fixed.replace(/\\.0+$/, '').replace(/(\\.[0-9]*?)0+$/, '$1');
  }};

  const applyModeChrome = () => {{
    modeBtns.forEach((btn) => {{
      const on = Number(btn.dataset.unitBalls) === unitBalls;
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    }});
    if (formulaEl) {{
      formulaEl.innerHTML = `<code>(現在スタート − 初期スタート) ÷ (玉数 ÷ ${{unitBalls}})</code>`;
    }}
    if (rateLabel) rateLabel.textContent = `${{unitYen}}円あたり回転数`;
    if (unitsLabel) unitsLabel.textContent = `使った${{unitYen}}円単位`;
    if (balls) balls.placeholder = `例 ${{unitBalls}}`;
    document.querySelectorAll('#rotation-calc [data-add-balls]').forEach((btn) => {{
      const add = Number(btn.dataset.addBalls);
      if (add === 250) btn.hidden = unitBalls !== 250;
      if (add === 230) btn.hidden = unitBalls !== 230 && unitBalls !== 115;
      if (add === 125) btn.hidden = unitBalls === 115 || unitBalls === 230;
      if (add === 115) btn.hidden = false;
      btn.classList.toggle('primary', add === unitBalls);
    }});
  }};

  const setMode = (nextBalls, nextYen) => {{
    unitBalls = nextBalls;
    unitYen = nextYen;
    applyModeChrome();
    try {{
      localStorage.setItem(STORAGE_KEY, JSON.stringify({{ balls: unitBalls, yen: unitYen }}));
    }} catch (_) {{}}
    render();
  }};

  const render = () => {{
    const a = num(initial);
    const b = num(balls);
    const c = num(current);
    if (a === null || b === null || c === null || b <= 0) {{
      rateEl.textContent = '—';
      diffEl.textContent = '—';
      unitsEl.textContent = '—';
      rateEl.parentElement.classList.remove('good', 'bad');
      return;
    }}
    const diff = c - a;
    const units = b / unitBalls;
    const rate = diff / units;
    diffEl.textContent = fmt(diff, 1);
    unitsEl.textContent = fmt(units, 2);
    rateEl.textContent = fmt(rate, 1);
    // 500円単位のときはボーダー比較用に1000円換算の目安も色判定へ（×2）
    const ratePer1000 = unitYen === 500 ? rate * 2 : rate;
    rateEl.parentElement.classList.toggle('good', ratePer1000 >= 18);
    rateEl.parentElement.classList.toggle('bad', ratePer1000 > 0 && ratePer1000 < 16);
  }};

  [initial, balls, current].forEach((el) => {{
    el.addEventListener('input', render);
    el.addEventListener('change', render);
  }});

  modeBtns.forEach((btn) => {{
    btn.addEventListener('click', () => {{
      setMode(Number(btn.dataset.unitBalls), Number(btn.dataset.unitYen));
    }});
  }});

  document.querySelectorAll('#rotation-calc [data-add-balls]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      const base = num(balls) ?? 0;
      balls.value = String(base + Number(btn.dataset.addBalls));
      balls.focus();
      render();
    }});
  }});

  document.querySelectorAll('#rotation-calc [data-reset-rotation]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      initial.value = '';
      balls.value = '';
      current.value = '';
      initial.focus();
      render();
    }});
  }});

  try {{
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
    if (saved && Number(saved.balls) > 0) {{
      const yen = Number(saved.yen) > 0 ? Number(saved.yen) : (Number(saved.balls) === 115 ? 500 : 1000);
      unitBalls = Number(saved.balls);
      unitYen = yen;
    }}
  }} catch (_) {{}}
  applyModeChrome();
  render();
}})();
</script>
"""


def cashout_markup(
    stores: list[dict[str, object]] | None = None,
    compact: bool = False,
) -> str:
    """持玉（弾数）→換金額。店舗選択で交換単価を自動入力。"""
    stores = stores if stores is not None else load_store_exchanges()
    stores_json = json.dumps(stores, ensure_ascii=False)
    store_options = ['<option value="">店舗を選ぶ（任意）</option>']
    for store in stores:
        name = str(store["name"])
        yen = store.get("yen_per_ball", round(100 / float(store.get("exchange_balls", store["balls"])), 4))
        ex_balls = store.get("exchange_balls", store["balls"])
        override = bool(store.get("yen_override"))
        yen_txt = f"{yen:g}"
        label = (
            f"{escape(name)}（{yen_txt}円/発）"
            if override
            else f"{escape(name)}（交換{ex_balls}玉≈{yen_txt}円/発）"
        )
        store_options.append(
            f'<option value="{escape(name)}" data-yen="{yen}" '
            f'data-balls="{ex_balls}" data-override="{1 if override else 0}">'
            f"{label}</option>"
        )
    note = (
        '<p class="calc-note">換金額 = 弾数 × 円/発。'
        "店舗を選ぶと単価が入る（あとから手で変えられる）。"
        "楽園町田は <strong>4パチ28玉・3.75円/発</strong>、中山UNOは <strong>4パチ25玉・4円/発</strong>。"
        "他店は記載が無ければ <code>100÷交換玉数</code>。"
        "投資額を入れると収支も出す。</p>"
        if not compact
        else '<p class="calc-note">店舗で単価自動（町田28玉・3.75円 / UNO25玉）。投資額は任意。</p>'
    )
    return f"""
<section class="calc" id="cashout-calc" aria-labelledby="cashout-title">
  <div class="calc-head">
    <h2 id="cashout-title">換金計算</h2>
    <p class="calc-formula"><code>換金額 = 弾数 × 円/発</code></p>
  </div>
  <div class="calc-grid calc-grid-store">
    <label class="calc-field">
      <span>店舗（任意）</span>
      <select id="cashout-store">{"".join(store_options)}</select>
    </label>
    <label class="calc-field">
      <span>円/発</span>
      <input id="cashout-yen" type="number" inputmode="decimal" step="0.01" min="0.01" value="3.75" placeholder="例 3.75" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>交換玉数（参考）</span>
      <input id="cashout-exballs" type="text" value="—" readonly tabindex="-1" aria-live="polite">
    </label>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>弾数</span>
      <input id="cashout-balls" type="number" inputmode="decimal" step="1" min="0" placeholder="例 7000" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>投資額（任意・円）</span>
      <input id="cashout-invest" type="number" inputmode="decimal" step="100" min="0" placeholder="例 10000" autocomplete="off">
    </label>
    <div class="calc-field">
      <span>クイック</span>
      <div class="calc-row">
        <button type="button" class="calc-btn" data-cashout-store="楽園町田店">楽園町田（28玉）</button>
        <button type="button" class="calc-btn" data-cashout-store="中山UNO">中山UNO（25玉）</button>
        <button type="button" class="calc-btn" data-set-cashout-yen="3.75">3.75円</button>
      </div>
    </div>
  </div>
  <div class="calc-result" aria-live="polite">
    <div class="stat">
      <b id="cashout-total">—</b>
      <span>換金額</span>
    </div>
    <div class="stat">
      <b id="cashout-rate-view">—</b>
      <span>適用単価</span>
    </div>
    <div class="stat">
      <b id="cashout-net">—</b>
      <span>収支（換金−投資）</span>
    </div>
  </div>
  {note}
</section>
<script>
(() => {{
  const STORES = {stores_json};
  const storeEl = document.getElementById('cashout-store');
  const yenEl = document.getElementById('cashout-yen');
  const exBallsEl = document.getElementById('cashout-exballs');
  const ballsEl = document.getElementById('cashout-balls');
  const investEl = document.getElementById('cashout-invest');
  const totalEl = document.getElementById('cashout-total');
  const rateView = document.getElementById('cashout-rate-view');
  const netEl = document.getElementById('cashout-net');
  if (!yenEl || !ballsEl || !totalEl) return;
  const STORAGE_KEY = 'pachi-cashout';

  const num = (el) => {{
    if (!el) return null;
    const v = el.value.trim();
    if (v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }};

  const fmtYen = (n) => {{
    if (!Number.isFinite(n)) return '—';
    return Math.round(n).toLocaleString('ja-JP') + '円';
  }};
  const fmtSignedYen = (n) => {{
    if (!Number.isFinite(n)) return '—';
    const rounded = Math.round(n);
    const body = Math.abs(rounded).toLocaleString('ja-JP') + '円';
    if (rounded > 0) return '+' + body;
    if (rounded < 0) return '-' + body;
    return body;
  }};
  const fmtRate = (n) => {{
    if (!Number.isFinite(n)) return '—';
    const t = n.toFixed(4).replace(/\\.?0+$/, '');
    return t + '円/発';
  }};

  const setExBallsLabel = (balls, override) => {{
    if (!exBallsEl) return;
    if (balls == null) {{
      exBallsEl.value = '—';
      return;
    }}
    exBallsEl.value = override
      ? `${{balls}}玉（単価指定あり）`
      : `${{balls}}玉（100÷${{balls}}）`;
  }};

  const applyStore = (name) => {{
    if (!storeEl || !name) return;
    const exists = [...storeEl.options].some((o) => o.value === name);
    if (!exists) return;
    storeEl.value = name;
    const opt = storeEl.selectedOptions[0];
    if (!opt) return;
    const yen = Number(opt.dataset.yen);
    if (Number.isFinite(yen) && yen > 0) yenEl.value = String(yen);
    const balls = Number(opt.dataset.balls);
    setExBallsLabel(
      Number.isFinite(balls) ? balls : null,
      opt.dataset.override === '1'
    );
  }};

  const persist = () => {{
    try {{
      localStorage.setItem(STORAGE_KEY, JSON.stringify({{
        store: storeEl ? storeEl.value : '',
        yen: yenEl.value,
        balls: ballsEl.value,
        invest: investEl ? investEl.value : ''
      }}));
    }} catch (_) {{}}
  }};

  const render = () => {{
    const yen = num(yenEl);
    const balls = num(ballsEl);
    const invest = num(investEl);
    if (rateView) rateView.textContent = fmtRate(yen);
    if (yen == null || yen <= 0 || balls == null || balls < 0) {{
      totalEl.textContent = '—';
      netEl.textContent = '—';
      totalEl.parentElement.classList.remove('good', 'bad');
      netEl.parentElement.classList.remove('good', 'bad');
      return;
    }}
    const total = balls * yen;
    totalEl.textContent = fmtYen(total);
    totalEl.parentElement.classList.add('good');
    totalEl.parentElement.classList.remove('bad');
    if (invest == null) {{
      netEl.textContent = '—';
      netEl.parentElement.classList.remove('good', 'bad');
    }} else {{
      const net = total - invest;
      netEl.textContent = fmtSignedYen(net);
      netEl.parentElement.classList.toggle('good', net > 0);
      netEl.parentElement.classList.toggle('bad', net < 0);
    }}
  }};

  if (storeEl) {{
    storeEl.addEventListener('change', () => {{
      const opt = storeEl.selectedOptions[0];
      if (opt && opt.value) {{
        const yen = Number(opt.dataset.yen);
        if (Number.isFinite(yen) && yen > 0) yenEl.value = String(yen);
        const balls = Number(opt.dataset.balls);
        setExBallsLabel(
          Number.isFinite(balls) ? balls : null,
          opt.dataset.override === '1'
        );
      }} else {{
        setExBallsLabel(null, false);
      }}
      persist();
      render();
    }});
  }}
  [yenEl, ballsEl, investEl].filter(Boolean).forEach((el) => {{
    el.addEventListener('input', () => {{ persist(); render(); }});
    el.addEventListener('change', () => {{ persist(); render(); }});
  }});
  document.querySelectorAll('[data-cashout-store]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      applyStore(btn.dataset.cashoutStore);
      persist();
      render();
      if (ballsEl) ballsEl.focus();
    }});
  }});
  document.querySelectorAll('[data-set-cashout-yen]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      yenEl.value = btn.dataset.setCashoutYen;
      persist();
      render();
    }});
  }});

  try {{
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
    if (saved && saved.store) applyStore(saved.store);
    if (saved && saved.yen) yenEl.value = String(saved.yen);
    if (saved && saved.balls) ballsEl.value = String(saved.balls);
    if (saved && saved.invest != null && investEl) investEl.value = String(saved.invest);
  }} catch (_) {{}}
  if (storeEl && storeEl.value) {{
    const opt = storeEl.selectedOptions[0];
    if (opt) {{
      const balls = Number(opt.dataset.balls);
      setExBallsLabel(
        Number.isFinite(balls) ? balls : null,
        opt.dataset.override === '1'
      );
    }}
  }}
  render();
}})();
</script>
"""


def exchange_profit_markup(
    machines: list[dict[str, object]] | None = None,
    stores: list[dict[str, object]] | None = None,
    compact: bool = False,
    dest: Path | None = None,
) -> str:
    """4パチ・交換率ごとの期待収支。機種名サジェストと店舗ごとの交換率。"""
    machines = machines if machines is not None else load_machine_borders()
    stores = stores if stores is not None else load_store_exchanges()
    dest = dest if dest is not None else OUT / "index.html"
    machines = machines_with_guide_hrefs(machines, dest)
    machines_json = json.dumps(machines, ensure_ascii=False)
    stores_json = json.dumps(stores, ensure_ascii=False)
    store_options = ['<option value="">店舗を選ぶ（任意）</option>']
    for store in stores:
        name = str(store["name"])
        balls = store["balls"]
        lend = store.get("lend", 4.0)
        lend_label = escape(str(store.get("lend_label", "100円/25玉")))
        yen = store.get("yen_per_ball")
        yen_attr = f' data-yen="{yen}"' if yen is not None else ""
        store_options.append(
            f'<option value="{escape(name)}" data-balls="{balls}" '
            f'data-lend="{lend}" data-lend-label="{lend_label}"{yen_attr}>'
            f"{escape(name)}（交換{balls}玉・貸出{lend_label}）</option>"
        )
    note = (
        "<p class=\"calc-note\">店舗を選ぶと <strong>この店の交換率</strong> と貸出価格が自動で入る（あとから手で変えられる）。"
        "表の色付き列＝選択中の交換率、強調行＝実測回転率。"
        "貸出価格を選んでいるときは <strong>貸出価格込み</strong> で計算する。"
        "ボーダーは攻略の交換率別の値を使う。表に無い交換率だけ、近い交換率から補う。"
        "貸出が4円と違うときは <code>√(貸出単価 ÷ 4)</code> で補正する。"
        "期待差玉は <code>回転数 × (1000÷貸出単価) × (1/ボーダー − 1/回転率)</code>。"
        "機種名で検索すると、選択中の交換率のボーダーが入る。</p>"
        if not compact
        else "<p class=\"calc-note\">店舗で交換率・貸出が自動反映。ボーダーは選択中の交換率。色付き列＝交換率、強調行＝実測回転率。</p>"
    )
    spins_ui = ""
    if not compact:
        spins_ui = """
    <div class="calc-presets" role="group" aria-label="回転数の目安">
      <button type="button" class="calc-btn" data-set-spins="800">800回転（約4時間）</button>
      <button type="button" class="calc-btn" data-set-spins="2000">2000回転（約10時間）</button>
    </div>"""
    return f"""
<section class="calc" id="profit-calc" aria-labelledby="profit-title">
  <div class="calc-head">
    <h2 id="profit-title">4パチ 交換率別の期待収支</h2>
    <p class="calc-formula" id="profit-formula"><code>差玉 = 回転数 × (1000÷貸出) × (1/ボーダー − 1/回転率)</code></p>
  </div>
  <div class="calc-grid calc-grid-store">
    <label class="calc-field">
      <span>店舗（任意）</span>
      <select id="profit-store">{"".join(store_options)}</select>
    </label>
    <label class="calc-field" id="profit-exchange-field">
      <span>この店の交換率 <small id="profit-exchange-hint" class="calc-hint" hidden></small></span>
      <select id="profit-exchange">
        <option value="40">40玉（2.5円）</option>
        <option value="33">33玉（約3.03円）</option>
        <option value="30">30玉（約3.33円）</option>
        <option value="28" selected>28玉（約3.57円）</option>
        <option value="25">25玉（4.0円・等価）</option>
      </select>
    </label>
    <label class="calc-field">
      <span>貸出価格</span>
      <select id="profit-lend">
        <option value="">未選択（貸玉4円・明記なし）</option>
        <option value="4">4.0円（100円/25玉）</option>
        <option value="4.3478">約4.35円（500円/115玉）</option>
      </select>
    </label>
  </div>
  <div class="calc-field calc-machine">
    <span>機種名</span>
    <div class="suggest" id="profit-suggest">
      <input id="profit-machine" type="search" inputmode="search" placeholder="鬼がかり、なのは、電音部…" autocomplete="off" spellcheck="false" aria-autocomplete="list" aria-controls="profit-suggest-list" aria-expanded="false">
      <ul id="profit-suggest-list" class="suggest-list" role="listbox" hidden></ul>
    </div>
    <p class="calc-picked" id="profit-picked" hidden></p>
    <p class="calc-guide" id="profit-guide" hidden></p>
  </div>
  <div class="calc-grid calc-grid-profit">
    <label class="calc-field">
      <span id="profit-border-label">等価ボーダー</span>
      <input id="profit-border" type="number" inputmode="decimal" step="0.1" min="1" placeholder="機種を選ぶか手入力" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>実測回転率（/1000円）</span>
      <input id="profit-rate" type="number" inputmode="decimal" step="0.1" min="1" placeholder="例 18.0" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>通常回転数</span>
      <div class="calc-row">
        <input id="profit-spins" type="number" inputmode="decimal" step="1" min="1" value="800" autocomplete="off">
        <button type="button" class="calc-btn" data-set-spins="800" title="800回転">800</button>
        <button type="button" class="calc-btn" data-set-spins="2000" title="2000回転">2000</button>
      </div>
    </label>
  </div>
  {spins_ui}
  <div class="calc-result" aria-live="polite">
    <div class="stat">
      <b id="profit-eq-border">—</b>
      <span id="profit-eq-border-label">選択交換のボーダー</span>
    </div>
    <div class="stat">
      <b id="profit-focus-balls">—</b>
      <span id="profit-focus-balls-label">選択交換の差玉</span>
    </div>
    <div class="stat">
      <b id="profit-focus-yen">—</b>
      <span id="profit-focus-yen-label">選択交換の収支円</span>
    </div>
  </div>
  <div class="table-wrap">
    <table class="profit-table" id="profit-table">
      <thead>
        <tr>
          <th>回転率</th>
          <th class="num" data-balls="40">2.5円<br><small>40玉</small></th>
          <th class="num" data-balls="33">3.0円<br><small>33玉</small></th>
          <th class="num" data-balls="30">3.3円<br><small>30玉</small></th>
          <th class="num" data-balls="28">3.5円<br><small>28玉</small></th>
          <th class="num" data-balls="25">4.0円<br><small>25玉</small></th>
        </tr>
      </thead>
      <tbody id="profit-body"></tbody>
    </table>
  </div>
  <p class="calc-caption" id="profit-caption">通常時の期待収支一覧（単位: 玉 / 下段は円）</p>
  {note}
</section>
<script>
(() => {{
  const MACHINES = {machines_json};
  const STORES = {stores_json};
  const borderEl = document.getElementById('profit-border');
  const rateEl = document.getElementById('profit-rate');
  const spinsEl = document.getElementById('profit-spins');
  const storeEl = document.getElementById('profit-store');
  const exchangeEl = document.getElementById('profit-exchange');
  const lendEl = document.getElementById('profit-lend');
  const machineEl = document.getElementById('profit-machine');
  const suggestRoot = document.getElementById('profit-suggest');
  const suggestList = document.getElementById('profit-suggest-list');
  const pickedEl = document.getElementById('profit-picked');
  const guideEl = document.getElementById('profit-guide');
  const body = document.getElementById('profit-body');
  const eqBorder = document.getElementById('profit-eq-border');
  const focusBalls = document.getElementById('profit-focus-balls');
  const focusYen = document.getElementById('profit-focus-yen');
  const focusBallsLabel = document.getElementById('profit-focus-balls-label');
  const focusYenLabel = document.getElementById('profit-focus-yen-label');
  const caption = document.getElementById('profit-caption');
  const formulaEl = document.getElementById('profit-formula');
  const table = document.getElementById('profit-table');
  const exchangeField = document.getElementById('profit-exchange-field');
  const exchangeHint = document.getElementById('profit-exchange-hint');
  if (!borderEl || !rateEl || !spinsEl || !body || !exchangeEl) return;

  const EXCHANGES = [
    {{ label: '2.5', balls: 40 }},
    {{ label: '3.0', balls: 33 }},
    {{ label: '3.3', balls: 30 }},
    {{ label: '3.5', balls: 28 }},
    {{ label: '4.0', balls: 25 }}
  ];
  const RATES = [16,17,18,19,20,21,22,23,24,25,26,27,28,29,30];
  let activeIndex = -1;
  let matches = [];
  let selectedMachine = null;
  const STORAGE_KEY = 'pachi-profit-exchange';
  const borderLabel = document.getElementById('profit-border-label');
  const eqBorderLabel = document.getElementById('profit-eq-border-label');


  const num = (el) => {{
    const v = el.value.trim();
    if (v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }};

  const yenOf = (balls) => 100 / balls;
  const selectedLend = () => {{
    if (!lendEl || lendEl.value === '') return null;
    const n = Number(lendEl.value);
    return Number.isFinite(n) && n > 0 ? n : null;
  }};
  const lendYenOrDefault = () => selectedLend() ?? 4;
  const lendIncluded = () => selectedLend() != null;
  const fmtBorder = (n) => {{
    if (!Number.isFinite(n)) return '—';
    return (Math.round(n * 10) / 10).toFixed(1);
  }};
  const rateLabel = (balls, lendYen) => {{
    if (balls === 25 && Math.abs(lendYen - 4) < 0.02) return '等価ボーダー';
    return `${{balls}}玉ボーダー`;
  }};
  const publishedPoints = (machine) => {{
    if (!machine) return [];
    const rows = [
      [25, machine.border],
      [28, machine.border_28],
      [30, machine.border_30],
      [33, machine.border_33],
      [40, machine.border_40]
    ];
    return rows
      .map(([balls, value]) => [balls, Number(value)])
      .filter(([, value]) => Number.isFinite(value) && value > 0)
      .sort((a, b) => a[0] - b[0]);
  }};
  const machineBaseBorder = (machine, balls) => {{
    const pts = publishedPoints(machine);
    if (!pts.length) return null;
    const exact = pts.find(([pointBalls]) => pointBalls === balls);
    if (exact) return exact[1];
    if (pts.length >= 2) {{
      let left = pts[0];
      let right = pts[pts.length - 1];
      if (balls < pts[0][0]) {{
        left = pts[0];
        right = pts[1];
      }} else if (balls > pts[pts.length - 1][0]) {{
        left = pts[pts.length - 2];
        right = pts[pts.length - 1];
      }} else {{
        for (let i = 0; i < pts.length - 1; i += 1) {{
          if (pts[i][0] <= balls && balls <= pts[i + 1][0]) {{
            left = pts[i];
            right = pts[i + 1];
            break;
          }}
        }}
      }}
      const span = right[0] - left[0];
      if (!span) return left[1];
      return left[1] + (right[1] - left[1]) * ((balls - left[0]) / span);
    }}
    const only = pts[0];
    return only[1] * Math.sqrt(yenOf(only[0]) / yenOf(balls));
  }};
  const borderAt = (borderEq, balls, lendYen, machine = selectedMachine) => {{
    let base = null;
    if (machine) base = machineBaseBorder(machine, balls);
    if (base == null && borderEq != null && borderEq > 0) {{
      base = borderEq * Math.sqrt(4 / yenOf(balls));
    }}
    if (base == null) return null;
    return base * Math.sqrt(lendYen / 4);
  }};
  const netBalls = (spins, rate, border, lendYen) =>
    spins * (1000 / lendYen) * (1 / border - 1 / rate);
  const lendLabelText = () => {{
    if (!lendEl || !lendEl.selectedOptions[0] || lendEl.value === '') return '';
    return lendEl.selectedOptions[0].textContent.trim();
  }};

  const fmtBalls = (n) => {{
    if (!Number.isFinite(n)) return '—';
    const rounded = Math.round(n);
    if (rounded > 0) return '+' + rounded.toLocaleString('ja-JP');
    return rounded.toLocaleString('ja-JP');
  }};
  const fmtYen = (n) => {{
    if (!Number.isFinite(n)) return '—';
    const rounded = Math.round(n);
    if (rounded > 0) return '+' + rounded.toLocaleString('ja-JP') + '円';
    return rounded.toLocaleString('ja-JP') + '円';
  }};
  const cellClass = (n) => (n > 0 ? 'pos' : n < 0 ? 'neg' : '');

  const normalize = (text) => (text || '').toLowerCase().replace(/\\s+/g, '');

  const filterMachines = (query) => {{
    const q = normalize(query);
    if (!q) return MACHINES.slice(0, 12);
    return MACHINES.filter((m) => normalize(m.find || m.name).includes(q)).slice(0, 12);
  }};

  const hideSuggest = () => {{
    if (!suggestList || !machineEl) return;
    suggestList.hidden = true;
    suggestList.innerHTML = '';
    machineEl.setAttribute('aria-expanded', 'false');
    activeIndex = -1;
    matches = [];
  }};

  const showSuggest = (items) => {{
    if (!suggestList || !machineEl) return;
    matches = items;
    activeIndex = items.length ? 0 : -1;
    suggestList.innerHTML = '';
    if (!items.length) {{
      hideSuggest();
      return;
    }}
    items.forEach((m, index) => {{
      const li = document.createElement('li');
      li.setAttribute('role', 'option');
      li.id = 'profit-opt-' + index;
      li.dataset.index = String(index);
      if (index === activeIndex) li.setAttribute('aria-selected', 'true');
      const shown = borderAt(Number(m.border), selectedBalls(), lendYenOrDefault(), m);
      const suggestBorder = shown != null ? fmtBorder(shown) : m.border;
      li.innerHTML = `<span class="suggest-name">${{m.name}}</span>`
        + `<span class="suggest-border">${{suggestBorder}}</span>`;
      li.addEventListener('mousedown', (event) => {{
        event.preventDefault();
        pickMachine(m);
      }});
      suggestList.appendChild(li);
    }});
    suggestList.hidden = false;
    machineEl.setAttribute('aria-expanded', 'true');
  }};

  const syncBorderField = () => {{
    const focus = selectedBalls();
    const lendYen = lendYenOrDefault();
    const label = rateLabel(focus, lendYen);
    if (borderLabel) borderLabel.textContent = selectedMachine ? label : '等価ボーダー';
    if (eqBorderLabel) eqBorderLabel.textContent = label;
    if (!selectedMachine) return;
    const shown = borderAt(Number(selectedMachine.border), focus, lendYen);
    if (shown != null) borderEl.value = fmtBorder(shown);
    if (pickedEl) {{
      const eq = borderAt(Number(selectedMachine.border), 25, 4);
      pickedEl.hidden = false;
      pickedEl.textContent = eq != null && Math.abs(shown - eq) >= 0.05
        ? `${{selectedMachine.name}} → ${{label}} ${{fmtBorder(shown)}}（等価 ${{fmtBorder(eq)}}）`
        : `${{selectedMachine.name}} → ${{label}} ${{fmtBorder(shown)}}`;
    }}
  }};

  const renderGuideLink = (machine) => {{
    if (!guideEl) return;
    guideEl.replaceChildren();
    if (!machine) {{
      guideEl.hidden = true;
      return;
    }}
    guideEl.hidden = false;
    const href = String(machine.guide || '').trim();
    if (href) {{
      const link = document.createElement('a');
      link.href = href;
      link.textContent = 'この機種の攻略を開く';
      guideEl.appendChild(link);
    }} else {{
      guideEl.textContent = 'この機種の攻略ページはありません';
    }}
  }};

  const pickMachine = (m) => {{
    if (!m) return;
    selectedMachine = m;
    if (machineEl) machineEl.value = m.name;
    hideSuggest();
    syncBorderField();
    renderGuideLink(m);
    render();
    rateEl.focus();
  }};

  const moveActive = (delta) => {{
    if (!matches.length || !suggestList) return;
    activeIndex = (activeIndex + delta + matches.length) % matches.length;
    [...suggestList.children].forEach((li, index) => {{
      if (index === activeIndex) li.setAttribute('aria-selected', 'true');
      else li.removeAttribute('aria-selected');
    }});
    const active = suggestList.children[activeIndex];
    if (active) active.scrollIntoView({{ block: 'nearest' }});
  }};

  const selectedBalls = () => {{
    const n = Number(exchangeEl.value);
    return Number.isFinite(n) ? n : 28;
  }};

  const markFocusColumn = () => {{
    if (!table) return;
    const balls = selectedBalls();
    table.querySelectorAll('[data-balls]').forEach((el) => {{
      el.classList.toggle('is-focus', Number(el.dataset.balls) === balls);
    }});
  }};

  const pulseExchangeField = () => {{
    if (!exchangeField) return;
    exchangeField.classList.remove('is-auto-flash');
    void exchangeField.offsetWidth;
    exchangeField.classList.add('is-auto-flash');
  }};

  const setExchangeHint = (storeName, balls) => {{
    if (!exchangeHint) return;
    if (!storeName) {{
      exchangeHint.hidden = true;
      exchangeHint.textContent = '';
      return;
    }}
    exchangeHint.hidden = false;
    exchangeHint.textContent = `← ${{storeName}} で ${{balls}}玉`;
  }};

  const render = () => {{
    const borderEq = num(borderEl);
    const rate = num(rateEl);
    const spins = num(spinsEl);
    const focus = selectedBalls();
    const focusYenValue = yenOf(focus);
    const lendYen = lendYenOrDefault();
    const withLend = lendIncluded();
    body.innerHTML = '';
    const focusBorder = borderAt(borderEq, focus, lendYen);
    if (eqBorder) eqBorder.textContent = focusBorder != null ? fmtBorder(focusBorder) : '—';
    if (focusBalls) focusBalls.textContent = '—';
    if (focusYen) focusYen.textContent = '—';
    if (focusBalls) focusBalls.parentElement.classList.remove('good', 'bad');
    if (focusYen) focusYen.parentElement.classList.remove('good', 'bad');
    if (focusBallsLabel) {{
      focusBallsLabel.textContent = withLend
        ? `${{focus}}玉の差玉（貸出価格込み）`
        : `${{focus}}玉の差玉`;
    }}
    if (focusYenLabel) {{
      focusYenLabel.textContent = withLend
        ? `${{focus}}玉の収支円（貸出価格込み）`
        : `${{focus}}玉の収支円`;
    }}
    if (formulaEl) {{
      const lendTxt = withLend ? lendYen.toFixed(2).replace(/\\.0+$/, '').replace(/(\\..*?)0+$/, '$1') : '4';
      formulaEl.innerHTML = withLend
        ? `<code>差玉 = 回転数 × (1000÷${{lendTxt}}) × (1/ボーダー − 1/回転率)</code> <strong>貸出価格込み</strong>`
        : `<code>差玉 = 回転数 × 250 × (1/ボーダー − 1/回転率)</code>`;
    }}
    markFocusColumn();

    if (focusBorder == null || focusBorder <= 0 || spins == null || spins <= 0) {{
      body.innerHTML = '<tr><td colspan="6">機種を選ぶかボーダーを入れると表が出ます。</td></tr>';
      return;
    }}
    if (caption) {{
      const hours = spins / 200;
      const storeName = storeEl && storeEl.value ? storeEl.value + '・' : '';
      const lendNote = withLend
        ? ` / 貸出価格込み（${{lendLabelText() || (lendYen + '円')}}）`
        : '';
      caption.textContent = `通常時 ${{spins}} 回転（約${{hours}}時間）の期待収支一覧（単位: 玉 / 下段は円） / 選択 ${{storeName}}${{focus}}玉${{lendNote}}`;
    }}

    if (rate != null && rate > 0) {{
      const borderFocus = focusBorder;
      const nFocus = netBalls(spins, rate, borderFocus, lendYen);
      const yFocus = nFocus * focusYenValue;
      if (focusBalls) {{
        focusBalls.textContent = fmtBalls(nFocus);
        focusBalls.parentElement.classList.toggle('good', nFocus > 0);
        focusBalls.parentElement.classList.toggle('bad', nFocus < 0);
      }}
      if (focusYen) {{
        focusYen.textContent = fmtYen(yFocus);
        focusYen.parentElement.classList.toggle('good', yFocus > 0);
        focusYen.parentElement.classList.toggle('bad', yFocus < 0);
      }}
    }}

    const highlight = rate != null && rate > 0 ? rate : null;
    const rows = [...RATES];
    if (highlight != null && !rows.some((r) => Math.abs(r - highlight) < 0.05)) {{
      rows.push(highlight);
      rows.sort((a, b) => a - b);
    }}

    let hitRow = null;
    for (const r of rows) {{
      const tr = document.createElement('tr');
      const isHit = highlight != null && Math.abs(r - highlight) < 0.05;
      if (isHit) {{
        tr.classList.add('is-rate-hit');
        tr.setAttribute('aria-current', 'true');
        hitRow = tr;
      }}
      const th = document.createElement('th');
      th.scope = 'row';
      const rateLabel = Number.isInteger(r) ? String(r) : r.toFixed(1);
      th.innerHTML = isHit
        ? `<span class="rate-hit-label">${{rateLabel}}</span><span class="rate-hit-badge">実測</span>`
        : rateLabel;
      tr.appendChild(th);
      for (const ex of EXCHANGES) {{
        const yen = yenOf(ex.balls);
        const border = borderAt(borderEq, ex.balls, lendYen);
        const ballsNet = border != null && border > 0 ? netBalls(spins, r, border, lendYen) : NaN;
        const yenNet = ballsNet * yen;
        const td = document.createElement('td');
        td.dataset.balls = String(ex.balls);
        td.className = `num ${{cellClass(ballsNet)}}`;
        if (ex.balls === focus) td.classList.add('is-focus');
        td.innerHTML = `<span class="profit-balls">${{fmtBalls(ballsNet)}}</span>`
          + `<span class="profit-yen">${{fmtYen(yenNet)}}</span>`;
        td.title = border == null
          ? 'ボーダーなし'
          : (withLend
            ? `ボーダー ${{border.toFixed(2)}} / 貸出価格込み ${{lendYen}}円`
            : `ボーダー ${{border.toFixed(2)}}`);
        tr.appendChild(td);
      }}
      body.appendChild(tr);
    }}
    // 実測行の強調のみ。回転率計算からの同期ではスクロールしない
  }};

  if (machineEl && suggestList) {{
    machineEl.addEventListener('input', () => {{
      selectedMachine = null;
      if (pickedEl) {{
        pickedEl.hidden = true;
        pickedEl.textContent = '';
      }}
      renderGuideLink(null);
      if (borderLabel) borderLabel.textContent = '等価ボーダー';
      showSuggest(filterMachines(machineEl.value));
    }});
    machineEl.addEventListener('focus', () => {{
      showSuggest(filterMachines(machineEl.value));
    }});
    machineEl.addEventListener('keydown', (event) => {{
      if (suggestList.hidden && (event.key === 'ArrowDown' || event.key === 'Enter')) {{
        showSuggest(filterMachines(machineEl.value));
      }}
      if (suggestList.hidden) return;
      if (event.key === 'ArrowDown') {{
        event.preventDefault();
        moveActive(1);
      }} else if (event.key === 'ArrowUp') {{
        event.preventDefault();
        moveActive(-1);
      }} else if (event.key === 'Enter') {{
        event.preventDefault();
        if (activeIndex >= 0) pickMachine(matches[activeIndex]);
      }} else if (event.key === 'Escape') {{
        hideSuggest();
      }}
    }});
    document.addEventListener('click', (event) => {{
      if (suggestRoot && !suggestRoot.contains(event.target)) hideSuggest();
    }});
  }}

  [borderEl, rateEl, spinsEl].forEach((el) => {{
    el.addEventListener('input', render);
    el.addEventListener('change', render);
  }});
  borderEl.addEventListener('input', () => {{
    selectedMachine = null;
    if (borderLabel) borderLabel.textContent = '等価ボーダー';
    if (pickedEl && !pickedEl.hidden) {{
      pickedEl.textContent = (pickedEl.textContent.split('→')[0] || '').trim()
        + (borderEl.value ? ` → 等価ボーダー ${{borderEl.value}}（手入力）` : '');
    }}
  }});
  document.querySelectorAll('#profit-calc [data-set-spins]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      spinsEl.value = btn.dataset.setSpins;
      spinsEl.focus();
      render();
    }});
  }});

  const persist = () => {{
    try {{
      localStorage.setItem(STORAGE_KEY, JSON.stringify({{
        store: storeEl ? storeEl.value : '',
        balls: exchangeEl.value,
        lend: lendEl ? lendEl.value : ''
      }}));
    }} catch (_) {{}}
  }};

  const applyStoreDefaults = ({{ pulse = false }} = {{}}) => {{
    if (!storeEl) return false;
    const opt = storeEl.selectedOptions[0];
    if (!opt || !opt.value) {{
      setExchangeHint('', null);
      return false;
    }}
    if (opt.dataset.balls) {{
      exchangeEl.value = opt.dataset.balls;
      setExchangeHint(opt.value, opt.dataset.balls);
      if (pulse) pulseExchangeField();
    }}
    if (lendEl && opt.dataset.lend) {{
      const lend = String(opt.dataset.lend);
      const match = [...lendEl.options].find((o) => {{
        if (!o.value) return false;
        return Math.abs(Number(o.value) - Number(lend)) < 0.01;
      }});
      if (match) lendEl.value = match.value;
      else {{
        // 店舗固有値が選択肢に無いときだけ一時 option を足す
        let custom = [...lendEl.options].find((o) => o.dataset.custom === '1');
        if (!custom) {{
          custom = document.createElement('option');
          custom.dataset.custom = '1';
          lendEl.appendChild(custom);
        }}
        custom.value = lend;
        custom.textContent = opt.dataset.lendLabel || (lend + '円');
        lendEl.value = lend;
      }}
    }}
    return true;
  }};

  if (storeEl) {{
    storeEl.addEventListener('change', () => {{
      // 店舗を選んだら必ずその店の交換率・貸出を反映（手入力の記憶より優先）
      applyStoreDefaults({{ pulse: true }});
      persist();
      syncBorderField();
      render();
    }});
  }}
  exchangeEl.addEventListener('change', () => {{
    // 手で交換率を変えたらヒントは残しつつ flash は消す
    if (exchangeField) exchangeField.classList.remove('is-auto-flash');
    if (storeEl && storeEl.value) setExchangeHint(storeEl.value, exchangeEl.value);
    else setExchangeHint('', null);
    persist();
    syncBorderField();
    render();
  }});
  if (lendEl) {{
    lendEl.addEventListener('change', () => {{
      persist();
      syncBorderField();
      render();
    }});
  }}

  try {{
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null');
    if (saved && saved.store && storeEl) {{
      const exists = [...storeEl.options].some((o) => o.value === saved.store);
      if (exists) storeEl.value = saved.store;
    }}
    if (storeEl && storeEl.value) {{
      // 店舗があるときは店舗の交換率を優先（古い localStorage の玉数で上書きしない）
      applyStoreDefaults();
    }} else if (saved && saved.balls) {{
      exchangeEl.value = String(saved.balls);
    }}
    if (saved && saved.lend != null && lendEl && !(storeEl && storeEl.value)) {{
      const existsLend = [...lendEl.options].some((o) => o.value === String(saved.lend));
      if (existsLend) lendEl.value = String(saved.lend);
    }}
  }} catch (_) {{}}

  syncBorderField();

  const calcInputs = ['calc-initial', 'calc-balls', 'calc-current']
    .map((id) => document.getElementById(id))
    .filter(Boolean);
  calcInputs.forEach((el) => el.addEventListener('input', () => {{
    const calcRate = document.getElementById('calc-rate');
    if (!calcRate) return;
    const text = calcRate.textContent.trim();
    const n = Number(text);
    if (Number.isFinite(n) && text !== '—') {{
      rateEl.value = String(n);
      render();
    }}
  }}));
  render();
}})();
</script>
"""


def slot_tools_markup(
    compact: bool = False,
    more_href: str = "",
    dest: Path | None = None,
) -> str:
    """スマスロ用。パチンコの玉計算とは入力も式も分ける。"""
    dest = dest if dest is not None else OUT / "index.html"
    machines = machines_with_guide_hrefs(load_slot_machines(), dest, slot=True)
    options = ['<option value="">機種を選ぶ（任意）</option>']
    for machine in machines:
        low = float(machine["low"])
        high = float(machine["high"])
        rank = int(machine["rank"])
        name = str(machine["name"])
        guide = str(machine.get("guide") or "")
        label = f"{rank}. {name}（{low:g}〜{high:g}%）" if rank < 99 else name
        options.append(
            f'<option value="{escape(name)}" data-low="{low}" data-high="{high}" '
            f'data-guide="{escape(guide, quote=True)}">'
            f"{escape(label)}</option>"
        )
    extra = ""
    if not compact:
        extra = """
<section class="calc" id="slot-ev" aria-labelledby="slot-ev-title">
  <div class="calc-head">
    <h2 id="slot-ev-title">期待差枚</h2>
    <p class="calc-formula"><code>期待差枚 = ゲーム数 × 掛け枚数 × (機械割 − 1)</code></p>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>ゲーム数</span>
      <input id="slot-games" type="number" inputmode="numeric" step="1" min="0" placeholder="例 500" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>機械割（%）</span>
      <input id="slot-payout" type="number" inputmode="decimal" step="0.1" min="0" placeholder="例 110" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>掛け枚数</span>
      <input id="slot-bet" type="number" inputmode="decimal" step="0.1" min="0.1" value="3" autocomplete="off">
    </label>
  </div>
  <div class="calc-result" aria-live="polite">
    <div class="stat"><b id="slot-ev-medals">—</b><span>期待差枚</span></div>
    <div class="stat"><b id="slot-ev-invest">—</b><span>投入額</span></div>
    <div class="stat"><b id="slot-ev-net">—</b><span>期待収支</span></div>
  </div>
  <p class="calc-note">投入額はゲーム数×掛け枚数×貸出円。期待収支は、戻る枚数を交換単価で現金にして投入額を引いた値。ゾーンやモードは入っていない。</p>
</section>
<section class="calc" id="slot-ceiling" aria-labelledby="slot-ceiling-title">
  <div class="calc-head">
    <h2 id="slot-ceiling-title">天井までの投資</h2>
    <p class="calc-formula"><code>残りゲーム × 掛け枚数 × 貸出円</code></p>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>いまのゲーム数</span>
      <input id="slot-now" type="number" inputmode="numeric" step="1" min="0" placeholder="例 400" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>天井ゲーム数</span>
      <input id="slot-ceil" type="number" inputmode="numeric" step="1" min="0" placeholder="例 600" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>天井時の枚数（任意）</span>
      <input id="slot-ceil-medals" type="number" inputmode="numeric" step="1" min="0" placeholder="例 300" autocomplete="off">
    </label>
  </div>
  <div class="calc-result" aria-live="polite">
    <div class="stat"><b id="slot-remain">—</b><span>残りゲーム</span></div>
    <div class="stat"><b id="slot-ceil-invest">—</b><span>到達までの投入上限</span></div>
    <div class="stat"><b id="slot-ceil-net">—</b><span>途中当選0の収支</span></div>
  </div>
  <p class="calc-note">途中でCZやボーナスに当たる分は含まない。天井時の枚数を空にすると、到達までに減る現金の上限だけを出す。掛け枚数は期待差枚の欄（無ければ3枚）。</p>
</section>
"""
    more = ""
    if compact and more_href:
        more = f'<p class="calc-more"><a href="{more_href}">期待差枚と天井までの投資</a></p>'
    return f"""
<div id="slot-tools">
<section class="calc" id="slot-rate" aria-labelledby="slot-rate-title">
  <div class="calc-head">
    <h2 id="slot-rate-title">貸出と交換</h2>
    <p class="calc-formula"><code>ボーダー(%) = 貸出円/枚 × 100円あたりの交換枚数</code></p>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>貸出（円/枚）</span>
      <input id="slot-lend" type="number" inputmode="decimal" step="0.1" min="0.1" value="20" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>交換（枚/100円）</span>
      <input id="slot-ex" type="number" inputmode="decimal" step="0.1" min="0.1" value="5.6" autocomplete="off">
    </label>
    <div class="calc-field">
      <span>クイック</span>
      <div class="calc-row">
        <button type="button" class="calc-btn" data-slot-ex="5">5.0（UNO）</button>
        <button type="button" class="calc-btn" data-slot-ex="5.2">5.2（町田）</button>
        <button type="button" class="calc-btn" data-slot-ex="5.5">5.5枚</button>
        <button type="button" class="calc-btn" data-slot-ex="5.6">5.6枚</button>
        <button type="button" class="calc-btn" data-slot-ex="6">6.0枚</button>
      </div>
    </div>
  </div>
  <div class="calc-result" aria-live="polite">
    <div class="stat"><b id="slot-yen">—</b><span>1枚の交換価値</span></div>
    <div class="stat"><b id="slot-border">—</b><span>ボーダー機械割</span></div>
  </div>
</section>
<section class="calc" id="slot-cash" aria-labelledby="slot-cash-title">
  <div class="calc-head">
    <h2 id="slot-cash-title">枚数の換金</h2>
    <p class="calc-formula"><code>換金額 = 枚数 × (100 ÷ 交換枚数)</code></p>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>枚数</span>
      <input id="slot-medals" type="number" inputmode="numeric" step="1" min="0" placeholder="例 5000" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>投資額（任意・円）</span>
      <input id="slot-invest" type="number" inputmode="numeric" step="100" min="0" placeholder="例 10000" autocomplete="off">
    </label>
  </div>
  <div class="calc-result" aria-live="polite">
    <div class="stat"><b id="slot-cash-total">—</b><span>換金額</span></div>
    <div class="stat"><b id="slot-cash-net">—</b><span>収支（換金−投資）</span></div>
  </div>
  <p class="calc-note">上の交換枚数を使う。パチンコの円/発とは別の入力。</p>
</section>
<section class="calc" id="slot-border-machine" aria-labelledby="slot-border-title">
  <div class="calc-head">
    <h2 id="slot-border-title">機種の機械割とボーダー</h2>
    <p class="calc-formula">公表の最低〜最高が、いまの交換でボーダーを超えるか</p>
  </div>
  <div class="calc-grid">
    <label class="calc-field">
      <span>機種（任意）</span>
      <select id="slot-machine">{"".join(options)}</select>
    </label>
    <label class="calc-field">
      <span>機械割 最低（%）</span>
      <input id="slot-low" type="number" inputmode="decimal" step="0.1" min="0" placeholder="例 97.5" autocomplete="off">
    </label>
    <label class="calc-field">
      <span>機械割 最高（%）</span>
      <input id="slot-high" type="number" inputmode="decimal" step="0.1" min="0" placeholder="例 114.9" autocomplete="off">
    </label>
  </div>
  <p class="calc-note" id="slot-border-note">機種を選ぶと公表幅が入る。幅のどこが何設定かは入っていない。</p>
  <p class="calc-guide" id="slot-guide" hidden></p>
</section>
{extra}
{more}
</div>
<script>
(() => {{
  const lendEl = document.getElementById('slot-lend');
  const exEl = document.getElementById('slot-ex');
  const medalsEl = document.getElementById('slot-medals');
  const investEl = document.getElementById('slot-invest');
  const machineEl = document.getElementById('slot-machine');
  const lowEl = document.getElementById('slot-low');
  const highEl = document.getElementById('slot-high');
  const noteEl = document.getElementById('slot-border-note');
  const slotGuideEl = document.getElementById('slot-guide');
  const gamesEl = document.getElementById('slot-games');
  const payoutEl = document.getElementById('slot-payout');
  const betEl = document.getElementById('slot-bet');
  const nowEl = document.getElementById('slot-now');
  const ceilEl = document.getElementById('slot-ceil');
  const ceilMedalsEl = document.getElementById('slot-ceil-medals');
  if (!lendEl || !exEl) return;

  const num = (el) => {{
    if (!el) return null;
    const v = String(el.value || '').trim();
    if (v === '') return null;
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }};
  const yen = (n) => Number.isFinite(n) ? Math.round(n).toLocaleString('ja-JP') + '円' : '—';
  const signed = (n) => {{
    if (!Number.isFinite(n)) return '—';
    const r = Math.round(n);
    const body = Math.abs(r).toLocaleString('ja-JP') + '円';
    if (r > 0) return '+' + body;
    if (r < 0) return '-' + body;
    return body;
  }};
  const medalsText = (n) => Number.isFinite(n) ? (Math.round(n * 10) / 10).toLocaleString('ja-JP') + '枚' : '—';
  const pct = (n) => Number.isFinite(n) ? (Math.round(n * 10) / 10).toLocaleString('ja-JP') + '%' : '—';
  const setText = (id, value) => {{
    const el = document.getElementById(id);
    if (el) el.textContent = value;
  }};

  const yenPerMedal = () => {{
    const ex = num(exEl);
    if (ex == null || ex <= 0) return null;
    return 100 / ex;
  }};
  const lend = () => {{
    const v = num(lendEl);
    return v != null && v > 0 ? v : null;
  }};
  const border = () => {{
    const y = yenPerMedal();
    const l = lend();
    if (y == null || l == null) return null;
    return (l / y) * 100;
  }};
  const bet = () => {{
    const v = num(betEl);
    return v != null && v > 0 ? v : 3;
  }};

  const judge = (rate, line) => {{
    if (rate == null || line == null) return '';
    if (rate > line) return 'ボーダー超え';
    if (rate === line) return 'ボーダーと同じ';
    return 'ボーダー未満';
  }};

  const render = () => {{
    const y = yenPerMedal();
    const line = border();
    setText('slot-yen', y == null ? '—' : (Math.round(y * 100) / 100).toLocaleString('ja-JP') + '円');
    setText('slot-border', pct(line));

    const medals = num(medalsEl);
    const invest = num(investEl);
    const cash = medals != null && y != null ? medals * y : null;
    setText('slot-cash-total', yen(cash));
    setText('slot-cash-net', invest == null || cash == null ? '—' : signed(cash - invest));

    const low = num(lowEl);
    const high = num(highEl);
    if (noteEl) {{
      if (line == null || (low == null && high == null)) {{
        noteEl.textContent = '機種を選ぶと公表幅が入る。幅のどこが何設定かは入っていない。';
      }} else {{
        const parts = [];
        if (low != null) parts.push('最低 ' + pct(low) + ' は' + judge(low, line));
        if (high != null) parts.push('最高 ' + pct(high) + ' は' + judge(high, line));
        parts.push('何設定が何%かはこの幅だけでは分からない。');
        noteEl.textContent = parts.join('。').replace('。。', '。');
      }}
    }}

    const games = num(gamesEl);
    const payout = num(payoutEl);
    const b = bet();
    const l = lend();
    if (games != null && payout != null && l != null && y != null && b > 0) {{
      const inMedals = games * b;
      const outMedals = inMedals * (payout / 100);
      setText('slot-ev-medals', medalsText(outMedals - inMedals));
      setText('slot-ev-invest', yen(inMedals * l));
      setText('slot-ev-net', signed(outMedals * y - inMedals * l));
    }} else {{
      setText('slot-ev-medals', '—');
      setText('slot-ev-invest', '—');
      setText('slot-ev-net', '—');
    }}

    const now = num(nowEl);
    const ceil = num(ceilEl);
    const remain = now != null && ceil != null ? ceil - now : null;
    setText('slot-remain', remain == null ? '—' : Math.max(0, Math.round(remain)).toLocaleString('ja-JP') + 'G');
    if (remain != null && remain > 0 && l != null) {{
      const cap = remain * b * l;
      setText('slot-ceil-invest', yen(cap));
      const bonus = num(ceilMedalsEl);
      setText('slot-ceil-net', bonus == null || y == null ? '—' : signed(bonus * y - cap));
    }} else if (remain != null && remain <= 0) {{
      setText('slot-ceil-invest', '天井到達済み');
      setText('slot-ceil-net', '—');
    }} else {{
      setText('slot-ceil-invest', '—');
      setText('slot-ceil-net', '—');
    }}
  }};

  const renderSlotGuide = (opt) => {{
    if (!slotGuideEl) return;
    slotGuideEl.replaceChildren();
    if (!opt || !opt.value) {{
      slotGuideEl.hidden = true;
      return;
    }}
    slotGuideEl.hidden = false;
    const href = String(opt.dataset.guide || '').trim();
    if (href) {{
      const link = document.createElement('a');
      link.href = href;
      link.textContent = 'この機種の攻略を開く';
      slotGuideEl.appendChild(link);
    }} else {{
      slotGuideEl.textContent = 'この機種の攻略ページはありません';
    }}
  }};

  if (machineEl) {{
    machineEl.addEventListener('change', () => {{
      const opt = machineEl.selectedOptions[0];
      renderSlotGuide(opt);
      if (!opt || !opt.value) return;
      if (lowEl && opt.dataset.low) lowEl.value = opt.dataset.low;
      if (highEl && opt.dataset.high) highEl.value = opt.dataset.high;
      if (payoutEl && opt.dataset.high && payoutEl.value.trim() === '') {{
        payoutEl.value = opt.dataset.high;
      }}
      render();
    }});
  }}
  document.querySelectorAll('[data-slot-ex]').forEach((btn) => {{
    btn.addEventListener('click', () => {{
      exEl.value = btn.dataset.slotEx;
      render();
    }});
  }});
  [lendEl, exEl, medalsEl, investEl, lowEl, highEl, gamesEl, payoutEl, betEl, nowEl, ceilEl, ceilMedalsEl]
    .filter(Boolean)
    .forEach((el) => el.addEventListener('input', render));
  render();
}})();
</script>
"""


def build_tools_page(
    machines: list[dict[str, object]] | None = None,
    stores: list[dict[str, object]] | None = None,
) -> Path:
    """tools/ 直下を index にし、/tools/ が 404 にならないようにする。"""
    machines = machines if machines is not None else load_machine_borders()
    stores = stores if stores is not None else load_store_exchanges()
    dest = OUT / "tools" / "index.html"
    page = shell(
        dest,
        "計算ツール",
        crumb(dest, [("Top", OUT / "index.html", ""), ("計算ツール", None)]),
        f"""
<h1>計算ツール</h1>
<p class="intro">パチンコは換金額・回転率・交換率ごとの期待収支。スマスロは枚数の換金・機械割のボーダー・期待差枚・天井までの投資。入力は分けています。</p>
<h2 id="pachinko-tools">パチンコ</h2>
{cashout_markup(stores, compact=False)}
{rotation_calc_markup(compact=False)}
{exchange_profit_markup(machines, stores, compact=False, dest=dest)}
<h2>スマスロ</h2>
<p class="intro">20円貸し・5.6枚交換が初期値。機種の機械割は公表の最低〜最高で、設定ごとの表ではありません。</p>
{slot_tools_markup(compact=False, dest=dest)}
""",
        wide=True,
    )
    write(dest, page)

    # 旧URL（tools/回転率.html）からの誘導
    legacy = OUT / "tools" / "回転率.html"
    write(
        legacy,
        """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url=./">
<link rel="canonical" href="./">
<title>計算ツール</title>
</head>
<body>
<p><a href="./">計算ツールへ</a></p>
</body>
</html>
""",
    )
    return dest


def _child_page_label(name: str) -> str:
    return name.replace("_", " ").strip() or name


_SKIP_SIDE_NAMES = {
    ".git",
    ".github",
    ".cursor",
    ".cache",
    ".venv",
    "__pycache__",
    "docs",
    "templates",
    "tools",
    "店舗画像",
    "node_modules",
}
_TOP_SIDE_DIRS = {
    "tools",
    "店舗",
    "プレイ結果",
    "店舗別収支",
    "攻略情報",
    "解説",
}
_TOP_SIDE_FILES = {
    "店舗一覧.html",
}


def discover_child_pages(from_file: Path) -> list[tuple[str, Path]]:
    """現在ページの下層（同じフォルダの子ページ／サブディレクトリ）を列挙する。"""
    out_dir = from_file.parent
    items: list[tuple[str, Path]] = []
    seen: set[Path] = set()

    def add(label: str, path: Path) -> None:
        if ".local" in path.name or path.name.startswith("."):
            return
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen or path == from_file:
            return
        seen.add(key)
        items.append((_child_page_label(label), path))

    try:
        rel = from_file.relative_to(OUT)
    except ValueError:
        rel = None

    if rel is not None and rel.parts and rel.parts[0] == "スマスロ":
        add("一覧", OUT / "スマスロ" / "index.html")
        if SLOT_DIR.is_dir():
            for md in sorted(SLOT_DIR.glob("*.md")):
                if md.stem == "index":
                    continue
                add(md.stem, OUT / "スマスロ" / f"{site_name(md.stem)}.html")
        if len(items) > 80:
            return []
        return items

    # トップは公開セクションだけ（リポジトリ直下の md/tools は出さない）
    if from_file == OUT / "index.html":
        for name in sorted(_TOP_SIDE_FILES):
            path = OUT / name
            if path.exists():
                add(path.stem, path)
        named: list[Path] = []
        dated: list[Path] = []
        for sub in OUT.iterdir():
            if not sub.is_dir() or sub.name.startswith("."):
                continue
            if DATE_RE.fullmatch(sub.name):
                dated.append(sub)
            elif sub.name in _TOP_SIDE_DIRS:
                named.append(sub)
        # 日付フォルダは新しいものが上（Pages 全体で統一）
        for sub in [*sorted(named, key=lambda path: path.name), *sorted(dated, key=lambda path: path.name, reverse=True)]:
            if (sub / "index.html").exists():
                add(sub.name, sub / "index.html")
            elif sub.name == "解説":
                htmls = sorted(sub.glob("*.html"))
                if len(htmls) == 1:
                    add(htmls[0].stem, htmls[0])
        return items

    src_dir: Path | None = None
    if rel is not None and len(rel.parts) > 1:
        src_dir = ROOT.joinpath(*rel.parts[:-1])
        # docs 配下の専用ツリー（店舗/・攻略情報/ など）は OUT 側だけ見る
        if rel.parts[0] in {"店舗", "tools", "プレイ結果", "店舗別収支", "攻略情報", "解説", "スマスロ"}:
            src_dir = None

    if from_file.name == "index.html":
        if src_dir and src_dir.is_dir():
            for md in sorted(src_dir.glob("*.md")):
                if ".local" in md.name:
                    continue
                add(md.stem, out_dir / f"{md.stem}.html")
            for csv_path in sorted(src_dir.glob("*.csv")):
                if csv_path.stem in {"実測回転"}:
                    continue
                add(csv_path.stem, out_dir / f"{csv_path.stem}.html")
            for sub in sorted(src_dir.iterdir()):
                if not sub.is_dir() or sub.name.startswith(".") or sub.name in _SKIP_SIDE_NAMES:
                    continue
                if any(sub.iterdir()):
                    add(sub.name, out_dir / sub.name / "index.html")
        if out_dir.is_dir():
            for html in sorted(out_dir.glob("*.html")):
                if html.name == "index.html" or ".local" in html.name:
                    continue
                add(html.stem, html)
            for sub in sorted(out_dir.iterdir()):
                if sub.is_dir() and sub.name not in _SKIP_SIDE_NAMES and (sub / "index.html").exists():
                    add(sub.name, sub / "index.html")
    else:
        # foo.html → foo/ 以下が下層
        child_dir = out_dir / from_file.stem
        src_child = (src_dir / from_file.stem) if src_dir else None
        if src_child and src_child.is_dir():
            for md in sorted(src_child.glob("*.md")):
                if ".local" in md.name:
                    continue
                add(md.stem, child_dir / f"{md.stem}.html")
            for csv_path in sorted(src_child.glob("*.csv")):
                if csv_path.stem in {"実測回転"}:
                    continue
                add(csv_path.stem, child_dir / f"{csv_path.stem}.html")
            for sub in sorted(src_child.iterdir()):
                if sub.is_dir() and any(sub.iterdir()):
                    add(sub.name, child_dir / sub.name / "index.html")
        if child_dir.is_dir():
            for html in sorted(child_dir.glob("*.html")):
                label = child_dir.name if html.name == "index.html" else html.stem
                add(label, html)
            for sub in sorted(child_dir.iterdir()):
                if sub.is_dir() and (sub / "index.html").exists():
                    add(sub.name, sub / "index.html")

    # 多すぎる一覧（攻略・スペック全件など）はサイドに出さない
    if len(items) > 80:
        return []
    return items


def _side_link_html(from_file: Path, label: str, path: Path) -> tuple[str, bool]:
    current = False
    attrs = ""
    try:
        if path.resolve() == from_file.resolve():
            current = True
            attrs = ' aria-current="page" class="is-current"'
    except OSError:
        pass
    return f'<a href="{href(from_file, path)}"{attrs}>{escape(label)}</a>', current


def sidemenu_html(from_file: Path) -> str:
    children = discover_child_pages(from_file)
    links: list[str] = []
    if from_file == OUT / "index.html":
        # 専用 index が無い主要セクションはページ内アンカーへ
        for label, anchor in (
            ("店舗", "#stores"),
            ("解説", "#explain"),
            ("攻略情報", "#guide"),
            ("スマスロ", "#slot"),
        ):
            links.append(f'<a href="{anchor}">{escape(label)}</a>')

    # 日付リンクは直近3件を展開、それ以前は折りたたみ（現在ページが中なら開く）
    recent_dates = 3
    date_links: list[tuple[str, bool]] = []
    for label, path in children:
        html, is_current = _side_link_html(from_file, label, path)
        if DATE_RE.fullmatch(label):
            date_links.append((html, is_current))
        else:
            links.append(html)

    if date_links:
        shown = date_links[:recent_dates]
        older = date_links[recent_dates:]
        links.extend(html for html, _ in shown)
        if older:
            older_open = any(is_current for _, is_current in older)
            open_attr = " open" if older_open else ""
            older_html = "".join(html for html, _ in older)
            links.append(
                f'<details class="side-older-dates"{open_attr}>'
                f"<summary>以前の日付（{len(older)}）</summary>"
                f'<div class="side-older-dates-list">{older_html}</div>'
                f"</details>"
            )

    if not links:
        return ""
    parent_link = ""
    parent = _sidemenu_parent_index(from_file)
    if parent is not None:
        parent_link = (
            f'<a class="side-parent" href="{href(from_file, parent)}">上の階層</a>'
        )
    return f"""
<aside class="sidemenu" aria-label="下層ページ">
  <details open>
    <summary>下層ページ</summary>
    <nav>
      {parent_link}
      {"".join(links)}
    </nav>
  </details>
</aside>"""


def _sidemenu_parent_index(from_file: Path) -> Path | None:
    """存在する親 index.html を返す。台データ直下は店舗ハブを優先。"""
    try:
        rel = from_file.resolve().relative_to(OUT.resolve())
    except ValueError:
        rel = Path()
    parts = rel.parts
    skip_roots = {
        "店舗", "攻略情報", "解説", "スマスロ", "プレイ結果", "店舗別収支", "tools", "images",
    }
    if parts and parts[0] not in skip_roots and not DATE_RE.fullmatch(parts[0]):
        hub = OUT / "店舗" / parts[0] / "index.html"
        if hub.is_file():
            # 機種・台ページなど、店舗フォルダ直下の index が無いとき
            if from_file.name != "index.html":
                sibling = from_file.parent / "index.html"
                if not sibling.is_file():
                    return hub
            elif from_file.parent != OUT / parts[0]:
                store_root_index = OUT / parts[0] / "index.html"
                if not store_root_index.is_file():
                    return hub

    if from_file.name != "index.html":
        start = from_file.parent
        direct = start / "index.html"
        if direct.is_file():
            return direct
    else:
        start = from_file.parent.parent

    cur = start
    out_res = OUT.resolve()
    while True:
        cand = cur / "index.html"
        if cand.is_file():
            return cand
        if cur.resolve() == out_res or cur.parent == cur:
            top = OUT / "index.html"
            return top if top.is_file() else None
        cur = cur.parent


def shell(from_file: Path, title: str, crumb: str, body: str, wide: bool = False) -> str:
    items = [
        ("Top", OUT / "index.html", ""),
        ("ツール", OUT / "index.html", "#tools"),
        ("店舗", OUT / "index.html", "#stores"),
        ("日付", OUT / "index.html", "#dates"),
        ("結果", OUT / "プレイ結果" / "index.html", ""),
        ("店別", OUT / "店舗別収支" / "index.html", ""),
        ("攻略", OUT / "index.html", "#guide"),
        ("スマスロ", OUT / "index.html", "#slot"),
        ("指示", OUT / "解説" / "指示一覧.html", ""),
    ]
    nav = "".join(
        f'<a href="{href(from_file, path, anchor)}">{label}</a>'
        for label, path, anchor in items
    )
    css = href(from_file, OUT / "style.css")
    wide_class = " wide" if wide else ""
    crumb_html = f'\n  <p class="crumb">{crumb}</p>' if crumb.strip() else ""
    side = sidemenu_html(from_file)
    has_side = " has-sidemenu" if side else ""
    main_inner = f"""{crumb_html}
  {body}"""
    if side:
        layout = f"""
<div class="layout">
{side}
<main>
{main_inner}
</main>
</div>"""
    else:
        layout = f"""
<main>
{main_inner}
</main>"""
    updated = (
        f'<time class="updated-at" datetime="{escape(PAGES_BUILT_AT)}">'
        f"最終更新 {escape(PAGES_BUILT_AT)}（JST）"
        f"</time>"
    )
    return f"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<link rel="stylesheet" href="{css}">
</head>
<body class="{wide_class.strip()}{has_side}">
<header class="top">
  <a class="brand" href="{href(from_file, OUT / 'index.html')}">wop</a>
  <nav>{nav}</nav>
  {updated}
</header>
{layout}
{table_sort_script()}
</body>
</html>
"""


def crumb(from_file: Path, parts: list[tuple]) -> str:
    bits = []
    for part in parts:
        label, path = part[0], part[1]
        anchor = part[2] if len(part) > 2 else ""
        if path is None:
            bits.append(escape(label))
        else:
            bits.append(f'<a href="{href(from_file, path, anchor)}">{escape(label)}</a>')
    return " / ".join(bits)


def decorate_tables(fragment: str) -> str:
    def row(match: re.Match[str]) -> str:
        inner = match.group(1)
        today = False

        def cell(cell_match: re.Match[str]) -> str:
            nonlocal today
            content = cell_match.group(1)
            text = unescape(re.sub(r"<[^>]+>", "", content)).strip()
            classes = []
            if text == "当日":
                classes.append("today")
                today = True
            if text.startswith(("+", "＋")):
                classes.append("pos")
            elif text.startswith(("−", "-", "－")):
                classes.append("neg")
            if text.startswith("否"):
                classes.append("no")
            if re.fullmatch(r"[+＋−\-－]?[\d,]+(\.\d+)?(円(/千円|/朝)?)?", text):
                classes.append("num")
            if not classes:
                return cell_match.group(0)
            return f'<td class="{" ".join(classes)}">{content}</td>'

        inner = re.sub(r"<td>(.*?)</td>", cell, inner, flags=re.S)
        if today:
            return f'<tr class="is-today">{inner}</tr>'
        return f"<tr>{inner}</tr>"

    return re.sub(r"<tr>(.*?)</tr>", row, fragment, flags=re.S)


_UNIT_VALUE_SUFFIX = re.compile(r"^(回転|回|%|％|個|玉|発|円|連)")


def _unit_link_allowed(text: str, start: int, end: int) -> bool:
    """台番号として書いた数字だけリンクする。小数・回転・出玉・確率は対象外。"""
    before = text[:start]
    after = text[end:]
    if before.endswith(".") or after.startswith("."):
        return False
    if _UNIT_VALUE_SUFFIX.match(after):
        return False
    if before.endswith("/") or before.upper().endswith("ST"):
        return False
    return True


def link_units(fragment: str, mapping: dict[str, str]) -> str:
    if not mapping:
        return fragment
    pattern = re.compile(r"(?<!\d)(" + "|".join(sorted(mapping, key=len, reverse=True)) + r")(?!\d)")
    parts = re.split(r"(<[^>]+>)", fragment)

    def replace_in(text: str):
        def replace(match: re.Match[str]) -> str:
            number = match.group(1)
            if not _unit_link_allowed(text, match.start(), match.end()):
                return number
            return f'<a class="unit-link" href="{escape(mapping[number], quote=True)}">{number}</a>'

        return pattern.sub(replace, text)

    output = []
    for part in parts:
        if part.startswith("<"):
            output.append(part)
        else:
            output.append(replace_in(part))
    return "".join(output)


_MACHINE_PREFIX_RE = re.compile(
    r"^(?:デカスタ|デジハネ|スマパチ|PF\.?|PA|P|eF\.?|e)\s*",
    re.IGNORECASE,
)


_GENERIC_MACHINE_LABELS = {
    "climax",
    "クライマックス",
    "紅丸",
    "紅丸ver",
    "ver",
    "light",
    "premium",
}


def strip_machine_prefix(name: str) -> str:
    text = unicodedata.normalize("NFKC", name or "").strip()
    for _ in range(3):
        nxt = re.sub(r"^【[^】]*】\s*", "", text)
        nxt = _MACHINE_PREFIX_RE.sub("", nxt).strip()
        if nxt == text:
            break
        text = nxt
    return text or (name or "").strip()


def canon_machine_key(name: str) -> str:
    """全角コロン等を吸収した機種キー。"""
    text = unicodedata.normalize("NFKC", name or "")
    text = re.sub(r"[:：]", ":", text)
    return site_name(text).casefold()


def machine_label_variants(name: str) -> list[str]:
    """分析文中に出やすい機種名バリエーション。"""
    raw = unicodedata.normalize("NFKC", name or "").strip()
    raw = re.sub(r"[:：]", ":", raw)
    if not raw:
        return []
    labels: list[str] = []

    def add(value: str) -> None:
        text = unicodedata.normalize("NFKC", value or "").strip()
        text = re.sub(r"[:：]", ":", text)
        if not text or len(text) < 2:
            return
        if text.casefold() in _GENERIC_MACHINE_LABELS:
            return
        # 年号・台番号・数値だけの誤リンクを防ぐ
        if re.fullmatch(r"\d{2,4}", text):
            return
        labels.append(text)

    def drip(value: str) -> None:
        add(value)
        no_ver = re.sub(r"\s*ver\.?$", "", value, flags=re.I).strip()
        add(no_ver)
        for src, dst in (("クライマックス", "CLIMAX"), ("CLIMAX", "クライマックス")):
            if src in value:
                add(value.replace(src, dst))
                add(no_ver.replace(src, dst))
        for prefix in ("機動戦士", "フィーバー", "ドラムde", "AC"):
            if value.startswith(prefix):
                rest = value[len(prefix) :].strip()
                add(rest)
                rest_nv = no_ver[len(prefix) :].strip() if no_ver.startswith(prefix) else no_ver
                add(rest_nv)
                for src, dst in (("クライマックス", "CLIMAX"), ("CLIMAX", "クライマックス")):
                    if src in rest:
                        add(rest.replace(src, dst))
                    if src in rest_nv:
                        add(rest_nv.replace(src, dst))

    add(raw)
    add(site_name(raw))
    stripped = strip_machine_prefix(raw)
    drip(stripped)
    # 先頭の短い識別子（牙狼12 / 華牌RR）
    head = re.match(r"^([^\s・/／]{2,}?\d+[A-Za-z]*)", stripped)
    if head:
        add(head.group(1))
    head2 = re.match(r"^([^\s・/／]*[A-Za-z]{2,}[^\s・/／]*)", stripped)
    if head2 and len(head2.group(1)) >= 4:
        add(head2.group(1))
    # 末尾の特徴語（鬼がかり2）。汎用語だけの尾は捨てる
    tail = re.search(r"([^\s・/／]{2,}(?:\d+)?(?:ver)?)$", stripped, re.I)
    if tail and tail.group(1).casefold() not in _GENERIC_MACHINE_LABELS:
        piece = tail.group(1)
        if len(piece) >= 4 or re.search(r"\d", piece):
            drip(piece)
    # 「の〜」を落とした短縮（ひきこまり吸血姫）
    if "の" in stripped and len(stripped) >= 6:
        add(stripped.rsplit("の", 1)[0])
    # エイリアス＋識別子（リコリコM3 など）
    token = re.search(r"(M\d+|\d{2,}|4500|319)", stripped)
    suffix = token.group(1) if token else ""
    for key, extras in ALIASES:
        if key not in raw and not any(extra in raw for extra in extras):
            continue
        for extra in extras:
            add(extra)
            if suffix and not extra.endswith(suffix):
                add(f"{extra}{suffix}")
                add(f"{extra} {suffix}")
    return list(dict.fromkeys(labels))


def build_machine_guide_map(
    dest: Path, guides: dict[str, Path], source_dir: Path | None = None
) -> dict[str, str]:
    """表示名 → 攻略HTML相対パス。同一機種の表記ゆれは1本にまとめる。"""
    # canon → 代表ガイドキー
    canon_to_key: dict[str, str] = {}
    for key in guides:
        canon = canon_machine_key(key)
        # 短いキー（ASCII寄り）や先勝ちで安定化
        prev = canon_to_key.get(canon)
        if prev is None or len(key) < len(prev):
            canon_to_key[canon] = key

    owners: dict[str, set[str]] = {}
    guide_dir = source_dir or (_paths.guides_dir())
    for md in sorted(guide_dir.glob("*.md")) if guide_dir.is_dir() else []:
        key = site_name(md.stem)
        if key not in guides:
            continue
        rep = canon_to_key.get(canon_machine_key(key), key)
        title = title_of(md.read_text(encoding="utf-8"), md.stem)
        for label in machine_label_variants(md.stem) + machine_label_variants(title):
            owners.setdefault(label, set()).add(rep)

    mapping: dict[str, str] = {}
    for label, keys in owners.items():
        if len(keys) != 1:
            continue
        key = next(iter(keys))
        mapping[label] = href(dest, guides[key])
    return mapping


def link_machines(fragment: str, mapping: dict[str, str]) -> str:
    """本文中の機種名を攻略情報へリンクする。"""
    if not mapping:
        return fragment
    # 長い名前優先。既存の a タグ内は触らない。
    labels = sorted(mapping, key=len, reverse=True)
    escaped = [re.escape(label) for label in labels if len(label) >= 2]
    if not escaped:
        return fragment
    pattern = re.compile("(" + "|".join(escaped) + ")")
    parts = re.split(r"(<[^>]+>)", fragment)
    in_anchor = 0
    output = []

    def replace(match: re.Match[str]) -> str:
        label = match.group(1)
        return (
            f'<a class="machine-link" href="{escape(mapping[label], quote=True)}">'
            f"{escape(label)}</a>"
        )

    for part in parts:
        if part.startswith("</a"):
            in_anchor = max(0, in_anchor - 1)
            output.append(part)
        elif part.startswith("<a ") or part.startswith("<a>"):
            in_anchor += 1
            output.append(part)
        elif part.startswith("<"):
            output.append(part)
        elif in_anchor:
            output.append(part)
        else:
            output.append(pattern.sub(replace, part))
    return "".join(output)


def wrap_sections(fragment: str) -> tuple[str, str]:
    parts = re.split(r"(<h2>.*?</h2>)", fragment, flags=re.S)
    toc_items = []
    output = []
    if parts[0].strip():
        output.append(f'<div class="lede">{parts[0]}</div>')
    index = 1
    number = 1
    while index < len(parts):
        heading = parts[index]
        body = parts[index + 1] if index + 1 < len(parts) else ""
        text = unescape(re.sub(r"<[^>]+>", "", heading)).strip()
        kind = section_kind(text)
        hid = f"s{number}"
        heading = heading.replace("<h2>", f'<h2 id="{hid}">', 1)
        toc_items.append(f'<a href="#{hid}">{escape(text)}</a>')
        output.append(f'<section class="block {kind}">{heading}{body}</section>')
        number += 1
        index += 2
    toc_html = f'<nav class="toc">{"".join(toc_items)}</nav>' if toc_items else ""
    return toc_html, "\n".join(output)


def is_wide(fragment: str) -> bool:
    widths = []
    for row in re.findall(r"<tr>.*?</tr>", fragment, flags=re.S):
        widths.append(row.count("<th>") + row.count("<td>"))
    return max(widths, default=0) >= 7


def svg_bars(points: list[tuple[str, int | None]], label: str) -> str:
    width, height = 640, 196
    pad_l, pad_r, pad_t, pad_b = 8, 8, 22, 28
    count = len(points)
    if count == 0:
        return ""
    numbers = [value for _, value in points if value is not None]
    peak = max(numbers) if numbers else 1
    if peak <= 0:
        peak = 1
    inner_w = width - pad_l - pad_r
    inner_h = height - pad_t - pad_b
    gap = 8 if count <= 10 else 4
    bar_w = max(2, (inner_w - gap * (count - 1)) / count)
    shapes = [
        f'<line x1="{pad_l}" y1="{pad_t + inner_h}" x2="{width - pad_r}" y2="{pad_t + inner_h}" stroke="#e4dcd0"/>'
    ]
    for index, (name, value) in enumerate(points):
        x = pad_l + index * (bar_w + gap)
        shown = 0 if value is None else value
        bar_h = inner_h * (shown / peak) if value is not None else 0
        if value == 0:
            bar_h = 2
        y = pad_t + inner_h - bar_h
        color = "#c4553a" if index == count - 1 else "#2f5d50"
        if value is None:
            color = "#d9d0c4"
        tip = f"{name} {fmt_int(value) if value is not None else '—'}"
        shapes.append(
            f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{max(bar_h, 0):.1f}" rx="3" fill="{color}">'
            f"<title>{escape(tip)}</title></rect>"
        )
        if value not in (None, 0) and bar_w >= 28:
            shapes.append(
                f'<text x="{x + bar_w / 2:.1f}" y="{max(y - 4, 12):.1f}" text-anchor="middle" font-size="11" fill="#1e1a16">{fmt_int(value)}</text>'
            )
        shapes.append(
            f'<text x="{x + bar_w / 2:.1f}" y="{height - 8}" text-anchor="middle" font-size="11" fill="#6f675e">{escape(name)}</text>'
        )
    return (
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{escape(label)}">'
        + "".join(shapes)
        + "</svg>"
    )


def rows_newest_date_first(
    rows: list[dict[str, str]],
    *,
    date_key: str = "日付",
) -> list[dict[str, str]]:
    """日付列がある行を新しい日付が上になるよう並べる（表用）。"""
    if not rows or not any((row.get(date_key) or "").strip() for row in rows):
        return rows
    return sorted(rows, key=lambda row: (row.get(date_key) or "").strip(), reverse=True)


def rows_oldest_date_first(
    rows: list[dict[str, str]],
    *,
    date_key: str = "日付",
) -> list[dict[str, str]]:
    """日付列がある行を古い→新しい（グラフ左→右・右端が当日）。"""
    if not rows or not any((row.get(date_key) or "").strip() for row in rows):
        return rows
    return sorted(rows, key=lambda row: (row.get(date_key) or "").strip())


def chart_block(rows: list[dict[str, str]], column: str) -> str:
    # 表は新しい上が原則だが、棒グラフは左→右で時系列（右端＝当日）
    points = []
    for row in rows_oldest_date_first(rows):
        day = row.get("相対日") or fmt_date(row.get("日付", ""))
        if row.get("日付"):
            day = fmt_date(row["日付"])
        points.append((day, to_int(row.get(column, ""))))
    note = "右端が当日。棒にカーソルを合わせると数値が出ます。"
    return (
        f'<section class="chart"><h3>{escape(column)}</h3><p>{note}</p>'
        f"{svg_bars(points, column)}</section>"
    )


def table_html(fieldnames: list[str], rows: list[dict[str, str]]) -> str:
    # 日付列がある表はすべて新しい日付が上（Pages 全体で統一）
    display_rows = rows_newest_date_first(rows) if "日付" in fieldnames else rows
    heads = []
    for name in fieldnames:
        cls = ' class="num"' if name in COUNT_COLS or name in PROB_COLS or name == "時間" else ""
        # 確率は小さいほど良いのでデフォルト昇順、回数・差玉は降順ヒント
        sort_pref = ""
        if name in PROB_COLS:
            sort_pref = ' data-sort-pref="asc"'
        elif name in {"おすすめ順", "期待値順", "順"}:
            sort_pref = ' data-sort-pref="asc"'
        elif name in {"差玉", "最高出玉", "大当り回数", "初当り回数", "累計スタート", "順位", "期待出玉"}:
            sort_pref = ' data-sort-pref="desc"'
        heads.append(f"<th{cls}{sort_pref}>{escape(name)}</th>")
    body = []
    for row in display_rows:
        today = row.get("相対日") == "当日"
        cells = []
        for name in fieldnames:
            raw = row.get(name, "")
            value = fmt_cell(name, raw)
            classes = []
            if name in COUNT_COLS or name in PROB_COLS or name == "時間":
                classes.append("num")
            if name == "相対日" and value == "当日":
                classes.append("today")
            class_attr = f' class="{" ".join(classes)}"' if classes else ""
            data_n = ""
            if name in PROB_COLS:
                num = None
                if re.fullmatch(r"\d+(\.\d+)?", str(raw or "").strip()):
                    num = float(str(raw).strip())
                elif str(value).startswith("1/"):
                    m = re.match(r"1/([\d,]+(?:\.\d+)?)", str(value).replace(",", ""))
                    if m:
                        num = float(m.group(1))
                if num is not None:
                    data_n = f' data-n="{num}"'
            elif name in COUNT_COLS:
                n = to_int(raw)
                if n is not None:
                    data_n = f' data-n="{n}"'
            cells.append(f"<td{class_attr}{data_n}>{escape(value)}</td>")
        body.append(f'<tr class="{"is-today" if today else ""}">{"".join(cells)}</tr>')
    return (
        '<div class="table-wrap"><table class="sheet sortable"><thead><tr>'
        + "".join(heads)
        + "</tr></thead><tbody>"
        + "".join(body)
        + "</tbody></table></div>"
    )


def history_rows_newest_first(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """大当り履歴を新しい日付・新しい当りが上になるよう並べる。"""
    by_day: dict[str, list[dict[str, str]]] = {}
    day_meta: dict[str, str] = {}
    for row in rows:
        day = (row.get("日付") or "").strip()
        if not day:
            continue
        by_day.setdefault(day, []).append(row)
        if row.get("相対日"):
            day_meta[day] = row.get("相対日", "")
    ordered: list[dict[str, str]] = []
    for day in sorted(by_day, reverse=True):
        items = by_day[day]
        closing = [item for item in items if item.get("回数") in {"-", "—", ""}]
        hits = [item for item in items if item.get("回数") not in {"-", "—", ""}]
        hits.sort(key=lambda item: to_int(item.get("回数")) or 0, reverse=True)
        # 日内も新しい当りが上。最終スタート行は日の先頭に残す。
        ordered.extend(closing[:1] + hits + closing[1:])
    return ordered


def history_html(rows: list[dict[str, str]]) -> str:
    """日付ブロックも日内の当りも新しいものが上。先頭2日を開く。"""
    by_day: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        day = (row.get("日付") or "").strip()
        if not day:
            continue
        by_day.setdefault(day, []).append(row)
    days = sorted(by_day, reverse=True)
    blocks = []
    for index, date in enumerate(days):
        items = by_day[date]
        relative = next((item.get("相対日", "") for item in items if item.get("相対日")), "")
        closing = next((item for item in items if item.get("回数") in {"-", "—"}), None)
        hits = [item for item in items if item.get("回数") not in {"-", "—", ""}]
        hits.sort(key=lambda item: to_int(item.get("回数")) or 0, reverse=True)
        close_text = fmt_cell("スタート", closing.get("スタート", "")) if closing else "—"
        summary = (
            f"{fmt_date(date)} {relative} · 当り {len(hits)}回 · 最終スタート {close_text}"
        )
        body_rows = []
        for hit in hits:
            body_rows.append(
                "<tr>"
                f'<td class="num">{escape(hit.get("回数", ""))}</td>'
                f'<td class="num">{escape(fmt_time(hit.get("時間", "")))}</td>'
                f'<td class="num">{escape(fmt_cell("スタート", hit.get("スタート", "")))}</td>'
                "</tr>"
            )
        if not body_rows:
            body_rows.append('<tr><td colspan="3">当りなし</td></tr>')
        opened = " open" if index < 2 else ""
        blocks.append(
            f"<details{opened}><summary>{escape(summary)}</summary>"
            '<div class="table-wrap"><table class="sheet"><thead><tr>'
            '<th class="num">回数</th><th class="num">時刻</th><th class="num">スタート</th>'
            f'</tr></thead><tbody>{"".join(body_rows)}</tbody></table></div></details>'
        )
    return "\n".join(blocks)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def related_links(
    from_file: Path,
    stem: str,
    guides: dict[str, Path],
    specs: dict[str, Path],
    units_by_machine: dict[str, list[tuple[str, Path]]],
) -> str:
    links = []
    key = site_name(stem)
    guide = guides.get(key)
    spec = specs.get(key)
    if guide and guide != from_file:
        links.append(f'<a href="{href(from_file, guide)}">攻略</a>')
    if spec and spec != from_file:
        links.append(f'<a href="{href(from_file, spec)}">スペック</a>')
    machine = key if key in units_by_machine else None
    if machine:
        for number, page in units_by_machine[machine]:
            links.append(f'<a href="{href(from_file, page)}">{escape(number)}</a>')
    if not links:
        return ""
    return f'<div class="related">{"".join(links)}</div>'


def build_markdown(
    source: Path,
    dest: Path,
    crumb_parts: list[tuple],
    unit_map: dict[str, str],
    guides: dict[str, Path],
    specs: dict[str, Path],
    units_by_machine: dict[str, list[tuple[str, Path]]],
    guide_source: Path | None = None,
) -> None:
    text = source.read_text(encoding="utf-8")
    title = title_of(text, source.stem)
    fragment = markdown.markdown(text, extensions=["tables", "sane_lists"])

    def md_href_to_html(match: re.Match[str]) -> str:
        raw = unquote(match.group(1))
        # プレイ履歴.md → プレイ結果ページ（ルート直下の .html は存在しない）
        if raw.rstrip("/").endswith("プレイ履歴") or raw.endswith("プレイ履歴.md"):
            return f'href="{href(dest, OUT / "プレイ結果" / "index.html")}"'
        return f'href="{url_path(raw)}.html"'

    fragment = re.sub(r'href="([^"]+?)\.md"', md_href_to_html, fragment)

    def encode_img_src(match: re.Match[str]) -> str:
        alt = match.group(1)
        src = match.group(2)
        # 相対パスの各セグメントをパーセントエンコード（日本語ファイル名対策）
        encoded = "/".join(quote(part, safe=".+-_~") for part in src.split("/"))
        return (
            f'<figure class="panel-fig">'
            f'<img alt="{alt}" src="{encoded}" loading="lazy" />'
            f"</figure>"
        )

    fragment = re.sub(
        r'<p><img alt="([^"]*)" src="([^"]+)" /></p>',
        encode_img_src,
        fragment,
    )
    fragment = re.sub(r"^\s*<h1>.*?</h1>\s*", "", fragment, count=1, flags=re.S)
    toc_html, fragment = wrap_sections(fragment)
    wide = is_wide(fragment)
    def mark_dense(match: re.Match[str]) -> str:
        table = match.group(0)
        columns = table.split("</tr>", 1)[0].count("<th")
        if columns >= 6:
            table = table.replace("<table>", '<table class="dense">', 1)
        return f'<div class="table-wrap">{table}</div>'

    fragment = re.sub(r"<table>.*?</table>", mark_dense, fragment, flags=re.S)
    fragment = decorate_tables(fragment)
    # 機種名→攻略を先に（長い名前優先）。台番号リンクはその後。
    fragment = link_machines(
        fragment, build_machine_guide_map(dest, guides, guide_source)
    )
    fragment = link_units(fragment, unit_map)
    extra = related_links(dest, source.stem, guides, specs, units_by_machine)
    source_rel = escape(str(source.relative_to(ROOT)))
    body = (
        f"<h1>{escape(title)}</h1>{toc_html}{fragment}{extra}"
        f'<p class="foot">元ファイル <code>{source_rel}</code></p>'
    )
    page = shell(dest, title, crumb(dest, crumb_parts), body, wide=wide)
    write(dest, page)


def csv_day_key(path: Path) -> str:
    match = re.search(r"_(\d{4}-\d{2}-\d{2})\.csv$", path.name)
    return match.group(1) if match else ""


def find_dated_csv(store: str, kind: str, day: str | None = None) -> Path | None:
    """kind は 全台データ / 出玉ランキング。店フォルダを日付フォルダより優先。"""
    if day:
        for path in (
            _paths.store_dir(store) / f"{kind}_{day}.csv",
            _paths.day_store_dir(day, store) / f"{kind}_{day}.csv",
        ):
            if path.exists():
                return path
        return None
    found: list[Path] = []
    store_path = _paths.store_dir(store)
    if store_path.is_dir():
        found.extend(store_path.glob(f"{kind}_*.csv"))
    for day_path in _paths.iter_day_dirs(include_archive=True):
        nested = day_path / store
        if nested.is_dir():
            found.extend(nested.glob(f"{kind}_*.csv"))
    # 全台データ_1.08_日付.csv のような別レートは、4円の最新全台一覧に使わない
    found = [path for path in found if re.fullmatch(rf"{re.escape(kind)}_\d{{4}}-\d{{2}}-\d{{2}}\.csv", path.name)]
    if not found:
        return None
    found.sort(key=lambda path: (csv_day_key(path), -len(path.parts)))
    return found[-1]


def load_snap_json(path: Path) -> dict[str, object]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def normalize_fetched_at(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"（Asia/Tokyo）|\(Asia/Tokyo\)", "", text).strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", text):
        return f"{text}（Asia/Tokyo）"
    return text


def fetch_meta_from_memo(store: str, day: str) -> tuple[str, str]:
    """生データ取得結果.md から取得日時と集計期間を拾う。"""
    fetched = ""
    period = ""
    for path in (
        _paths.day_store_dir(day, store) / "生データ取得結果.md",
        _paths.day_dir(day) / "生データ取得結果.md",
    ):
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        match = re.search(r"取得日時:\s*(.+)$", text, re.M)
        if match and not fetched:
            fetched = normalize_fetched_at(match.group(1))
        period_match = re.search(r"集計期間\s*(\d+/\d+\([^)]+\))", text)
        if period_match and not period:
            period = period_match.group(1).strip()
        if fetched and period:
            break
    return fetched, period


def resolve_fetch_meta(store: str, day: str, kind: str) -> dict[str, str]:
    """prefetch snapshot と生データメモから取得時刻・集計期間を返す。mtime は使わない。"""
    fetched = ""
    period = ""
    source = ""
    snap = SNAP_DIR / store
    if kind == RANK_KIND:
        meta = load_snap_json(snap / "last.json")
        if str(meta.get("day") or "") == day or (
            not meta.get("day") and str(meta.get("fetched_at") or "").startswith(day)
        ):
            fetched = normalize_fetched_at(str(meta.get("fetched_at") or ""))
            period = str(meta.get("period") or "").strip()
            if fetched:
                source = "prefetch_snapshots/last.json"
    elif kind == ALL_UNITS_KIND:
        meta = load_snap_json(snap / "site777_all_units_last.json")
        if str(meta.get("day") or "") == day or (
            not meta.get("day") and str(meta.get("fetched_at") or "").startswith(day)
        ):
            fetched = normalize_fetched_at(str(meta.get("fetched_at") or ""))
            if fetched:
                source = "prefetch_snapshots/site777_all_units_last.json"
        # ランキング snapshot の集計期間も併記用に拾う
        rank_meta = load_snap_json(snap / "last.json")
        if str(rank_meta.get("day") or "") == day:
            period = str(rank_meta.get("period") or "").strip() or period

    memo_fetched, memo_period = fetch_meta_from_memo(store, day)
    if memo_fetched:
        # メモの取得日時は両CSV共通の実取得時刻として優先
        fetched = memo_fetched
        source = "生データ取得結果.md"
    if memo_period:
        period = memo_period
    return {"fetched_at": fetched, "period": period, "source": source}


def preferred_csv_columns(kind: str, fieldnames: list[str]) -> list[str]:
    preferred = ALL_UNITS_COLS if kind == ALL_UNITS_KIND else RANK_COLS if kind == RANK_KIND else []
    if not preferred:
        return fieldnames
    ordered = [name for name in preferred if name in fieldnames]
    ordered.extend(name for name in fieldnames if name not in ordered)
    return ordered


def csv_kind_from_stem(stem: str) -> str:
    if stem.startswith(ALL_UNITS_KIND):
        return ALL_UNITS_KIND
    if stem.startswith(RANK_KIND):
        return RANK_KIND
    return ""


def fetch_meta_html(meta: dict[str, str], *, row_count: int | None = None) -> str:
    parts: list[str] = []
    fetched = meta.get("fetched_at") or ""
    if fetched:
        parts.append(f"取得日時: {escape(fetched)}")
    else:
        parts.append("取得日時: 不明（snapshot / 生データメモなし）")
    period = meta.get("period") or ""
    if period:
        parts.append(f"ホール集計期間: {escape(period)}")
    if row_count is not None:
        parts.append(f"{row_count}件")
    return f'<p class="section-note">{" · ".join(parts)}</p>'


def decorate_csv_fragment(
    dest: Path,
    fragment: str,
    *,
    guides: dict[str, Path] | None = None,
    unit_map: dict[str, str] | None = None,
) -> str:
    text = fragment
    if guides:
        text = link_machines(text, build_machine_guide_map(dest, guides))
    if unit_map:
        text = link_units(text, unit_map)
    return text


MACHINE_RATES_KIND = "機種別確率"
FIRST_HIT_RANK_KIND = "初当り確率ランキング"
JACKPOT_RANK_KIND = "大当り確率ランキング"
AMADIG_KIND = "甘デジ台一覧"
LIGHT_KIND = "ライト機台一覧"
UNIT_RATE_RANK_KINDS = (FIRST_HIT_RANK_KIND, JACKPOT_RANK_KIND)
BAND_LIST_KINDS = (AMADIG_KIND, LIGHT_KIND)


def store_data_page_paths(store: str) -> dict[str, Path]:
    hub = OUT / "店舗" / store
    return {
        ALL_UNITS_KIND: hub / "全台一覧.html",
        RANK_KIND: hub / "出玉ランキング.html",
        MACHINE_RATES_KIND: hub / "機種別確率.html",
        FIRST_HIT_RANK_KIND: hub / "初当り確率ランキング.html",
        JACKPOT_RANK_KIND: hub / "大当り確率ランキング.html",
        AMADIG_KIND: hub / "甘デジ台一覧.html",
        LIGHT_KIND: hub / "ライト機台一覧.html",
    }


def find_band_list_csv(store: str, kind: str, day: str | None = None) -> Path | None:
    """甘デジ台一覧_YYYY-MM-DD.csv / ライト機台一覧_*.csv を店フォルダ優先で探す。"""
    prefix = kind  # 甘デジ台一覧 / ライト機台一覧
    candidates: list[Path] = []
    store_path = _paths.store_dir(store)
    if store_path.is_dir():
        candidates.extend(sorted(store_path.glob(f"{prefix}_*.csv"), reverse=True))
    if day:
        day_path = _paths.day_store_dir(day, store)
        if day_path.is_dir():
            p = day_path / f"{prefix}_{day}.csv"
            if p.is_file():
                return p
    for path in candidates:
        if path.is_file():
            return path
    # 日付フォルダを新しい順に
    day_dirs = _paths.iter_day_dirs(include_archive=True)
    for d in day_dirs:
        folder = d / store
        if not folder.is_dir():
            continue
        matches = sorted(folder.glob(f"{prefix}_*.csv"), reverse=True)
        if matches:
            return matches[0]
    return None


def build_store_band_list_page(
    store: str,
    kind: str,
    *,
    guides: dict[str, Path],
    unit_map: dict[str, str],
) -> Path | None:
    """甘デジ／ライト機の全台一覧（おすすめ順・期待値順・列ソート可）。"""
    if kind not in BAND_LIST_KINDS:
        return None
    source = find_band_list_csv(store, kind)
    if source is None:
        return None
    dest = store_data_page_paths(store)[kind]
    hub = OUT / "店舗" / store / "index.html"
    day = csv_day_key(source)
    fieldnames, rows = read_csv(source)
    # おすすめ順が付いている行を上に（空は末尾）。初期表示用。ソートで変更可。
    def sort_key(row: dict[str, str]) -> tuple:
        rec = to_int(row.get("おすすめ順"))
        unit = to_int(row.get("台番号")) or 0
        return (0 if rec is not None else 1, rec or 0, unit)

    rows = sorted(rows, key=sort_key)
    columns = [
        c
        for c in (
            "おすすめ順",
            "期待値順",
            "台番号",
            "機種",
            "タイプ",
            "累計スタート",
            "大当り回数",
            "初当り回数",
            "大当り確率",
            "初当り確率",
            "差玉順位",
            "期待出玉",
            "BD等価",
            "BD28玉",
            "天井",
            "遊タイム",
        )
        if c in fieldnames
    ]
    meta = (
        resolve_fetch_meta(store, day, ALL_UNITS_KIND)
        if day and find_dated_csv(store, ALL_UNITS_KIND)
        else {"fetched_at": "", "period": "", "source": ""}
    )
    note = (
        f"{kind}（攻略タイプで抽出）。おすすめ順＝通常測り候補、期待値順＝攻略期待出玉。"
        "列見出しクリックでソート。4パチ全台分析とは別一覧。"
    )
    data = (
        f'<p class="section-note">{escape(note)}</p>'
        + decorate_csv_fragment(
            dest,
            table_html(columns, rows),
            guides=guides,
            unit_map=unit_map,
        )
    )
    paths = store_data_page_paths(store)
    links = [f'<a href="{href(dest, hub)}">店舗ページ</a>']
    for sibling_kind, label in (
        (ALL_UNITS_KIND, "全台一覧"),
        (AMADIG_KIND, "甘デジ台一覧"),
        (LIGHT_KIND, "ライト機台一覧"),
        (FIRST_HIT_RANK_KIND, "初当り確率ランキング"),
        (JACKPOT_RANK_KIND, "大当り確率ランキング"),
    ):
        if sibling_kind == kind:
            continue
        sibling = paths.get(sibling_kind)
        if sibling is None:
            continue
        if sibling_kind in BAND_LIST_KINDS:
            if find_band_list_csv(store, sibling_kind) or sibling.exists():
                links.append(f'<a href="{href(dest, sibling)}">{escape(label)}</a>')
        elif sibling.exists() or find_dated_csv(store, sibling_kind if sibling_kind in (ALL_UNITS_KIND, RANK_KIND) else ALL_UNITS_KIND):
            links.append(f'<a href="{href(dest, sibling)}">{escape(label)}</a>')
    md_name = "甘デジ台分析.md" if kind == AMADIG_KIND else "ライト機台分析.md"
    day_md = OUT / day / store / md_name.replace(".md", ".html") if day else None
    if day_md and day_md.exists():
        links.append(f'<a href="{href(dest, day_md)}">この日の分析</a>')
    body = (
        f'<p class="kicker">{escape(store)}'
        f'{f" · {escape(date_label(day))}" if day else ""}</p>'
        f"<h1>{escape(kind)}</h1>"
        f"{fetch_meta_html(meta, row_count=len(rows))}"
        f'<div class="related">{"".join(links)}</div>'
        f"{data}"
        f'<p class="foot">ソース <code>{escape(str(source.relative_to(ROOT)))}</code>。'
        "データ取得・分析後に <code>python3 tools/analyze_amadig_light.py</code> と publish で更新。</p>"
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        ("店舗", OUT / "index.html", "#stores"),
        (store, hub, ""),
        (kind, None),
    ]
    page = shell(dest, f"{kind} / {store}", crumb(dest, trail), body, wide=True)
    write(dest, page)
    return dest


def scored_unit_hit_rates(
    rows: list[dict[str, str]],
    *,
    rank_rows: list[dict[str, str]] | None = None,
    rate_key: str,
) -> tuple[list[dict[str, str]], int]:
    """台ごとの確率（分母）で昇順ソート。戻り値: (行, 算出可能件数)。"""
    enriched = enrich_rows_with_hit_rates(rows, rank_rows=rank_rows)
    scored: list[tuple[float, dict[str, str]]] = []
    for row in enriched:
        raw = (row.get(rate_key) or "").strip()
        if not raw:
            continue
        try:
            den = float(raw)
        except ValueError:
            continue
        if den <= 0:
            continue
        scored.append((den, row))
    scored.sort(
        key=lambda item: (
            item[0],
            int(item[1].get("台番号") or 0)
            if str(item[1].get("台番号") or "").isdigit()
            else 0,
        )
    )
    out_rows: list[dict[str, str]] = []
    for i, (_den, row) in enumerate(scored, 1):
        copied = dict(row)
        copied["順"] = str(i)
        out_rows.append(copied)
    return out_rows, len(scored)


def build_store_unit_rate_rank_page(
    store: str,
    kind: str,
    *,
    guides: dict[str, Path],
    unit_map: dict[str, str],
) -> Path | None:
    """店舗の初当り／大当り確率ランキング（台単位・列ソート可）。取得のたびに publish で更新。"""
    if kind not in UNIT_RATE_RANK_KINDS:
        return None
    source = find_dated_csv(store, ALL_UNITS_KIND)
    if source is None:
        source = find_dated_csv(store, RANK_KIND)
    if source is None:
        return None
    dest = store_data_page_paths(store)[kind]
    hub = OUT / "店舗" / store / "index.html"
    day = csv_day_key(source)
    _, unit_rows = read_csv(source)
    rank_path = find_dated_csv(store, RANK_KIND, day) if day else find_dated_csv(store, RANK_KIND)
    rank_rows: list[dict[str, str]] = []
    if rank_path is not None and csv_kind_from_stem(source.stem) != RANK_KIND:
        _, rank_rows = read_csv(rank_path)
    rate_key = "初当り確率" if kind == FIRST_HIT_RANK_KIND else "大当り確率"
    scored_rows, scored_n = scored_unit_hit_rates(
        unit_rows, rank_rows=rank_rows or None, rate_key=rate_key
    )
    if kind == FIRST_HIT_RANK_KIND:
        columns = ["順", "台番号", "機種", rate_key, "累計スタート", "初当り回数", "大当り回数"]
    else:
        columns = ["順", "台番号", "機種", rate_key, "累計スタート", "大当り回数", "初当り回数"]
    available = {key for row in scored_rows for key in row}
    columns = [c for c in columns if c in available or c in {"順", rate_key}]
    meta = resolve_fetch_meta(
        store, day, ALL_UNITS_KIND if find_dated_csv(store, ALL_UNITS_KIND) else RANK_KIND
    ) if day else {"fetched_at": "", "period": "", "source": ""}
    note = (
        f"{rate_key}＝累計スタート÷回数（分母）。小さいほど当たりやすい。"
        f"算出可能 {scored_n}/{len(unit_rows)}台。列見出しクリックでソート。"
        "データ取得後の publish で毎回更新。"
    )
    data = (
        f'<p class="section-note">{escape(note)}</p>'
        + decorate_csv_fragment(
            dest,
            table_html(columns, scored_rows),
            guides=guides,
            unit_map=unit_map,
        )
    )
    paths = store_data_page_paths(store)
    links = [f'<a href="{href(dest, hub)}">店舗ページ</a>']
    for sibling_kind, label in (
        (ALL_UNITS_KIND, "全台一覧"),
        (RANK_KIND, "出玉ランキング"),
        (MACHINE_RATES_KIND, "機種別確率"),
        (FIRST_HIT_RANK_KIND, "初当り確率ランキング"),
        (JACKPOT_RANK_KIND, "大当り確率ランキング"),
    ):
        if sibling_kind == kind:
            continue
        sibling = paths[sibling_kind]
        if sibling.exists() or sibling_kind in UNIT_RATE_RANK_KINDS or sibling_kind == MACHINE_RATES_KIND or find_dated_csv(
            store, sibling_kind if sibling_kind in (ALL_UNITS_KIND, RANK_KIND) else ALL_UNITS_KIND
        ):
            links.append(f'<a href="{href(dest, sibling)}">{escape(label)}</a>')
    body = (
        f'<p class="kicker">{escape(store)}'
        f'{f" · {escape(date_label(day))}" if day else ""}</p>'
        f"<h1>{escape(kind)}</h1>"
        f"{fetch_meta_html(meta, row_count=len(scored_rows))}"
        f'<div class="related">{"".join(links)}</div>'
        f"{data}"
        f'<p class="foot">ソース <code>{escape(str(source.relative_to(ROOT)))}</code>'
        f'{f" · ランク補完 <code>{escape(str(rank_path.relative_to(ROOT)))}</code>" if rank_path and rank_rows else ""}'
        "。</p>"
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        ("店舗", OUT / "index.html", "#stores"),
        (store, hub, ""),
        (kind, None),
    ]
    page = shell(dest, f"{kind} / {store}", crumb(dest, trail), body, wide=True)
    write(dest, page)
    return dest


def build_store_machine_rates_page(
    store: str,
    *,
    guides: dict[str, Path],
    unit_map: dict[str, str],
) -> Path | None:
    """店舗の機種別・大当り／初当り確率ページ（列ソート可）。"""
    source = find_dated_csv(store, ALL_UNITS_KIND)
    if source is None:
        source = find_dated_csv(store, RANK_KIND)
    if source is None:
        return None
    dest = store_data_page_paths(store)[MACHINE_RATES_KIND]
    hub = OUT / "店舗" / store / "index.html"
    day = csv_day_key(source)
    _, unit_rows = read_csv(source)
    rank_path = find_dated_csv(store, RANK_KIND, day) if day else find_dated_csv(store, RANK_KIND)
    rank_rows: list[dict[str, str]] = []
    if rank_path is not None:
        _, rank_rows = read_csv(rank_path)
    # 全台が本体ならランクで補完。ランクのみならその行を使う
    if csv_kind_from_stem(source.stem) == RANK_KIND:
        aggregates = aggregate_machine_hit_rates(unit_rows)
    else:
        aggregates = aggregate_machine_hit_rates(unit_rows, rank_rows=rank_rows)
    meta = resolve_fetch_meta(
        store, day, ALL_UNITS_KIND if find_dated_csv(store, ALL_UNITS_KIND) else RANK_KIND
    ) if day else {"fetched_at": "", "period": "", "source": ""}

    body_rows: list[str] = []
    for row in aggregates:
        model = str(row["model"])
        name_html = escape(model)
        g = match_guide(model, guide_meta_map())
        if g and g.get("name") and guides:
            gpath = guides.get(site_name(str(g["name"]))) or guides.get(str(g["name"]))
            if gpath is not None:
                name_html = (
                    f'<a class="machine-link" href="{href(dest, gpath)}">{escape(model)}</a>'
                )
        jackpot = row.get("jackpot_den")
        first_hit = row.get("first_den")
        jackpot_n = f' data-n="{float(jackpot)}"' if jackpot is not None else ""
        first_n = f' data-n="{float(first_hit)}"' if first_hit is not None else ""
        st_sum = int(row["st_sum"])
        hits_sum = int(row["hits_sum"])
        first_sum = int(row["first_sum"])
        st_known = int(row["st_known"])
        body_rows.append(
            "<tr>"
            f"<td>{name_html}</td>"
            f'<td class="num" data-n="{int(row["count"])}">{int(row["count"])}</td>'
            f'<td class="num" data-n="{st_sum}">{fmt_int(st_sum) if st_known else "—"}</td>'
            f'<td class="num" data-n="{hits_sum}">{fmt_int(hits_sum)}</td>'
            f'<td class="num" data-n="{first_sum}">{fmt_int(first_sum)}</td>'
            f'<td class="num"{jackpot_n}>{escape(format_rate_display(float(jackpot) if jackpot is not None else None))}</td>'
            f'<td class="num"{first_n}>{escape(format_rate_display(float(first_hit) if first_hit is not None else None))}</td>'
            "</tr>"
        )

    table = (
        '<div class="table-wrap"><table class="sheet sortable" id="machine-rates-table">'
        "<thead><tr>"
        "<th>機種</th>"
        '<th class="num" data-sort-pref="desc">台数</th>'
        '<th class="num" data-sort-pref="desc">累計ST合計</th>'
        '<th class="num" data-sort-pref="desc">大当り合計</th>'
        '<th class="num" data-sort-pref="desc">初当り合計</th>'
        '<th class="num" data-sort-pref="asc" title="Σ累計ST÷Σ大当り。小さいほど当たりやすい">大当り確率</th>'
        '<th class="num" data-sort-pref="asc" title="Σ累計ST÷Σ初当り。小さいほど当たりやすい">初当り確率</th>'
        "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>"
    )

    paths = store_data_page_paths(store)
    links = [f'<a href="{href(dest, hub)}">店舗ページ</a>']
    for kind, label in (
        (ALL_UNITS_KIND, "全台一覧"),
        (RANK_KIND, "出玉ランキング"),
        (FIRST_HIT_RANK_KIND, "初当り確率ランキング"),
        (JACKPOT_RANK_KIND, "大当り確率ランキング"),
    ):
        sibling = paths[kind]
        if sibling.exists() or find_dated_csv(store, kind if kind in (ALL_UNITS_KIND, RANK_KIND) else ALL_UNITS_KIND):
            links.append(f'<a href="{href(dest, sibling)}">{escape(label)}</a>')

    note = (
        "機種ごとに Σ累計スタート ÷ Σ回数。小さいほど当たりやすい。"
        "列見出しクリックでソート。ST未公開台は出玉ランキングで補完。"
        "データ取得後の publish で毎回更新。"
    )
    body = (
        f'<p class="kicker">{escape(store)}'
        f'{f" · {escape(date_label(day))}" if day else ""}</p>'
        f"<h1>機種別確率</h1>"
        f"{fetch_meta_html(meta, row_count=len(aggregates))}"
        f'<p class="section-note">{escape(note)}</p>'
        f'<div class="related">{"".join(links)}</div>'
        f"{table}"
        f'<p class="foot">ソース <code>{escape(str(source.relative_to(ROOT)))}</code>'
        f'{f" · ランク補完 <code>{escape(str(rank_path.relative_to(ROOT)))}</code>" if rank_path else ""}'
        "。</p>"
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        ("店舗", OUT / "index.html", "#stores"),
        (store, hub, ""),
        ("機種別確率", None),
    ]
    page = shell(dest, f"機種別確率 / {store}", crumb(dest, trail), body, wide=True)
    write(dest, page)
    return dest


def build_store_data_page(
    store: str,
    kind: str,
    *,
    guides: dict[str, Path],
    unit_map: dict[str, str],
) -> Path | None:
    """店舗ハブ下層の最新全台一覧 / 出玉ランキングを生成。CSVが無ければ作らない。"""
    source = find_dated_csv(store, kind)
    dest = store_data_page_paths(store)[kind]
    title = "全台一覧" if kind == ALL_UNITS_KIND else "出玉ランキング"
    hub = OUT / "店舗" / store / "index.html"
    if source is None:
        return None
    day = csv_day_key(source)
    fieldnames, rows = read_csv(source)
    rank_rows: list[dict[str, str]] | None = None
    if kind == ALL_UNITS_KIND:
        rank_path = find_dated_csv(store, RANK_KIND, day) if day else find_dated_csv(store, RANK_KIND)
        if rank_path is not None:
            _, rank_rows = read_csv(rank_path)
        rows = enrich_rows_with_hit_rates(rows, rank_rows=rank_rows)
    else:
        rows = enrich_rows_with_hit_rates(rows)
    # 付与列を列順に含める
    for extra in ("大当り確率", "初当り確率"):
        if extra not in fieldnames:
            fieldnames.append(extra)
    columns = preferred_csv_columns(kind, fieldnames)
    meta = resolve_fetch_meta(store, day, kind) if day else {"fetched_at": "", "period": "", "source": ""}
    rate_note = (
        "<p>大当り確率・初当り確率は累計スタート÷回数（分母表示）。"
        "小さいほど当たりやすい。列見出しクリックでソート。"
        "全台表のST未公開は出玉ランキングで補完。</p>"
    )
    data = rate_note + decorate_csv_fragment(
        dest,
        table_html(columns, rows),
        guides=guides,
        unit_map=unit_map,
    )
    paths = store_data_page_paths(store)
    links = [f'<a href="{href(dest, hub)}">店舗ページ</a>']
    sibling = paths[RANK_KIND if kind == ALL_UNITS_KIND else ALL_UNITS_KIND]
    if sibling.exists() or find_dated_csv(
        store, RANK_KIND if kind == ALL_UNITS_KIND else ALL_UNITS_KIND
    ):
        other_label = "出玉ランキング" if kind == ALL_UNITS_KIND else "全台一覧"
        links.append(f'<a href="{href(dest, sibling)}">{escape(other_label)}</a>')
    rates_page = paths[MACHINE_RATES_KIND]
    if rates_page.exists() or find_dated_csv(store, ALL_UNITS_KIND) or find_dated_csv(store, RANK_KIND):
        links.append(f'<a href="{href(dest, rates_page)}">機種別確率</a>')
    for rank_kind in UNIT_RATE_RANK_KINDS:
        rank_page = paths[rank_kind]
        if rank_page.exists() or find_dated_csv(store, ALL_UNITS_KIND) or find_dated_csv(store, RANK_KIND):
            links.append(f'<a href="{href(dest, rank_page)}">{escape(rank_kind)}</a>')
    day_raw = OUT / day / store / f"{kind}_{day}.html" if day else None
    if day_raw and day_raw.exists():
        links.append(f'<a href="{href(dest, day_raw)}">この日のCSVページ</a>')
    body = (
        f'<p class="kicker">{escape(store)}'
        f'{f" · {escape(date_label(day))}" if day else ""}</p>'
        f"<h1>{escape(title)}</h1>"
        f'{fetch_meta_html(meta, row_count=len(rows))}'
        f'<div class="related">{"".join(links)}</div>'
        f"{data}"
        f'<p class="foot">元ファイル <code>{escape(str(source.relative_to(ROOT)))}</code>。'
        "データ取得後に <code>python3 tools/build_html.py</code> または "
        "<code>./tools/publish.sh</code> でこのページを更新する。</p>"
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        ("店舗", OUT / "index.html", "#stores"),
        (store, hub, ""),
        (title, None),
    ]
    page = shell(dest, f"{title} / {store}", crumb(dest, trail), body, wide=True)
    write(dest, page)
    return dest


def build_store_data_pages(
    store: str,
    *,
    guides: dict[str, Path],
    unit_map: dict[str, str],
) -> dict[str, Path]:
    built: dict[str, Path] = {}
    # 相互リンクのため先に両方の存在を確定してから生成する
    for kind in (ALL_UNITS_KIND, RANK_KIND):
        if find_dated_csv(store, kind) is None:
            continue
        path = build_store_data_page(store, kind, guides=guides, unit_map=unit_map)
        if path:
            built[kind] = path
    rates = build_store_machine_rates_page(store, guides=guides, unit_map=unit_map)
    if rates:
        built[MACHINE_RATES_KIND] = rates
    for rank_kind in UNIT_RATE_RANK_KINDS:
        rank_page = build_store_unit_rate_rank_page(
            store, rank_kind, guides=guides, unit_map=unit_map
        )
        if rank_page:
            built[rank_kind] = rank_page
    for band_kind in BAND_LIST_KINDS:
        band_page = build_store_band_list_page(
            store, band_kind, guides=guides, unit_map=unit_map
        )
        if band_page:
            built[band_kind] = band_page
    # 相互リンクを埋めるため2回目
    for kind in list(built):
        if kind == MACHINE_RATES_KIND:
            build_store_machine_rates_page(store, guides=guides, unit_map=unit_map)
        elif kind in UNIT_RATE_RANK_KINDS:
            build_store_unit_rate_rank_page(store, kind, guides=guides, unit_map=unit_map)
        elif kind in BAND_LIST_KINDS:
            build_store_band_list_page(store, kind, guides=guides, unit_map=unit_map)
        else:
            build_store_data_page(store, kind, guides=guides, unit_map=unit_map)
    return built


def raw_data_nav_html(
    dest: Path,
    store: str,
    *,
    day: str | None = None,
    pages: dict[str, Path] | None = None,
) -> str:
    """店舗ページ用の全台一覧・出玉ランキング・確率系リンク。"""
    pages = pages or {}
    links: list[str] = []
    notes: list[str] = []
    derived_kinds = {MACHINE_RATES_KIND, *UNIT_RATE_RANK_KINDS, *BAND_LIST_KINDS}
    for kind, label in (
        (ALL_UNITS_KIND, "全台一覧"),
        (RANK_KIND, "出玉ランキング"),
        (MACHINE_RATES_KIND, "機種別確率"),
        (FIRST_HIT_RANK_KIND, "初当り確率ランキング"),
        (JACKPOT_RANK_KIND, "大当り確率ランキング"),
        (AMADIG_KIND, "甘デジ台一覧"),
        (LIGHT_KIND, "ライト機台一覧"),
    ):
        hub_page = pages.get(kind) or store_data_page_paths(store).get(kind)
        day_page = (
            OUT / day / store / f"{kind}_{day}.html"
            if day and kind not in derived_kinds
            else None
        )
        target = None
        if day and day_page and day_page.exists():
            target = day_page
        elif hub_page and hub_page.exists():
            target = hub_page
        elif kind in BAND_LIST_KINDS and find_band_list_csv(store, kind):
            target = hub_page
        elif kind in derived_kinds and kind not in BAND_LIST_KINDS and (
            find_dated_csv(store, ALL_UNITS_KIND) or find_dated_csv(store, RANK_KIND)
        ):
            target = hub_page
        elif kind not in derived_kinds and (
            find_dated_csv(store, kind, day) or (day is None and find_dated_csv(store, kind))
        ):
            # build 途中でまだ書いていない場合は予定パスへ
            target = day_page if day and day_page else hub_page
        if target is None:
            continue
        links.append(f'<a href="{href(dest, target)}">{escape(label)}</a>')
        if kind in derived_kinds:
            continue
        csv_path = find_dated_csv(store, kind, day)
        if csv_path:
            meta = resolve_fetch_meta(store, csv_day_key(csv_path) or (day or ""), kind)
            if meta.get("fetched_at"):
                notes.append(f"{label} 取得日時 {meta['fetched_at']}")
            if kind == RANK_KIND and meta.get("period"):
                notes.append(f"ホール集計期間 {meta['period']}")
    if not links:
        return ""
    note_html = (
        f'<p class="section-note">{escape(" · ".join(dict.fromkeys(notes)))}</p>'
        if notes
        else ""
    )
    return (
        '<p class="section-label" id="raw-data">出玉データ</p>'
        f"{note_html}"
        f'<div class="related">{"".join(links)}</div>'
    )


_GUIDE_META_CACHE: dict[str, dict] | None = None


def guide_meta_map() -> dict[str, dict]:
    global _GUIDE_META_CACHE
    if _GUIDE_META_CACHE is None:
        _GUIDE_META_CACHE = load_guide_meta()
    return _GUIDE_META_CACHE


def ceiling_machines_for_store(store: str) -> list[dict[str, object]]:
    """最新全台CSVに台がある機種のうち、天井または遊タイム搭載だけ返す。"""
    csv_path = find_dated_csv(store, ALL_UNITS_KIND)
    if csv_path is None:
        return []
    _, rows = read_csv(csv_path)
    counts: dict[str, int] = defaultdict(int)
    for row in rows:
        model = (row.get("機種") or "").strip()
        if model:
            counts[model] += 1
    if not counts:
        return []
    guides = guide_meta_map()
    day = csv_day_key(csv_path)
    meta = resolve_fetch_meta(store, day, ALL_UNITS_KIND) if day else {}
    out: list[dict[str, object]] = []
    for model in sorted(counts):
        guide = match_guide(model, guides)
        if not has_ceiling_or_yutime(guide):
            continue
        out.append(
            {
                "model": model,
                "count": counts[model],
                "ceiling": short_flag(guide.get("ceiling") if guide else None),
                "yutime": short_flag(guide.get("yutime") if guide else None),
                "guide_name": (guide or {}).get("name") or "",
                "csv_day": day,
                "fetched_at": meta.get("fetched_at") or "",
            }
        )
    return out


def ceiling_list_html(
    dest: Path,
    store: str,
    guides: dict[str, Path] | None = None,
) -> str:
    """店舗ハブ用: 天井・遊タイム機の機種名一覧（攻略リンク付き）。台が無い店は空文字。"""
    rows = ceiling_machines_for_store(store)
    if not rows:
        return ""
    guides = guides or {}
    day = str(rows[0].get("csv_day") or "")
    fetched = str(rows[0].get("fetched_at") or "")
    note_bits = [f"最新全台データ {date_label(day)}" if day else "最新全台データ"]
    if fetched:
        note_bits.append(f"取得日時 {fetched}")
    note_bits.append("設置台がある機種のみ。天井・遊タイム非搭載と調査中は載せない")
    body_rows: list[str] = []
    for row in rows:
        model = str(row["model"])
        guide_name = str(row.get("guide_name") or "")
        guide_path = guides.get(site_name(guide_name)) if guide_name else None
        if guide_path is None and guide_name:
            # site_name 揺れ用のフォールバック
            guide_path = guides.get(site_name(model)) or guides.get(model)
        if guide_path is not None:
            name_html = (
                f'<a class="machine-link" href="{href(dest, guide_path)}">'
                f"{escape(model)}</a>"
            )
        else:
            name_html = escape(model)
        body_rows.append(
            "<tr>"
            f"<td>{name_html}</td>"
            f'<td class="num">{int(row["count"])}</td>'
            f"<td>{escape(str(row['ceiling']))}</td>"
            f"<td>{escape(str(row['yutime']))}</td>"
            "</tr>"
        )
    table = (
        '<div class="table-wrap"><table class="sheet">'
        "<thead><tr>"
        "<th>機種</th><th class=\"num\">台数</th><th>天井</th><th>遊タイム</th>"
        "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>"
    )
    return (
        '<p class="section-label" id="ceiling">天井・遊タイム機</p>'
        f'<p class="section-note">{escape(" · ".join(note_bits))}</p>'
        f"{table}"
    )


def guide_path_for_model(
    model: str,
    guides: dict[str, Path] | None,
) -> Path | None:
    """機種名から攻略 HTML パスを探す。"""
    if not guides:
        return None
    meta = match_guide(model, guide_meta_map())
    guide_name = (meta or {}).get("name") or ""
    if guide_name:
        path = guides.get(site_name(str(guide_name)))
        if path is not None:
            return path
    for key in (site_name(model), model, nfkc_model(model)):
        path = guides.get(key)
        if path is not None:
            return path
    return None


def nfkc_model(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").strip()


def irekae_list_html(
    dest: Path,
    store: str,
    guides: dict[str, Path] | None = None,
    *,
    limit: int = IREKAE_LIMIT,
) -> str:
    """店舗ハブ用: 新台入れ替え（入ってきた機種・攻略リンク）。無ければ空文字。"""
    incoming = latest_incoming(store, limit=limit)
    if not incoming:
        return ""
    guides = guides or {}
    days = list(dict.fromkeys(item.day for item in incoming))
    note_bits = [
        "全台データの機種集合を日次比較（欠測取得は除外）",
        f"最大{limit}件・新しい入れ替え優先",
    ]
    if len(days) == 1:
        note_bits.insert(0, f"入れ替え日 {date_label(days[0])}")
    body_rows: list[str] = []
    for item in incoming:
        guide_path = guide_path_for_model(item.display_model, guides)
        if guide_path is None:
            guide_path = guide_path_for_model(item.model, guides)
        if guide_path is not None:
            name_html = (
                f'<a class="machine-link" href="{href(dest, guide_path)}">'
                f"{escape(item.display_model)}</a>"
            )
            guide_html = (
                f'<a href="{href(dest, guide_path)}">攻略情報</a>'
            )
        else:
            name_html = escape(item.display_model)
            guide_html = "—"
        body_rows.append(
            "<tr>"
            f"<td>{escape(date_label(item.day))}</td>"
            f"<td>{name_html}</td>"
            f'<td class="num">{int(item.count)}</td>'
            f"<td>{guide_html}</td>"
            "</tr>"
        )
    table = (
        '<div class="table-wrap"><table class="sheet">'
        "<thead><tr>"
        "<th>入れ替え日</th><th>入ってきた機種</th>"
        '<th class="num">台数</th><th>攻略</th>'
        "</tr></thead><tbody>"
        + "".join(body_rows)
        + "</tbody></table></div>"
    )
    return (
        '<p class="section-label" id="irekae">新台入れ替え</p>'
        f'<p class="section-note">{escape(" · ".join(note_bits))}</p>'
        f"{table}"
    )


def build_raw_csv_page(
    source: Path,
    dest: Path,
    *,
    store: str,
    day: str,
    store_page: Path | None = None,
    guides: dict[str, Path] | None = None,
    unit_map: dict[str, str] | None = None,
) -> None:
    """日付フォルダ直下の生データ CSV（出玉ランキング・全台データなど）を表にする。"""
    fieldnames, rows = read_csv(source)
    kind = csv_kind_from_stem(source.stem)
    title = "全台一覧" if kind == ALL_UNITS_KIND else "出玉ランキング" if kind == RANK_KIND else source.stem
    columns = preferred_csv_columns(kind, fieldnames) if kind else fieldnames
    note = ""
    if any(name in PROB_COLS for name in columns):
        note = "<p>確率は分母です。772 なら 1/772 と表示しています。</p>"
    data = note + decorate_csv_fragment(
        dest,
        table_html(columns, rows),
        guides=guides,
        unit_map=unit_map,
    )
    meta = resolve_fetch_meta(store, day, kind) if kind else {"fetched_at": "", "period": "", "source": ""}
    hub = OUT / "店舗" / store / "index.html"
    links = []
    if store_page and store_page.exists():
        links.append(f'<a href="{href(dest, store_page)}">この日の店舗</a>')
    if hub.exists():
        links.append(f'<a href="{href(dest, hub)}">店舗ページ</a>')
    hub_latest = store_data_page_paths(store).get(kind) if kind else None
    if hub_latest:
        latest_label = "最新の全台一覧" if kind == ALL_UNITS_KIND else "最新の出玉ランキング"
        links.append(f'<a href="{href(dest, hub_latest)}">{escape(latest_label)}</a>')
    related = f'<div class="related">{"".join(links)}</div>' if links else ""
    body = (
        f'<p class="kicker">{escape(store)} · {escape(date_label(day))}</p>'
        f"<h1>{escape(title)}</h1>"
        f"{fetch_meta_html(meta, row_count=len(rows))}"
        f"{related}{data}"
        f'<p class="foot">元ファイル <code>{escape(str(source.relative_to(ROOT)))}</code></p>'
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        ("店舗", OUT / "index.html", "#stores"),
        (store, hub if hub.exists() else None, ""),
        (date_label(day), OUT / day / "index.html", ""),
        (store, store_page, ""),
        (title, None),
    ]
    page = shell(dest, f"{title} / {store}", crumb(dest, trail), body, wide=True)
    write(dest, page)


def build_csv_page(
    source: Path,
    dest: Path,
    store: str,
    machine: str,
    number: str,
    unit_page: Path,
    guide: Path | None,
    spec: Path | None,
    store_page: Path | None = None,
) -> None:
    fieldnames, rows = read_csv(source)
    title = f"{number} {source.stem}"
    charts = ""
    if source.stem != "大当り履歴データ":
        present = [column for column in CHART_COLS if column in fieldnames]
        if source.stem in COUNT_COLS and source.stem in fieldnames:
            present = [source.stem]
        if present:
            charts = f'<div class="charts">{"".join(chart_block(rows, column) for column in present)}</div>'
    if source.stem == "大当り履歴データ":
        data = (
            '<p class="section-label">日付ごとの当り</p>'
            "<p>新しい日付が上。各日内も新しい当りが上。"
            "回数の「-」は、その日の最終スタートです。時刻は当日の当り時刻です。</p>"
            + history_html(rows)
        )
    else:
        note = ""
        if any(name in PROB_COLS for name in fieldnames):
            note = "<p>確率は分母です。772 なら 1/772 と表示しています。</p>"
        data = note + table_html(fieldnames, rows)
    links = [f'<a href="{href(dest, unit_page)}">この台のまとめ</a>']
    if guide:
        links.append(f'<a href="{href(dest, guide)}">攻略</a>')
    if spec:
        links.append(f'<a href="{href(dest, spec)}">スペック</a>')
    machine_html = (
        f'<a class="machine-link" href="{href(dest, guide)}">{escape(machine)}</a>'
        if guide
        else escape(machine)
    )
    body = (
        f'<p class="kicker">{machine_html}</p><h1>{escape(number)} {escape(source.stem)}</h1>'
        f'<div class="related">{"".join(links)}</div>{charts}{data}'
        f'<p class="foot">元ファイル <code>{escape(str(source.relative_to(ROOT)))}</code></p>'
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        (store, store_page, ""),
        (machine, guide or spec or unit_page, ""),
        (number, unit_page, ""),
        (source.stem, None),
    ]
    page = shell(dest, f"{title} / {machine}", crumb(dest, trail), body, wide=True)
    write(dest, page)


def build_unit_page(
    store: str,
    machine: str,
    number: str,
    folder: Path,
    dest: Path,
    siblings: list[tuple[str, Path]],
    guide: Path | None,
    spec: Path | None,
    csv_pages: list[tuple[str, Path]],
    store_page: Path | None = None,
) -> None:
    files = {path.stem: path for path in folder.glob("*.csv")}
    summary_name = "大当り一覧"
    fieldnames, rows = read_csv(files[summary_name]) if summary_name in files else ([], [])
    # 統計は最古〜最新。表表示は table_html 側で新しい上が原則
    chron = rows_oldest_date_first(rows) if rows else []
    latest = chron[-1] if chron else {}
    first = chron[0] if chron else {}
    span = ""
    if first and latest:
        span = f'{escape(first.get("日付", ""))} 〜 {escape(latest.get("日付", ""))}（{escape(latest.get("相対日", ""))}）'
    stats = []
    measure_html = measure_stat_html(folder)
    if measure_html:
        stats.append(measure_html)
    for column, label in (
        ("スタート", "最終スタート"),
        ("累計スタート", "累計スタート"),
        ("大当り回数", "大当り回数"),
        ("初当り回数", "初当り回数"),
        ("最高出玉", "最高出玉"),
        ("大当り確率", "大当り確率"),
        ("初当り確率", "初当り確率"),
        ("チャンス中大当り確率", "チャンス中確率"),
    ):
        if column not in latest:
            continue
        stats.append(
            f'<div class="stat"><span>{escape(label)}</span><b>{escape(fmt_cell(column, latest.get(column, "")))}</b></div>'
        )
    graph_rows = read_csv(files["出玉推移グラフ"])[1] if "出玉推移グラフ" in files else rows
    charts = "".join(chart_block(graph_rows, column) for column in CHART_COLS)
    history = ""
    if "大当り履歴データ" in files:
        _, history_rows = read_csv(files["大当り履歴データ"])
        history = (
            '<p class="section-label">大当り履歴</p>'
            "<p>新しい日付が上（先頭2日を開く）。各日内も新しい当りが上。"
            "回数の「-」は最終スタートです。</p>"
            + history_html(history_rows)
        )
    daily = table_html(fieldnames, rows) if rows else ""
    links = []
    if guide:
        links.append(f'<a href="{href(dest, guide)}">攻略</a>')
    if spec:
        links.append(f'<a href="{href(dest, spec)}">スペック</a>')
    index = next(i for i, (num, _) in enumerate(siblings) if num == number)
    pager = ['<div class="pager">']
    if index > 0:
        prev_num, prev_page = siblings[index - 1]
        pager.append(f'<a href="{href(dest, prev_page)}">← {escape(prev_num)}</a>')
    else:
        pager.append("<span></span>")
    if index + 1 < len(siblings):
        next_num, next_page = siblings[index + 1]
        pager.append(f'<a href="{href(dest, next_page)}">{escape(next_num)} →</a>')
    pager.append("</div>")
    sources = "".join(f'<a href="{href(dest, page)}">{escape(name)}</a>' for name, page in csv_pages)
    machine_html = (
        f'<a class="machine-link" href="{href(dest, guide)}">{escape(machine)}</a>'
        if guide
        else escape(machine)
    )
    body = (
        f'<p class="kicker">{machine_html}</p><h1>台 {escape(number)}</h1>'
        f"<p>{span}</p>"
        f'<div class="related">{"".join(links)}</div>'
        f'<div class="stats">{"".join(stats)}</div>'
        f'<div class="charts">{charts}</div>'
        '<p class="section-label">日別</p>'
        "<p>確率は分母です。772 なら 1/772 と表示しています。</p>"
        f"{daily}{history}"
        '<p class="section-label">元のCSV</p>'
        f'<div class="sources">{sources}</div>'
        + "".join(pager)
    )
    trail = [
        ("Top", OUT / "index.html", ""),
        (store, store_page, ""),
        (machine, guide or spec or (store_page or OUT / "index.html"), ""),
        (number, None),
    ]
    page = shell(dest, f"{number} {machine}", crumb(dest, trail), body, wide=True)
    write(dest, page)


def machine_sections_html(
    dest: Path,
    machines: list[tuple[str, Path | None, Path | None, list[tuple[str, Path, dict[str, str]]]]],
    store: str | None = None,
) -> str:
    plays = play_summary_by_unit(store) if store else play_summary_by_unit()
    machine_plays = play_summary_by_machine()
    blocks = []
    for index, (name, guide, spec, units) in enumerate(machines):
        links = []
        if guide:
            links.append(f'<a href="{href(dest, guide)}">攻略</a>')
        if spec:
            links.append(f'<a href="{href(dest, spec)}">スペック</a>')
        machine_play = machine_plays.get(site_name(name))
        machine_badge = ""
        if machine_play:
            machine_badge = " " + play_badge_html(str(machine_play["date"]))
        chips = []
        for number, page, latest in units:
            start = fmt_cell("スタート", latest.get("スタート", ""))
            wins = fmt_cell("大当り回数", latest.get("大当り回数", ""))
            best = fmt_cell("最高出玉", latest.get("最高出玉", ""))
            estimated = (latest.get("推定/250") or "").strip()
            measure = (latest.get("実測/250") or "").strip()
            rate_lines = []
            if estimated:
                rate_lines.append(
                    f"<small>推定/250玉 {escape(estimated)}</small>"
                )
            if measure:
                rate_lines.append(
                    f"<small>実測/250玉 {escape(measure)}</small>"
                )
            unit_play = None
            if store:
                unit_play = plays.get((store, number))
            else:
                # 店舗不明時は台番号一致の最新
                for (play_store, play_number), row in plays.items():
                    if play_number == number:
                        if unit_play is None or str(row["date"]) > str(unit_play["date"]):
                            unit_play = row
            played_class = " played" if unit_play else ""
            badge = play_badge_html(str(unit_play["date"]), compact=True) if unit_play else ""
            find_extra = f" 打った {fmt_date(str(unit_play['date']))}" if unit_play else ""
            chips.append(
                f'<a class="unit{played_class}" data-find="{escape(number + find_extra)}" '
                f'href="{href(dest, page)}">'
                f"<strong>{escape(number)}</strong>{badge}"
                f"<small>スタート {escape(start)} · 大当り {escape(wins)}</small>"
                f"<small>最高出玉 {escape(best)}</small>"
                f"{''.join(rate_lines)}</a>"
            )
        find_machine = aliases_for(name)
        if machine_play:
            find_machine += f" 打った {fmt_date(str(machine_play['date']))}"
        if guide:
            name_html = (
                f'<a class="machine-link" href="{href(dest, guide)}">{escape(name)}</a>'
            )
        else:
            name_html = escape(name)
        blocks.append(
            f'<section class="machine" id="m{index}" data-find="{escape(find_machine)}">'
            f"<h3>{name_html}{machine_badge} <span class=\"sublinks\">{''.join(links)}</span></h3>"
            f'<div class="units">{"".join(chips)}</div></section>'
        )
    return "".join(blocks)


def card_collapse_script(limit: int = 3) -> str:
    """トップ等のカード一覧で、先頭 limit 件以外を展開ボタンで出す。"""
    return f"""
<script>
(() => {{
  const LIMIT = {limit};
  const applyCardCollapse = () => {{
    document.querySelectorAll('.card-collapse').forEach((box) => {{
      const limit = Number(box.dataset.collapseLimit || LIMIT);
      const cards = [...box.querySelectorAll(':scope > .card')].filter((card) => !card.hidden);
      const expanded = box.classList.contains('is-expanded');
      cards.forEach((card, index) => {{
        card.classList.toggle('is-collapsed', !expanded && index >= limit);
      }});
      let btn = box.nextElementSibling;
      if (!btn || !btn.classList.contains('card-more')) {{
        btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'card-more';
        box.insertAdjacentElement('afterend', btn);
        btn.addEventListener('click', () => {{
          box.classList.toggle('is-expanded');
          applyCardCollapse();
        }});
      }}
      const extra = Math.max(0, cards.length - limit);
      if (extra === 0) {{
        btn.hidden = true;
        box.classList.remove('is-expanded');
        cards.forEach((card) => card.classList.remove('is-collapsed'));
        return;
      }}
      btn.hidden = false;
      const open = box.classList.contains('is-expanded');
      btn.textContent = open ? '閉じる' : `ほか ${{extra}} 件を表示`;
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    }});
  }};
  window.applyCardCollapse = applyCardCollapse;
  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', applyCardCollapse);
  }} else {{
    applyCardCollapse();
  }}
}})();
</script>
"""


def search_script(section_pairs: list[tuple[str, str]]) -> str:
    pairs = ",\n    ".join(f"['{label}', '{box}']" for label, box in section_pairs)
    return f"""
<script>
const q = document.getElementById('q');
const empty = document.getElementById('empty');
const applyCatalogFilter = () => {{
  const query = (q && q.value ? q.value : '').trim().toLowerCase();
  let shown = 0;
  document.querySelectorAll('.machine').forEach((sec) => {{
    const nameHit = !query || sec.dataset.find.toLowerCase().includes(query);
    let any = false;
    sec.querySelectorAll('.unit').forEach((unit) => {{
      const hit = nameHit || unit.dataset.find.toLowerCase().includes(query);
      unit.hidden = !!query && !hit;
      if (!unit.hidden) any = true;
    }});
    sec.hidden = !!query && !any;
    if (!sec.hidden) shown += 1;
  }});
  document.querySelectorAll('.doc-grid .card, .cards .card').forEach((card) => {{
    const box = card.parentElement;
    const kindFilter = (box && box.dataset.kindFilter) || 'all';
    const nameFilter = ((box && box.dataset.nameFilter) || '').trim().toLowerCase();
    const kind = card.dataset.kind || '';
    const find = (card.dataset.find || '').toLowerCase();
    const kindOk = kindFilter === 'all' || !kind || kind === kindFilter;
    const nameOk = !nameFilter || find.includes(nameFilter);
    const textOk = !query || find.includes(query);
    const hit = kindOk && nameOk && textOk;
    card.hidden = !hit;
    if (hit) shown += 1;
  }});
  [
    {pairs}
  ].forEach(([labelId, boxId]) => {{
    const label = document.getElementById(labelId);
    const box = document.getElementById(boxId);
    if (!label || !box) return;
    const any = [...box.querySelectorAll(':scope > .card')].some((el) => !el.hidden);
    const nameFilter = (box.dataset.nameFilter || '').trim();
    // 種類・機種名フィルタだけではバーを残す（すべてに戻せなくなるため）
    label.hidden = !!query && !nameFilter && !any;
    let note = label.nextElementSibling;
    while (note && note.classList.contains('section-note')) {{
      note.hidden = label.hidden;
      note = note.nextElementSibling;
    }}
  }});
  if (empty) empty.hidden = shown !== 0;
  if (typeof window.applyCardCollapse === 'function') window.applyCardCollapse();
}};
if (q) q.addEventListener('input', applyCatalogFilter);
window.applyCatalogFilter = applyCatalogFilter;
</script>
"""


def kind_filter_script() -> str:
    return """
<script>
(() => {
  const bindKind = (barId, boxId) => {
    const bar = document.getElementById(barId);
    const box = document.getElementById(boxId);
    if (!bar || !box) return;
    box.dataset.kindFilter = 'all';
    bar.addEventListener('click', (event) => {
      const btn = event.target.closest('button[data-kind]');
      if (!btn) return;
      const kind = btn.dataset.kind || 'all';
      box.dataset.kindFilter = kind;
      bar.querySelectorAll('button[data-kind]').forEach((el) => {
        el.setAttribute('aria-pressed', el.dataset.kind === kind ? 'true' : 'false');
      });
      if (typeof window.applyCatalogFilter === 'function') window.applyCatalogFilter();
    });
  };
  const bindName = (inputId, boxId) => {
    const input = document.getElementById(inputId);
    const box = document.getElementById(boxId);
    if (!input || !box) return;
    box.dataset.nameFilter = '';
    const apply = () => {
      box.dataset.nameFilter = (input.value || '').trim();
      // 機種名で絞ったときは先頭3件制限を外して結果を全部見せる
      if (box.dataset.nameFilter) box.classList.add('is-expanded');
      else box.classList.remove('is-expanded');
      if (typeof window.applyCatalogFilter === 'function') window.applyCatalogFilter();
    };
    input.addEventListener('input', apply);
  };
  bindKind('guide-kind', 'guide-cards');
  bindName('guide-name', 'guide-cards');
})();
</script>
"""


def guide_sort_script() -> str:
    return """
<script>
(() => {
  const box = document.getElementById('guide-cards');
  const bar = document.getElementById('guide-sort');
  if (!box || !bar) return;
  const cards = [...box.querySelectorAll(':scope > .card')];
  cards.forEach((card, index) => { card.dataset.order = String(index); });

  const num = (card, key) => {
    const raw = card.dataset[key];
    if (raw === undefined || raw === '') return null;
    const n = Number(raw);
    return Number.isFinite(n) ? n : null;
  };

  const apply = (mode) => {
    bar.querySelectorAll('button[data-sort]').forEach((btn) => {
      btn.setAttribute('aria-pressed', btn.dataset.sort === mode ? 'true' : 'false');
    });
    const sorted = [...cards].sort((a, b) => {
      if (mode === 'rush-desc' || mode === 'rush-asc') {
        const av = num(a, 'rushContinue');
        const bv = num(b, 'rushContinue');
        if (av === null && bv === null) return Number(a.dataset.order) - Number(b.dataset.order);
        if (av === null) return 1;
        if (bv === null) return -1;
        const cmp = mode === 'rush-desc' ? bv - av : av - bv;
        if (cmp !== 0) return cmp;
      } else if (mode === 'first-sweet' || mode === 'first-hard') {
        // 分母が小さいほど初当りは甘い
        const av = num(a, 'firstHit');
        const bv = num(b, 'firstHit');
        if (av === null && bv === null) return Number(a.dataset.order) - Number(b.dataset.order);
        if (av === null) return 1;
        if (bv === null) return -1;
        const cmp = mode === 'first-sweet' ? av - bv : bv - av;
        if (cmp !== 0) return cmp;
      } else if (mode === 'entry-desc' || mode === 'entry-asc') {
        const av = num(a, 'rushEntry');
        const bv = num(b, 'rushEntry');
        if (av === null && bv === null) return Number(a.dataset.order) - Number(b.dataset.order);
        if (av === null) return 1;
        if (bv === null) return -1;
        const cmp = mode === 'entry-desc' ? bv - av : av - bv;
        if (cmp !== 0) return cmp;
      }
      return Number(a.dataset.order) - Number(b.dataset.order);
    });
    sorted.forEach((card) => box.appendChild(card));
    if (mode !== 'default') box.classList.add('is-expanded');
    if (typeof window.applyCardCollapse === 'function') window.applyCardCollapse();
    if (typeof window.applyCatalogFilter === 'function') window.applyCatalogFilter();
  };

  bar.addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-sort]');
    if (!btn) return;
    apply(btn.dataset.sort || 'default');
  });
})();
</script>
"""


def rush_notes_html(day: str, store: str) -> str:
    """当日トップに、引き戻し・CZ・ラッシュ後の打ち方を表で出す。"""
    path = _paths.day_store_dir(day, store) / "引き戻しとCZ.md"
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8")
    # 見出しはページ側で付けるので、MD先頭の h1 は落とす
    text = re.sub(r"^# .+\n+", "", text, count=1)
    body = markdown.markdown(text, extensions=["tables"])
    return (
        '<section class="block" id="rush-notes">'
        "<h2>引き戻し・CZ・ラッシュ後の打ち方</h2>"
        f"{body}"
        "</section>"
    )


def build_store_page(
    day: str,
    store: str,
    detail_pages: list[tuple[str, str, Path, str]],
    machines: list[tuple[str, Path | None, Path | None, list[tuple[str, Path, dict[str, str]]]]],
    data_pages: dict[str, Path] | None = None,
) -> Path:
    dest = OUT / day / store / "index.html"
    day_page = OUT / day / "index.html"

    def card(kicker: str, title: str, summary: str, page: Path, find: str) -> str:
        return (
            f'<a class="card" data-find="{escape(find)}" href="{href(dest, page)}">'
            f'<span class="kicker">{escape(kicker)}</span><h3>{escape(title)}</h3>'
            f"<p>{escape(summary)}</p></a>"
        )

    detail_html = "".join(
        card(when, label, summary, page, f"{label} {summary}")
        for label, summary, page, when in detail_pages
    )
    times = [when for *_, when in detail_pages if when != date_label(day)]
    intro_when = times[0] if times else date_label(day)
    machine_html = machine_sections_html(dest, machines, store=store)
    info = store_info_html(store, dest, OUT / "店舗一覧.html")
    hub = OUT / "店舗" / store / "index.html"
    hub_link = (
        f'<p class="related"><a href="{href(dest, hub)}">この店の分析一覧</a></p>'
    )
    raw_nav = raw_data_nav_html(dest, store, day=day, pages=data_pages)
    today = today_iso()
    has_judgment = any(label in JUDGMENT_STEMS for label, *_ in detail_pages)
    if has_judgment and day < today:
        detail_label = "この日の判断"
        detail_note = "スナップショットです。この日付の判断を残しています。"
        intro = f"{escape(date_label(day))}のスナップショットです。分析日時は {escape(intro_when)} です。"
    elif has_judgment:
        detail_label = "当日の判断"
        detail_note = "この日付の判断は追っかけ更新します。再分析で上書きされます。"
        intro = f"{escape(date_label(day))}の判断です。分析日時は {escape(intro_when)} で、この日付は追っかけ更新します。"
    elif day < today:
        detail_label = "この日の記録"
        detail_note = "スナップショットです。この日付の記録を残しています。"
        intro = f"{escape(date_label(day))}のスナップショットです。分析日時は {escape(intro_when)} です。"
    else:
        detail_label = "この日の記録"
        detail_note = "判断はまだありません。収集データです。"
        intro = f"{escape(date_label(day))}の収集データです。判断ができたあと同じ日付を追っかけ更新します。"
    body = f"""
<h1>{escape(store)}</h1>
<p class="intro">{intro}</p>
{hub_link}
{raw_nav}
{info}
<input class="search" id="q" type="search" placeholder="台番号、機種名（なのは、鬼がかり、1088）" autocomplete="off">
<p id="empty" class="empty" hidden>一致するページがありません。</p>
<p class="section-label" id="details">{detail_label}</p>
<p class="section-note">{detail_note}</p>
{rush_notes_html(day, store)}
<div class="doc-grid" id="detail-cards">{detail_html}</div>
<p class="section-label" id="machines">台データ</p>
<div id="machine-list">{machine_html}</div>
<p class="foot">表示を作り直すときは <code>python3 tools/build_html.py</code></p>
{search_script([("details", "detail-cards"), ("machines", "machine-list")])}
"""
    page = shell(
        dest,
        f"{store} / {date_label(day)}",
        crumb(
            dest,
            [
                ("Top", OUT / "index.html", ""),
                ("店舗", OUT / "index.html", "#stores"),
                (store, hub, ""),
                (date_label(day), day_page, ""),
                (store, None),
            ],
        ),
        body,
        wide=True,
    )
    write(dest, page)
    return dest


def build_store_hub(
    store: str,
    analyses: list[tuple[str, str, Path, str]],
    machines: list[tuple[str, Path | None, Path | None, list[tuple[str, Path, dict[str, str]]]]],
    region: str = "",
    station: str = "",
    judgments: list[tuple[str, list[tuple[str, str, Path, str]]]] | None = None,
    data_pages: dict[str, Path] | None = None,
    guides: dict[str, Path] | None = None,
) -> Path:
    """店舗ページ。当日の判断は追っかけ、過去日はスナップショットとして分ける。"""
    dest = OUT / "店舗" / store / "index.html"
    dest.parent.mkdir(parents=True, exist_ok=True)

    today = today_iso()
    by_day = {day: (summary, page, when) for day, summary, page, when in analyses}
    judgment_by_day = {day: pages for day, pages in (judgments or [])}
    stem_order = {stem: index for index, stem in enumerate([*(Path(name).stem for name in DETAIL_ORDER), "分析不可"])}
    live_days = sorted((day for day in by_day if day >= today), reverse=True)
    past_days = sorted((day for day in by_day if day < today), reverse=True)

    def day_card(day: str, prefix: str) -> str:
        summary, page, when = by_day[day]
        labels = judgment_labels(summary)
        text = " · ".join(labels) if labels else summary
        find = f"{day} {when} {summary}"
        return (
            f'<a class="card" data-find="{escape(find)}" href="{href(dest, page)}">'
            f'<span class="kicker">{escape(prefix)} · {escape(when)}</span>'
            f"<h3>{escape(date_label(day))}</h3>"
            f"<p>{escape(text)}</p></a>"
        )

    today_cards: list[str] = []
    for day in live_days:
        pages = sorted(judgment_by_day.get(day, []), key=lambda row: stem_order.get(row[0], 99))
        for label, summary, page, when in pages:
            title = label if day == today else f"{date_label(day)} {label}"
            find = f"{day} {label} {summary} {when}"
            today_cards.append(
                f'<a class="card" data-find="{escape(find)}" href="{href(dest, page)}">'
                f'<span class="kicker">追っかけ · {escape(when)}</span>'
                f"<h3>{escape(title)}</h3>"
                f"<p>{escape(summary)}</p></a>"
            )
    if today_cards:
        today_html = "".join(today_cards)
    elif live_days:
        _summary, page, _when = by_day[live_days[0]]
        today_html = (
            "<p>まだ当日の判断はありません。"
            f'<a href="{href(dest, page)}">この日の収集データ</a>を開けます。</p>'
        )
    else:
        today_html = "<p>まだ当日の判断はありません。</p>"

    past_cards = [day_card(day, "スナップショット") for day in past_days]
    past_html = "".join(past_cards) or "<p>過去の判断はまだありません。</p>"
    past_class = "doc-grid card-collapse" if past_cards else "doc-grid"
    collapse = card_collapse_script(5) if past_cards else ""

    place = " · ".join(part for part in (region, station) if part)
    lead = "当日の判断は追っかけ更新します。日付が変わると、その日の判断はスナップショットとして残ります。"
    place_html = (
        f'<p class="intro">{escape(place)}。{lead}</p>' if place else f'<p class="intro">{lead}</p>'
    )
    info = store_info_html(store, dest, OUT / "店舗一覧.html")
    raw_nav = raw_data_nav_html(dest, store, pages=data_pages)
    irekae_nav = irekae_list_html(dest, store, guides=guides)
    ceiling_nav = ceiling_list_html(dest, store, guides=guides)
    machine_html = machine_sections_html(dest, machines, store=store) if machines else ""
    machines_block = (
        f'<p class="section-label" id="machines">台データ</p>'
        f'<div id="machine-list">{machine_html}</div>'
        if machine_html
        else ""
    )
    search_pairs = [("today", "today-cards"), ("past", "past-cards")]
    if machine_html:
        search_pairs.append(("machines", "machine-list"))
    irekae_block = f"{irekae_nav}\n" if irekae_nav else ""
    ceiling_block = f"{ceiling_nav}\n" if ceiling_nav else ""
    body = f"""
<h1>{escape(store)}</h1>
{place_html}
{raw_nav}
{irekae_block}{ceiling_block}{info}
<input class="search" id="q" type="search" placeholder="日付、判断名、台番号、機種名" autocomplete="off">
<p id="empty" class="empty" hidden>一致するページがありません。</p>
<p class="section-label" id="today">当日の判断（{len(today_cards)}件）</p>
<p class="section-note">同じ日の再分析で、この欄を上書きします。</p>
<div class="doc-grid" id="today-cards">{today_html}</div>
<p class="section-label" id="past">過去の判断（{len(past_cards)}件）</p>
<p class="section-note">日付を過ぎた判断です。開くとその日のスナップショットを確認できます。</p>
<div class="{past_class}" id="past-cards" data-collapse-limit="5">{past_html}</div>
{machines_block}
<p class="foot">分析 MD の置き場は <code>YYYY-MM-DD/{escape(store)}/</code>。当日フォルダだけ追っかけ更新し、過去日はスナップショットです。</p>
{collapse}
{search_script(search_pairs)}
"""
    page = shell(
        dest,
        store,
        crumb(
            dest,
            [
                ("Top", OUT / "index.html", ""),
                ("店舗", OUT / "index.html", "#stores"),
                (store, None),
            ],
        ),
        body,
        wide=True,
    )
    write(dest, page)
    return dest


def build_date_page(day: str, store_cards: list[tuple[str, str, Path, str]]) -> Path:
    dest = OUT / day / "index.html"

    cards = []
    for store, summary, page, when in store_cards:
        cards.append(
            f'<a class="card" data-find="{escape(store)}" href="{href(dest, page)}">'
            f'<span class="kicker">{escape(when)}</span><h3>{escape(store)}</h3>'
            f"<p>{escape(summary)}</p></a>"
        )
    body = f"""
<h1>{escape(date_label(day))}</h1>
<p class="intro">この日に分析した店舗です。店舗を選ぶと判断と台データへ進みます。</p>
<div class="doc-grid">{''.join(cards)}</div>
<p class="foot">表示を作り直すときは <code>python3 tools/build_html.py</code></p>
"""
    page = shell(
        dest,
        date_label(day),
        crumb(dest, [("Top", OUT / "index.html", ""), (date_label(day), None)]),
        body,
        wide=True,
    )
    write(dest, page)
    return dest


def date_cards_sort_script() -> str:
    return """
<script>
(() => {
  const box = document.getElementById('date-cards');
  const bar = document.getElementById('date-sort');
  if (!box || !bar) return;
  const cards = [...box.querySelectorAll('.card')];
  cards.forEach((card, index) => { card.dataset.order = String(index); });
  const keyOf = (card, mode) => {
    if (mode === 'region') return card.dataset.region || 'その他';
    if (mode === 'station') return card.dataset.station || '未設定';
    return '';
  };
  const apply = (mode) => {
    bar.querySelectorAll('button').forEach((btn) => {
      const on = btn.dataset.sort === mode;
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const sorted = [...cards].sort((a, b) => {
      if (mode === 'region' || mode === 'station') {
        const cmp = keyOf(a, mode).localeCompare(keyOf(b, mode), 'ja');
        if (cmp !== 0) return cmp;
      }
      return Number(a.dataset.order) - Number(b.dataset.order);
    });
    sorted.forEach((card) => box.appendChild(card));
    if (typeof window.applyCardCollapse === 'function') window.applyCardCollapse();
  };
  bar.addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-sort]');
    if (!btn) return;
    apply(btn.dataset.sort);
  });
})();
</script>
"""


def store_cards_sort_script() -> str:
    return """
<script>
(() => {
  const box = document.getElementById('store-cards');
  const bar = document.getElementById('store-sort');
  if (!box || !bar) return;
  const cards = [...box.querySelectorAll('.card')];
  const keyOf = (card, mode) => {
    if (mode === 'region') return card.dataset.region || 'その他';
    if (mode === 'station') return card.dataset.station || '未設定';
    return '';
  };
  const apply = (mode) => {
    bar.querySelectorAll('button').forEach((btn) => {
      const on = btn.dataset.sort === mode;
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    const sorted = [...cards].sort((a, b) => {
      if (mode === 'newest') {
        const cmp = Number(b.dataset.count || 0) - Number(a.dataset.count || 0);
        if (cmp !== 0) return cmp;
        return Number(a.dataset.order) - Number(b.dataset.order);
      }
      if (mode === 'region' || mode === 'station') {
        const cmp = keyOf(a, mode).localeCompare(keyOf(b, mode), 'ja');
        if (cmp !== 0) return cmp;
      }
      return Number(a.dataset.order) - Number(b.dataset.order);
    });
    sorted.forEach((card) => box.appendChild(card));
    if (typeof window.applyCardCollapse === 'function') window.applyCardCollapse();
  };
  bar.addEventListener('click', (event) => {
    const btn = event.target.closest('button[data-sort]');
    if (!btn) return;
    apply(btn.dataset.sort);
  });
})();
</script>
"""


def build_index(
    store_cards: list[tuple[str, str, str, Path, str]],
    guide_cards: list[
        tuple[str, str, Path, Path | None, list[tuple[str, Path]], dict[str, float | None]]
    ],
    spec_cards: list[
        tuple[str, str, Path, Path | None, list[tuple[str, Path]], list[str]]
    ],
    explain_cards: list[tuple[str, str, Path]] | None = None,
    store_hub_cards: list[tuple[str, str, Path, str, str, int]] | None = None,
    store_regions: dict[str, str] | None = None,
    store_stations: dict[str, str] | None = None,
    slot_cards: list[tuple[str, str, Path, str]] | None = None,
) -> None:
    """store_cards: (day, store, summary, store_page, when)
    store_hub_cards: (store, summary, hub_page, region, station, count)
    explain_cards: (title, summary, page)
    """
    dest = OUT / "index.html"
    regions = store_regions or {}
    stations = store_stations or {}
    explain_cards = explain_cards or []
    store_hub_cards = store_hub_cards or []
    slot_cards = slot_cards or []

    explain_html = []
    for title, summary, page in explain_cards:
        kicker = "店舗" if "店舗" in title else "解説"
        explain_html.append(
            f'<a class="card" data-find="{escape(title)} {escape(summary)}" href="{href(dest, page)}">'
            f'<span class="kicker">{escape(kicker)}</span><h3>{escape(title)}</h3>'
            f"<p>{escape(summary)}</p></a>"
        )

    store_html = []
    for index, (store, summary, page, region, station, count) in enumerate(store_hub_cards):
        store_html.append(
            f'<a class="card" data-find="{escape(store)} {escape(region)} {escape(station)} {escape(summary)}" '
            f'data-region="{escape(region)}" data-station="{escape(station)}" '
            f'data-count="{count}" data-order="{index}" href="{href(dest, page)}">'
            f'<span class="kicker">{escape(region)} · {escape(station)} · {count}件</span>'
            f"<h3>{escape(store)}</h3>"
            f"<p>{escape(summary)}</p></a>"
        )

    date_html = []
    for day, store, summary, page, when in store_cards:
        region = regions.get(store) or guess_region(store)
        station = stations.get(store) or guess_station(store)
        date_html.append(
            f'<a class="card" data-find="{escape(day)} {escape(store)} {escape(region)} {escape(station)} {escape(summary)}" '
            f'data-region="{escape(region)}" data-station="{escape(station)}" href="{href(dest, page)}">'
            f'<span class="kicker">{escape(when)} · {escape(region)} · {escape(station)}</span>'
            f"<h3>{escape(store)}</h3>"
            f"<p>{escape(summary)}</p></a>"
        )

    kind_bar = (
        '<button type="button" data-kind="all" aria-pressed="true">すべて</button>'
        '<button type="button" data-kind="P" aria-pressed="false">P</button>'
        '<button type="button" data-kind="e" aria-pressed="false">e</button>'
        '<button type="button" data-kind="その他" aria-pressed="false">その他</button>'
    )

    machine_plays = play_summary_by_machine()

    guide_html = []
    for title, summary, page, spec, units, rates in guide_cards:
        extra_bits = []
        if units:
            extra_bits.append(f"<span>台 {len(units)}</span>")
        extra = f'<div class="links">{"".join(extra_bits)}</div>' if extra_bits else ""
        kind = machine_letter_kind(title)
        play = machine_plays.get(site_name(title))
        play_find = f" 打った {fmt_date(str(play['date']))}" if play else ""
        find = f"{aliases_for(title)} {kind} " + " ".join(num for num, _ in units) + play_find
        play_tag = play_tag_html(str(play["date"])) if play else ""
        rate_bits = []
        cont = rates.get("continue_pct")
        entry = rates.get("entry_pct")
        first_den = rates.get("first_hit_den")
        if cont is not None:
            rate_bits.append(f"継続 {cont:g}%")
            find += f" 継続{cont:g}"
        if entry is not None:
            rate_bits.append(f"突入 {entry:g}%")
            find += f" 突入{entry:g}"
        if first_den is not None:
            den_txt = f"{first_den:g}"
            rate_bits.append(f"初当 1/{den_txt}")
            find += f" 初当1/{den_txt}"
        rate_line = (
            f'<p class="rate-line">{escape(" · ".join(rate_bits))}</p>' if rate_bits else ""
        )
        play_tags = f'<div class="tags">{play_tag}</div>' if play_tag else ""
        data_rush = "" if cont is None else f"{cont:g}"
        data_entry = "" if entry is None else f"{entry:g}"
        data_first = "" if first_den is None else f"{first_den:g}"
        guide_html.append(
            f'<div class="card" data-kind="{escape(kind)}" data-find="{escape(find)}" '
            f'data-rush-continue="{escape(data_rush)}" data-rush-entry="{escape(data_entry)}" '
            f'data-first-hit="{escape(data_first)}">'
            f'<a href="{href(dest, page)}"><span class="kicker">攻略 · {escape(kind)}</span>'
            f"<h3>{escape(title)}</h3>"
            f"{rate_line}"
            f"<p>{escape(summary)}</p>"
            f"{play_tags}</a>{extra}</div>"
        )

    spec_html = []
    for title, summary, page, guide, units, tags in spec_cards:
        extra = ""
        if guide:
            extra = f'<div class="links"><a href="{href(dest, guide)}">攻略</a></div>'
        kind = machine_letter_kind(title)
        play = machine_plays.get(site_name(title))
        play_find = f" 打った {fmt_date(str(play['date']))}" if play else ""
        find = " ".join(
            [aliases_for(title), kind, *tags, *(num for num, _ in units)]
        ) + play_find
        tag_bits = list(tags)
        tags_html = (
            '<div class="tags">'
            + "".join(
                f'<span class="{tag_class(tag)}">{escape(tag)}</span>' for tag in tag_bits
            )
            + (play_tag_html(str(play["date"])) if play else "")
            + "</div>"
            if tag_bits or play
            else ""
        )
        spec_html.append(
            f'<div class="card" data-kind="{escape(kind)}" data-find="{escape(find)}">'
            f'<a href="{href(dest, page)}"><span class="kicker">スペック · {escape(kind)}</span>'
            f"<h3>{escape(title)}</h3>"
            f"<p>{escape(summary)}</p>{tags_html}</a>{extra}</div>"
        )

    result_rows = play_result_rows()
    play_page = OUT / "プレイ結果" / "index.html"
    totals = play_totals(result_rows)
    play_html = [play_result_card_html(dest, row) for row in result_rows]
    plays_block = ""
    if play_html or load_play_records():
        more = (
            f'<p class="related"><a href="{href(dest, play_page)}">プレイ結果一覧・累計収支を見る</a></p>'
        )
        if play_html:
            plays_block = (
                '<div class="section-head" id="plays">'
                '<p class="section-label">プレイ結果</p>'
                "</div>"
                f"{play_totals_html(totals)}"
                f'<div class="doc-grid card-collapse" id="play-cards" data-collapse-limit="3">{"".join(play_html)}</div>'
                f"{play_roi_script()}"
                f"{more}"
            )
        else:
            plays_block = (
                '<div class="section-head" id="plays">'
                '<p class="section-label">プレイ結果</p>'
                "</div>"
                '<p class="intro">打った台の記録はあるが、収支が入っている行はまだありません。'
                '<code>プレイ履歴.md</code> に収支を追記するとここに出ます。</p>'
                f"{more}"
            )

    explain_block = ""
    search_pairs = [
        ("stores", "store-cards"),
        ("dates", "date-cards"),
        ("guide", "guide-cards"),
        ("slot", "slot-cards"),
    ]
    if play_html:
        search_pairs.insert(2, ("plays", "play-cards"))
    if explain_html:
        explain_block = (
            '<p class="section-label" id="explain">解説</p>'
            f'<div class="doc-grid card-collapse" id="explain-cards" data-collapse-limit="3">{"".join(explain_html)}</div>'
        )
        search_pairs = [("explain", "explain-cards"), *search_pairs]

    store_block = (
        '<div class="section-head" id="stores">'
        '<p class="section-label">店舗</p>'
        '<div class="sort-bar" id="store-sort" role="group" aria-label="店舗の並び">'
        '<button type="button" data-sort="newest" aria-pressed="true">分析が多い順</button>'
        '<button type="button" data-sort="region" aria-pressed="false">地域順</button>'
        '<button type="button" data-sort="station" aria-pressed="false">最寄り駅順</button>'
        "</div></div>"
        f'<div class="doc-grid card-collapse" id="store-cards" data-collapse-limit="3">{"".join(store_html)}</div>'
        if store_html
        else ""
    )

    tool_page = OUT / "tools" / "index.html"
    slot_html = []
    for title, summary, page, kicker in slot_cards:
        slot_html.append(
            f'<a class="card" data-find="{escape(kicker)} {escape(title)} {escape(summary)}" '
            f'href="{href(dest, page)}">'
            f'<span class="kicker">{escape(kicker)}</span><h3>{escape(title)}</h3>'
            f"<p>{escape(summary)}</p></a>"
        )
    slot_home = OUT / "スマスロ" / "index.html"
    slot_block = ""
    if slot_html:
        slot_block = (
            '<div class="section-head" id="slot">'
            '<p class="section-label">スマスロ</p>'
            "</div>"
            '<p class="intro">パチンコの攻略・台分析とは別枠。選び方、用語、人気機種。'
            "遊び方、選び方、用語、人気機種。計算は枚数と機械割で、玉の回転率は使わない。</p>"
            f'<div class="cards" id="slot-cards">{"".join(slot_html)}</div>'
            f'<p class="related"><a href="{href(dest, slot_home)}">スマスロのページ一覧</a></p>'
            f"{slot_tools_markup(compact=True, more_href=href(dest, tool_page, '#slot-ev'), dest=dest)}"
        )
    machines = load_machine_borders()
    stores = load_store_exchanges()
    tools_block = (
        '<p class="section-label" id="tools">ツール</p>'
        f'{cashout_markup(stores, compact=True)}'
        f'{rotation_calc_markup(compact=True)}'
        f'{exchange_profit_markup(machines, stores, compact=True, dest=dest)}'
        f'<p class="calc-more"><a href="{href(dest, tool_page)}">計算ツールを開く</a></p>'
    )

    toc_links = [
        ("ツール", "#tools"),
        *( [("解説", "#explain")] if explain_html else [] ),
        *( [("店舗", "#stores")] if store_html else [] ),
        ("分析日", "#dates"),
        *( [("プレイ結果", href(dest, play_page))] if plays_block else [] ),
        ("攻略情報", "#guide"),
        ("スマスロ", "#slot"),
    ]
    toc_nav = "".join(
        f'<a href="{anchor}">{escape(label)}</a>' for label, anchor in toc_links
    )
    index_toc = (
        '<details class="toc-panel">'
        "<summary>目次</summary>"
        f"<nav>{toc_nav}</nav>"
        "</details>"
    )

    body = f"""
<p class="intro">店舗または日付から詳細へ進みます。攻略（スペック込み）は店舗共通です。</p>
{index_toc}
{tools_block}
{slot_block}
<input class="search" id="q" type="search" placeholder="日付、店舗、地域、駅、機種名（町田駅、中山、なのは、獣王）" autocomplete="off">
<p id="empty" class="empty" hidden>一致するページがありません。</p>
{explain_block}
{store_block}
<div class="section-head" id="dates">
  <p class="section-label">分析日</p>
  <div class="sort-bar" id="date-sort" role="group" aria-label="分析日の並び">
    <button type="button" data-sort="newest" aria-pressed="true">新しい順</button>
    <button type="button" data-sort="region" aria-pressed="false">地域順</button>
    <button type="button" data-sort="station" aria-pressed="false">最寄り駅順</button>
  </div>
</div>
<div class="doc-grid card-collapse" id="date-cards" data-collapse-limit="3">{''.join(date_html)}</div>
{plays_block}
<div class="section-head" id="guide">
  <p class="section-label">攻略情報</p>
  <div class="section-tools">
    <input class="section-filter" id="guide-name" type="search" placeholder="機種名（なのは、鬼がかり）" autocomplete="off" aria-label="攻略情報を機種名で絞り込み">
    <div class="sort-bar" id="guide-kind" role="group" aria-label="攻略情報の種類">
      {kind_bar}
    </div>
    <div class="sort-bar" id="guide-sort" role="group" aria-label="攻略情報の並び">
      <button type="button" data-sort="default" aria-pressed="true">標準</button>
      <button type="button" data-sort="rush-desc" aria-pressed="false">継続率↓</button>
      <button type="button" data-sort="rush-asc" aria-pressed="false">継続率↑</button>
      <button type="button" data-sort="first-sweet" aria-pressed="false">初当り甘い順</button>
      <button type="button" data-sort="first-hard" aria-pressed="false">初当り辛い順</button>
      <button type="button" data-sort="entry-desc" aria-pressed="false">突入率↓</button>
      <button type="button" data-sort="entry-asc" aria-pressed="false">突入率↑</button>
    </div>
  </div>
</div>
<p class="related"><a href="攻略情報/スペック一覧.html">全機種スペック一覧（ソート可）</a> · <a href="攻略情報/ユーザー評価一覧.html">ユーザー評価が高い順</a></p>
<div class="cards card-collapse" id="guide-cards" data-collapse-limit="3">{''.join(guide_html)}</div>
<p class="foot">表示を作り直すときは <code>python3 tools/build_html.py</code></p>
{card_collapse_script(3)}
{search_script(search_pairs)}
{date_cards_sort_script()}
{store_cards_sort_script()}
{kind_filter_script()}
{guide_sort_script()}
"""
    page = shell(dest, "wop", "", body, wide=True)
    write(dest, page)


def main(argv: list[str] | None = None) -> None:
    global _PLAY_CACHE, _GUIDE_META_CACHE
    import argparse

    ap = argparse.ArgumentParser(description="Markdown/CSV → docs HTML")
    ap.add_argument(
        "--full",
        action="store_true",
        help="全HTMLを消してから再生成（既定は増分: 当日＋直近とハブ中心）",
    )
    ap.add_argument(
        "--incremental",
        action="store_true",
        help="増分ビルド（台データ個別HTMLは既存を流用）",
    )
    ap.add_argument("--days", default="", help="カンマ区切り YYYY-MM-DD（増分の対象日）")
    args = ap.parse_args(argv)
    incremental = (not args.full) or args.incremental
    if args.full:
        incremental = False

    _PLAY_CACHE = None
    _GUIDE_META_CACHE = None
    built_at = refresh_pages_built_at()
    mode_label = "incremental" if incremental else "full"
    print(f"pages built_at={built_at}（JST） mode={mode_label}")
    if not incremental:
        for path in OUT.rglob("*.html"):
            path.unlink()

    guide_sources = sorted((_paths.guides_dir()).glob("*.md"))
    slot_sources = sorted(SLOT_DIR.glob("*.md")) if SLOT_DIR.is_dir() else []
    explain_dir = _paths.explain_dir()
    explain_sources = sorted(explain_dir.glob("*.md")) if explain_dir.is_dir() else []
    day_stores = discover_day_stores()
    from datetime import datetime as _dt, timedelta as _td
    from zoneinfo import ZoneInfo as _TZ

    today = _dt.now(_TZ("Asia/Tokyo")).date()
    rebuild_days: set[str] | None = None
    if incremental:
        rebuild_days = {today.isoformat(), (today - _td(days=1)).isoformat()}
        if args.days:
            rebuild_days.update(d.strip() for d in args.days.split(",") if d.strip())
        print(f"incremental rebuild_days={sorted(rebuild_days)}")
    store_names = load_store_names()
    for _, store, _ in day_stores:
        if store not in store_names:
            store_names.append(store)

    guide_out = {
        site_name(path.stem): OUT / "攻略情報" / f"{site_name(path.stem)}.html" for path in guide_sources
    }
    explain_out = {
        site_name(path.stem): OUT / "解説" / f"{site_name(path.stem)}.html" for path in explain_sources
    }
    slot_out = {
        site_name(path.stem): OUT / "スマスロ" / f"{site_name(path.stem)}.html" for path in slot_sources
    }
    # スペックは攻略へ統合済み。互換のため空マップを渡す。
    spec_out: dict[str, Path] = {}

    # 台データ HTML は店舗直下に置き、日付をまたいで共有する。
    # パンくずは直近の分析日の店舗ページへ戻す。
    latest_store_page: dict[str, Path] = {}
    for day, store, _ in day_stores:
        latest_store_page.setdefault(store, OUT / day / store / "index.html")

    store_machine_index: dict[str, list[tuple[str, Path | None, Path | None, list[tuple[str, Path, dict[str, str]]]]]] = {}
    units_by_store_machine: dict[str, dict[str, list[tuple[str, Path]]]] = {}
    unit_map_base: dict[str, Path] = {}

    for store in store_names:
        machines = list_machines(store)
        units_by_machine: dict[str, list[tuple[str, Path]]] = {}
        index_machines = []
        store_page = latest_store_page.get(store)
        for name, units in machines:
            key = site_name(name)
            guide = guide_out.get(key)
            spec = spec_out.get(key)
            sibling_pages = [
                (number, OUT / store / site_name(name) / number / "index.html") for number, _ in units
            ]
            units_by_machine[key] = sibling_pages
            index_units = []
            for number, folder in units:
                unit_page = OUT / store / key / number / "index.html"
                if not incremental:
                    csv_pages = []
                    for csv_path in sorted(folder.glob("*.csv")):
                        csv_dest = unit_page.parent / f"{csv_path.stem}.html"
                        build_csv_page(
                            csv_path,
                            csv_dest,
                            store,
                            name,
                            number,
                            unit_page,
                            guide,
                            spec,
                            store_page,
                        )
                        csv_pages.append((csv_path.stem, csv_dest))
                    build_unit_page(
                        store,
                        name,
                        number,
                        folder,
                        unit_page,
                        sibling_pages,
                        guide,
                        spec,
                        csv_pages,
                        store_page,
                    )
                latest = {}
                if not incremental:
                    summary = folder / "大当り一覧.csv"
                    if summary.exists():
                        _, rows = read_csv(summary)
                        if rows:
                            latest = dict(rows[-1])
                    estimated = estimate_rate_from_history(folder)
                    if estimated:
                        latest["推定/250"] = str(estimated["text"])
                        latest["推定raw"] = str(estimated["raw"])
                    measure = latest_measure(folder)
                    if measure:
                        latest["実測/250"] = measure_display_text(measure)
                        when = (measure.get("日時") or measure.get("日付") or "").strip()
                        if when:
                            latest["実測日時"] = when
                index_units.append((number, unit_page, latest))
                unit_map_base[number] = unit_page
            index_machines.append((name, guide, spec, index_units))
        store_machine_index[store] = index_machines
        units_by_store_machine[store] = units_by_machine

    # 攻略・スペックは全店舗の台番号をリンク対象にする
    all_units_by_machine: dict[str, list[tuple[str, Path]]] = {}
    for units_by_machine in units_by_store_machine.values():
        for key, units in units_by_machine.items():
            all_units_by_machine.setdefault(key, []).extend(units)

    def unit_map_for(dest: Path) -> dict[str, str]:
        return {number: href(dest, page) for number, page in unit_map_base.items()}

    for source in guide_sources:
        dest = guide_out[site_name(source.stem)]
        build_markdown(
            source,
            dest,
            [("Top", OUT / "index.html", ""), ("攻略情報", OUT / "index.html", "#guide")],
            unit_map_for(dest),
            guide_out,
            spec_out,
            all_units_by_machine,
        )
    for source in explain_sources:
        dest = explain_out[site_name(source.stem)]
        build_markdown(
            source,
            dest,
            [("Top", OUT / "index.html", ""), ("解説", OUT / "index.html", "#explain")],
            unit_map_for(dest),
            guide_out,
            spec_out,
            all_units_by_machine,
        )
    slot_home = OUT / "スマスロ" / "index.html"
    for source in slot_sources:
        dest = slot_out[site_name(source.stem)]
        build_markdown(
            source,
            dest,
            [("Top", OUT / "index.html", ""), ("スマスロ", slot_home, "")],
            {},
            slot_out,
            {},
            {},
            guide_source=SLOT_DIR,
        )

    stores_by_day: dict[str, list[tuple[str, str, Path]]] = {}
    for day, store, folder in day_stores:
        stores_by_day.setdefault(day, []).append((day, store, folder))

    store_judgments: dict[str, list[tuple[str, list[tuple[str, str, Path, str]]]]] = {}
    index_store_cards: list[tuple[str, str, str, Path, str]] = []
    for day, entries in stores_by_day.items():
        do_rebuild = rebuild_days is None or day in rebuild_days
        day_store_cards: list[tuple[str, str, Path, str]] = []
        for _, store, folder in entries:
            detail_sources = [folder / name for name in DETAIL_ORDER if (folder / name).exists()]
            for path in sorted(folder.glob("*.md")):
                if path not in detail_sources:
                    detail_sources.append(path)

            units_by_machine = units_by_store_machine.get(store, {})
            detail_pages: list[tuple[str, str, Path, str]] = []
            for source in detail_sources:
                dest = OUT / day / store / f"{source.stem}.html"
                text = source.read_text(encoding="utf-8")
                when = analysis_time_label(text, day)
                if do_rebuild:
                    build_markdown(
                        source,
                        dest,
                        [
                            ("Top", OUT / "index.html", ""),
                            ("店舗", OUT / "index.html", "#stores"),
                            (store, OUT / "店舗" / store / "index.html", ""),
                            (date_label(day), OUT / day / "index.html", ""),
                            (store, OUT / day / store / "index.html", ""),
                        ],
                        unit_map_for(dest),
                        guide_out,
                        spec_out,
                        units_by_machine,
                    )
                detail_pages.append((source.stem, blurb(text), dest, when))

            judgment_pages = [row for row in detail_pages if row[0] in JUDGMENT_STEMS]
            store_judgments.setdefault(store, []).append((day, judgment_pages))

            store_page = OUT / day / store / "index.html"
            if do_rebuild:
                store_page = build_store_page(
                    day,
                    store,
                    detail_pages,
                    store_machine_index.get(store, []),
                )
                for csv_path in sorted(folder.glob("*.csv")):
                    if csv_path.stem in {"実測回転"} or ".local" in csv_path.name:
                        continue
                    csv_dest = OUT / day / store / f"{csv_path.stem}.html"
                    build_raw_csv_page(
                        csv_path,
                        csv_dest,
                        store=store,
                        day=day,
                        store_page=store_page,
                        guides=guide_out,
                        unit_map=unit_map_for(csv_dest),
                    )
            summary = " · ".join(label for label, *_ in detail_pages) or "詳細なし"
            store_when = next(
                (when for *_, when in detail_pages if when != date_label(day)),
                date_label(day),
            )
            day_store_cards.append((store, summary, store_page, store_when))
            index_store_cards.append((day, store, summary, store_page, store_when))

        if do_rebuild:
            build_date_page(day, day_store_cards)

            # 日付直下の MD（店舗横断メモ・README・取得結果など）も HTML 化する。
            day_root = _paths.day_dir(day)
            if day_root.is_dir():
                for source in sorted(day_root.glob("*.md")):
                    if ".local" in source.name:
                        continue
                    dest = OUT / day / f"{source.stem}.html"
                    build_markdown(
                        source,
                        dest,
                        [
                            ("Top", OUT / "index.html", ""),
                            (date_label(day), OUT / day / "index.html", ""),
                        ],
                        unit_map_for(dest),
                        guide_out,
                        spec_out,
                        all_units_by_machine,
                    )

    # トップは新しい分析日時順で店舗カードを出す（日付ページと同じ見た目）
    def _when_sort_key(item: tuple[str, str, str, Path, str]) -> str:
        day, _store, _summary, _page, when = item
        m = re.search(r"(\d{1,2}):(\d{2})", when)
        hhmm = f"{int(m.group(1)):02d}{int(m.group(2)):02d}" if m else "0000"
        return f"{day}-{hhmm}"

    index_store_cards.sort(key=_when_sort_key, reverse=True)

    explain_cards = []
    for source in explain_sources:
        text = source.read_text(encoding="utf-8")
        key = site_name(source.stem)
        explain_cards.append((title_of(text, source.stem), blurb(text), explain_out[key]))

    # 店舗一覧.md を公開ページにし、解説カード先頭に載せる。
    if STORES_FILE.exists():
        stores_dest = OUT / "店舗一覧.html"
        build_markdown(
            STORES_FILE,
            stores_dest,
            [("Top", OUT / "index.html", ""), ("店舗一覧", None)],
            unit_map_for(stores_dest),
            guide_out,
            spec_out,
            all_units_by_machine,
        )
        stores_text = STORES_FILE.read_text(encoding="utf-8")
        explain_cards.insert(
            0,
            (title_of(stores_text, "店舗一覧"), blurb(stores_text), stores_dest),
        )

    guide_cards = []
    for source in guide_sources:
        text = source.read_text(encoding="utf-8")
        key = site_name(source.stem)
        units = all_units_by_machine.get(key, [])
        rates = parse_guide_rates(text)
        guide_cards.append(
            (
                title_of(text, source.stem),
                blurb(text),
                guide_out[key],
                None,
                units,
                rates,
            )
        )

    spec_cards: list[
        tuple[str, str, Path, Path | None, list[tuple[str, Path]], list[str]]
    ] = []

    machines = load_machine_borders()
    stores = load_store_exchanges()
    build_tools_page(machines, stores)
    build_plays_page()
    build_store_pnl_page()

    regions = load_store_regions()
    stations = load_store_stations()
    by_store: dict[str, list[tuple[str, str, Path, str]]] = {}
    for day, store, summary, page, when in index_store_cards:
        by_store.setdefault(store, []).append((day, summary, page, when))

    store_hub_cards: list[tuple[str, str, Path, str, str, int]] = []
    # 店舗一覧の全店＋分析がある店（フロアマップのみの店も含む）
    hub_stores = list(dict.fromkeys([*load_store_names(), *sorted(by_store)]))
    # 店舗下層の最新全台一覧・出玉ランキング（CSVがある店だけ）
    store_data_pages: dict[str, dict[str, Path]] = {}
    for store in hub_stores:
        pages = build_store_data_pages(
            store,
            guides=guide_out,
            unit_map=unit_map_for(store_data_page_paths(store)[ALL_UNITS_KIND]),
        )
        if pages:
            store_data_pages[store] = pages
    for store in hub_stores:
        analyses = by_store.get(store, [])
        hub = build_store_hub(
            store,
            analyses,
            store_machine_index.get(store, []),
            regions.get(store) or guess_region(store),
            stations.get(store) or guess_station(store),
            store_judgments.get(store, []),
            store_data_pages.get(store),
            guides=guide_out,
        )
        if analyses:
            latest = max(analyses, key=lambda row: row[0])
            summary = f"最新 {date_label(latest[0])} · {latest[1]}"
        else:
            summary = "店舗情報・フロアマップ"
        store_hub_cards.append(
            (
                store,
                summary,
                hub,
                regions.get(store) or guess_region(store),
                stations.get(store) or guess_station(store),
                len(analyses),
            )
        )
    # 件数の多い店を先に（目次の初期並び）
    store_hub_cards.sort(key=lambda row: (-row[5], row[0]))

    slot_rows: list[tuple[int, str, str, Path, str]] = []
    for source in slot_sources:
        text = source.read_text(encoding="utf-8")
        title = title_of(text, source.stem)
        page = slot_out[site_name(source.stem)]
        if source.stem == "遊び方":
            kicker, order = "遊び方", 0
        elif source.stem == "選び方":
            kicker, order = "選び方", 1
        elif source.stem == "用語一覧":
            kicker, order = "用語", 2
        elif source.stem == "index":
            kicker, order = "一覧", 3
        else:
            rank_m = re.search(r"人気順\s*\|\s*(\d+)", text)
            rank = int(rank_m.group(1)) if rank_m else 99
            kicker, order = f"人気{rank}位", 10 + rank
        maker_m = re.search(r"^\|\s*メーカー\s*\|\s*([^|]+)\|", text, re.M)
        maker = maker_m.group(1).strip() if maker_m else ""
        summary = blurb(text)
        if maker and maker not in summary:
            summary = f"{maker}。{summary}"
        slot_rows.append((order, title, summary, page, kicker))
    slot_cards_sorted = [
        (title, summary, page, kicker)
        for _order, title, summary, page, kicker in sorted(slot_rows, key=lambda row: row[0])
    ]

    build_index(
        index_store_cards,
        guide_cards,
        spec_cards,
        explain_cards,
        store_hub_cards,
        regions,
        stations,
        slot_cards_sorted,
    )
    build_specs_list_page(guide_out)
    build_user_ratings_page(guide_out)
    # 攻略情報の盤面図解など、Markdown から参照する静的画像を docs へコピーする。
    guide_images = _paths.guides_dir() / "images"
    if guide_images.is_dir():
        dest_images = OUT / "攻略情報" / "images"
        if dest_images.exists():
            shutil.rmtree(dest_images)
        shutil.copytree(guide_images, dest_images)
    # 旧 機種スペック 公開物が残らないようにする
    legacy_spec = OUT / "機種スペック"
    if legacy_spec.exists():
        shutil.rmtree(legacy_spec)

    # 店舗フロアマップなど、店舗画像/<店名>/ を docs/店舗/<店名>/ へコピーする。
    store_images_root = _paths.store_images_dir()
    if store_images_root.is_dir():
        for store_dir in sorted(store_images_root.iterdir()):
            if not store_dir.is_dir():
                continue
            dest_dir = OUT / "店舗" / store_dir.name
            dest_dir.mkdir(parents=True, exist_ok=True)
            for path in store_dir.iterdir():
                if path.is_file() and path.suffix.lower() in {
                    ".jpg",
                    ".jpeg",
                    ".png",
                    ".webp",
                    ".svg",
                    ".gif",
                }:
                    shutil.copy2(path, dest_dir / path.name)

    (OUT / ".nojekyll").write_text("", encoding="utf-8")
    for path in sorted(OUT.rglob("*"), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    html_count = sum(1 for _ in OUT.rglob("*.html"))
    print(f"wrote {html_count} html files under {OUT}")


if __name__ == "__main__":
    main()


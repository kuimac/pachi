#!/usr/bin/env python3
"""全台CSV＋出玉ランキングから判断 MD を自動生成する（エージェント不要）。

出力（YYYY-MM-DD/<店>/）:
  台分析.md / 天井ある台.md / 天井狙い目.md / 期待値が高い台.md
  午後狙い目.md or 朝イチ狙い目.md / 重要ポイント.md / スタート多・大当り少ランキング（上位20）
  データ無しのときは 分析不可.md

例:
  python3 tools/analyze_store.py --store 楽園池袋店
  python3 tools/analyze_store.py --store 楽園町田店 --mode afternoon
  python3 tools/analyze_store.py --store 楽園町田店 --rankings-only
  # 複数店は店ごとに叩く
  for s in 楽園池袋店 楽園町田店; do
    python3 tools/analyze_store.py --store "$s" --mode afternoon
  done

データ取得後の全台確率・ランキング更新は `tools/update_hit_rates.py`（AI不使用）。
`--rankings-only` は互換用。中身は update_hit_rates に委譲する。
"""

from __future__ import annotations

import argparse
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from paths import day_store_dir, guides_dir  # noqa: E402

import brief  # noqa: E402
from store_registry import can_collect, require_one_store  # noqa: E402

TZ = ZoneInfo("Asia/Tokyo")


def now_tokyo() -> datetime:
    return datetime.now(TZ)


def default_day() -> str:
    n = now_tokyo()
    if n.hour < 10:
        return (n - timedelta(days=1)).strftime("%Y-%m-%d")
    return n.strftime("%Y-%m-%d")


def exchange_note(store: str) -> str:
    blocks = brief.load_store_blocks().get(store) or {}
    exch = blocks.get("交換", "—")
    cash = blocks.get("換金単価", "")
    lend = blocks.get("貸出", "")
    parts = [f"交換{exch}"]
    if cash:
        parts.append(f"換金単価{cash}")
    if lend:
        parts.append(f"貸出{lend}")
    parts.append("分析BDは4パチ250玉交換基準・等価と28玉を併記")
    parts.append("町田楽園の3.75円/発は町田のみ")
    return "・".join(parts)


def bd_pair(meta: dict) -> str:
    """等価と28玉を必ず併記。"""
    eq = meta.get("bd_eq") or "—"
    b28 = meta.get("bd28") or "—"
    return f"等価{eq} / 28玉{b28}"


def bd_stop(meta: dict) -> str:
    eq = meta.get("bd_eq") or "—"
    b28 = meta.get("bd28") or "—"
    return f"等価{eq}未満または28玉{b28}未満で即切（未測は切・分析は250玉交換基準）"


def parse_float(val) -> float | None:
    if val is None or val in ("", "—", "-"):
        return None
    try:
        return float(str(val).replace("約", "").strip())
    except ValueError:
        return None


def trigger_rotations(text: str) -> int | None:
    """遊タイム／天井テキストから発動回転を拾う。"""
    if not text:
        return None
    patterns = [
        r"低確率(?:状態)?(?:を)?\s*(\d+)\s*回転",
        r"低確\s*\*?\*?(\d+)\s*回転",
        r"(\d+)\s*回転\s*(?:消化|で遊タイム|で発動|→)",
        r"大当り間\s*\*?\*?(\d+)\s*回転",
    ]
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return int(m.group(1))
    return None


def sit_remain_default(trigger: int | None, model: str, yutime: str) -> int | None:
    """ガイドに数値線が無いときの簡易残回転（過去運用）。"""
    name = model or ""
    yt = yutime or ""
    if "アグネス" in name or (trigger == 239):
        return 100
    if "電音" in name or "1500個" in yt or (trigger and trigger >= 500):
        return 200
    if trigger and trigger >= 800:
        return 150
    if trigger and trigger >= 200:
        return 100
    if trigger:
        return max(30, trigger // 3)
    return None


def sit_criteria_for(model: str, meta: dict) -> dict:
    """座る基準（割り込み線・スタート何回転以上）。"""
    g = meta.get("guide") or {}
    yutime = g.get("yutime") or meta.get("yutime") or ""
    ceiling = g.get("ceiling") or meta.get("ceiling") or ""
    guide_name = g.get("name") or ""
    line_note = ""
    remain: int | None = None
    trigger = trigger_rotations(str(yutime)) or trigger_rotations(str(ceiling))

    guide_path = guides_dir() / f"{guide_name}.md" if guide_name else None
    if guide_path and guide_path.is_file():
        text = guide_path.read_text(encoding="utf-8", errors="ignore")
        if "## ハイエナ基準" in text:
            chunk = text.split("## ハイエナ基準", 1)[1].split("\n## ", 1)[0]
            m = re.search(r"残り[がおおよそ\s]*(\d+)\s*回転", chunk)
            if m:
                remain = int(m.group(1))
                line_note = f"ガイド線入り: 残≤約{remain}"
            m2 = re.search(r"残[≤≦]?\s*(\d+)", chunk)
            if remain is None and m2:
                remain = int(m2.group(1))
                line_note = f"ガイド簡易線: 残≤{remain}"
            m3 = re.search(r"スタート\s*(\d+)\s*から", chunk)
            start_from = int(m3.group(1)) if m3 else None
            if start_from is not None and trigger:
                remain = max(0, trigger - start_from)
                line_note = f"ガイド: スタート{start_from}〜（残≤{remain}）"

    if remain is None:
        remain = sit_remain_default(trigger, model, str(yutime))
        if remain is not None:
            line_note = f"運用簡易線: 残≤約{remain}"

    sit_start: int | None = None
    if trigger is not None and remain is not None:
        sit_start = max(0, trigger - remain)

    if sit_start is not None:
        sit_text = (
            f"割り込み: 線入り（残≤約{remain}）のみ。"
            f"スタート{sit_start}回転以上相当＋液晶確認。"
            f"{line_note}"
        )
    elif remain is not None:
        sit_text = f"割り込み: 線入り（残≤約{remain}）＋液晶のみ。ST未公開時は残表示必須。{line_note}"
    else:
        sit_text = "割り込み: 線入り時のみ（数値線未掲載）。液晶残が浅いときだけ。線外は本命にしない"

    return {
        "trigger": trigger,
        "remain": remain,
        "sit_start": sit_start,
        "text": sit_text,
        "line_note": line_note or "線入り時のみ",
    }


def write_unavailable(store: str, day: str, mode: str, reason: str) -> Path:
    out = day_store_dir(day, store)
    out.mkdir(parents=True, exist_ok=True)
    now = now_tokyo().strftime("%Y-%m-%d %H:%M")
    collect = "可" if can_collect(store) else "不可（Site Seven 未接続）"
    text = f"""# {store} {day} 分析不可

分析日時: {now}（Asia/Tokyo）

## 理由

{reason}

| 項目 | 値 |
| --- | --- |
| 自動収集 | {collect} |
| モード | {mode} |
| 換金 | {exchange_note(store)} |

## 次の一手

- Site Seven 接続店: `python3 tools/collect_store.py --store {store}` のあと再分析
- 未接続店: 一覧の無料取得範囲どおり。手動・他ソースが無い限り判断 MD は出さない
"""
    path = out / "分析不可.md"
    path.write_text(text, encoding="utf-8")
    return path


def st_of(row: dict) -> int | None:
    return row.get("start")


def hits_of(row: dict) -> int | None:
    return row.get("hits")


def first_of(row: dict) -> int | None:
    return row.get("first")


def rate_den(st: int | None, count: int | None) -> float | None:
    """確率分母（累計ST÷回数）。小さいほど当たりやすい。"""
    if st is None or count is None or count <= 0 or st < 0:
        return None
    return st / count


def first_hit_den(row: dict) -> float | None:
    """初当り確率の分母（累計ST÷初当り）。"""
    return rate_den(st_of(row), first_of(row))


def jackpot_den(row: dict) -> float | None:
    """大当り確率の分母（累計ST÷大当り）。"""
    return rate_den(st_of(row), hits_of(row))


def st_disp(row: dict) -> str:
    v = st_of(row)
    if v is not None:
        return str(v)
    return "—（全台表未公開・液晶確認）"


def fmt_rate(den: float) -> str:
    if den >= 100:
        return f"1/{den:.0f}"
    if den >= 10:
        return f"1/{den:.1f}"
    return f"1/{den:.2f}"


# 後方互換
fmt_first_hit = fmt_rate


def build_rate_rank(
    rows: list[dict],
    den_fn,
    count_fn,
    *,
    top_n: int = 10,
    label: str,
) -> tuple[list[tuple[float, dict]], str, str, str]:
    """確率ランキング表を作る。戻り値: top, note, full_table, mini_table。"""
    scored: list[tuple[float, dict]] = []
    for r in rows:
        den = den_fn(r)
        if den is None:
            continue
        scored.append((den, r))
    scored.sort(key=lambda x: (x[0], int(x[1]["unit"]) if str(x[1]["unit"]).isdigit() else 0))
    top = scored[:top_n]
    note = (
        f"算出可能 {len(scored)}/{len(rows)}台"
        f"（累計ST÷{label}。全台表未公開は出玉ランキングで補完。{label}0は除外）"
    )
    full_rows: list[str] = []
    mini_rows: list[str] = []
    for i, (den, r) in enumerate(top, 1):
        first_n = first_of(r)
        st_n = st_of(r)
        hits_n = hits_of(r)
        count_n = count_fn(r)
        rank_n = r.get("rank")
        full_rows.append(
            f"| {i} | {r['unit']} | {r['model']} | {fmt_rate(den)} | "
            f"{st_n if st_n is not None else '—'} | {first_n if first_n is not None else '—'} | "
            f"{hits_n if hits_n is not None else '—'} | {rank_n if rank_n is not None else '—'} |"
        )
        mini_rows.append(
            f"| {i} | {r['unit']} | {r['model']} | {fmt_rate(den)} | "
            f"{st_n if st_n is not None else '—'} | {count_n if count_n is not None else '—'} |"
        )
    if not full_rows:
        full_rows = ["| — | — | — | 算出不可 | — | — | — | — |"]
        mini_rows = ["| — | — | — | 算出不可 | — | — |"]
    return top, note, "\n".join(full_rows), "\n".join(mini_rows)


# スタート多・大当り少ランキング: 累計STが一定以上で、同日の大当りが相対的に少ない台
HIGH_ST_MIN_START = 300


def high_st_low_hits_key(r: dict) -> tuple:
    """回転/当り（ST÷(大当り+1)）降順・大当り昇順・ST降順。"""
    st = st_of(r)
    ht = hits_of(r)
    unit = int(r["unit"]) if str(r["unit"]).isdigit() else 0
    if st is None or ht is None or st < 0:
        return (0.0, 10**9, 0, unit)
    density = st / (ht + 1)
    return (-density, ht, -st, unit)


def build_high_st_low_hits_rank(
    rows: list[dict],
    *,
    top_n: int = 20,
    min_st: int = HIGH_ST_MIN_START,
) -> tuple[list[dict], str, str, str]:
    """大当り少・スタート多の参照ランキング。戻り値: top, note, full_table, mini_table。"""
    eligible: list[dict] = []
    for r in rows:
        st = st_of(r)
        ht = hits_of(r)
        if st is None or ht is None:
            continue
        if st < min_st:
            continue
        eligible.append(r)
    eligible.sort(key=high_st_low_hits_key)
    top = eligible[:top_n]
    note = (
        f"対象 {len(eligible)}/{len(rows)}台"
        f"（累計ST≥{min_st}・ST/大当り公開。"
        f"並び=累計ST÷(大当り+1)の大きい順＝回転が進み大当りが相対的に少ない台。"
        f"通常測りの浅台優先とは別。持ち越し・消化中は液晶確認）"
    )
    full_rows: list[str] = []
    mini_rows: list[str] = []
    for i, r in enumerate(top, 1):
        st_n = st_of(r)
        hits_n = hits_of(r)
        first_n = first_of(r)
        jp = jackpot_den(r)
        rank_n = r.get("rank")
        full_rows.append(
            f"| {i} | {r['unit']} | {r['model']} | {st_n} | {hits_n} | "
            f"{first_n if first_n is not None else '—'} | "
            f"{fmt_rate(jp) if jp is not None else '—'} | "
            f"{rank_n if rank_n is not None else '—'} |"
        )
        mini_rows.append(
            f"| {i} | {r['unit']} | {r['model']} | {st_n} | {hits_n} | "
            f"{fmt_rate(jp) if jp is not None else '—'} |"
        )
    if not full_rows:
        full_rows = ["| — | — | — | — | — | — | — | — |"]
        mini_rows = ["| — | — | — | — | — | — |"]
    return top, note, "\n".join(full_rows), "\n".join(mini_rows)


def high_st_low_hits_section_body(note: str, mini_table: str, *, link_dai: bool) -> str:
    link = "詳細は [台分析](台分析.md)。" if link_dai else ""
    return (
        f"\n{note}。{link}\n\n"
        f"| 順 | 台番号 | 機種 | 累計ST | 大当り | 大当り確率 |\n"
        f"| --- | --- | --- | --- | --- | --- |\n"
        f"{mini_table}\n"
    )


def high_st_low_hits_section_body_full(note: str, full_table: str) -> str:
    return (
        f"\n{note}。通常測り（浅台）とは別の参照。\n\n"
        f"| 順 | 台番号 | 機種 | 累計ST | 大当り | 初当り | 大当り確率 | 差玉順位 |\n"
        f"| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        f"{full_table}\n"
    )


def analyze_one(store: str, day: str, mode: str) -> int:
    now = now_tokyo().strftime("%Y-%m-%d %H:%M")
    out = day_store_dir(day, store)
    out.mkdir(parents=True, exist_ok=True)

    try:
        rows, source = brief.load_units(store, day)
    except SystemExit as e:
        path = write_unavailable(store, day, mode, str(e))
        print(f"[skip] {store}: {e} -> {path}")
        # 未接続店の分析不可は正常終了。接続店の欠データは失敗（先に collect）
        return 0 if not can_collect(store) else 1
    if not rows:
        path = write_unavailable(
            store,
            day,
            mode,
            "全台CSV／出玉ランキングが無い、または台行が0。"
            + (" 収集パイプライン未接続。" if not can_collect(store) else " 先に collect_store を実行。"),
        )
        print(f"[skip] {store}: no units -> {path}")
        return 0 if not can_collect(store) else 1

    guides = brief.load_guides()
    blocks = brief.load_store_blocks().get(store) or {}
    rate_note = exchange_note(store)

    # model meta
    by_model: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_model[row["model"] or "—"].append(row)

    model_meta: dict[str, dict] = {}
    for model, units in by_model.items():
        g = brief.match_guide(model, guides) if model and model != "—" else None
        model_meta[model] = {
            "guide": g,
            "ceiling": brief.short_flag((g or {}).get("ceiling")),
            "yutime": brief.short_flag((g or {}).get("yutime")),
            "bd28": (g or {}).get("border_28") or "—",
            "bd_eq": (g or {}).get("border_eq") or "—",
            "has_ceil": brief.has_ceiling_or_yutime(g),
            "count": len(units),
        }

    ceiling_units = [r for r in rows if model_meta.get(r["model"] or "—", {}).get("has_ceil")]
    ceiling_models = sorted({r["model"] for r in ceiling_units if r["model"]})

    # sit criteria per ceiling model
    sit_by_model: dict[str, dict] = {}
    for model in ceiling_models:
        sit_by_model[model] = sit_criteria_for(model, model_meta[model])

    # ranking tops as avoid / right-check（結果台は測り順から除外）
    ranked = sorted(
        [r for r in rows if r.get("rank") is not None],
        key=lambda r: r["rank"] or 10**9,
    )
    avoid = ranked[:8]
    avoid_units = {str(r.get("unit")) for r in avoid if r.get("unit") is not None}

    def has_known_bd(r: dict) -> bool:
        meta = model_meta.get(r["model"] or "—", {})
        return parse_float(meta.get("bd28")) is not None or parse_float(meta.get("bd_eq")) is not None

    def cold_key(r: dict) -> tuple:
        st = st_of(r)
        ht = hits_of(r)
        unit = int(r["unit"]) if str(r["unit"]).isdigit() else 0
        # ST=0 は有効な浅台。`or` だと 0 が欠落と誤扱される
        return (st if st is not None else 10**9, ht if ht is not None else 0, unit)

    # cold order: 低ST・低当り・既知BD。ST公開台を優先しつつ機種偏りを抑える
    primary: list[dict] = []
    secondary: list[dict] = []
    for r in rows:
        if str(r.get("unit")) in avoid_units:
            continue
        ht = hits_of(r)
        if ht is not None and ht > 2:
            continue
        if not has_known_bd(r):
            continue
        st = st_of(r)
        if st is not None:
            if st <= 200:
                primary.append(r)
        else:
            # ST未公開は液晶確認前提の測り候補（特定機種だけSTが出る店での偏り防止）
            secondary.append(r)
    def secondary_key(r: dict) -> tuple:
        meta = model_meta.get(r["model"] or "—", {})
        bd = parse_float(meta.get("bd_eq"))
        if bd is None:
            bd = parse_float(meta.get("bd28"))
        ht = hits_of(r)
        unit = int(r["unit"]) if str(r["unit"]).isdigit() else 0
        return (ht if ht is not None else 0, bd if bd is not None else 10**9, unit)

    primary.sort(key=cold_key)
    secondary.sort(key=secondary_key)

    order: list[dict] = []
    per_model: dict[str, int] = defaultdict(int)
    max_per_model = 2

    def take(pool: list[dict], limit_per: int) -> None:
        for r in pool:
            if len(order) >= 8:
                return
            model = r.get("model") or "—"
            if per_model[model] >= limit_per:
                continue
            order.append(r)
            per_model[model] += 1

    take(primary, max_per_model)
    take(secondary, 1)  # 未公開STは機種あたり1台で横断
    if len(order) < 8:
        take(primary, 8)  # まだ枠があれば同一機種の浅台を補充
    if len(order) < 8:
        take(secondary, 8)

    def order_table(items: list[dict]) -> str:
        lines = []
        for i, r in enumerate(items, 1):
            meta = model_meta.get(r["model"] or "—", {})
            lines.append(
                f"| {i} | {r['unit']} | {r['model']} | 1000円実測。ST{st_disp(r)}・当{hits_of(r) if hits_of(r) is not None else '—'}。"
                f"BD {bd_pair(meta)} | {bd_stop(meta)} |"
            )
        return "\n".join(lines) if lines else "| 1 | — | — | 到着後に番号確定 | — |"

    def ceiling_table() -> str:
        lines = []
        for r in sorted(ceiling_units, key=lambda x: (x["model"] or "", int(x["unit"]) if str(x["unit"]).isdigit() else 0)):
            meta = model_meta[r["model"]]
            g = meta["guide"] or {}
            sit = sit_by_model.get(r["model"]) or sit_criteria_for(r["model"], meta)
            sit_start = sit["sit_start"]
            sit_col = f"ST≥{sit_start}" if sit_start is not None else "液晶残"
            lines.append(
                f"| {r['unit']} | {r['model']} | {g.get('ceiling') or meta['ceiling']} | {g.get('yutime') or meta['yutime']} | "
                f"{st_disp(r)} | {hits_of(r) if hits_of(r) is not None else '—'} | {bd_pair(meta)} | "
                f"{sit_col} / {sit['line_note']} |"
            )
        return "\n".join(lines) if lines else "| — | — | — | — | — | — | — | 該当なし |"

    def ceiling_mini() -> str:
        lines = []
        for r in sorted(ceiling_units, key=lambda x: (x["model"] or "", int(x["unit"]) if str(x["unit"]).isdigit() else 0)):
            meta = model_meta[r["model"]]
            sit = sit_by_model.get(r["model"]) or {}
            sit_start = sit.get("sit_start")
            note = f"座る基準ST≥{sit_start}" if sit_start is not None else "線入り＋液晶"
            lines.append(
                f"| {r['unit']} | {r['model']} | {meta['ceiling']} / {meta['yutime']} | {st_disp(r)} | "
                f"{bd_pair(meta)} | {note} |"
            )
        return "\n".join(lines) if lines else "| — | — | 該当なし | — | — | — |"

    # 台分析 sections
    sections = []
    for model in sorted(by_model.keys()):
        meta = model_meta[model]
        ceil_note = "あり" if meta["has_ceil"] else "なし"
        g = meta["guide"] or {}
        sit = sit_by_model.get(model)
        sit_line = f"／座る基準: {sit['text']}" if sit else ""
        lines = []
        for r in sorted(by_model[model], key=lambda x: int(x["unit"]) if str(x["unit"]).isdigit() else 0):
            note = "回転次第" if not meta["has_ceil"] else "遊タイム残り液晶"
            if r.get("rank") is not None:
                note += f"／差玉順位{r['rank']}"
            fh = first_hit_den(r)
            jp = jackpot_den(r)
            lines.append(
                f"| {r['unit']} | {st_disp(r)} | {hits_of(r) if hits_of(r) is not None else '—'} | "
                f"{r['max_out'] if r.get('max_out') is not None else '—'} | "
                f"{fmt_rate(fh) if fh is not None else '—'} | "
                f"{fmt_rate(jp) if jp is not None else '—'} | "
                f"— | — | {note} |"
            )
        sections.append(
            f"### {model}\n\n"
            f"天井/遊タイム: {ceil_note}（天井={g.get('ceiling') or meta['ceiling']}／"
            f"遊={g.get('yutime') or meta['yutime']}／BD {bd_pair(meta)}{sit_line}）\n\n"
            f"| 台番号 | スタート | 大当り | 最高出玉 | 初当り確率 | 大当り確率 | 推定/250玉 | 実測/250玉 | 所見 |\n"
            f"| --- | --- | --- | --- | --- | --- | --- | --- | --- |\n"
            + "\n".join(lines)
        )

    model_sum = "\n".join(
        (
            f"| {m} | {model_meta[m]['count']} | {model_meta[m]['ceiling']} | {model_meta[m]['yutime']} | "
            f"{bd_pair(model_meta[m])} | "
            f"{('ST≥' + str(sit_by_model[m]['sit_start'])) if sit_by_model.get(m, {}).get('sit_start') is not None else sit_by_model.get(m, {}).get('line_note', '線入り')} |"
        )
        for m in ceiling_models
    ) or "| — | — | — | — | — | 該当なし |"

    line_cands = [r for r in ceiling_units if hits_of(r) is not None and (hits_of(r) or 0) <= 2]
    line_cands.sort(key=lambda r: (hits_of(r) or 0, int(r["unit"]) if str(r["unit"]).isdigit() else 0))
    line_rows = []
    for i, r in enumerate(line_cands[:10], 1):
        meta = model_meta[r["model"]]
        sit = sit_by_model.get(r["model"]) or {}
        sit_start = sit.get("sit_start")
        sit_bit = f"座る基準ST≥{sit_start}" if sit_start is not None else sit.get("line_note", "線入り")
        line_rows.append(
            f"| {i} | {r['unit']} | {r['model']} | 当{hits_of(r)} / ST {st_disp(r)}。{sit_bit}。BD {bd_pair(meta)} | 液晶で残り確認・線外は切 |"
        )
    if not line_rows:
        line_rows = ["| — | — | — | 線入り候補なし（ST未公開多） | 液晶巡回 |"]

    # 初当り／大当り確率上位10（分母小さい＝当たりやすい）
    first_hit_top, first_hit_note, first_hit_full_table, first_hit_mini_table = build_rate_rank(
        rows, first_hit_den, first_of, label="初当り"
    )
    jackpot_top, jackpot_note, jackpot_full_table, jackpot_mini_table = build_rate_rank(
        rows, jackpot_den, hits_of, label="大当り"
    )
    high_st_top, high_st_note, high_st_full_table, high_st_mini_table = build_high_st_low_hits_rank(rows)

    pick_name = "朝イチ狙い目.md" if mode == "morning" else "午後狙い目.md"
    pick_title = "朝イチ狙い目" if mode == "morning" else "午後狙い目"

    files: dict[str, str] = {}
    files["天井ある台.md"] = f"""# {store} {day} 天井ある台

分析日時: {now}（Asia/Tokyo）

**天井／遊タイム搭載機の全台**（ハイエナ候補だけに絞らない）。  
数値詳細は [台分析](台分析.md)。割り込み順は [天井狙い目](天井狙い目.md)。  
換金: {rate_note}。BDは **等価と28玉を併記**（分析の玉基準は4パチ250玉交換）。  
ソース: `{source}`

## 天井ある台（全台）

| 台番号 | 機種 | 天井 | 遊タイム | スタート | 大当り | BD（等価/28玉） | 座る基準 |
| --- | --- | --- | --- | --- | --- | --- | --- |
{ceiling_table()}

## 機種別サマリ

| 機種 | 台数 | 天井 | 遊タイム | BD（等価/28玉） | 座る基準 |
| --- | --- | --- | --- | --- | --- |
{model_sum}
"""

    files["天井狙い目.md"] = f"""# {store} {day} 天井狙い目

分析日時: {now}（Asia/Tokyo）

全台一覧は [天井ある台](天井ある台.md)。ここは **割り込みで座る順** だけ。  
BDは等価/28玉併記。線外は本命にしない。

## 線入りで座る順

| 順 | 台番号 | 機種 | 根拠 | やめ時 |
| --- | --- | --- | --- | --- |
{chr(10).join(line_rows)}
"""

    upper = []
    for i, r in enumerate(order, 1):
        upper.append(
            f"| {i} | {r['unit']} | {r['model']} | 当日ST {st_of(r) if st_of(r) is not None else '—'}・当{hits_of(r) if hits_of(r) is not None else '—'}。冷え／浅め | 結果台と混ぜない |"
        )
    for r in avoid[:5]:
        upper.append(
            f"| — | {r['unit']} | {r['model']} | 差玉順位{r.get('rank')}（結果） | 通常では座らない |"
        )

    files["期待値が高い台.md"] = f"""# {store} {day} 期待値が高い台

分析日時: {now}（Asia/Tokyo）

数値は [台分析](台分析.md)。ここは通常画面で座る順だけ。  
自動生成（`tools/analyze_store.py`）。換金: {rate_note}。ソース: `{source}`

## 通常画面での打つ順番

| 順 | 台番号 | 機種 | やること | やめ時 |
| --- | --- | --- | --- | --- |
{order_table(order)}

## 上位（根拠メモ）

| 順 | 台番号 | 機種 | 根拠 | 注意 |
| --- | --- | --- | --- | --- |
{chr(10).join(upper) if upper else '| — | — | — | 候補なし | — |'}

## 初当り確率ランキング（上位10）

{first_hit_note}。詳細は [台分析](台分析.md)。

| 順 | 台番号 | 機種 | 初当り確率 | 累計ST | 初当り |
| --- | --- | --- | --- | --- | --- |
{first_hit_mini_table}

## 大当り確率ランキング（上位10）

{jackpot_note}。詳細は [台分析](台分析.md)。

| 順 | 台番号 | 機種 | 大当り確率 | 累計ST | 大当り |
| --- | --- | --- | --- | --- | --- |
{jackpot_mini_table}

## スタート多・大当り少ランキング（上位20）

{high_st_low_hits_section_body(high_st_note, high_st_mini_table, link_dai=True)}

## 天井ある台

全表は [天井ある台](天井ある台.md)。

| 台番号 | 機種 | 天井/遊タイム | スタート | BD（等価/28玉） | 座る基準 |
| --- | --- | --- | --- | --- | --- |
{ceiling_mini()}

## 総評

- おすすめ・狙い目は先入観なく（特定機種・甘寄り・エヴァ等への偏りや除外前提なし。データ・期待値・スペック根拠）。
- 通常測りは浅台・低当り優先。差玉上位は結果台として通常では座らない（結果扱いであり先入観ではない）。
- 初当り／大当り確率上位は当たりやすさの参考（結果台も含む。通常測り順とは別）。
- スタート多・大当り少上位は深回転の参照（通常測りの浅台優先とは別。持ち越しは液晶確認）。
- 天井／遊タイム機は全台掲載。線入り＋座る基準のみ割り込み。液晶必須。
- BDは等価と28玉を併記。推定/実測が無い台は 1000円実測で切る（250玉交換基準）。
"""

    files[pick_name] = f"""# {store} {day} {pick_title}

分析日時: {now}（Asia/Tokyo）

数値は [台分析](台分析.md)。自動生成。換金: {rate_note}。BDは等価/28玉併記。

## 通常画面での打つ順番

| 順 | 台番号 | 機種 | やること | やめ時 |
| --- | --- | --- | --- | --- |
{order_table(order)}

## 天井ある台

| 台番号 | 機種 | 天井/遊タイム | スタート | BD（等価/28玉） | 座る基準 |
| --- | --- | --- | --- | --- | --- |
{ceiling_mini()}

## スタート多・大当り少ランキング（上位20）

{high_st_low_hits_section_body(high_st_note, high_st_mini_table, link_dai=True)}

## 総評

- おすすめ・狙い目は先入観なく（特定機種・甘寄り・エヴァ等への偏りや除外前提なし。データ・期待値・スペック根拠）。
- {pick_title}も通常測りは上表優先。差玉上位は触らない（結果扱いであり先入観ではない）。
- 遊タイム機は線入り＋座る基準だけ割り込み。
"""

    right_rows = []
    for i, r in enumerate(avoid[:5], 1):
        right_rows.append(
            f"| {i} | {r['unit']} | {r['model']} | 差玉順位{r.get('rank')} | ST{st_disp(r)} | 持ち越しなら消化確認 | 通常なら測り順へ |"
        )
    if not right_rows:
        right_rows = ["| 1 | — | — | — | — | 液晶確認 | 測り順へ |"]

    files["重要ポイント.md"] = f"""# {store} {day} 重要ポイント

分析日時: {now}（Asia/Tokyo）

営業: {blocks.get('営業時間', '—')}。朝入場: {blocks.get('朝の入場', '—')}。  
換金: {rate_note}。日次集計リセット: {blocks.get('日次集計リセット', '—')}。

## 開店で最初に見る台（右確認）

| 順 | 台番号 | 機種 | 前日の最後 | 閉店スタート | 画面が右打ちなら | 通常画面なら |
| --- | --- | --- | --- | --- | --- | --- |
{chr(10).join(right_rows)}

## 通常画面での打つ順番

| 順 | 台番号 | 機種 | やること | やめ時 |
| --- | --- | --- | --- | --- |
{order_table(order)}

## 初当り確率ランキング（上位10）

{first_hit_note}。

| 順 | 台番号 | 機種 | 初当り確率 | 累計ST | 初当り |
| --- | --- | --- | --- | --- | --- |
{first_hit_mini_table}

## 大当り確率ランキング（上位10）

{jackpot_note}。

| 順 | 台番号 | 機種 | 大当り確率 | 累計ST | 大当り |
| --- | --- | --- | --- | --- | --- |
{jackpot_mini_table}

## スタート多・大当り少ランキング（上位20）

{high_st_low_hits_section_body(high_st_note, high_st_mini_table, link_dai=False)}

## 天井ある台

| 台番号 | 機種 | 天井/遊タイム | スタート | BD（等価/28玉） | 座る基準 |
| --- | --- | --- | --- | --- | --- |
{ceiling_mini()}

## 触らない / 注意

| 台番号 | 機種 | 理由 |
| --- | --- | --- |
{chr(10).join(f"| {r['unit']} | {r['model']} | 差玉上位の結果台 |" for r in avoid[:8]) or '| — | — | — |'}
"""

    files["台分析.md"] = f"""# {store} {day} 台分析

分析日時: {now}（Asia/Tokyo）

対象: **{len(rows)}台 / {len(by_model)}機種**。ソース `{source}`。  
**天井・遊タイムの有無を問わず4円全台。** 推定/実測は未整備なら `—`。  
換金: {rate_note}。BDは等価/28玉併記。自動生成（`tools/analyze_store.py`）。

## 初当り確率ランキング（上位10）

{first_hit_note}。小さいほど初当りしやすい。結果台も含む（通常測り順とは別）。

| 順 | 台番号 | 機種 | 初当り確率 | 累計ST | 初当り | 大当り | 差玉順位 |
| --- | --- | --- | --- | --- | --- | --- | --- |
{first_hit_full_table}

## 大当り確率ランキング（上位10）

{jackpot_note}。小さいほど大当りしやすい（連チャン含む）。結果台も含む（通常測り順とは別）。

| 順 | 台番号 | 機種 | 大当り確率 | 累計ST | 初当り | 大当り | 差玉順位 |
| --- | --- | --- | --- | --- | --- | --- | --- |
{jackpot_full_table}

## スタート多・大当り少ランキング（上位20）

{high_st_low_hits_section_body_full(high_st_note, high_st_full_table)}

## 機種別

{chr(10).join(sections)}

## 天井ある台

詳細は [天井ある台](天井ある台.md)。

| 台番号 | 機種 | 天井 | 遊タイム | スタート | BD（等価/28玉） | 座る基準 |
| --- | --- | --- | --- | --- | --- | --- |
{chr(10).join(
    (
        f"| {r['unit']} | {r['model']} | {model_meta[r['model']]['ceiling']} | {model_meta[r['model']]['yutime']} | "
        f"{st_disp(r)} | {bd_pair(model_meta[r['model']])} | "
        f"{('ST≥' + str(sit_by_model[r['model']]['sit_start'])) if sit_by_model.get(r['model'], {}).get('sit_start') is not None else sit_by_model.get(r['model'], {}).get('line_note', '線入り')} |"
    )
    for r in sorted(ceiling_units, key=lambda x: (x['model'] or '', int(x['unit']) if str(x['unit']).isdigit() else 0))
) or '| — | — | — | — | — | — | 該当なし |'}

## 総評

- 通常測り候補: {', '.join(f"{r['unit']}" for r in order[:4]) or 'なし'}。
- 初当り確率上位: {', '.join(f"{r['unit']}" for _, r in first_hit_top[:4]) or '算出不可'}（{first_hit_note}）。
- 大当り確率上位: {', '.join(f"{r['unit']}" for _, r in jackpot_top[:4]) or '算出不可'}（{jackpot_note}）。
- スタート多・大当り少: {', '.join(f"{r['unit']}" for r in high_st_top[:4]) or '算出不可'}（{high_st_note}）。
- 天井／遊タイム全台: {len(ceiling_units)}台（座る基準付き）。
"""

    for name, body in files.items():
        (out / name).write_text(body, encoding="utf-8")
        print(f"[ok] {store}: {out / name}")

    # CSV→MD の一方向。派生CSVも同時出力（AI不介入）
    try:
        import analysis_exports as ax

        ax.export_after_collect(store, day, fetched_at=now)
    except Exception as e:  # noqa: BLE001
        print(f"[warn] analysis_exports: {e}", flush=True)

    print(
        f"[done] {store} units={len(rows)} ceiling={len(ceiling_units)} "
        f"order={len(order)} first_hit_top={len(first_hit_top)} "
        f"jackpot_top={len(jackpot_top)} high_st_low_hits={len(high_st_top)} "
        f"mode={mode} needs_ai=false"
    )
    return 0


def _replace_heading_section(text: str, heading: str, body: str) -> str:
    """`## heading` から次の `## ` 直前までを body で置換。無ければ末尾に追加。"""
    pattern = re.compile(
        rf"(^## {re.escape(heading)}\n)(.*?)(?=^## |\Z)",
        re.M | re.S,
    )
    block = f"## {heading}\n{body.rstrip()}\n\n"
    if pattern.search(text):
        return pattern.sub(lambda _m: block, text, count=1)
    return text.rstrip() + "\n\n" + block


def _upsert_rankings_stamp(text: str, stamp: str) -> str:
    line = f"確率ランキング更新: {stamp}（Asia/Tokyo）"
    if re.search(r"^確率ランキング更新:", text, re.M):
        return re.sub(r"^確率ランキング更新:.*$", line, text, count=1, flags=re.M)
    if re.search(r"^分析日時:", text, re.M):
        return re.sub(r"(^分析日時:.*$)", rf"\1\n{line}", text, count=1, flags=re.M)
    return line + "\n\n" + text


def _replace_summary_bullet(text: str, label: str, value: str) -> str:
    pattern = re.compile(rf"(^- {re.escape(label)}: ).*$", re.M)
    if pattern.search(text):
        # value が数字始まりでも \1 と結合して壊さない
        return pattern.sub(lambda m: m.group(1) + value, text, count=1)
    return text


def update_rankings_only(store: str, day: str) -> int:
    """既存判断 MD の初当り／大当り確率ランキングだけを最新 CSV で差し替える。"""
    now = now_tokyo().strftime("%Y-%m-%d %H:%M")
    out = day_store_dir(day, store)
    if not out.is_dir():
        print(f"[skip] {store}: 当日フォルダなし（先に analyze）-> {out}")
        return 0
    try:
        rows, source = brief.load_units(store, day)
    except SystemExit as e:
        print(f"[skip] {store}: {e}")
        return 0 if not can_collect(store) else 1
    if not rows:
        print(f"[skip] {store}: 台行0（{source}）")
        return 0 if not can_collect(store) else 1

    first_hit_top, first_hit_note, first_hit_full_table, first_hit_mini_table = build_rate_rank(
        rows, first_hit_den, first_of, label="初当り"
    )
    jackpot_top, jackpot_note, jackpot_full_table, jackpot_mini_table = build_rate_rank(
        rows, jackpot_den, hits_of, label="大当り"
    )
    high_st_top, high_st_note, high_st_full_table, high_st_mini_table = build_high_st_low_hits_rank(rows)

    first_full = (
        f"\n{first_hit_note}。小さいほど初当りしやすい。結果台も含む（通常測り順とは別）。\n\n"
        f"| 順 | 台番号 | 機種 | 初当り確率 | 累計ST | 初当り | 大当り | 差玉順位 |\n"
        f"| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        f"{first_hit_full_table}\n"
    )
    jackpot_full = (
        f"\n{jackpot_note}。小さいほど大当りしやすい（連チャン含む）。結果台も含む（通常測り順とは別）。\n\n"
        f"| 順 | 台番号 | 機種 | 大当り確率 | 累計ST | 初当り | 大当り | 差玉順位 |\n"
        f"| --- | --- | --- | --- | --- | --- | --- | --- |\n"
        f"{jackpot_full_table}\n"
    )
    first_mini = (
        f"\n{first_hit_note}。詳細は [台分析](台分析.md)。\n\n"
        f"| 順 | 台番号 | 機種 | 初当り確率 | 累計ST | 初当り |\n"
        f"| --- | --- | --- | --- | --- | --- |\n"
        f"{first_hit_mini_table}\n"
    )
    jackpot_mini = (
        f"\n{jackpot_note}。詳細は [台分析](台分析.md)。\n\n"
        f"| 順 | 台番号 | 機種 | 大当り確率 | 累計ST | 大当り |\n"
        f"| --- | --- | --- | --- | --- | --- |\n"
        f"{jackpot_mini_table}\n"
    )
    first_mini_plain = (
        f"\n{first_hit_note}。\n\n"
        f"| 順 | 台番号 | 機種 | 初当り確率 | 累計ST | 初当り |\n"
        f"| --- | --- | --- | --- | --- | --- |\n"
        f"{first_hit_mini_table}\n"
    )
    jackpot_mini_plain = (
        f"\n{jackpot_note}。\n\n"
        f"| 順 | 台番号 | 機種 | 大当り確率 | 累計ST | 大当り |\n"
        f"| --- | --- | --- | --- | --- | --- |\n"
        f"{jackpot_mini_table}\n"
    )
    high_st_full = high_st_low_hits_section_body_full(high_st_note, high_st_full_table)
    high_st_mini = high_st_low_hits_section_body(high_st_note, high_st_mini_table, link_dai=True)
    high_st_mini_plain = high_st_low_hits_section_body(high_st_note, high_st_mini_table, link_dai=False)

    targets = {
        "台分析.md": (first_full, jackpot_full, high_st_full),
        "期待値が高い台.md": (first_mini, jackpot_mini, high_st_mini),
        "重要ポイント.md": (first_mini_plain, jackpot_mini_plain, high_st_mini_plain),
        "午後狙い目.md": (None, None, high_st_mini),
        "朝イチ狙い目.md": (None, None, high_st_mini),
    }
    updated = 0
    for name, (first_body, jackpot_body, high_st_body) in targets.items():
        path = out / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        text = _upsert_rankings_stamp(text, now)
        if first_body is not None:
            text = _replace_heading_section(text, "初当り確率ランキング（上位10）", first_body)
        if jackpot_body is not None:
            text = _replace_heading_section(text, "大当り確率ランキング（上位10）", jackpot_body)
        if high_st_body is not None:
            text = _replace_heading_section(text, "スタート多・大当り少ランキング（上位20）", high_st_body)
        if name == "台分析.md":
            first_units = ", ".join(str(r["unit"]) for _, r in first_hit_top[:4]) or "算出不可"
            jackpot_units = ", ".join(str(r["unit"]) for _, r in jackpot_top[:4]) or "算出不可"
            text = _replace_summary_bullet(
                text,
                "初当り確率上位",
                f"{first_units}（{first_hit_note}）。",
            )
            text = _replace_summary_bullet(
                text,
                "大当り確率上位",
                f"{jackpot_units}（{jackpot_note}）。",
            )
            high_st_units = ", ".join(str(r["unit"]) for r in high_st_top[:4]) or "算出不可"
            text = _replace_summary_bullet(
                text,
                "スタート多・大当り少",
                f"{high_st_units}（{high_st_note}）。",
            )
        path.write_text(text, encoding="utf-8")
        print(f"[ok] {store}: rankings -> {path}")
        updated += 1

    if updated == 0:
        print(f"[skip] {store}: 更新対象 MD なし（先に analyze） source={source}")
        return 0
    print(
        f"[done] {store} rankings-only units={len(rows)} "
        f"first_hit_top={len(first_hit_top)} jackpot_top={len(jackpot_top)} "
        f"high_st_low_hits={len(high_st_top)} source={source}"
    )
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--store", required=True, help="正規店名（1店のみ。複数店はスクリプトを複数回叩く）")
    ap.add_argument("--day", default="")
    ap.add_argument("--mode", choices=["morning", "afternoon", "adhoc"], default="adhoc")
    ap.add_argument(
        "--rankings-only",
        action="store_true",
        help="初当り／大当り確率ランキング節だけを最新データで差し替え",
    )
    args = ap.parse_args()
    day = args.day or default_day()
    mode = "morning" if args.mode == "morning" else "afternoon"
    store = require_one_store(args.store)
    try:
        if args.rankings_only:
            # 全台CSV＋フルランキングMD＋上位10節更新（AI不使用）
            from update_hit_rates import update_hit_rates

            return update_hit_rates(store, day)
        code = analyze_one(store, day, mode)
        if code == 0:
            # フル分析後も全台確率CSV／フルランキングMDを同期
            from update_hit_rates import update_hit_rates

            rates = update_hit_rates(store, day)
            if rates:
                return rates
            from analyze_amadig_light import analyze_bands

            band = analyze_bands(store, day)
            if band:
                return band
        return code
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

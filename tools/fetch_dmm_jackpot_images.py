#!/usr/bin/env python3
"""DMM P-town から大当り詳細・ゲームフロー画像を取得し、攻略MDへ紐付ける。

使い方:
  python3 tools/fetch_dmm_jackpot_images.py
  python3 tools/fetch_dmm_jackpot_images.py --dry-run
  python3 tools/fetch_dmm_jackpot_images.py --only "e東京喰種"
  python3 tools/fetch_dmm_jackpot_images.py --limit 5 --sleep 1.0

Cloudflare 等でブロックされたら失敗を記録して止める（画像は捏造しない）。
"""

from __future__ import annotations

import argparse
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from paths import guides_dir
GUIDE_DIR = guides_dir()
IMG_DIR = GUIDE_DIR / "images" / "jackpots"
REPORT_PATH = ROOT / "tools" / "prefetch_snapshots" / "dmm_jackpot_images_last.json"

SKIP = {
    "パチンコ用語一覧.md",
    "オカルトパチンコ動作一覧.md",
}

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
MIN_JPEG_BYTES = 8_000


@dataclass
class ItemResult:
    guide: str
    stem: str
    machine_id: str | None = None
    machine_url: str | None = None
    match_method: str | None = None
    dmm_title: str | None = None
    fetched_detail: bool = False
    fetched_flow: bool = False
    linked_detail: bool = False
    linked_flow: bool = False
    skipped_existing: bool = False
    failed: bool = False
    errors: list[str] = field(default_factory=list)


def nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


def normalize_name(text: str) -> str:
    s = nfkc(text)
    s = s.replace("〜", "～").replace("：", ":").replace("／", "/").replace("・", "")
    s = s.replace("！", "!").replace("．", ".").replace("　", "")
    s = re.sub(r"\s+", "", s)
    s = re.sub(r"[（(].*?[）)]", "", s)
    s = s.rstrip(".")
    return s.lower()


def extract_version_tokens(name: str) -> set[str]:
    """129ver / YBA / SCEA / A10 など版・基板コード。"""
    s = normalize_name(name)
    toks = set(re.findall(r"\d{2,3}ver", s))
    toks |= set(re.findall(r"(?<![a-z])[a-z]{2,5}\d{0,2}$", s))
    toks |= set(re.findall(r"a\d{1,2}(?=\(|$)", s))
    # explicit board-ish tokens inside
    for t in ("yba", "sba", "rba", "arbc", "scea", "fwqg", "hcl", "mte2", "m08", "m13", "k4"):
        if t in s:
            toks.add(t)
    return toks


def is_cloudflare_block(code: int, body: bytes | str) -> bool:
    if code in {403, 429, 503}:
        sample = body if isinstance(body, str) else body[:4000].decode("utf-8", "replace")
        low = sample.lower()
        if any(
            k in low
            for k in (
                "cloudflare",
                "cf-ray",
                "attention required",
                "just a moment",
                "captcha",
                "access denied",
            )
        ):
            return True
        if code in {403, 429}:
            return True
    sample = body if isinstance(body, str) else body[:4000].decode("utf-8", "replace")
    low = sample.lower()
    return "cf-browser-verification" in low or "challenge-platform" in low


def fetch(
    url: str,
    *,
    referer: str | None = None,
    binary: bool = False,
    timeout: float = 45.0,
) -> tuple[int, bytes | str, dict[str, str]]:
    headers = {
        "User-Agent": UA,
        "Accept": "*/*" if binary else "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ja,en-US;q=0.8,en;q=0.7",
    }
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            code = getattr(resp, "status", 200) or 200
            meta = {k.lower(): v for k, v in resp.headers.items()}
            if binary:
                return code, raw, meta
            return code, raw.decode("utf-8", "replace"), meta
    except urllib.error.HTTPError as e:
        raw = e.read() if e.fp else b""
        meta = {k.lower(): v for k, v in (e.headers.items() if e.headers else [])}
        if binary:
            return e.code, raw, meta
        return e.code, raw.decode("utf-8", "replace"), meta
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"network error for {url}: {e}") from e


def existing_machine_id(text: str) -> str | None:
    m = re.search(r"p-town\.dmm\.com/machines/(\d+)", text)
    return m.group(1) if m else None


def search_machines(keyword: str) -> list[tuple[str, str]]:
    url = "https://p-town.dmm.com/machines/search?keyword=" + urllib.parse.quote(keyword)
    code, body, _ = fetch(url)
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    if is_cloudflare_block(code, body):
        raise RuntimeError(f"Cloudflare/block on search http={code} url={url}")
    if code != 200:
        raise RuntimeError(f"search http={code} url={url}")
    out: list[tuple[str, str]] = []
    for m in re.finditer(
        r'<li class="unit"><a class="link" href="/machines/(\d+)">(.*?)</a></li>',
        body,
        flags=re.S,
    ):
        mid, block = m.group(1), m.group(2)
        titles = re.findall(r'<p class="[^"]*title[^"]*"[^>]*>(.*?)</p>', block, flags=re.S)
        title = re.sub(r"<[^>]+>", "", titles[0]).strip() if titles else ""
        if not title:
            continue
        out.append((mid, title))
    return out


def _prefix_variants(name: str) -> list[str]:
    """P / PA / PF. / e / eF などの接頭差を吸収した候補を返す。"""
    out = [name]
    for pref in ("pa", "pf.", "pf", "ef.", "ef", "e", "p"):
        if name.startswith(pref) and len(name) > len(pref) + 2:
            out.append(name[len(pref) :])
    # PA ↔ P
    if name.startswith("pa"):
        out.append("p" + name[2:])
    if name.startswith("p") and not name.startswith("pa"):
        out.append("pa" + name[1:])
    # de-dupe
    seen: set[str] = set()
    uniq: list[str] = []
    for x in out:
        if x and x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def score_name(stem: str, candidate: str) -> float:
    a0 = normalize_name(stem)
    b0 = normalize_name(candidate)
    if not a0 or not b0:
        return 0.0
    best = 0.0
    for a in _prefix_variants(a0):
        for b in _prefix_variants(b0):
            if a == b:
                return 100.0
            if a in b or b in a:
                best = max(best, 85.0 + min(len(a), len(b)) / max(len(a), len(b)) * 10)
                continue
            ratio = SequenceMatcher(None, a, b).ratio() * 100.0
            best = max(best, ratio)
            toks_a = set(re.findall(r"[a-z0-9ぁ-んァ-ン一-龥]+", a))
            toks_b = set(re.findall(r"[a-z0-9ぁ-んァ-ン一-龥]+", b))
            if toks_a and toks_b:
                inter = len(toks_a & toks_b)
                best = max(best, 55.0 * inter / max(len(toks_a), len(toks_b)))
    # distinctive long token shared (e.g. ガンゲイル)
    long_a = {t for t in re.findall(r"[ぁ-んァ-ン一-龥]{3,}|[a-z]{4,}", a0) if t not in {"から", "する", "もの", "ver"}}
    long_b = {t for t in re.findall(r"[ぁ-んァ-ン一-龥]{3,}|[a-z]{4,}", b0) if t not in {"から", "する", "もの", "ver"}}
    if long_a and long_b:
        inter_long = long_a & long_b
        if inter_long and max(len(t) for t in inter_long) >= 4:
            best = max(best, 70.0 + 5.0 * len(inter_long))

    # Destiny / デスティニー など英日ゆれの軽い補正
    if ("destiny" in a0 and "デスティニー" in nfkc(candidate)) or (
        "デスティニー" in a0 and "destiny" in b0
    ):
        best = max(best, 82.0)

    # penalize mismatched board/version codes (YBA≠夜桜, 129≠249, SCEA≠119ver)
    va, vb = extract_version_tokens(stem), extract_version_tokens(candidate)
    if va and vb and va.isdisjoint(vb):
        best *= 0.45
    elif va and not vb:
        # hall-only board code (M08 等) — 名前が十分一致していれば軽く減点
        best *= 0.85 if best >= 70 else 0.55
    return best


def guide_type_name(text: str) -> str:
    m = re.search(r"\|\s*型式名\s*\|\s*([^|]+)\|", text)
    return nfkc(m.group(1)).strip() if m else ""


def resolve_machine(stem: str, text: str) -> tuple[str, str, str]:
    """Return (machine_id, match_method, dmm_title_or_empty)."""
    mid = existing_machine_id(text)
    if mid:
        try:
            _, _, _, page_title = machine_page(mid)
            short_title = page_title.split("（")[0].split("|")[0].strip()
            targets = [stem]
            type_name = guide_type_name(text)
            if type_name:
                targets.append(type_name)
            sc = max(score_name(t, short_title) for t in targets)
            if sc >= 78:
                return mid, "guide_link", short_title
        except RuntimeError:
            pass
        # 記載URLが別機種を指しているときは検索にフォールバック

    type_name = guide_type_name(text)
    short = re.sub(r"\s+", " ", nfkc(stem)).strip()
    keywords: list[str] = []
    for raw in (type_name, short, stem):
        if raw and raw not in keywords:
            keywords.append(raw)

    # drop trailing ver / board codes for broader search
    short2 = re.sub(
        r"(?i)[\s　_-]*(light\s*ver\.?|lt[- ]?light\s*ver\.?|\d{2,3}\s*ver\.?|"
        r"甘デジ.*|超デカ.*|premium.*|[A-Z]{2,5}\d{0,2})$",
        "",
        short,
    ).strip(" -_")
    if short2 and short2 not in keywords and len(short2) >= 4:
        keywords.append(short2)
    if type_name:
        type2 = re.sub(r"(?i)[A-Z]{2,5}\d{0,2}$", "", type_name).strip()
        if type2 and type2 not in keywords and len(type2) >= 4:
            keywords.append(type2)

    # first significant chunk / slash segments
    for part in re.split(r"[〜～・/／]", short):
        part = part.strip(" -_")
        if part and part not in keywords and len(part) >= 4:
            keywords.append(part)

    # core title without latin subtitle in dashes: eタクトオーパス-takt op.- Destiny
    core = re.sub(r"(?i)-[a-z][a-z0-9 .'-]*-", "-", short)
    core = re.sub(r"(?i)\btakt op\.?\b", "", core)
    core = re.sub(r"(?i)\bdestiny\b", "デスティニー", core)
    core = re.sub(r"\s+", " ", core).strip(" -_")
    if core and core not in keywords and len(core) >= 4:
        keywords.append(core)

    # notable JP token (>=4 chars) as fallback search
    for tok in re.findall(r"[一-龥ァ-ン]{4,}", nfkc(stem)):
        if tok not in keywords:
            keywords.append(tok)

    score_targets = [stem] + ([type_name] if type_name else [])
    best: tuple[float, str, str] | None = None
    seen: set[str] = set()
    for kw in keywords:
        kw_n = nfkc(kw).strip()
        if not kw_n or kw_n in seen:
            continue
        seen.add(kw_n)
        results = search_machines(kw_n)
        for mid2, title in results:
            sc = max(score_name(t, title) for t in score_targets)
            if best is None or sc > best[0]:
                best = (sc, mid2, title)
        if best and best[0] >= 80:
            break
        time.sleep(0.35)

    if not best or best[0] < 78:
        raise RuntimeError(f"no confident DMM match for {stem!r} (best={best})")
    return best[1], "search", best[2]


def machine_page(machine_id: str) -> tuple[str, str | None, str | None, str]:
    url = f"https://p-town.dmm.com/machines/{machine_id}"
    code, body, _ = fetch(url, referer="https://p-town.dmm.com/")
    if isinstance(body, bytes):
        body = body.decode("utf-8", "replace")
    if is_cloudflare_block(code, body):
        raise RuntimeError(f"Cloudflare/block on machine page http={code} id={machine_id}")
    if code != 200:
        raise RuntimeError(f"machine page http={code} id={machine_id}")
    title_m = re.search(r"<title>([^<]+)</title>", body)
    title = title_m.group(1).strip() if title_m else ""
    hit = None
    flow = None
    m_hit = re.search(r'src="(/upload/machines/\d+/hit_rate\.jpg[^"]*)"', body)
    m_flow = re.search(r'src="(/upload/machines/\d+/flow\.jpg[^"]*)"', body)
    if m_hit:
        hit = "https://p-town.dmm.com" + m_hit.group(1)
    if m_flow:
        flow = "https://p-town.dmm.com" + m_flow.group(1)
    # fallback canonical paths
    if not hit:
        hit = f"https://p-town.dmm.com/upload/machines/{machine_id}/hit_rate.jpg"
    if not flow:
        flow = f"https://p-town.dmm.com/upload/machines/{machine_id}/flow.jpg"
    return url, hit, flow, title


def download_image(url: str, dest: Path, *, referer: str, dry_run: bool) -> bool:
    if dry_run:
        return True
    code, raw, _ = fetch(url, referer=referer, binary=True)
    if isinstance(raw, str):
        raw = raw.encode("utf-8", "replace")
    if is_cloudflare_block(code, raw):
        raise RuntimeError(f"Cloudflare/block on image http={code} url={url}")
    if code != 200:
        return False
    if len(raw) < MIN_JPEG_BYTES or raw[:2] != b"\xff\xd8":
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(raw)
    return True


def image_paths(stem: str) -> tuple[Path, Path]:
    return (
        IMG_DIR / f"{stem}-大当り詳細.jpg",
        IMG_DIR / f"{stem}-ゲームフロー.jpg",
    )


def has_h2(text: str, title: str) -> bool:
    return bool(re.search(rf"^##\s*{re.escape(title)}\s*$", text, re.M))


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
    # insert after スペック if present
    m = re.search(r"(## スペック\n.*?)(\n## )", text, flags=re.S)
    if m:
        return text[: m.end(1)] + "\n" + block.rstrip() + "\n" + text[m.start(2) + 1 :]
    return text.rstrip() + "\n\n" + block.rstrip() + "\n"


def extract_existing_bullets(section: str) -> list[str]:
    bullets: list[str] = []
    for line in section.splitlines():
        s = line.strip()
        if s.startswith("- ") and "調査中" not in s and "画像未取得" not in s:
            bullets.append(s)
    return bullets


def build_detail_body(
    stem: str,
    *,
    machine_id: str,
    existing_section: str | None,
    have_image: bool,
) -> str:
    bullets = extract_existing_bullets(existing_section or "")
    # drop generic placeholder-only bullets
    bullets = [b for b in bullets if "振り分け詳細は調査中" not in b]
    lines = [
        "振り分け・出玉の拡大図（DMM P-town の大当り詳細画像）。公開解析の概数。",
        "",
    ]
    if have_image:
        lines += [f"![大当り詳細](images/jackpots/{stem}-大当り詳細.jpg)", ""]
    else:
        lines += ["（画像未取得・DMMに大当り詳細画像なし）", ""]
    lines.append(f"出典: [DMM P-town {stem}](https://p-town.dmm.com/machines/{machine_id})")
    lines.append("")
    if bullets:
        lines.extend(bullets)
        lines.append("")
    elif not have_image:
        lines.append("- 振り分け詳細は調査中。スペック表を優先。")
        lines.append("")
    return "\n".join(lines)


def build_flow_body(stem: str, *, have_image: bool, existing_section: str | None) -> str:
    if have_image:
        return f"![ゲームフロー](images/jackpots/{stem}-ゲームフロー.jpg)\n"
    # keep existing non-placeholder content if any
    if existing_section:
        cleaned = existing_section.strip()
        if cleaned and "調査中" not in cleaned[:40]:
            return cleaned + "\n"
    return (
        "調査中（DMMにゲームフロー画像なし）。一般的な流れは次のとおり（機種差あり）。\n\n"
        "1. 通常時（左打ち）\n"
        "2. 初当り → 出玉消化\n"
        "3. RUSH / 電サポ / 時短（右打ち指示に従う）\n"
        "4. 終了後は通常復帰。回転率を見て継続かやめを決める\n\n"
        "天井・遊タイムがある機種は液晶の残り表示を優先。\n"
    )


def section_body(text: str, title: str) -> str | None:
    m = re.search(
        rf"^##\s*{re.escape(title)}\s*\n(.*?)(?=\n## |\Z)",
        text,
        flags=re.S | re.M,
    )
    return m.group(1) if m else None


def already_linked(text: str, stem: str, kind: str) -> bool:
    return f"images/jackpots/{stem}-{kind}." in text


def process_guide(
    path: Path,
    *,
    dry_run: bool,
    force: bool,
    sleep_s: float,
) -> ItemResult:
    stem = path.stem
    text = path.read_text(encoding="utf-8")
    result = ItemResult(guide=path.name, stem=stem)
    detail_path, flow_path = image_paths(stem)

    need_detail = force or not detail_path.is_file()
    need_flow = force or not flow_path.is_file()
    need_link_detail = force or not already_linked(text, stem, "大当り詳細")
    need_link_flow = force or not already_linked(text, stem, "ゲームフロー")

    if not need_detail and not need_flow and not need_link_detail and not need_link_flow:
        result.skipped_existing = True
        result.fetched_detail = detail_path.is_file()
        result.fetched_flow = flow_path.is_file()
        result.linked_detail = already_linked(text, stem, "大当り詳細")
        result.linked_flow = already_linked(text, stem, "ゲームフロー")
        mid = existing_machine_id(text)
        result.machine_id = mid
        if mid:
            result.machine_url = f"https://p-town.dmm.com/machines/{mid}"
        return result

    machine_id, method, dmm_title = resolve_machine(stem, text)
    result.machine_id = machine_id
    result.match_method = method
    result.dmm_title = dmm_title or None
    page_url, hit_url, flow_url, page_title = machine_page(machine_id)
    result.machine_url = page_url
    if page_title:
        result.dmm_title = result.dmm_title or page_title.split("（")[0].split("|")[0].strip()
    time.sleep(sleep_s)

    have_detail = detail_path.is_file() and not force
    have_flow = flow_path.is_file() and not force

    if need_detail and hit_url:
        ok = download_image(hit_url, detail_path, referer=page_url, dry_run=dry_run)
        have_detail = ok if not dry_run else ok
        result.fetched_detail = ok
        if not ok:
            result.errors.append("hit_rate.jpg missing or invalid")
        time.sleep(sleep_s)
    else:
        result.fetched_detail = have_detail

    if need_flow and flow_url:
        ok = download_image(flow_url, flow_path, referer=page_url, dry_run=dry_run)
        have_flow = ok if not dry_run else ok
        result.fetched_flow = ok
        if not ok:
            result.errors.append("flow.jpg missing or invalid")
        time.sleep(sleep_s)
    else:
        result.fetched_flow = have_flow

    # re-check files after download
    if not dry_run:
        have_detail = detail_path.is_file()
        have_flow = flow_path.is_file()

    if need_link_detail or need_link_flow or need_detail or need_flow:
        detail_sec = section_body(text, "大当り詳細")
        flow_sec = section_body(text, "ゲームフロー")
        # if ゲームフロー is only under ### inside 大当り詳細, still write ## sections
        new_text = text
        new_detail = build_detail_body(
            stem,
            machine_id=machine_id,
            existing_section=detail_sec,
            have_image=have_detail,
        )
        new_flow = build_flow_body(stem, have_image=have_flow, existing_section=flow_sec)
        new_text = replace_section(new_text, "大当り詳細", new_detail)
        new_text = replace_section(new_text, "ゲームフロー", new_flow)
        # remove nested ### ゲームフロー leftovers inside 大当り詳細 if any remain oddly
        if not dry_run and new_text != text:
            path.write_text(new_text, encoding="utf-8")
        result.linked_detail = have_detail
        result.linked_flow = have_flow

    if result.errors and not (have_detail or have_flow):
        result.failed = True
    return result


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="再取得・再リンク")
    ap.add_argument("--only", action="append", default=[], help="機種名（stem）部分一致可")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--sleep", type=float, default=0.8)
    ap.add_argument("--stop-on-block", action="store_true", default=True)
    args = ap.parse_args()

    guides = sorted(
        p for p in GUIDE_DIR.glob("*.md") if p.name not in SKIP and not p.name.startswith(".")
    )
    if args.only:
        keys = [nfkc(x) for x in args.only]
        guides = [g for g in guides if any(k in nfkc(g.stem) or k in g.name for k in keys)]

    results: list[ItemResult] = []
    blocked = False
    blocked_error = ""

    for i, path in enumerate(guides):
        if args.limit and i >= args.limit:
            break
        print(f"[{i+1}/{len(guides) if not args.limit else min(args.limit, len(guides))}] {path.name}", flush=True)
        try:
            item = process_guide(path, dry_run=args.dry_run, force=args.force, sleep_s=args.sleep)
            results.append(item)
            status = []
            if item.skipped_existing:
                status.append("skip-existing")
            if item.fetched_detail:
                status.append("detail-ok")
            if item.fetched_flow:
                status.append("flow-ok")
            if item.linked_detail:
                status.append("linked-detail")
            if item.linked_flow:
                status.append("linked-flow")
            if item.errors:
                status.append("err=" + ";".join(item.errors))
            print(
                f"  -> id={item.machine_id} method={item.match_method} "
                f"{' '.join(status) or 'no-op'}",
                flush=True,
            )
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            print(f"  !! {msg}", flush=True)
            item = ItemResult(guide=path.name, stem=path.stem, failed=True, errors=[msg])
            results.append(item)
            if "Cloudflare" in msg or "block" in msg.lower():
                blocked = True
                blocked_error = msg
                if args.stop_on_block:
                    print("STOP: Cloudflare/block detected; not inventing images.", flush=True)
                    break

    fetched = sum(1 for r in results if r.fetched_detail) + sum(1 for r in results if r.fetched_flow)
    linked = sum(1 for r in results if r.linked_detail) + sum(1 for r in results if r.linked_flow)
    failed = sum(1 for r in results if r.failed or r.errors)
    skipped = sum(1 for r in results if r.skipped_existing)

    summary = {
        "ok": not blocked,
        "blocked": blocked,
        "blocked_error": blocked_error or None,
        "dry_run": args.dry_run,
        "guides_considered": len(results),
        "images_fetched": fetched,
        "images_linked": linked,
        "guides_failed": failed,
        "guides_skipped_existing": skipped,
        "detail_fetched": sum(1 for r in results if r.fetched_detail),
        "flow_fetched": sum(1 for r in results if r.fetched_flow),
        "detail_linked": sum(1 for r in results if r.linked_detail),
        "flow_linked": sum(1 for r in results if r.linked_flow),
        "results": [asdict(r) for r in results],
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"SUMMARY fetched={fetched} linked={linked} failed={failed} "
        f"skipped={skipped} blocked={blocked} report={REPORT_PATH}",
        flush=True,
    )
    return 2 if blocked else (1 if failed and fetched == 0 else 0)


if __name__ == "__main__":
    raise SystemExit(main())

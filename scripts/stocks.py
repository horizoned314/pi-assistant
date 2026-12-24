#!/usr/bin/env python3
"""Daily IDX stock news brief: today's RSS (WIB) -> Groq JSON digest -> SQLite cache.

Watchlist tickers first, then market highlights. Entry/TP/CL levels survive only when
every number also appears in today's source text for that ticker (anti-hallucination);
otherwise they are null. No headless browser: RSS + plain article HTML (<p> text).

  python3 scripts/stocks.py --print          # build (or use cache) and print
  python3 scripts/stocks.py --send --force   # timer: rebuild and send to Telegram
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import edge_db  # noqa: E402
from sync_ics import ROOT, load_env  # noqa: E402

WIB = ZoneInfo("Asia/Jakarta")
# Chosen for reliability + daily analyst coverage; Bisnis/Investor.id/IDX answer 403 to bots.
FEEDS = (
    "https://www.cnbcindonesia.com/market/rss",
    "https://investasi.kontan.co.id/rss",
    "https://feed.liputan6.com/rss/saham",
    "https://www.idxchannel.com/rss",
)
UA = "Mozilla/5.0 (X11; Linux aarch64) edge-assistant/1.0"
MAX_FEED, MAX_PAGE = 2 * 1024 * 1024, 600 * 1024
MAX_WATCH, MAX_STOCKS, MAX_HEADLINES = 30, 8, 25
EXCERPT = 900
RETENTION_DAYS = 14
DISCLAIMER = "⚠️ Bukan saran finansial/ajakan beli; riset mandiri (DYOR)."
SENTIMENTS = ("positif", "netral", "negatif", "campuran")
CONFIDENCE = ("rendah", "sedang", "tinggi")
LEVEL_KEYS = ("entry", "tp", "cl")

CODE_RE = re.compile(r"\(([A-Z]{4})\)|\b([A-Z]{4})\.JK\b|\b(?i:saham|emiten|kode)\s+([A-Z]{4})\b")
NOT_TICKERS = {"IHSG", "KSEI", "MSCI", "FTSE", "BUMN", "APBN", "APBD", "FOMC", "BPJS", "WITA",
               "LPEI", "OJKI", "NASA", "COVID"}
MARKET_RE = re.compile(r"\b(saham|ihsg|emiten|bursa|bei|dividen|ipo|rights? issue|buyback|"
                       r"sekuritas|analis|rekomendasi|target harga|investor|lq45)\b", re.I)
ANALYST_RE = re.compile(r"\b(rekomendasi|target harga|analis|sekuritas|trading buy|buy on weakness|"
                        r"speculative buy|akumulasi|support|resistance|cut ?loss|stop ?loss|"
                        r"take profit|entry)\b", re.I)
LEVEL_RE = re.compile(r"\b(entry|beli|buy|target|tp|take profit|cut ?loss|stop ?loss|support|"
                      r"resistance|rekomendasi|harga)\b", re.I)

SYSTEM = """Kamu merangkum berita saham Indonesia untuk mahasiswa. HANYA pakai fakta dari ARTIKEL
(semua terbit hari ini). Jangan pakai pengetahuan luar. Jangan mengarang angka atau nama analis.
Jawab HANYA JSON:
{"market": "<=3 kalimat ringkasan pasar/IHSG hari ini dari artikel, atau null",
 "stocks": [{"ticker": "BBCA", "sentiment": "positif|netral|negatif|campuran",
   "analyst_view": "pandangan/rekomendasi analis + sekuritasnya bila disebut, atau null",
   "upside_thesis": "potensi/katalis, atau null", "risks": "risiko, atau null",
   "levels_from_news": {"entry": null, "tp": null, "cl": null},
   "article_ids": [1, 2], "confidence": "rendah|sedang|tinggi"}]}
Aturan:
- levels_from_news diisi HANYA bila angka entry/area beli, target/TP, cut loss/stop loss tertulis
  eksplisit di artikel untuk ticker itu (salin angkanya, mis. "9.500-9.600"). Selain itu null.
- Hanya ticker dari daftar TICKER. Ticker WATCHLIST dulu. Maksimal 8 saham.
- Kalimat singkat, Bahasa Indonesia."""


class StockError(RuntimeError):
    pass


# --- watchlist ---------------------------------------------------------------------

def watch_list(env=None) -> list[str]:
    with edge_db.connect(env) as conn:
        return [r["ticker"] for r in conn.execute("SELECT ticker FROM watchlist ORDER BY ticker")]


def watch_add(tickers: list[str], env=None) -> str:
    tickers = [t.upper() for t in tickers if re.fullmatch(r"[A-Za-z]{4}", t)]
    if not tickers:
        return "Ticker harus 4 huruf. Contoh: watchlist add BBCA"
    now = datetime.now(WIB).isoformat(timespec="seconds")
    with edge_db.connect(env) as conn:
        have = {r["ticker"] for r in conn.execute("SELECT ticker FROM watchlist")}
        new = [t for t in dict.fromkeys(tickers) if t not in have]
        if len(have) + len(new) > MAX_WATCH:
            return f"Watchlist maksimal {MAX_WATCH} ticker."
        conn.executemany("INSERT INTO watchlist (ticker, added) VALUES (?, ?)", [(t, now) for t in new])
    names = ", ".join(watch_list(env))
    return (f"⭐ Ditambah: {', '.join(new)}" if new else "Sudah ada di watchlist.") + f"\nWatchlist: {names}"


def watch_del(tickers: list[str], env=None) -> str:
    tickers = [t.upper() for t in tickers]
    with edge_db.connect(env) as conn:
        gone = [t for t in tickers
                if conn.execute("DELETE FROM watchlist WHERE ticker = ?", (t,)).rowcount]
    rest = ", ".join(watch_list(env)) or "(kosong)"
    return (f"🗑 Dihapus: {', '.join(gone)}" if gone else "Ticker tidak ada di watchlist.") + \
        f"\nWatchlist: {rest}"


def watch_text(env=None) -> str:
    items = watch_list(env)
    if not items:
        return "Watchlist kosong. Contoh: watchlist add BBCA INCO"
    return "⭐ Watchlist: " + ", ".join(items)


# --- ingestion ---------------------------------------------------------------------

def _get(url: str, limit: int, timeout: float = 12.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(limit)


def _text(raw) -> str:
    plain = html.unescape(re.sub(r"<[^>]+>", " ", str(raw or "")))
    return re.sub(r"\s+", " ", plain.replace("\xa0", " ")).strip()


def site(url: str) -> str:
    """Registrable domain for display + link checks: feed.liputan6.com -> liputan6.com."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    parts = host.split(".")
    keep = 3 if host.endswith((".co.id", ".ac.id", ".or.id")) else 2
    return ".".join(parts[-keep:])


def tickers_in(text: str, watch) -> set[str]:
    found = {g for m in CODE_RE.findall(text) for g in m if g}
    found |= {t for t in watch if re.search(rf"\b{t}\b", text)}
    return found - NOT_TICKERS


def parse_feed(raw: bytes, feed_url: str, today) -> list[dict]:
    root = ET.fromstring(raw)
    out = []
    for item in root.iter("item"):
        title, link = _text(item.findtext("title")), (item.findtext("link") or "").strip()
        try:
            pub = parsedate_to_datetime(item.findtext("pubDate") or "").astimezone(WIB)
        except (TypeError, ValueError):
            continue
        if pub.date() != today or not title or not link.startswith("https://") \
                or site(link) != site(feed_url):
            continue
        summary = _text(item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
                        or item.findtext("description"))
        out.append({"title": title[:200], "link": link, "summary": summary[:300],
                    "domain": site(feed_url), "published": pub.strftime("%H:%M")})
    return out


def _dedup_key(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def collect(today, feeds=FEEDS) -> tuple[list[dict], list[str]]:
    """Today's items from every feed, deduplicated by SHA-256 of URL and of title."""
    items, errors, seen = [], [], set()
    for url in feeds:
        try:
            batch = parse_feed(_get(url, MAX_FEED), url, today)
        except Exception as exc:
            print(f"stocks feed {site(url)} failed: {type(exc).__name__}", file=sys.stderr)
            errors.append(site(url))
            continue
        for it in batch:
            keys = {_dedup_key(it["link"].split("?")[0].split("#")[0]),
                    _dedup_key(re.sub(r"\W+", " ", it["title"].lower()).strip())}
            if keys & seen:
                continue
            seen |= keys
            items.append(it)
    return items, errors


def _score(item: dict, watch: set[str]) -> int:
    text = f"{item['title']} {item['summary']}"
    item["tickers"] = sorted(tickers_in(text, watch))
    return (10 * len(set(item["tickers"]) & watch) + 3 * bool(ANALYST_RE.search(text))
            + bool(MARKET_RE.search(text)) + bool(item["tickers"]))


def excerpt(page: str, tickers) -> str:
    paras = [_text(p) for p in re.findall(r"<p[^>]*>(.*?)</p>", page, re.S | re.I)]
    paras = [p for p in paras if len(p.split()) >= 12]
    keep = [p for p in paras if LEVEL_RE.search(p) or any(t in p for t in tickers)]
    return " ".join(keep or paras[:3])[:EXCERPT]


# --- synthesis ---------------------------------------------------------------------

def _numbers(text: str) -> set[str]:
    """'Rp9.500-9.600' -> {'9500', '9600'}; thousands dots/commas dropped, decimals kept."""
    return {re.sub(r"[.,](?=\d{3}(?!\d))", "", tok) for tok in re.findall(r"\d[\d.,]*\d|\d", text)}


def _llm_call(payload: dict, env) -> dict | None:
    import llm

    if not llm.enabled(env):
        return None
    key = (env.get("GROQ_API_KEY") or "").strip()
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]
    for model in ((env.get("LLM_MODEL") or "").strip() or llm.MODELS[0], *llm.MODELS[1:]):
        try:
            return llm._post(model, messages, key, 45.0, max_tokens=2000)
        except Exception as exc:
            print(f"stocks llm {model} failed: {type(exc).__name__}", file=sys.stderr)
    return None


def _clean(value, limit: int = 240):
    text = _text(value) if isinstance(value, str) else ""
    return text[:limit] if text and text.lower() not in ("null", "none", "-") else None


def validate(out, articles: list[dict], watch: set[str]) -> tuple[str | None, list[dict]]:
    """Trust nothing from the LLM that the sources do not show."""
    by_ticker: dict[str, list[dict]] = {}
    for a in articles:
        for t in a["tickers"]:
            by_ticker.setdefault(t, []).append(a)
    stocks = []
    for s in (out.get("stocks") if isinstance(out, dict) else None) or []:
        if not isinstance(s, dict):
            continue
        ticker = str(s.get("ticker") or "").upper()
        if ticker not in by_ticker or any(x["ticker"] == ticker for x in stocks):
            continue
        src = by_ticker[ticker]
        source_text = " ".join(f"{a['title']} {a['summary']} {a.get('excerpt', '')}" for a in src)
        have = _numbers(source_text)
        raw_levels = s.get("levels_from_news") if isinstance(s.get("levels_from_news"), dict) else {}
        levels = {}
        for k in LEVEL_KEYS:
            v = _clean(raw_levels.get(k), 40)
            nums = _numbers(v or "")
            levels[k] = v if nums and nums <= have else None
        stocks.append({
            "ticker": ticker, "in_watchlist": ticker in watch, "headlines_count": len(src),
            "sentiment": s.get("sentiment") if s.get("sentiment") in SENTIMENTS else "netral",
            "analyst_view": _clean(s.get("analyst_view")), "upside_thesis": _clean(s.get("upside_thesis")),
            "risks": _clean(s.get("risks")), "levels_from_news": levels,
            "source_domains": sorted({a["domain"] for a in src}),
            "confidence": s.get("confidence") if s.get("confidence") in CONFIDENCE else "rendah",
        })
    stocks.sort(key=lambda x: (not x["in_watchlist"], -x["headlines_count"]))
    market = _clean(out.get("market"), 500) if isinstance(out, dict) else None
    return market, stocks[:MAX_STOCKS]


def _fallback_stocks(articles: list[dict], watch: set[str]) -> list[dict]:
    """No LLM: headline counts only, never views or levels."""
    counts: dict[str, list[dict]] = {}
    for a in articles:
        for t in a["tickers"]:
            counts.setdefault(t, []).append(a)
    order = sorted(counts, key=lambda t: (t not in watch, -len(counts[t]), t))
    return [{"ticker": t, "in_watchlist": t in watch, "headlines_count": len(counts[t]),
             "sentiment": None, "analyst_view": None, "upside_thesis": None, "risks": None,
             "levels_from_news": dict.fromkeys(LEVEL_KEYS), "confidence": "rendah",
             "source_domains": sorted({a["domain"] for a in counts[t]})} for t in order[:MAX_STOCKS]]


def build(env=None, now: datetime | None = None, ticker: str | None = None) -> dict:
    env = os.environ if env is None else env
    now = (now or datetime.now(WIB)).astimezone(WIB)
    today = now.date()
    watch = set(watch_list(env))
    focus = {ticker} if ticker else watch
    feeds = tuple(u.strip() for u in (env.get("STOCK_RSS_URLS") or "").split(",")
                  if u.strip().startswith("https://")) or FEEDS
    items, errors = collect(today, feeds)
    if len(errors) == len(feeds):  # offline: keep the old cache, report instead of "no news"
        raise StockError("semua sumber berita gagal diakses")
    scored = sorted(((_score(it, focus), it) for it in items), key=lambda x: -x[0])
    if ticker:
        relevant = [it for _, it in scored if ticker in it["tickers"]]
    else:
        relevant = [it for s, it in scored if s > 0]
    relevant = relevant[:MAX_HEADLINES]
    max_bodies = int(env.get("STOCK_MAX_ARTICLES") or 6)
    for it in [it for it in relevant if set(it["tickers"]) & focus or ANALYST_RE.search(it["title"])
               ][:max_bodies]:
        try:
            page = _get(it["link"], MAX_PAGE, 15).decode("utf-8", "replace")
        except Exception as exc:
            print(f"stocks page {it['domain']} failed: {type(exc).__name__}", file=sys.stderr)
            continue
        it["excerpt"] = excerpt(page, set(it["tickers"]) | focus)
        it["tickers"] = sorted(set(it["tickers"]) | tickers_in(it["excerpt"], focus))
    articles = [{**it, "id": i + 1} for i, it in enumerate(relevant)]
    market, stocks, used_llm = None, [], False
    if articles:
        tickers = sorted({t for a in articles for t in a["tickers"]}, key=lambda t: (t not in watch, t))
        payload = {"watchlist": sorted(watch), "ticker": tickers[:20],
                   "articles": [{k: a.get(k) for k in ("id", "domain", "title", "summary", "excerpt", "tickers")
                                 if a.get(k)} for a in articles]}
        out = _llm_call(payload, env)
        if out is not None:
            used_llm = True
            market, stocks = validate(out, articles, watch)
        else:
            stocks = _fallback_stocks(articles, watch)
    found = {s["ticker"] for s in stocks}
    return {
        "day": today.isoformat(), "scope": ticker or "all",
        "created": now.isoformat(timespec="seconds"), "llm": used_llm, "errors": errors,
        "market": market, "stocks": stocks,
        "watch_missing": sorted((focus if ticker else watch) - found),
        "articles": [{k: a[k] for k in ("id", "title", "domain", "link", "published", "tickers")}
                     for a in articles],
    }


# --- cache -------------------------------------------------------------------------

def _load(env, day: str, scope: str) -> dict | None:
    with edge_db.connect(env) as conn:
        row = conn.execute("SELECT data FROM stock_briefs WHERE day = ? AND scope = ?",
                           (day, scope)).fetchone()
    try:
        return json.loads(row["data"]) if row else None
    except ValueError:
        return None


def _save(env, brief: dict) -> None:
    cutoff = (datetime.fromisoformat(brief["day"]) - timedelta(days=RETENTION_DAYS)).date().isoformat()
    with edge_db.connect(env) as conn:
        conn.execute("INSERT OR REPLACE INTO stock_briefs (day, scope, created, data) VALUES (?, ?, ?, ?)",
                     (brief["day"], brief["scope"], brief["created"], json.dumps(brief, ensure_ascii=False)))
        conn.execute("DELETE FROM stock_briefs WHERE day < ?", (cutoff,))


def _fresh(brief: dict | None, now: datetime, max_age_min: int) -> bool:
    try:
        return now - datetime.fromisoformat(brief["created"]) < timedelta(minutes=max_age_min)
    except Exception:
        return False


def get(env=None, now: datetime | None = None, ticker: str | None = None, force: bool = False,
        cache_only: bool = False) -> dict | None:
    """Today's brief from SQLite when fresh (STOCK_CACHE_MIN, default 180), else rebuilt."""
    env = os.environ if env is None else env
    now = (now or datetime.now(WIB)).astimezone(WIB)
    day = now.date().isoformat()
    ticker = ticker.upper() if ticker else None
    max_age = int(env.get("STOCK_CACHE_MIN") or 180)
    if not force:
        whole = _load(env, day, "all")
        if ticker and whole and _fresh(whole, now, max_age) and \
                any(s["ticker"] == ticker for s in whole["stocks"]):
            return whole
        cached = _load(env, day, ticker or "all")
        if cached and (cache_only or _fresh(cached, now, max_age)):
            return cached
    if cache_only:
        return None
    brief = build(env, now, ticker)
    _save(env, brief)
    return brief


# --- rendering ---------------------------------------------------------------------

DAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
MISSING = "tidak disebut di berita hari ini"


def _levels(levels: dict) -> str:
    if not any(levels.get(k) for k in LEVEL_KEYS):
        return f"Level: {MISSING}"
    return "Level: " + " · ".join(f"{name} {levels.get(k) or '-'}" for k, name in
                                  (("entry", "Entry"), ("tp", "TP"), ("cl", "CL")))


def _stock_lines(s: dict) -> list[str]:
    head = f"• {s['ticker']}" + (f" ({s['sentiment']})" if s.get("sentiment") else "") + \
        f" · {s['headlines_count']} berita: {', '.join(s['source_domains'])}"
    lines = [head]
    for key, label in (("analyst_view", "Analis"), ("upside_thesis", "Potensi"), ("risks", "Risiko")):
        if s.get(key):
            lines.append(f"  {label}: {s[key]}")
    lines.append(f"  {_levels(s['levels_from_news'])}")
    return lines


def render(brief: dict | None, ticker: str | None = None) -> str:
    if brief is None:
        return "Ringkasan saham hari ini belum ada. Ketik: saham"
    day = datetime.fromisoformat(brief["day"])
    created = datetime.fromisoformat(brief["created"]).strftime("%H:%M")
    ticker = ticker.upper() if ticker else None
    stocks = [s for s in brief["stocks"] if not ticker or s["ticker"] == ticker]
    articles = [a for a in brief["articles"] if not ticker or ticker in a["tickers"]]
    lines = [f"📈 Saham {DAYS[day.weekday()]}, {day.day} {MONTHS[day.month - 1]} {day.year}"
             + (f" — {ticker}" if ticker else "") + f" (update {created}, {len(articles)} berita)"]
    if not articles:
        lines.append(f"Belum ada berita saham{' ' + ticker if ticker else ''} hari ini dari "
                     "CNBC Indonesia, Kontan, Liputan6, IDX Channel.")
    if brief.get("market") and not ticker:
        lines += ["", f"🏦 Pasar: {brief['market']}"]
    watch = [s for s in stocks if s["in_watchlist"]]
    other = [s for s in stocks if not s["in_watchlist"]]
    if watch or (brief.get("watch_missing") and not ticker):
        lines += ["", "⭐ Watchlist"]
        for s in watch:
            lines += _stock_lines(s)
        if not ticker:
            lines += [f"• {t}: tidak ada berita hari ini" for t in brief.get("watch_missing", [])]
    if other:
        lines += ["", "📰 Saham lain di berita"]
        for s in other:
            lines += _stock_lines(s)
    if articles:
        lines += ["", "🗞 Judul:"]
        lines += [f"- {a['published']} {a['title']} ({a['domain']})" for a in articles[:8]]
    if brief.get("errors"):
        lines.append(f"(sumber gagal: {', '.join(brief['errors'])})")
    if not brief.get("llm") and articles:
        lines.append("(analisis LLM tidak tersedia: hanya judul & hitungan berita)")
    lines += ["", DISCLAIMER]
    return "\n".join(lines)


def speech(brief: dict | None, ticker: str | None = None, limit: int = 700) -> str:
    """Short spoken version (no emoji, ids, URLs)."""
    if brief is None or not brief["articles"]:
        return "Belum ada berita saham hari ini."
    ticker = ticker.upper() if ticker else None
    parts = ["Ringkasan saham hari ini."]
    if brief.get("market") and not ticker:
        parts.append(brief["market"])
    for s in [s for s in brief["stocks"] if not ticker or s["ticker"] == ticker][:4]:
        bit = f"{s['ticker']}{', ' + s['sentiment'] if s.get('sentiment') else ''}."
        view = s.get("analyst_view") or s.get("upside_thesis")
        if view:
            bit += f" {view.rstrip('.')}."
        lv = s["levels_from_news"]
        if any(lv.get(k) for k in LEVEL_KEYS):
            bit += " " + ", ".join(f"{n} {lv[k]}" for k, n in
                                   (("entry", "entri"), ("tp", "target"), ("cl", "cut loss")) if lv.get(k)) + "."
        parts.append(bit)
    if len(parts) == 1:
        parts.append(f"Ada {len(brief['articles'])} berita, tanpa analisis rinci.")
    text = " ".join(parts)
    if len(text) > limit - 40:
        text = text[: limit - 40].rsplit(" ", 1)[0]
    return text.rstrip(" ,.") + ". Ini bukan saran finansial."


def highlight(brief: dict | None, limit: int = 220) -> str | None:
    """One line for the morning brief: watchlist first."""
    if not brief or not brief["articles"]:
        return None
    bits = [f"{s['ticker']} {s['sentiment']}" if s.get("sentiment") else s["ticker"]
            for s in brief["stocks"][:3]]
    text = "Saham: " + (", ".join(bits) + ". " if bits else "") + (brief.get("market") or "")
    return text[:limit].rsplit(" ", 1)[0].rstrip(" ,.") + "." if len(text) > limit else text.strip()


# --- CLI / timer -------------------------------------------------------------------

def _send_telegram(text: str, env) -> None:
    import notify

    token, chat = (env.get("TELEGRAM_BOT_TOKEN") or "").strip(), (env.get("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not chat:
        raise StockError("telegram config missing")
    chunk = ""
    for line in text.splitlines():
        if len(chunk) + len(line) > 3800:
            notify.send_telegram(chunk, token, chat)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        notify.send_telegram(chunk, token, chat)


# Google "Hari libur di Indonesia"/"Holidays in Indonesia" also lists observances (1 Ramadan,
# Hari Ibu, ...) on which BEI trades, so only titles of days off count.
HOLIDAY_RE = re.compile(
    r"cuti bersama|joint holiday|tahun baru|new year|imlek|isra|ascension|nyepi|wafat|jumat agung|"
    r"good friday|idul|eid|hari raya|lebaran|buruh|labou?r day|kenaikan|waisak|vesak|"
    r"lahir pancasila|pancasila day|kemerdekaan|independence|maulid|prophet|muharram|natal|christmas",
    re.I,
)
OBSERVANCE_RE = re.compile(r"(?:malam natal|christmas eve)", re.I)


def market_holiday(now: datetime, calendar_path=None) -> str | None:
    """Title of today's BEI holiday (from synced holiday calendars), else None."""
    if now.month == 12 and now.day == 31:
        return "libur akhir tahun bursa"
    import calendar_store

    day = now.astimezone(WIB).date().isoformat()
    for event in calendar_store.list_calendar_events(calendar_path):
        title = str(event.get("title") or "")
        if (event.get("all_day") and str(event.get("start", ""))[:10] == day
                and re.search(r"libur|holiday", str(event.get("calendar") or ""), re.I)
                and HOLIDAY_RE.search(title) and not OBSERVANCE_RE.fullmatch(title.strip())):
            return title
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Daily IDX stock news brief")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--send", action="store_true", help="send to Telegram (timer)")
    parser.add_argument("--force", action="store_true", help="ignore today's cache")
    parser.add_argument("--print", action="store_true")
    parser.add_argument("--ticker", default=None)
    args = parser.parse_args(argv)
    load_env(Path(args.env_file))
    env = os.environ
    if args.send:
        try:
            holiday = market_holiday(datetime.now(WIB))
        except Exception as exc:  # calendar unreadable: send anyway
            print(f"stocks holiday check failed: {type(exc).__name__}", file=sys.stderr)
            holiday = None
        if holiday:
            print(f"stocks: bursa libur ({holiday}), not sent")
            return 0
    try:
        brief = get(env, ticker=args.ticker, force=args.force)
    except StockError as exc:
        print(f"stocks failed: {exc}", file=sys.stderr)
        return 1
    text = render(brief, args.ticker)
    if args.print or not args.send:
        print(text)
    if args.send:
        try:
            import pomodoro

            if pomodoro.focus_active(env):  # DND: stored in SQLite, `saham` shows it later
                print("stocks: pomodoro focus, not sent")
                return 0
        except Exception:
            pass
        try:
            _send_telegram(text, env)
        except Exception as exc:
            print(f"stocks telegram failed: {type(exc).__name__}", file=sys.stderr)
            return 1
        print(f"stocks: sent {len(brief['articles'])} articles, {len(brief['stocks'])} stocks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

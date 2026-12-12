"""APAC & Middle East tax update monitor -> Telegram.

Runs on a schedule (GitHub Actions, hourly). Each run:
  1. reads every source in sources.yaml (RSS feeds and listing pages),
  2. finds items not seen before (state.json),
  3. filters by keywords.yaml where a source says filter: keywords,
  4. drops near-duplicate headlines across sources,
  5. sends Tier 1 urgent items as individual Telegram alerts and the rest
     as one grouped message, with source links,
  6. once a week, sends a health report of sources that are failing.

Environment:
  TELEGRAM_BOT_TOKEN  bot token from @BotFather (GitHub secret)
  TELEGRAM_CHAT_ID    your chat id (GitHub secret)
  DRY_RUN=1           print instead of sending
  TEST_MESSAGE=1      send one test message and exit
  FORCE_HEALTH=1      send the health report now
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import feedparser
import requests
import yaml
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state.json"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36 tax-update-monitor")
TIMEOUT = 30
MAX_NEW_PER_PAGE = 15          # more than this = page redesign, send one notice instead
SEEN_CAP = 2000                # ids remembered per source
TITLE_MEMORY_DAYS = 7
TG_LIMIT = 3900

DRY_RUN = os.getenv("DRY_RUN") == "1"


# ---------------------------------------------------------------- helpers
def now() -> float:
    return time.time()


def load_yaml(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text(encoding="utf-8")) or {}


def load_state() -> dict:
    if STATE_FILE.exists():
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    return {"seen": {}, "health": {}, "titles": {}, "last_health_report": 0}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=1, sort_keys=True),
                          encoding="utf-8")


def norm_title(t: str) -> str:
    t = re.sub(r"\s+-\s+[^-]{2,60}$", "", t)          # drop " - Publisher" suffix (Google News)
    t = re.sub(r"[^\w\s]", " ", t.lower())
    return " ".join(w for w in t.split() if len(w) > 2)


def title_key(t: str) -> str:
    return hashlib.sha1(norm_title(t).encode()).hexdigest()[:16]


def similar(a: str, b: str) -> bool:
    sa, sb = set(norm_title(a).split()), set(norm_title(b).split())
    if not sa or not sb:
        return False
    return len(sa & sb) / len(sa | sb) >= 0.75


def fetch(url: str) -> requests.Response:
    r = requests.get(url, headers={"User-Agent": UA, "Accept-Language": "en"}, timeout=TIMEOUT)
    r.raise_for_status()
    return r


# ---------------------------------------------------------------- sources
def read_rss(src: dict) -> list[dict]:
    if "news.google." in src["url"]:
        time.sleep(3)          # Google rate-limits bursts of searches
    r = fetch(src["url"])
    feed = feedparser.parse(r.content)
    if feed.bozo and not feed.entries:
        raise ValueError(f"not a feed: {feed.bozo_exception}")
    items = []
    for e in feed.entries[:60]:
        link = e.get("link") or ""
        title = html.unescape(BeautifulSoup(e.get("title", ""), "html.parser").get_text(" ").strip())
        summary = BeautifulSoup(e.get("summary", ""), "html.parser").get_text(" ").strip()
        tp = e.get("published_parsed") or e.get("updated_parsed")
        date = time.strftime("%Y-%m-%d", tp) if tp else ""
        items.append({"id": e.get("id") or link or title, "title": title or link,
                      "link": link, "text": summary[:500], "date": date})
    return items


NAV_WORDS = {"home", "contact", "contact us", "sitemap", "faq", "login", "search", "about us",
             "privacy", "terms", "accessibility", "careers", "english", "عربي", "bahasa"}


def read_page(src: dict) -> list[dict]:
    r = fetch(src["url"])
    soup = BeautifulSoup(r.content, "html.parser")
    for tag in soup(["nav", "header", "footer", "script", "style", "noscript"]):
        tag.decompose()
    host = urlparse(src["url"]).netloc
    items, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("#", "mailto:", "javascript:", "tel:")):
            continue
        link = urljoin(src["url"], href).split("#")[0]
        text = " ".join(a.get_text(" ").split())
        is_doc = link.lower().endswith((".pdf", ".doc", ".docx", ".xlsx"))
        if text.lower() in NAV_WORDS:
            continue
        if not is_doc and len(text) < 15:
            continue
        if not is_doc and urlparse(link).netloc not in (host, "") and src.get("same_host", True):
            continue
        if link in seen:
            continue
        seen.add(link)
        items.append({"id": link, "title": text or link.rsplit("/", 1)[-1], "link": link, "text": ""})
    if not items:
        raise ValueError("no links found (page may need a browser, or blocked us)")
    return items


# ---------------------------------------------------------------- filtering
def matches(item: dict, terms: list[str]) -> bool:
    hay = f" {item['title']} {item['text']} ".lower()
    return any(t.lower() in hay for t in terms)


# ---------------------------------------------------------------- summaries
MAX_SUMMARIES = 30            # pages fetched per run for summaries


def clip(text: str, limit: int = 320) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("; "))
    return (cut[:end + 1] if end > limit * 0.5 else cut.rsplit(" ", 1)[0] + " ...")


def summarise(it: dict) -> str:
    """Free, extractive summary taken from the source itself (no AI, nothing invented):
    the feed's description, else the page's meta description or first real paragraph,
    else the first lines of the PDF."""
    title = it["title"].lower()
    desc = " ".join(it.get("text", "").split())
    if len(desc) > 60 and not desc.lower().startswith(title[:40]) and "news.google" not in it["link"]:
        return clip(desc)
    if "news.google." in it["link"]:
        return ""
    try:
        r = fetch(it["link"])
    except Exception:  # noqa: BLE001
        return ""
    ctype = (getattr(r, "headers", None) or {}).get("content-type", "").lower()
    if "pdf" in ctype or it["link"].lower().endswith(".pdf"):
        try:
            from io import BytesIO
            from pypdf import PdfReader
            reader = PdfReader(BytesIO(r.content))
            text = " ".join((pg.extract_text() or "") for pg in reader.pages[:2])
            return clip(text, 300)
        except Exception:  # noqa: BLE001
            return ""
    soup = BeautifulSoup(r.content, "html.parser")
    for attr in ({"property": "og:description"}, {"name": "description"}):
        m = soup.find("meta", attrs=attr)
        if m and len((m.get("content") or "").strip()) > 60:
            return clip(m["content"])
    for tag in soup(["nav", "header", "footer", "script", "style"]):
        tag.decompose()
    for para in soup.find_all("p"):
        t = " ".join(para.get_text(" ").split())
        if len(t) > 80 and not t.lower().startswith(("cookie", "we use cookies", "copyright")):
            return clip(t)
    return ""


GENERIC = re.compile(r"^(click here|download( file)?|more|read more|view|original|case report|here|link|"
                     r"\d+\.?|[\d.,]+\s*(kb|mb)|.*\([\d.,]+\s*(kb|mb)\))\W*$", re.I)


def better_title(it: dict) -> str:
    """Replace link text like 'Click here' or 'Original (300 KB)' with something readable."""
    t = it["title"].strip()
    if len(t) >= 12 and not GENERIC.match(t) and not re.search(r"\([\d.,]+\s*(kb|mb)\)", t, re.I):
        return t
    name = urlparse(it["link"]).path.rsplit("/", 1)[-1]
    name = re.sub(r"\.(pdf|docx?|xlsx?|html?|aspx)$", "", name, flags=re.I)
    name = re.sub(r"%20|[-_]+", " ", name)
    name = re.sub(r"^\d{8}\s*", "", name).strip()
    summ = it.get("summary", "")
    if len(name) >= 12:
        return (name.capitalize() if name.islower() else name)[:160]
    if summ:
        return summ[:120] + "..."
    if len(name) >= 4:
        return f"{name.upper()} ({it.get('source', '')})".strip()
    return t or it["link"]


# ---------------------------------------------------------------- dashboard feed
DASH_FILE = ROOT / "dashboard" / "items.json"
DASH_DAYS, DASH_CAP = 90, 1500


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug",
                                         "sep", "oct", "nov", "dec"], 1)}


def guess_date(it: dict) -> str:
    """Publication date as YYYY-MM-DD from the feed, the link (20261202-, /2026/12/) or the text."""
    d = (it.get("date") or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
        return d
    link = it.get("link", "")
    m = re.search(r"(20[12]\d)(0[1-9]|1[0-2])([0-2]\d|3[01])(?!\d)", link)
    if m:
        return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    text = f"{d} {it.get('title', '')} {it.get('summary', '')}"
    m = re.search(r"\b([0-3]?\d)(?:st|nd|rd|th)?\s+(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+(20[12]\d)\b", text, re.I)
    if m:
        return f"{m.group(3)}-{MONTHS[m.group(2).lower()]:02d}-{int(m.group(1)):02d}"
    m = re.search(r"/(20[12]\d)/(0[1-9]|1[0-2])/", link)
    if m:
        return f"{m.group(1)}-{m.group(2)}-01"
    return ""


def dash_record(it: dict, src: dict, t: float) -> dict:
    return {"id": hashlib.sha1(it["link"].encode()).hexdigest()[:16], "title": it["title"],
            "summary": it.get("summary", ""), "link": it["link"], "country": src.get("country", ""),
            "source": src["name"], "source_id": src["id"], "type": src.get("type", "authority"),
            "tier": src.get("tier", 2), "urgent": bool(it.get("urgent")), "date": guess_date(it),
            "first_seen": iso(t)}


def source_health(state: dict, sources: dict, t: float) -> list[dict]:
    """One row per configured source for the dashboard's source health panel."""
    out = []
    for kind in ("rss", "page"):
        for src in sources.get(kind, []) or []:
            h = state.get("health", {}).get(src["id"], {})
            fails, last_ok = h.get("fails", 0), h.get("last_ok", 0)
            if not last_ok and not fails:
                status = "unknown"
            elif fails >= 3:
                status = "failing"
            elif fails:
                status = "warning"
            else:
                status = "ok"
            out.append({"id": src["id"], "name": src["name"], "country": src.get("country", ""),
                        "type": src.get("type", "authority"), "kind": kind, "url": src["url"],
                        "via_google": "news.google." in src["url"], "status": status, "fails": fails,
                        "error": h.get("error", ""), "last_ok": iso(last_ok) if last_ok else "",
                        "last_new": iso(h["last_new"]) if h.get("last_new") else ""})
    return out


def write_dashboard(records: list[dict], t: float, health: list[dict] | None = None) -> None:
    old, old_doc = [], {}
    if DASH_FILE.exists():
        old_doc = json.loads(DASH_FILE.read_text(encoding="utf-8"))
        old = old_doc.get("items", [])
    seen = {r["id"] for r in records}
    merged = records + [r for r in old if r["id"] not in seen]
    cutoff = iso(t - DASH_DAYS * 86400)
    merged = [r for r in merged if r["first_seen"] >= cutoff]
    merged.sort(key=lambda r: (r.get("date") or r["first_seen"][:10], r["first_seen"]), reverse=True)
    DASH_FILE.parent.mkdir(exist_ok=True)
    doc = {"generated_at": iso(t), "schema": 2, "items": merged[:DASH_CAP]}
    sources = health if health is not None else old_doc.get("sources")
    if sources:
        doc["sources"] = sources
        doc["sources_ok"] = sum(1 for x in sources if x["status"] == "ok")
        doc["sources_total"] = len(sources)
    DASH_FILE.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")


def seed_dashboard(sources: dict, kw: dict, t: float, per_source: int = 4) -> None:
    """Fill the dashboard once with the latest few items per source."""
    import snapshot  # local module; imports monitor itself
    records = []
    for kind, fn in (("rss", snapshot.rss_latest), ("page", snapshot.page_latest)):
        for src in sources.get(kind, []) or []:
            try:
                items = fn(src)
            except Exception:  # noqa: BLE001
                continue
            if src.get("filter") == "keywords":
                items = [i for i in items if matches(i, kw.get("include", []))]
            if src.get("require_any"):
                items = [i for i in items if matches(i, src["require_any"])]
            for it in items[:per_source]:
                try:
                    it["summary"] = summarise(it)
                except Exception:  # noqa: BLE001
                    it["summary"] = ""
                it["title"] = better_title(it)
                rec = dash_record(it, src, t)
                if not rec["date"] or rec["date"] < iso(t - 365 * 86400)[:10]:
                    continue          # undated or old reference documents (forms, 2021 rules) are not news
                records.append(rec)
    write_dashboard(records, t)
    print(f"[dashboard] seeded {len(records)} items")


# ---------------------------------------------------------------- telegram
CHAT: dict = {"id": os.getenv("TELEGRAM_CHAT_ID", "")}


def find_chat_id(state: dict) -> str:
    """Use TELEGRAM_CHAT_ID if set, else the id saved earlier, else ask Telegram
    for the latest private chat that messaged the bot (the owner pressing Start)."""
    if CHAT["id"]:
        return CHAT["id"]
    if state.get("chat_id"):
        return state["chat_id"]
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    base = f"https://api.telegram.org/bot{token}"
    me = requests.get(f"{base}/getMe", timeout=TIMEOUT).json()
    print(f"[diag] getMe ok={me.get('ok')} bot=@{(me.get('result') or {}).get('username')} "
          f"err={me.get('description')}")
    wh = requests.get(f"{base}/getWebhookInfo", timeout=TIMEOUT).json().get("result") or {}
    print(f"[diag] webhook set={bool(wh.get('url'))} pending={wh.get('pending_update_count')}")
    r = requests.get(f"{base}/getUpdates", timeout=TIMEOUT)
    r.raise_for_status()
    res = r.json().get("result", [])
    print(f"[diag] updates={len(res)} kinds={[sorted(k for k in u if k != 'update_id') for u in res][:10]}")
    for upd in reversed(res):
        msg = upd.get("message") or upd.get("my_chat_member") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") == "private" and chat.get("id"):
            return str(chat["id"])
    return ""


def tg_send(text: str) -> None:
    if DRY_RUN:
        print("---- TELEGRAM ----\n" + text)
        return
    token, chat = os.environ["TELEGRAM_BOT_TOKEN"], CHAT["id"]
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      data={"chat_id": chat, "text": text, "parse_mode": "HTML",
                            "disable_web_page_preview": "true"}, timeout=TIMEOUT)
    if r.status_code == 429:
        time.sleep(int(r.json().get("parameters", {}).get("retry_after", 5)) + 1)
        return tg_send(text)
    if not r.ok:
        print(f"Telegram error {r.status_code}: {r.text[:300]}", file=sys.stderr)
    time.sleep(1.1)   # stay under Telegram's per-chat rate limit


def fmt_item(it: dict) -> str:
    flag = "🔴 " if it["urgent"] else ""
    lines = [f"{flag}{html.escape(it['country'])} · <i>{html.escape(it['source'])}</i>",
             f"<b>{html.escape(it['title'][:200])}</b>"]
    if it.get("summary"):
        lines.append(html.escape(it["summary"]))
    lines.append(f"<a href=\"{html.escape(it['link'], quote=True)}\">Open source</a>")
    return "\n".join(lines)


def send_batch(header: str, items: list[dict]) -> None:
    chunk = header
    for it in items:
        block = "\n\n" + fmt_item(it)
        if len(chunk) + len(block) > TG_LIMIT:
            tg_send(chunk)
            chunk = header + " (cont.)"
        chunk += block
    if chunk != header:
        tg_send(chunk)


# ---------------------------------------------------------------- main
def main() -> int:
    state = load_state()
    if not DRY_RUN:
        if not os.getenv("TELEGRAM_BOT_TOKEN"):
            print("TELEGRAM_BOT_TOKEN secret is not set yet; skipping this run.")
            return 0
        CHAT["id"] = find_chat_id(state)
        if not CHAT["id"]:
            print("No chat found. Open your bot in Telegram, press Start, send 'hi', then wait for the next run.")
            return 0
        if state.get("chat_id") != CHAT["id"]:
            state["chat_id"] = CHAT["id"]
            save_state(state)
    if os.getenv("TEST_MESSAGE") == "1":
        tg_send("✅ Tax update bot is connected. Alerts will arrive here.")
        return 0

    sources = load_yaml("sources.yaml")
    kw = load_yaml("keywords.yaml")
    include, urgent_terms = kw.get("include", []), kw.get("urgent", [])
    core = [c.lower() for c in kw.get("core_countries", [])]
    first_ever = not state.get("seen")
    t = now()

    # forget old titles
    state["titles"] = {k: v for k, v in state.get("titles", {}).items()
                       if t - v["ts"] < TITLE_MEMORY_DAYS * 86400}
    recent_titles = [v["title"] for v in state["titles"].values()]

    new_items: list[dict] = []
    notices: list[str] = []
    for kind, reader in (("rss", read_rss), ("page", read_page)):
        for src in sources.get(kind, []) or []:
            sid = src["id"]
            h = state["health"].setdefault(sid, {"fails": 0, "last_ok": 0, "last_new": 0, "error": ""})
            try:
                items = reader(src)
            except Exception as exc:  # noqa: BLE001 - keep going on any source failure
                h["fails"] += 1
                h["error"] = f"{type(exc).__name__}: {str(exc)[:160]}"
                print(f"[fail] {sid}: {h['error']}")
                continue
            h.update(fails=0, last_ok=t, error="")
            seen = state["seen"].get(sid)
            first_run = seen is None
            seen = set(seen or [])
            fresh = [i for i in items if i["id"] not in seen]
            state["seen"][sid] = (list(seen) + [i["id"] for i in fresh])[-SEEN_CAP:]
            if first_run:
                print(f"[seed] {sid}: {len(items)} items remembered, nothing sent")
                continue
            if fresh:
                h["last_new"] = t
            if kind == "page" and len(fresh) > MAX_NEW_PER_PAGE:
                notices.append(f"⚠️ <b>{html.escape(src['name'])}</b> changed a lot "
                               f"({len(fresh)} new links, maybe a redesign). "
                               f"<a href=\"{html.escape(src['url'], quote=True)}\">Check the page</a>.")
                continue
            for it in fresh:
                if src.get("filter", "all") == "keywords" and not matches(it, include):
                    continue
                if src.get("require_any") and not matches(it, src["require_any"]):
                    continue
                it.update(source=src["name"], country=src.get("country", ""),
                          tier=src.get("tier", 2), urgent=False, src=src)
                it["urgent"] = it["tier"] == 1 and (src.get("filter") == "all" or matches(it, urgent_terms))
                new_items.append(it)
            print(f"[ok] {sid}: {len(items)} items, {len(fresh)} new")

    # dedupe across sources and against the last 7 days
    final: list[dict] = []
    for it in new_items:
        if any(similar(it["title"], x) for x in recent_titles + [f["title"] for f in final]):
            continue
        final.append(it)
        state["titles"][title_key(it["title"])] = {"title": it["title"], "ts": t}

    def rank(it: dict) -> tuple:
        hay = (it["title"] + " " + it["country"]).lower()
        return (not it["urgent"], it["tier"], not any(c in hay for c in core))

    final.sort(key=rank)
    for it in final[:MAX_SUMMARIES]:
        try:
            it["summary"] = summarise(it)
        except Exception as exc:  # noqa: BLE001 - a summary is optional
            print(f"[summary-fail] {it['link']}: {exc}")
    for it in final:
        it["title"] = better_title(it)
    write_dashboard([dash_record(it, it["src"], t) for it in final], t, source_health(state, sources, t))
    if not DASH_FILE.exists() or len(json.loads(DASH_FILE.read_text()).get("items", [])) < 20:
        seed_dashboard(sources, kw, t)
    urgent = [i for i in final if i["urgent"]]
    rest = [i for i in final if not i["urgent"]]
    for it in urgent:
        tg_send(fmt_item(it))
    if rest:
        stamp = datetime.now(timezone.utc).strftime("%d %b %H:%M UTC")
        send_batch(f"🗂 <b>Other tax updates</b> · {len(rest)} items · {stamp}", rest)
    for n in notices:
        tg_send(n)

    # weekly health report (Mondays, or when forced)
    weekday = datetime.now(timezone.utc).weekday()
    due = t - state.get("last_health_report", 0) > 6.5 * 86400 and weekday == 0
    if due or os.getenv("FORCE_HEALTH") == "1":
        bad = [(sid, h) for sid, h in sorted(state["health"].items()) if h["fails"] >= 3]
        silent = [sid for sid, h in sorted(state["health"].items())
                  if h["last_ok"] and h["last_new"] and t - h["last_new"] > 60 * 86400]
        lines = ["🩺 <b>Weekly source health</b>"]
        if bad:
            lines.append(f"\nFailing ({len(bad)}):")
            lines += [f"• {html.escape(sid)}: {html.escape(h['error'])}" for sid, h in bad]
        if silent:
            lines.append(f"\nNo new items in 60+ days: {html.escape(', '.join(silent))}")
        ok = sum(1 for h in state["health"].values() if h["fails"] == 0)
        lines.append(f"\nWorking: {ok} of {len(state['health'])} sources.")
        tg_send("\n".join(lines))
        state["last_health_report"] = t

    if first_ever:
        ok = sum(1 for h in state["health"].values() if h["fails"] == 0)
        tg_send(f"✅ <b>Tax update bot is connected.</b>\nWatching {ok} of {len(state['health'])} sources "
                f"every hour. Existing items were noted; new ones will arrive here from the next run.")
    save_state(state)
    print(f"sent {len(urgent)} alerts, {len(rest)} grouped, {len(notices)} notices")
    return 0


if __name__ == "__main__":
    sys.exit(main())

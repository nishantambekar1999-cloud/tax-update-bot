"""Write the latest few items from each official source, with summaries, to snapshot.md.
Triggered by pushing a change to snapshot.trigger. Does not touch state.json or Telegram."""
import calendar
import time
from datetime import datetime, timezone

import feedparser
import monitor

PER_SOURCE = 3


def rss_latest(src):
    r = monitor.fetch(src["url"])
    feed = feedparser.parse(r.content)
    entries = sorted(feed.entries, key=lambda e: e.get("published_parsed") or e.get("updated_parsed") or time.gmtime(0), reverse=True)
    out = []
    for e in entries:
        it = {"title": monitor.BeautifulSoup(e.get("title", ""), "html.parser").get_text(" ").strip(),
              "link": e.get("link", ""), "text": monitor.BeautifulSoup(e.get("summary", ""), "html.parser").get_text(" ").strip()[:500]}
        tp = e.get("published_parsed") or e.get("updated_parsed")
        it["date"] = datetime.fromtimestamp(calendar.timegm(tp), timezone.utc).strftime("%Y-%m-%d") if tp else ""
        out.append(it)
    return out


def page_latest(src):
    items = monitor.read_page(src)
    docs = [i for i in items if i["link"].lower().endswith(".pdf")]
    long = [i for i in items if len(i["title"]) >= 30 and i not in docs]
    return [dict(i, date="") for i in (docs + long)]


def main():
    srcs = monitor.load_yaml("sources.yaml")
    kw = monitor.load_yaml("keywords.yaml")
    lines = [f"# Snapshot {datetime.now(timezone.utc):%d %b %Y %H:%M} UTC\n"]
    for kind, fn in (("rss", rss_latest), ("page", page_latest)):
        for src in srcs.get(kind, []):
            try:
                items = fn(src)
            except Exception as exc:  # noqa: BLE001
                lines.append(f"## {src['country']} | {src['name']}\nFAILED: {exc}\n")
                continue
            if src.get("filter") == "keywords":
                items = [i for i in items if monitor.matches(i, kw.get("include", []))]
            if src.get("require_any"):
                items = [i for i in items if monitor.matches(i, src["require_any"])]
            lines.append(f"## {src['country']} | tier {src.get('tier')} | {src['name']}")
            for it in items[:PER_SOURCE]:
                try:
                    summ = monitor.summarise(it)
                except Exception:  # noqa: BLE001
                    summ = ""
                lines.append(f"- {it['date']} | {it['title'][:200]}\n  S: {summ}\n  L: {it['link']}")
            lines.append("")
    open("snapshot.md", "w", encoding="utf-8").write("\n".join(lines))


if __name__ == "__main__":
    main()

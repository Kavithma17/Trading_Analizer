"""Get recent headlines from public news feeds. Feed text is untrusted: it's only ever data."""
import html
import re
import time
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime

import requests

FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "Decrypt": "https://decrypt.co/feed",
    "The Block": "https://www.theblock.co/rss.xml",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/feed",
    "SEC": "https://www.sec.gov/news/pressreleases.rss",
}
MAX_AGE_HOURS = 72
MAX_ITEMS = 120
MAX_BYTES = 5_000_000
MIN_FEEDS = 3  # with fewer working feeds, there isn't enough news to review


def clean(text, limit):
    text = re.sub(r"<[^>]+>", " ", html.unescape(text or ""))
    return re.sub(r"\s+", " ", text).strip()[:limit]


def parse_feed(source, content, now):
    """Return dated headlines from the last 72 hours. Skip anything undated or dated in the future."""
    if len(content) > MAX_BYTES or b"<!DOCTYPE" in content or b"<!ENTITY" in content:
        raise ValueError("unsafe or oversized feed")
    out = []
    for item in ET.fromstring(content).iter("item"):
        title, link = clean(item.findtext("title"), 200), (item.findtext("link") or "").strip()
        try:
            date = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            continue
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        age = now - date.timestamp()
        if title and link.startswith("https://") and -600 <= age <= MAX_AGE_HOURS * 3600:
            out.append({"source": source, "title": title, "summary": clean(item.findtext("description"), 300),
                        "link": link, "time": int(date.timestamp() * 1000)})
    return out


def fetch_news():
    """Return (headlines, feed errors), newest first. Each headline gets an id."""
    now, items, errors = time.time(), [], {}
    for source, url in FEEDS.items():
        try:
            r = requests.get(url, timeout=(10, 20), headers={"User-Agent": "rss-reader/1.0"})
            r.raise_for_status()
            items += parse_feed(source, r.content, now)
        except (requests.RequestException, ET.ParseError, ValueError) as e:
            errors[source] = type(e).__name__
    unique = {}
    for x in sorted(items, key=lambda x: -x["time"]):
        unique.setdefault(x["title"].lower(), x)
    return [{"id": n, **x} for n, x in enumerate(list(unique.values())[:MAX_ITEMS], 1)], errors

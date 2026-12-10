"""Layer 1: ingestion from RSS feeds, AMFI NAV file and (optionally) YouTube competitors."""
from __future__ import annotations

import hashlib
import html
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import feedparser
import httpx

from . import db
from .config import AMFI_NAV_URL, FEEDS, Feed, settings

log = logging.getLogger(__name__)
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; mfd-research-agent/0.1; RSS reader)"}
TAG_RE = re.compile(r"<[^>]+>")
# Regulatory feeds also carry enforcement orders naming individuals (with PANs). We only want
# rule changes and investor-facing items, and we don't want personal data in the store.
REGULATORY_KEEP = re.compile(r"circular|mutual fund|consultation|press release|investor|regulations?|amendment|framework", re.I)
REGULATORY_DROP = re.compile(r"recovery|certificate|defaulter|notice of demand|release order|attachment|adjudication|settlement order|PAN:", re.I)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG_RE.sub(" ", text or ""))).strip()


def _fingerprint(title: str) -> str:
    """Near-duplicate key: normalised title tokens (catches the same wire story across publishers)."""
    tokens = sorted(set(re.findall(r"[a-z0-9]{3,}", title.lower())))
    return hashlib.sha1(" ".join(tokens).encode()).hexdigest()[:16]


def _published(entry) -> str:
    for key in ("published", "updated"):
        if entry.get(key):
            try:
                return parsedate_to_datetime(entry[key]).astimezone(timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError):
                pass
    return db.now_iso()


def ingest_feed(feed: Feed, client: httpx.Client) -> int:
    try:
        r = client.get(feed.url, headers=HEADERS, timeout=20, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("feed %s failed: %s", feed.name, e)
        return 0
    parsed = feedparser.parse(r.content)
    added = 0
    with db.connect() as c:
        for e in parsed.entries:
            title, url = _clean(e.get("title", "")), e.get("link", "")
            if not title or not url:
                continue
            if feed.doc_type == "regulatory" and (REGULATORY_DROP.search(title) or not REGULATORY_KEEP.search(title)):
                continue
            doc_id = hashlib.sha1(url.encode()).hexdigest()[:12]
            fp = _fingerprint(title)
            if c.execute("SELECT 1 FROM raw_documents WHERE doc_id=? OR fingerprint=?", (doc_id, fp)).fetchone():
                continue
            c.execute(
                "INSERT INTO raw_documents(doc_id,source,doc_type,title,summary,url,published_at,ingested_at,fingerprint)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (doc_id, feed.name, feed.doc_type, title, _clean(e.get("summary", ""))[:1500], url,
                 _published(e), db.now_iso(), fp),
            )
            added += 1
    return added


def parse_amfi_nav(text: str) -> list[tuple]:
    """Parse AMFI NAVAll.txt. Category lines look like 'Open Ended Schemes(Equity Scheme - Large Cap Fund)';
    AMC lines are bare names; data lines end with ';nav;dd-Mon-yyyy'."""
    rows, category, amc = [], None, None
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("Scheme Code"):
            continue
        if ";" not in line:
            m = re.search(r"\((.+)\)", line)
            if m:
                category = m.group(1)
            else:
                amc = line
            continue
        parts = line.split(";")
        if len(parts) < 6:
            continue
        # Older files: code;isin;isin;name;nav;date. Newer files add Plan;Option before NAV.
        code, nav, date = parts[0], parts[-2], parts[-1]
        name = " - ".join(p.strip() for p in parts[3:-2] if p.strip())
        try:
            nav_f = float(nav)
            nav_date = datetime.strptime(date.strip(), "%d-%b-%Y").date().isoformat()
        except ValueError:
            continue
        rows.append((code, name, amc, category, nav_f, nav_date))
    return rows


def ingest_amfi(client: httpx.Client) -> int:
    try:
        r = client.get(AMFI_NAV_URL, headers=HEADERS, timeout=60, follow_redirects=True)
        r.raise_for_status()
    except httpx.HTTPError as e:
        log.warning("AMFI NAV failed: %s", e)
        return 0
    rows = parse_amfi_nav(r.text)
    with db.connect() as c:
        c.executemany("INSERT OR REPLACE INTO nav_daily VALUES (?,?,?,?,?,?)", rows)
    return len(rows)


def ingest_youtube(client: httpx.Client) -> int:
    """Latest uploads + stats for watched competitor channels (official YouTube Data API v3)."""
    if not settings.youtube_api_key or not settings.youtube_channels:
        return 0
    base, key, added = "https://www.googleapis.com/youtube/v3", settings.youtube_api_key, 0
    for channel in settings.youtube_channels:
        try:
            ch = client.get(f"{base}/channels", params={"part": "contentDetails,statistics", "id": channel, "key": key}).json()
            item = ch["items"][0]
            uploads = item["contentDetails"]["relatedPlaylists"]["uploads"]
            subs = int(item["statistics"].get("subscriberCount", 0)) or 1
            pl = client.get(f"{base}/playlistItems", params={"part": "contentDetails", "playlistId": uploads,
                                                               "maxResults": 15, "key": key}).json()
            ids = ",".join(i["contentDetails"]["videoId"] for i in pl.get("items", []))
            if not ids:
                continue
            vids = client.get(f"{base}/videos", params={"part": "snippet,statistics", "id": ids, "key": key}).json()
        except (httpx.HTTPError, KeyError, IndexError) as e:
            log.warning("YouTube channel %s failed: %s", channel, e)
            continue
        with db.connect() as c:
            for v in vids.get("items", []):
                s = v.get("statistics", {})
                likes, comments = int(s.get("likeCount", 0)), int(s.get("commentCount", 0))
                c.execute(
                    "INSERT OR REPLACE INTO competitor_posts VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (f"yt_{v['id']}", "youtube", v["snippet"]["channelTitle"], v["snippet"]["title"],
                     v["snippet"]["publishedAt"], int(s.get("viewCount", 0)), likes, comments,
                     round((likes + comments) / subs, 5), f"https://youtu.be/{v['id']}", db.now_iso()),
                )
                added += 1
    return added


def run_ingestion(include_amfi: bool = True) -> dict[str, int]:
    db.init_db()
    stats: dict[str, int] = {}
    with httpx.Client() as client:
        for feed in FEEDS:
            stats[feed.name] = ingest_feed(feed, client)
        if include_amfi:
            stats["AMFI NAV rows"] = ingest_amfi(client)
        stats["YouTube posts"] = ingest_youtube(client)
    return stats

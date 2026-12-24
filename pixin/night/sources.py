"""Sources the engine reads: the Pixels Post (Substack RSS), the wiki (through the wiki door), X (xflux). Code fetches; the AI only writes and checks."""
import html
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

FEED_URL = os.environ.get("PIXIN_NEWS_FEED_URL", "https://pixelspost.substack.com/feed")
TIMEOUT = 25
UA = "node"
NS = {"content": "http://purl.org/rss/1.0/modules/content/", "dc": "http://purl.org/dc/elements/1.1/"}
EVENT_WORDS = re.compile(r"\b(event|tournament|giveaway|festival|season|launch|live\s+(?:stream|on)|livestream|ama|town hall|airdrop|competition|contest|maintenance)\b", re.I)
RECAP_WORDS = re.compile(r"\b(was full of|recap|missed the stream|replay)\b", re.I)
LAND_TOUR = re.compile(r"(tour my .{0,60} land|check out my land)", re.I)


def plain(text):
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", text or "")
    text = re.sub(r"(?is)</?(?:span|b|strong|i|em|u|a|code|small|sup|sub|mark|font|abbr|time)\b[^>]*>", "", text)   # inline tags sit INSIDE a word or number ($0.<b>12</b>): no gap
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", html.unescape(text)).strip()
    return re.sub(r"(?<![\w.])([$\u20ac\u00a3]\s?\d[\d,]*)\.\s+(\d)", r"\1.\2", text)         # "$0. 12" is the price $0.12 split by markup; "in 2025. 12 players" is not touched (no currency sign)


def fetch(url, opener=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with (opener or urllib.request.urlopen)(req, timeout=TIMEOUT) as resp:
        return resp.read(6 * 1024 * 1024).decode("utf-8", "replace")


def parse_feed(xml_text):
    """[{key, title, link, published, text}] newest first, from RSS 2.0 (Substack) or Atom."""
    root = ET.fromstring(xml_text)
    items = []
    for it in root.iter("item"):
        link = (it.findtext("link") or "").strip()
        title = plain(it.findtext("title") or "")
        body = it.findtext("{%s}encoded" % NS["content"]) or it.findtext("description") or ""
        guid = (it.findtext("guid") or link or title).strip()
        items.append({"key": guid, "title": title, "link": link, "published": (it.findtext("pubDate") or "").strip(), "text": plain(body)})
    if not items:
        for en in root.iter("{http://www.w3.org/2005/Atom}entry"):
            link_el = en.find("{http://www.w3.org/2005/Atom}link")
            link = (link_el.get("href") if link_el is not None else "") or ""
            title = plain(en.findtext("{http://www.w3.org/2005/Atom}title") or "")
            body = en.findtext("{http://www.w3.org/2005/Atom}content") or en.findtext("{http://www.w3.org/2005/Atom}summary") or ""
            items.append({"key": (en.findtext("{http://www.w3.org/2005/Atom}id") or link or title).strip(), "title": title, "link": link,
                          "published": (en.findtext("{http://www.w3.org/2005/Atom}updated") or "").strip(), "text": plain(body)})
    return items


def pixels_post(url=None, opener=None):
    return parse_feed(fetch(url or FEED_URL, opener))


def is_event(item):
    title = html.unescape(item.get("title") or "")
    text = html.unescape(item.get("text") or "")
    blob = "%s %s" % (title, text)
    if RECAP_WORDS.search(blob) or LAND_TOUR.search(blob):
        return False
    return bool(EVENT_WORDS.search(title))


def is_ama(item):
    return bool(re.search(r"\bAMA\b", item.get("title", ""), re.I))

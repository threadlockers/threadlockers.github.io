#!/usr/bin/env python3
"""Keep blogroll/index.md and blogroll/index.html listing the same links.

  --from md    index.md is the source: new URLs are added to the HTML with a
               fetched title and favicon, removed URLs are dropped.
  --from html  index.html is the source: index.md is rewritten from it.

A line in index.md may be a bare URL or [Custom title](URL). Custom titles in
Markdown update the HTML; bare URLs keep existing HTML titles. Publication dates
live in blogroll/publication-dates.json. HTML, Markdown, and RSS use newest-first
publication order, with undated entries last.
"""
import argparse
import base64
import functools
import html
import http.client
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timezone
from email.utils import format_datetime
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MD = ROOT / "blogroll" / "index.md"
HTML = ROOT / "blogroll" / "index.html"
FEED = ROOT / "blogroll" / "feed.xml"
DATES = ROOT / "blogroll" / "publication-dates.json"
FAVICONS = ROOT / "favicons"

UA = "Mozilla/5.0 (compatible; threadlocked-blogroll-sync)"
LIST_RE = re.compile(r'(<ul id="blogroll">\n)(.*?)(\n    </ul>)', re.S)
ITEM_RE = re.compile(r'^\s*<li[^>]*><a href="([^"]+)">.*</li>\s*$')
ITEM_TITLE_RE = re.compile(r'^(.*<a href="[^"]+">(?:<img[^>]*>)?)(.*?)(</a>.*</li>\s*)$')
ANCHOR_RE = re.compile(r'<a href="[^"]+">.*?</a>')
MD_LINK_RE = re.compile(r"^\[(.+)\]\((\S+)\)$")
ICON = ('<img class="link-icon" src="../favicons/{}" width="16" height="16" '
        'alt="" aria-hidden="true" loading="lazy" decoding="async">')


def normalize_date(value):
    """Keep the author's calendar date and precision; never use modification time."""
    value = str(value).strip()
    if re.fullmatch(r"\d{4}-\d{2}", value):
        date.fromisoformat(value + "-01")
        return value
    if re.match(r"^\d{4}-\d{2}-\d{2}(?:$|T| )", value):
        return date.fromisoformat(value[:10]).isoformat()
    for pattern in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(value, pattern).date().isoformat()
        except ValueError:
            pass
    raise ValueError(f"Unrecognized publication date: {value!r}")


class PublicationParser(HTMLParser):
    """Read explicit publication metadata, ignoring updated dates and body text."""

    def __init__(self):
        super().__init__()
        self.candidates = []
        self.json_scripts = []
        self.script = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "meta":
            key = (attrs.get("property") or attrs.get("name") or attrs.get("itemprop") or "").lower()
            if key in ("article:published_time", "datepublished", "pubdate"):
                self.candidates.append((attrs.get("content", ""), key))
        if tag == "time" and ("pubdate" in attrs or
                              attrs.get("itemprop") == "datePublished" or
                              "dt-published" in attrs.get("class", "").split()):
            self.candidates.append((attrs.get("datetime", ""), "publication time element"))
        if tag == "script" and attrs.get("type") == "application/ld+json":
            self.script = []

    def handle_data(self, data):
        if self.script is not None:
            self.script.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self.script is not None:
            self.json_scripts.append("".join(self.script))
            self.script = None


def publication_from_html(page, url):
    parser = PublicationParser()
    parser.feed(page)
    # Only top-level articles or @graph articles; related-post objects are ignored.
    articles = []
    for script in parser.json_scripts:
        try:
            data = json.loads(script)
        except (ValueError, TypeError):
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            graph = node.get("@graph", [node])
            if not isinstance(graph, list):
                continue
            for article in graph:
                if not isinstance(article, dict):
                    continue
                kinds = article.get("@type", [])
                kinds = [kinds] if isinstance(kinds, str) else kinds
                if isinstance(kinds, list) and any(kind in ("Article", "BlogPosting", "NewsArticle") for kind in kinds):
                    articles.append(article)
    for article in articles:
        target = article.get("url") or article.get("mainEntityOfPage")
        if isinstance(target, dict):
            target = target.get("@id")
        if (isinstance(target, str) and target.rstrip("/") == url.rstrip("/")) or (not target and len(articles) == 1):
            parser.candidates.append((article.get("datePublished", ""), "JSON-LD datePublished"))
    for value, source in parser.candidates:
        try:
            return normalize_date(value), f"{source}: {value}."
        except ValueError:
            continue
    return None, "No explicit publication metadata found; review the article or author's index."


def publication_dates(items):
    records = json.loads(DATES.read_text()) if DATES.exists() else {}
    for url in items:
        if url not in records:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=20) as response:
                    page = response.read(2 * 1024 * 1024).decode("utf-8", "replace")
                    source = response.url
                published, evidence = publication_from_html(page, source)
            except (urllib.error.URLError, TimeoutError, ValueError) as error:
                source, published, evidence = url, None, f"Could not check publication date: {error}"
            records[url] = {"published": published, "source": source,
                            "evidence": evidence, "checked": date.today().isoformat()}
            if published is None:
                print(f"warning: undated post: {url}", file=sys.stderr)
        published = records[url].get("published")
        if published is not None and normalize_date(published) != published:
            raise ValueError(f"{DATES}: use YYYY-MM-DD or YYYY-MM for {url}")
    records = {url: records[url] for url in items}
    text = json.dumps(records, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if not DATES.exists() or DATES.read_text() != text:
        DATES.write_text(text)
    return records


def apply_publication_order():
    page, match, items = read_html()
    records = publication_dates(items)
    # A month-only date follows exact dates in that month. Equal dates stay stable.
    ordered = sorted(items, key=lambda url: records[url]["published"] or "", reverse=True)
    lines = []
    for url in ordered:
        link = ANCHOR_RE.search(items[url]).group(0)
        lines.append(f"      <li>{link}</li>")
    body = "\n".join(lines)
    if body != match.group(2):
        HTML.write_text(page[:match.start(2)] + body + page[match.end(2):])


def read_md():
    """Return [(url, title_or_None)] in file order."""
    entries = []
    for line in MD.read_text().splitlines():
        line = line.strip().lstrip("-* ").strip()
        if not line:
            continue
        m = MD_LINK_RE.match(line)
        entries.append((m.group(2), m.group(1)) if m else (line, None))
    return entries


def read_html():
    """Return (page text, list match, {url: <li> line}) with insertion order."""
    page = HTML.read_text()
    match = LIST_RE.search(page)
    if not match:
        sys.exit(f"{HTML}: could not find <ul id=\"blogroll\">")
    items = {}
    for line in match.group(2).splitlines():
        m = ITEM_RE.match(line)
        if not m:
            sys.exit(f"{HTML}: unexpected line in blogroll list:\n{line}")
        items[html.unescape(m.group(1))] = line
    return page, match, items


def fetch(url, limit=None):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.read(limit)


@functools.cache
def fetch_page(url):
    try:
        return fetch(url, 512 * 1024).decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        print(f"warning: could not fetch {url}: {e}", file=sys.stderr)
        return None


def fetch_title(url):
    page = fetch_page(url)
    if page is None:
        return url
    for pattern in (r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"',
                    r"<title[^>]*>(.*?)</title>"):
        m = re.search(pattern, page, re.I | re.S)
        if m and m.group(1).strip():
            return " ".join(html.unescape(m.group(1)).split())
    print(f"warning: no title found for {url}", file=sys.stderr)
    return url


ICON_TYPES = {"image/png": "png", "image/svg+xml": "svg", "image/gif": "gif",
              "image/x-icon": "ico", "image/vnd.microsoft.icon": "ico",
              "image/jpeg": "jpg", "image/webp": "webp"}


class IconParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "link" and "icon" in (attrs.get("rel") or "").lower().split() and attrs.get("href"):
            self.hrefs.append(attrs["href"].strip())


def fetch_icon(href):
    """Return (content type, bytes) for an icon URL or data: URI."""
    if href.startswith("data:"):
        meta, _, payload = href[5:].partition(",")
        data = (base64.b64decode(payload) if meta.endswith(";base64")
                else urllib.parse.unquote_to_bytes(payload))
        return meta.split(";")[0].lower(), data
    req = urllib.request.Request(href, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.headers.get_content_type(), resp.read()


def favicon_for(url):
    host = urllib.parse.urlsplit(url).hostname
    for ext in ("png", "svg", "ico", "gif", "jpg", "webp"):
        if (FAVICONS / f"{host}.{ext}").exists():
            return f"{host}.{ext}"
    parser = IconParser()
    parser.feed(fetch_page(url) or "")
    hrefs = [h if h.startswith("data:") else urllib.parse.urljoin(url, h) for h in parser.hrefs]
    hrefs += [urllib.parse.urljoin(url, "/favicon.ico"),
              f"https://www.google.com/s2/favicons?domain={host}&sz=32"]
    for href in hrefs:
        try:
            kind, data = fetch_icon(href)
        except (OSError, ValueError, http.client.HTTPException):
            continue
        if kind in ICON_TYPES and data:
            (FAVICONS / f"{host}.{ICON_TYPES[kind]}").write_bytes(data)
            return f"{host}.{ICON_TYPES[kind]}"
    print(f"warning: no favicon for {host}; using link.svg", file=sys.stderr)
    return "link.svg"


def new_item(url, title):
    title = title or fetch_title(url)
    print(f"adding: {title} <{url}>")
    return (f'      <li><a href="{html.escape(url)}">{ICON.format(favicon_for(url))}'
            f"{html.escape(title, quote=False)}</a></li>")


def update_title(line, title):
    match = ITEM_TITLE_RE.match(line)
    if not match:
        sys.exit(f"{HTML}: could not update title in blogroll item:\n{line}")
    return match.group(1) + html.escape(title, quote=False) + match.group(3)


def md_to_html():
    page, match, items = read_html()
    entries = read_md()
    wanted = {url for url, _ in entries}
    for url in items:
        if url not in wanted:
            print(f"removing: {url}")
    lines = [update_title(items[url], title) if url in items and title else
             items[url] if url in items else new_item(url, title)
             for url, title in entries]
    body = "\n".join(lines)
    if body != match.group(2):
        HTML.write_text(page[:match.start(2)] + body + page[match.end(2):])


def html_to_md():
    _, _, items = read_html()
    custom = {url: f"[{title}]({url})" for url, title in read_md() if title}
    text = "\n\n".join(custom.get(url, url) for url in items) + "\n"
    if text != MD.read_text():
        MD.write_text(text)


def write_feed():
    """Publish the same release-date order as the page, preserving existing GUIDs."""
    _, _, items = read_html()
    records = json.loads(DATES.read_text())
    ET.register_namespace("atom", "http://www.w3.org/2005/Atom")
    rss = ET.Element("rss", version="2.0")
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "Threadlocked Blogroll"
    ET.SubElement(channel, "link").text = "https://threadlocked.xyz/blogroll/"
    ET.SubElement(channel, "description").text = "Things our community played with."
    ET.SubElement(channel, "{http://www.w3.org/2005/Atom}link", {
        "href": "https://threadlocked.xyz/blogroll/feed.xml",
        "rel": "self",
        "type": "application/rss+xml",
    })
    for url, line in items.items():
        item = ET.SubElement(channel, "item")
        link = ANCHOR_RE.search(line).group(0)
        ET.SubElement(item, "title").text = html.unescape(re.sub(r"<[^>]+>", "", link)).strip()
        ET.SubElement(item, "link").text = url
        ET.SubElement(item, "guid", isPermaLink="true").text = url
        published = records[url]["published"]
        # RSS requires a complete date. Do not invent a day for month-only dates.
        if published and len(published) == 10:
            day = datetime.combine(date.fromisoformat(published), datetime.min.time(), timezone.utc)
            ET.SubElement(item, "pubDate").text = format_datetime(day)
    ET.indent(rss, space="  ")
    feed = ET.tostring(rss, encoding="utf-8", xml_declaration=True).decode() + "\n"
    if not FEED.exists() or feed != FEED.read_text():
        FEED.write_text(feed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--from", dest="source", choices=["md", "html"], required=True)
    args = parser.parse_args()
    if args.source == "md":
        md_to_html()
    apply_publication_order()
    html_to_md()
    write_feed()

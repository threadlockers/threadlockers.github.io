import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

import sync_blogroll as sync


class PublicationMetadataTests(unittest.TestCase):
    def test_original_date_wins_over_modified_date_and_keeps_author_timezone(self):
        page = '''<meta property="article:modified_time" content="2026-12-16T00:00:00Z">
        <meta property="article:published_time" content="2022-10-18T01:00:00+05:30">'''
        self.assertEqual(sync.publication_from_html(page, "https://example.com/post")[0], "2022-10-18")
        self.assertIsNone(sync.publication_from_html(
            '<meta property="article:modified_time" content="2026-12-16">', "https://example.com/post")[0])

    def test_json_ld_matches_article_and_ignores_related_posts(self):
        page = '''<script type="application/ld+json">{"@graph":[
        {"@type":"BlogPosting","url":"https://example.com/post","datePublished":"November 29, 2026",
         "relatedLink":{"@type":"BlogPosting","datePublished":"2026-12-16"}},
        {"@type":"BlogPosting","url":"https://example.com/other","datePublished":"2026-12-15"}
        ]}</script>'''
        self.assertEqual(sync.publication_from_html(page, "https://example.com/post")[0], "2026-11-29")
        self.assertIsNone(sync.publication_from_html(page, "https://example.com/unrelated")[0])

    def test_month_precision_and_ambiguous_dates(self):
        self.assertEqual(sync.normalize_date("2026-11"), "2026-11")
        self.assertEqual(sync.normalize_date("6 June 2026"), "2026-06-06")
        for invalid in ("2026-02-30", "2026-13", "11/12/26", "yesterday"):
            with self.assertRaises(ValueError):
                sync.normalize_date(invalid)
        self.assertIsNone(sync.publication_from_html(
            '<p>Updated on December 16, 2026</p><time datetime="2026-12-16">Today</time>',
            "https://example.com/post")[0])


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.paths = dict(MD=root / "index.md", HTML=root / "index.html",
                          FEED=root / "feed.xml", DATES=root / "publication-dates.json")
        self.patch = patch.multiple(sync, **self.paths)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.entries = {
            "https://example.com/old": "2020-01-01",
            "https://example.com/month": "2026-11",
            "https://example.com/undated": None,
            "https://example.com/new": "2026-12-15",
            "https://example.com/nov": "2026-11-29",
            "https://example.com/tie": "2026-11-29",
        }
        lines = [f'      <li data-featured><a href="{url}">{url.rsplit("/", 1)[1]}</a></li>'
                 for url in self.entries]
        sync.HTML.write_text('<main>\n    <ul id="blogroll">\n' + '\n'.join(lines) + '\n    </ul>\n</main>\n')
        sync.MD.write_text('\n\n'.join(self.entries) + '\n')
        self.records = {url: {"published": day, "source": url, "evidence": "Author's date."}
                        for url, day in self.entries.items()}
        sync.DATES.write_text(json.dumps(self.records))

    def run_sync(self, source):
        if source == "md":
            sync.md_to_html()
        sync.apply_publication_order()
        sync.html_to_md()
        sync.write_feed()

    def test_page_markdown_and_feed_share_publication_order(self):
        with patch.object(sync.urllib.request, "urlopen", side_effect=AssertionError("Unexpected network call")):
            self.run_sync("html")
        expected = ["new", "nov", "tie", "month", "old", "undated"]
        urls = list(sync.read_html()[2])
        self.assertEqual([url.rsplit("/", 1)[1] for url in urls], expected)
        self.assertEqual([url for url, _ in sync.read_md()], urls)
        page = sync.HTML.read_text()
        self.assertNotIn("data-featured", page)
        self.assertNotIn("<time", page)
        self.assertNotIn("blogroll-date", page)
        self.assertNotIn("2026-11", page)
        items = ET.parse(sync.FEED).findall("channel/item")
        self.assertEqual([item.findtext("link") for item in items], urls)
        self.assertEqual([item.findtext("guid") for item in items], urls)
        self.assertEqual([item.findtext("title") for item in items], expected)
        self.assertEqual(items[0].findtext("pubDate"), "Tue, 15 Dec 2026 00:00:00 +0000")
        self.assertIsNone(items[3].find("pubDate"))
        self.assertIsNone(items[-1].find("pubDate"))
        self.assertEqual(json.loads(sync.DATES.read_text()), self.records)
        before = {key: path.read_bytes() for key, path in self.paths.items()}
        self.run_sync("md")
        self.run_sync("html")
        self.assertEqual({key: path.read_bytes() for key, path in self.paths.items()}, before)

    def test_custom_titles_survive_dates_and_both_sync_directions(self):
        self.run_sync("html")
        text = sync.MD.read_text().replace("https://example.com/new", "[New & improved](https://example.com/new)")
        sync.MD.write_text(text)
        self.run_sync("md")
        self.assertIn("New &amp; improved</a></li>", sync.HTML.read_text())
        self.assertEqual(ET.parse(sync.FEED).findtext("channel/item/title"), "New & improved")
        self.run_sync("html")
        self.assertIn("[New & improved](https://example.com/new)", sync.MD.read_text())

    def test_new_post_without_publication_metadata_is_not_dated_from_modification(self):
        response = unittest.mock.MagicMock()
        response.__enter__.return_value = response
        response.url = "https://example.com/unknown"
        response.read.return_value = b'<meta property="article:modified_time" content="2026-12-16">'
        with patch.object(sync.urllib.request, "urlopen", return_value=response):
            records = sync.publication_dates({**self.entries, response.url: ""})
        self.assertIsNone(records[response.url]["published"])
        self.assertEqual(records["https://example.com/old"], self.records["https://example.com/old"])


class FaviconTests(unittest.TestCase):
    def test_site_icon_wins_and_html_responses_are_skipped(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.addCleanup(sync.fetch_page.cache_clear)
        routes = {"https://a.example/post": ("text/html", b'<link rel="shortcut icon" href="/missing.png">'),
                  "https://a.example/favicon.ico": ("text/html", b"<html>soft 404</html>"),
                  "https://www.google.com/s2/favicons?domain=a.example&sz=32": ("image/png", b"PNG")}

        def urlopen(req, timeout=None):
            if req.full_url not in routes:
                raise sync.urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
            kind, body = routes[req.full_url]
            response = unittest.mock.MagicMock()
            response.__enter__.return_value = response
            response.headers.get_content_type.return_value = kind
            response.read.return_value = body
            return response

        with patch.object(sync, "FAVICONS", Path(temp.name)), \
                patch.object(sync.urllib.request, "urlopen", side_effect=urlopen):
            self.assertEqual(sync.favicon_for("https://a.example/post"), "a.example.png")
            routes["https://b.example/"] = ("text/html", b'<link rel="icon" href="data:image/svg+xml,%3Csvg%2F%3E">')
            self.assertEqual(sync.favicon_for("https://b.example/"), "b.example.svg")
            self.assertEqual((Path(temp.name) / "b.example.svg").read_bytes(), b"<svg/>")


if __name__ == "__main__":
    unittest.main()

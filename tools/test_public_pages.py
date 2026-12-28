from html.parser import HTMLParser
from pathlib import Path
import unittest


class PublicPage(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.ids = set()
        self.links = []
        self.copy = []
        self.feed(path.read_text(encoding="utf-8"))
        self.close()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if "id" in fields:
            self.ids.add(fields["id"])
        if tag == "a" and "href" in fields:
            self.links.append(fields["href"])
        if tag == "meta" and "content" in fields:
            self.copy.append(fields["content"])

    def handle_data(self, data):
        self.copy.append(data)


class PublicPagesTest(unittest.TestCase):
    def test_profile_pages(self):
        for name in ("index.html", "portfolio.html"):
            with self.subTest(page=name):
                page = PublicPage(Path(__file__).resolve().parents[1] / name)
                self.assertNotIn("channels", page.ids)
                self.assertIn("ai-usage", page.ids)
                for link in page.links:
                    if link.startswith("#"):
                        self.assertIn(link[1:], page.ids)
                    self.assertNotRegex(link, r"https://(www\.)?(x|youtube|tiktok)\.com/")
                for metric in ("logged delivery failures", "full rewrites"):
                    mentions = [item for item in page.copy if metric in item]
                    self.assertEqual(len(mentions), 4)
                    for item in mentions:
                        self.assertRegex(item, rf"\d+\+? {metric}")

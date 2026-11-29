"""The sitemap must list crawlable pages only.

Fragment URLs (https://blueyco.in/#dashboard and friends) pointed at sections of
index.html, not separate pages. Search engines drop the fragment, GA4 drops it
from page_location, and Search Console treats the four entries as duplicates of
the homepage. They were removed on 2026-11-29; this test keeps them out.
"""
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).parent
SITEMAP = ROOT / 'sitemap.xml'
SITEMAP_NS = 'http://www.sitemaps.org/schemas/sitemap/0.9'
NS = {'sm': SITEMAP_NS}


class TestSitemap(unittest.TestCase):
    def setUp(self):
        self.root = ET.parse(SITEMAP).getroot()
        self.locs = [loc.text.strip() for loc in self.root.findall('sm:url/sm:loc', NS)]

    def test_parses_and_lists_urls(self):
        self.assertEqual(self.root.tag, '{%s}urlset' % SITEMAP_NS)
        self.assertGreater(len(self.locs), 0)

    def test_no_fragment_urls(self):
        # A fragment is never a separate indexable page.
        fragments = [loc for loc in self.locs if '#' in loc]
        self.assertEqual(fragments, [])

    def test_every_loc_is_an_absolute_https_url(self):
        for loc in self.locs:
            self.assertTrue(loc.startswith('https://blueyco.in/'), loc)

    def test_locs_are_unique(self):
        self.assertEqual(len(self.locs), len(set(self.locs)))


if __name__ == '__main__':
    unittest.main()

"""The /coins catalogue index, and WebP siblings for the catalogue images.

Before this page existed the 79 product pages were reachable only through
sitemap.xml, because the homepage builds its coin tree in JavaScript. These
tests keep the index complete (every product linked), routed, listed and
linked from the homepage, and keep the WebP build honest for every image the
page references.
"""
import importlib.util
import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INDEX = (ROOT / 'index.html').read_text(encoding='utf-8')
MANIFEST = json.loads((ROOT / 'coin-pages.json').read_text(encoding='utf-8'))
PAGES = MANIFEST['pages']
SITEMAP = (ROOT / 'sitemap.xml').read_text(encoding='utf-8')


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestCoinsIndex(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.coins = load_module('coins_api', ROOT / 'api' / 'coins.py')
        cls.html = cls.coins.render_page(PAGES)

    def test_every_product_is_linked(self):
        for page in PAGES:
            self.assertIn('href="%s"' % page['url'], self.html,
                          '%s is missing from the catalogue index' % page['name'])

    def test_canonical_and_head(self):
        self.assertIn('<link rel="canonical" href="https://blueyco.in/coins">', self.html)
        self.assertIn('<meta name="robots" content="index, follow', self.html)
        self.assertEqual(self.html.count('<h1>'), 1)

    def test_structured_data_lists_every_product(self):
        match = re.search(r'<script type="application/ld\+json">(.*?)</script>', self.html, re.S)
        self.assertIsNotNone(match)
        doc = json.loads(match.group(1).replace('<\\/', '</'))
        self.assertEqual(doc['@type'], 'CollectionPage')
        self.assertEqual(doc['mainEntity']['numberOfItems'], len(PAGES))
        self.assertEqual(len(doc['mainEntity']['itemListElement']), len(PAGES))

    def test_routed_in_vercel(self):
        conf = json.loads((ROOT / 'vercel.json').read_text(encoding='utf-8'))
        targets = {r['source']: r['destination'] for r in conf['rewrites']}
        self.assertEqual(targets.get('/coins'), '/api/coins')
        self.assertEqual(targets.get('/coins/'), '/api/coins')

    def test_listed_in_sitemap(self):
        self.assertIn('<loc>https://blueyco.in/coins</loc>', SITEMAP)

    def test_linked_from_homepage_without_javascript(self):
        self.assertRegex(INDEX, r'<a href="/coins"',
                         'the homepage must carry a static link to /coins')


class TestWebpSiblings(unittest.TestCase):
    def test_every_referenced_local_image_has_a_webp(self):
        # Social cards keep their original framing, so meta tags are excluded.
        body = re.sub(r'<meta\b[^>]*>', '', INDEX, flags=re.I)
        refs = set(re.findall(r'((?:coin-images|img|frames)/[^"\'()\s]+?\.(?:png|jpe?g))', body, re.I))
        for page in PAGES:
            src = ((page.get('image') or {}).get('src') or '').lstrip('/')
            if src:
                refs.add(src)
        # Shop frame photos are referenced through FRAME_PHOTOS entries.
        for name in re.findall(r"file:\s*'([^']+\.(?:png|jpe?g))'", INDEX, re.I):
            refs.add('frames/' + name)
        self.assertTrue(refs)
        missing = []
        for src in sorted(refs):
            if re.match(r'^https?:', src, re.I):
                continue
            webp = re.sub(r'\.(png|jpe?g)$', '.webp', src, flags=re.I)
            if not (ROOT / webp).is_file():
                missing.append(webp)
        self.assertEqual([], missing, 'run python scripts/build_webp.py')

    def test_images_render_the_webp_with_a_fallback(self):
        self.assertIn('function _webpSrc(', INDEX)
        self.assertEqual(INDEX.count('_applyImg('), 4,
                         'helper plus the dashboard thumb, product image and tree image')

    def test_every_bare_coin_face_has_a_webp(self):
        faces = sorted((ROOT / 'coin-images' / 'coin-faces').glob('*.png'))
        self.assertTrue(faces)
        missing = [p.name for p in faces if not p.with_suffix('.webp').is_file()]
        self.assertEqual([], missing, 'run python scripts/build_webp.py')


class TestCoinTree(unittest.TestCase):
    FAMILY = re.compile(
        r"\{ key: '(?P<key>[^']+)', group: '(?P<group>[^']+)', title: '(?P<title>[^']*)', "
        r"note: '(?P<note>[^']*)', coins: \[(?P<coins>[^\]]*)\] \}")

    def families(self):
        block = INDEX.split('const COIN_TREE_FAMILIES = [')[1].split('];')[0]
        rows = [m.groupdict() for m in self.FAMILY.finditer(block)]
        self.assertTrue(rows, 'coin tree families did not parse')
        return rows

    def test_2024_dollarbucks_split_into_june_and_september(self):
        groups = INDEX.split('const COIN_TREE_GROUPS = [')[1].split('];')[0]
        self.assertIn("key: '2024june'", groups)
        self.assertIn("key: '2024sep'", groups)
        june = [f for f in self.families() if f['group'] == '2024june']
        self.assertEqual(
            sorted(c for f in june for c in re.findall(r"'([^']+)'", f['coins'])),
            ['2024-june-coloured-bluey', 's1_coloured_grannies', 's1_coloured_heelers'],
            'June 2024 is the three coloured coins with their own artwork')

    def test_no_june_artwork_is_filed_with_the_september_release(self):
        for family in self.families():
            ids = re.findall(r"'([^']+)'", family['coins'])
            if family['group'] == '2024sep':
                self.assertNotIn('2024-june-coloured-bluey', ids)
                self.assertNotIn('s1_coloured_heelers', ids)
                self.assertNotIn('s1_coloured_grannies', ids)
            if 's1_card_' in ' '.join(ids):
                self.assertNotEqual('2024june', family['group'])

    def test_bare_coin_faces_are_transparent_cutouts(self):
        # IHDR colour type 6 is RGBA. An opaque RGB face would bring its white
        # studio square (and shadow) back into the tree.
        faces = sorted((ROOT / 'coin-images' / 'coin-faces').glob('*.png'))
        self.assertTrue(faces)
        opaque = []
        for path in faces:
            data = path.read_bytes()[:26]
            self.assertEqual(b'\x89PNG\r\n\x1a\n', data[:8])
            if data[25] != 6:
                opaque.append(path.name)
        self.assertEqual([], opaque,
                         'run python scripts/normalise_coin_faces.py')


if __name__ == '__main__':
    unittest.main()

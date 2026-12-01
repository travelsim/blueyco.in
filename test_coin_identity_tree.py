import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class CoinIdentityTreeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalogue = json.loads((ROOT / 'bluey-coins.draft.json').read_text(encoding='utf-8'))
        cls.variants = {coin['id']: coin for coin in cls.catalogue['variants']}
        cls.products = {product['id']: product for product in cls.catalogue['products']}
        html = (ROOT / 'index.html').read_text(encoding='utf-8')
        section = html.split('const COIN_TREE_FAMILIES = [', 1)[1].split('\n];', 1)[0]
        cls.families = re.findall(r"group: '([^']+)', title: '([^']+)', note: '[^']*', coins: \[([^]]+)\]", section)

    def test_links_resolve_and_variants_are_unique(self):
        self.assertEqual(len(self.variants), len(self.catalogue['variants']))
        for product in self.catalogue['products']:
            for link in product['coin_relationships']:
                self.assertIn(link['variant_id'], self.variants, product['id'])

    def test_every_coin_has_one_tree_family(self):
        explicit = []
        families = [(group, title) for group, title, _ in self.families]
        for _, _, ids in self.families:
            explicit.extend(re.findall(r"'([^']+)'", ids))
        self.assertEqual(len(explicit), len(set(explicit)))
        for coin in self.catalogue['variants']:
            self.assertEqual(families.count((coin['release'], coin['design'])), 1, coin['id'])
            if coin['id'] not in explicit:
                self.assertTrue(any(p in self.products for p in coin['source_product_ids']), coin['id'])

    def test_folder_and_till_are_same_coin(self):
        for product_id in ('s1_10_coin_folder_set', 's1_10_coin_folder_opened'):
            links = [r['variant_id'] for r in self.products[product_id]['coin_relationships']]
            self.assertIn('s1_bluey', links)
            self.assertIn('s1_bingo', links)
            self.assertEqual(len(links), 10)
        self.assertNotIn('2024-september-folder-bluey', self.variants)
        self.assertNotIn('2024-september-folder-bingo', self.variants)

    def test_pnc_set_reuses_the_ten_privy_coins(self):
        links = [r['variant_id'] for r in self.products['s1_pnc_set_ten']['coin_relationships']]
        self.assertEqual(len(set(links)), 10)
        self.assertTrue(all(id.startswith('s1_card_') for id in links))


if __name__ == '__main__':
    unittest.main()

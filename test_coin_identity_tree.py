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
            self.assertEqual(len(links), 11)
            self.assertIn('s1_coloured_insert_variant', links)
            self.assertEqual(next(r['relationship'] for r in self.products[product_id]['coin_relationships'] if r['variant_id'] == 's1_bluey'), 'possibly_contains')
        self.assertNotIn('2024-september-folder-bluey', self.variants)
        self.assertNotIn('2024-september-folder-bingo', self.variants)

    def test_june_coin_is_distinct_from_september_product(self):
        # James, 2 Dec 2026: s1_coloured_bluey is the June coin in card (it carries the
        # confirmed June sales); the September coloured coin is a variant, not a product.
        june = self.variants['2024-june-coloured-bluey']
        self.assertEqual(june['release'], '2024june')
        self.assertEqual(june['source_product_ids'], ['s1_coloured_bluey', 's1_three_coin_set'])
        product = self.products['s1_coloured_bluey']
        self.assertEqual(product['series'], 'series1_june')
        self.assertEqual(product['productCode'], '11369')
        links = [r['variant_id'] for r in product['coin_relationships']]
        self.assertIn('2024-june-coloured-bluey', links)
        self.assertNotIn('2024-september-coloured-bluey', links)
        september = self.variants['2024-september-coloured-bluey']
        self.assertNotIn('s1_coloured_bluey', september['source_product_ids'])
        self.assertIn('s1_coloured_insert_variant', september['source_product_ids'])

    def test_impressions_colour_pnc_does_not_inherit_unverified_mint_code(self):
        product = self.products['s1_impressions_pnc_colour']
        self.assertEqual(product['issueQuantity'], 3000)
        self.assertIsNone(product['productCode'])
        self.assertIn('11450', product['metadata_review_note'])

    def test_september_pncs_keep_coloured_variant_provisional(self):
        for product_id in ('s1_impressions_pnc_colour', 's1_impressions_pnc_2coin', 's1_impressions_pnc_3coin'):
            links = self.products[product_id]['coin_relationships']
            link = next(r for r in links if r['variant_id'] == '2024-september-coloured-bluey')
            self.assertIn('provisional', link['certainty'])
            self.assertNotIn('2024-june-coloured-bluey', [r['variant_id'] for r in links])

    def test_chase_replaces_standard_bluey(self):
        links = [r['variant_id'] for r in self.products['s1_coloured_insert_variant']['coin_relationships']]
        self.assertIn('s1_coloured_insert_variant', links)
        self.assertNotIn('s1_bluey', links)

    def test_pnc_set_reuses_the_ten_privy_coins(self):
        links = [r['variant_id'] for r in self.products['s1_pnc_set_ten']['coin_relationships']]
        self.assertEqual(len(set(links)), 10)
        self.assertTrue(all(id.startswith('s1_card_') for id in links))


if __name__ == '__main__':
    unittest.main()

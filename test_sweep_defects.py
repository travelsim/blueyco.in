import io
import json
import unittest
import urllib.error
from contextlib import nullcontext
from unittest import mock

import server
from test_buy_options import buy_options
from test_daily_check import daily_check


class SweepDefectTests(unittest.TestCase):
    def test_tracking_excludes_banned_and_keeps_valid(self):
        banned = next(iter(buy_options.EXCLUDED_EBAY_ITEMS['s1_card_bingo']))
        options = [{'url': f'https://www.ebay.com.au/itm/{i}'} for i in (banned, '111111111111')]
        with mock.patch.object(server, '_ebay_live_tracking_options', return_value=(options, True)):
            result, complete = buy_options.get_buy_options('s1_card_bingo', 'test', tracking=True)
        self.assertTrue(complete)
        self.assertEqual([x['url'].split('/')[-1] for x in result], ['111111111111'])

    def test_transient_page_retries_and_exhaustion_fails(self):
        error = urllib.error.HTTPError('https://example.test', 429, 'busy', {}, None)
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps({'total': 0}).encode()
        with mock.patch.object(server, 'EBAY_CLIENT_ID', 'id'), mock.patch.object(server, 'EBAY_CLIENT_SECRET', 'secret'), mock.patch.object(server, '_get_ebay_token', return_value='token'), mock.patch.object(server.time, 'sleep'), mock.patch.object(server.urllib.request, 'urlopen', side_effect=[error, response]) as fetch:
            self.assertEqual(server._ebay_browse_search_page('test'), ([], 0, True))
            self.assertEqual(fetch.call_count, 2)
        with mock.patch.object(server, 'EBAY_CLIENT_ID', 'id'), mock.patch.object(server, 'EBAY_CLIENT_SECRET', 'secret'), mock.patch.object(server, '_get_ebay_token', return_value='token'), mock.patch.object(server.time, 'sleep'), mock.patch.object(server.urllib.request, 'urlopen', side_effect=error) as fetch:
            self.assertEqual(server._ebay_browse_search_page('test'), ([], None, False))
            self.assertEqual(fetch.call_count, 3)

    def test_drift_and_duplicate_suppress_absences(self):
        retailer = next(r for r in server.RETAILERS if r['id'] == 'ebay')
        def item(i):
            return {'price': 10, 'title': '2024 Bluey $1 Dollarbucks Uncirculated Coin', 'url': f'https://www.ebay.com.au/itm/{i}'}
        first = [item(100000+i) for i in range(200)]
        with mock.patch.object(server, '_query_variants', return_value=[]), mock.patch.object(server, '_ebay_browse_search_page', side_effect=[(first, 201, True), ([item(100000)], 200, True)]):
            result, complete, absences = server._ebay_live_tracking_options(retailer, '2024 $1 Bluey Dollarbuck coin uncirculated', 's1_bluey', details=True, page_budget=2)
        self.assertTrue(complete)
        self.assertFalse(absences)
        self.assertEqual(len(result), 200)

    def test_budget_keeps_seen_and_stable_full_marks_absences(self):
        retailer = next(r for r in server.RETAILERS if r['id'] == 'ebay')
        items = [{'price': 10, 'title': '2024 Bluey $1 Dollarbucks Uncirculated Coin', 'url': f'https://www.ebay.com.au/itm/{100000+i}'} for i in range(200)]
        with mock.patch.object(server, '_query_variants', return_value=[]), mock.patch.object(server, '_ebay_browse_search_page', return_value=(items, 201, True)):
            result, complete, absences = server._ebay_live_tracking_options(retailer, '2024 $1 Bluey Dollarbuck coin uncirculated', 's1_bluey', details=True, page_budget=1)
        self.assertTrue(complete)
        self.assertFalse(absences)
        self.assertEqual(len(result), 200)
        with mock.patch.object(server, '_query_variants', return_value=[]), mock.patch.object(server, '_ebay_browse_search_page', return_value=(items[:1], 1, True)):
            _, complete, absences = server._ebay_live_tracking_options(retailer, '2024 $1 Bluey Dollarbuck coin uncirculated', 's1_bluey', details=True, page_budget=1)
        self.assertTrue(complete and absences)

    def test_tracking_timeout_is_usable_and_deadline_suppresses_absences(self):
        retailer = next(r for r in server.RETAILERS if r['id'] == 'ebay')
        item = {'price': 10, 'title': '2024 Bluey $1 Dollarbucks Uncirculated Coin', 'url': 'https://www.ebay.com.au/itm/100001'}
        seen = {}

        def fake_page(*args, **kwargs):
            seen.update(kwargs)
            return [item], 1, True

        with mock.patch.object(server, '_query_variants', return_value=[]), mock.patch.object(server, '_ebay_browse_search_page', side_effect=fake_page):
            _, complete, absences = server._ebay_live_tracking_options(
                retailer, '2024 $1 Bluey Dollarbuck coin uncirculated', 's1_bluey', details=True)
        self.assertGreaterEqual(seen.get('timeout', 0), 2.0)
        self.assertTrue(complete and absences)

        expired = iter([0.0, 100.0])
        with mock.patch.object(server, '_query_variants', return_value=[]), mock.patch.object(server.time, 'monotonic', side_effect=lambda: next(expired)), mock.patch.object(server, '_ebay_browse_search_page', side_effect=AssertionError('no request after deadline')):
            _, complete, absences = server._ebay_live_tracking_options(
                retailer, '2024 $1 Bluey Dollarbuck coin uncirculated', 's1_bluey', details=True)
        self.assertTrue(complete)
        self.assertFalse(absences)

    def test_ownership_repair_refuses_claimed_and_sold(self):
        conn = mock.MagicMock()
        conn.execute.side_effect = [mock.Mock(fetchone=lambda: None), mock.Mock(fetchone=lambda: ('123',))]
        self.assertTrue(daily_check.repair_unclaimed_owner(conn, '123', 'a', 'b', 'available', None, None))
        self.assertFalse(daily_check.repair_unclaimed_owner(conn, '123', 'a', 'b', 'available', None, 'claimed'))
        self.assertFalse(daily_check.repair_unclaimed_owner(conn, '123', 'a', 'b', 'confirmed_sold', None, None))
        sql = ' '.join(str(c.args[0]) for c in conn.execute.call_args_list)
        self.assertNotIn('likely_sold', sql)
        self.assertNotIn('confirmed_sold', sql)

    def test_ambiguity_and_partial_snapshot_never_infer_sale(self):
        options = {'1': {'title': 'good'}, '2': {'title': 'ambiguous'}}
        with mock.patch.object(daily_check, 'uniquely_matches_product', side_effect=lambda title, pid: title == 'good'):
            kept, held = daily_check.partition_ambiguous_items('a', options)
        self.assertEqual(set(kept), {'1'})
        self.assertEqual(held, {'2'})
        self.assertFalse(daily_check.snapshot_is_usable(True, True, [], {}))
        conn = mock.MagicMock()
        conn.transaction.return_value = nullcontext()
        conn.execute.return_value.fetchone.return_value = ('1',)
        with mock.patch.object(daily_check.ACTIVE_OFFERS_API, '_blocked_ids', return_value=set()), mock.patch.object(daily_check.ACTIVE_OFFERS_API, 'persist_snapshot') as persist:
            self.assertEqual(daily_check.apply_product_snapshot(conn, 'a', {}, kept, held_ids=held, absences=False), 0)
        persist.assert_called_once()
        self.assertFalse(any("likely_sold" in str(c.args[0]) for c in conn.execute.call_args_list))
        conn.reset_mock()
        conn.transaction.return_value = nullcontext()
        conn.execute.return_value.fetchone.return_value = ('1',)
        with mock.patch.object(daily_check.ACTIVE_OFFERS_API, '_blocked_ids', return_value=set()), mock.patch.object(daily_check.ACTIVE_OFFERS_API, 'persist_snapshot'):
            daily_check.apply_product_snapshot(conn, 'a', {}, kept, held_ids=held, excluded_ids={'3'})
        update = next(c for c in conn.execute.call_args_list if 'likely_sold' in str(c.args[0]))
        self.assertEqual(set(update.args[1][1]), {'1', '2', '3'})

if __name__ == '__main__':
    unittest.main()


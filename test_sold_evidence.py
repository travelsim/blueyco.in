"""Sold-evidence contract: one row per sale, honest postage, newest-first list,
like-for-like estimates and a 30-day window when the market has moved.

Each rule is tested behaviourally against api/prices.py (the projection the
site serves) and, where it lives in the page, against index.html executed under
node. Fixtures are synthetic so a future change to the live file cannot mask a
regression.
"""
import importlib.util
import json
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent
INDEX = ROOT / "index.html"


def load_prices():
    spec = importlib.util.spec_from_file_location(
        "sold_evidence_prices", ROOT / "api" / "prices.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def coin(product_id, keywords=""):
    return {"id": product_id, "ebay_kw": keywords or product_id}


DAY = 24 * 3600
NOW = 1_800_000_000  # 15 Jan 2027 UTC, a fixed clock for every fixture


def day(age_days):
    return time.strftime("%d %b %Y", time.gmtime(NOW - age_days * DAY))


def sale(title, price, age_days, **extra):
    row = {"title": title, "sale_price": price, "currency": "AU",
           "date_sold": day(age_days)}
    row.update(extra)
    return row


def reviewed(product_id, title, price, age_days, **extra):
    """A published row as the file carries it: mapped to the catalogue product.

    Published rows keep the reviewer's catalogue mapping, so they reach the
    card even when the strict title matcher would discount a packaging word.
    """
    row = sale(title, price, age_days, coin_id=product_id,
               source_type="user_pasted_search", record_status="Retained")
    row.update(extra)
    return row


class PostageTests(unittest.TestCase):
    def setUp(self):
        self.prices = load_prices()

    def test_pasted_zero_postage_with_exclusion_reason_becomes_null(self):
        row = sale("2026 Bluey FULL set 5-Coin Tube + 2 Till coins", 48.10, 5,
                   shipping_price=0, source_type="user_pasted_search",
                   record_status="Retained",
                   record_reason="item price excludes postage")
        out = self.prices._normalise_sale_row(row)
        self.assertIsNone(out["shipping_price"])
        self.assertNotIn("delivered_price", out)
        self.assertNotIn("excludes postage", out["record_reason"])

    def test_stated_free_postage_stays_zero(self):
        row = sale("2026 Bluey Folder and Tube Set FREE POSTAGE", 45.00, 5,
                   shipping_price=0, source_type="user_pasted_search",
                   record_status="Retained")
        self.assertEqual(self.prices._normalise_sale_row(row)["shipping_price"], 0)

    def test_ledger_zero_is_a_verified_zero(self):
        row = sale("2026 Bluey Dollarbuck Individual Coin", 9.50, 5,
                   shipping_price=0, source_type="melbourne_confirmed_ledger",
                   record_status="AutoApproved", listing_id="manual-1")
        self.assertEqual(self.prices._normalise_sale_row(row)["shipping_price"], 0)

    def test_payload_never_prices_unstated_postage_as_zero(self):
        rows = [reviewed("s3_till_bluey", "2026 Bluey Dollar Bucks Coloured Coin - Bluey",
                         8.0, 10, shipping_price=0,
                         record_reason="item price excludes postage")]
        out = self.prices._quality_filter_ebay(
            {"products": rows}, coin("s3_till_bluey"), now=NOW)
        self.assertEqual(len(out["products"]), 1)
        self.assertIsNone(out["products"][0]["shipping_price"])
        self.assertIsNone(out["products"][0]["delivered_price"])


class DedupeTests(unittest.TestCase):
    def setUp(self):
        self.prices = load_prices()

    def pair(self):
        title = "Sealed - 2026 $2 Bluey 7 Coin Set Tube & Folder + 2 Till Coloured Coin"
        pasted = reviewed("s3_folder", title, 57.50, 12, shipping_price=0,
                          record_reason="item price excludes postage")
        ledger = sale(title, 57.50, 12, coin_id="s3_folder", shipping_price=12.0,
                      source_type="melbourne_confirmed_ledger",
                      record_status="AutoApproved", listing_id="manual-e549d0959170191b")
        return pasted, ledger

    def test_same_sale_is_published_once_and_the_ledger_row_is_kept(self):
        pasted, ledger = self.pair()
        rows, dropped = self.prices._dedupe_sales([pasted, ledger])
        self.assertEqual(dropped, 1)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["listing_id"], "manual-e549d0959170191b")
        self.assertEqual(rows[0]["source_type"], "melbourne_confirmed_ledger")

    def test_postage_from_the_dropped_copy_is_preserved(self):
        title = "2026 Bluey $2 Uncirculated Coin Folder & Five-Coin Tube Set RAM UNOPEN"
        pasted = reviewed("s3_folder", title, 38.0, 24, shipping_price=8.26)
        ledger = sale(title, 38.0, 24, coin_id="s3_folder",
                      source_type="melbourne_confirmed_ledger",
                      record_status="AutoApproved", listing_id="manual-e4f0127907c2faa2")
        rows, _ = self.prices._dedupe_sales([ledger, pasted])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["shipping_price"], 8.26)

    def test_distinct_sales_are_not_collapsed(self):
        title = "2026 BLUEY FOLDER & TUBE 5-COIN SET"
        rows, dropped = self.prices._dedupe_sales([
            reviewed("s3_folder", title, 50.0, 25, listing_id="a"),
            reviewed("s3_folder", title, 50.0, 55, listing_id="b"),
            reviewed("s3_folder", title, 45.0, 25, listing_id="c"),
        ])
        self.assertEqual(dropped, 0)
        self.assertEqual(len(rows), 3)

    def test_a_sale_in_both_snapshots_is_published_once(self):
        title = "2026 BLUEY FOLDER & TUBE 5-COIN SET"
        row = reviewed("s3_folder", title, 50.0, 10, listing_id="a")
        stale = reviewed("s3_folder", title, 50.0, 100, listing_id="a")
        out = self.prices._quality_filter_ebay(
            {"products": [row], "historical_products": [stale]},
            coin("s3_folder"), now=NOW)
        self.assertEqual(len(out["products"]), 1)
        self.assertEqual(out["historical_products"], [])

    def test_payload_dedupes_a_real_duplicate_pair(self):
        pasted, ledger = self.pair()
        out = self.prices._quality_filter_ebay(
            {"products": [pasted, ledger]}, coin("s3_folder"), now=NOW)
        self.assertEqual(len(out["products"]), 1)
        self.assertEqual(out["median_price"], 69.5)  # 57.50 + 12.00 postage, one sale


class SortOrderTests(unittest.TestCase):
    def setUp(self):
        self.prices = load_prices()

    def test_payload_products_are_newest_first(self):
        rows = [reviewed("s3_till_bingo", f"2026 Bluey $2 Dollar Bucks Coloured Coin {n}",
                         price, age)
                for n, (price, age) in enumerate(
                    [(8.0, 60), (9.0, 2), (7.0, 30), (6.5, 80)])]
        out = self.prices._quality_filter_ebay(
            {"products": rows}, coin("s3_till_bingo"), now=NOW)
        dates = [row["sale_price"] for row in out["products"]]
        self.assertEqual(dates, [9.0, 7.0, 8.0, 6.5])

    @unittest.skipIf(shutil.which("node") is None, "node not available")
    def test_card_list_is_newest_first_with_price_tie_break(self):
        source = INDEX.read_text(encoding="utf-8")
        start = source.index("function _soldListOrder(")
        end = source.index("\n}", start) + 2
        harness = """
const rows = [
  {soldAt: 100, valuePrice: 50},
  {soldAt: 300, valuePrice: 20},
  {soldAt: 300, valuePrice: 40},
  {soldAt: 200, valuePrice: 10},
];
const ordered = _soldListOrder(rows, 3).map(r => [r.soldAt, r.valuePrice]);
console.log(JSON.stringify(ordered));
"""
        proc = subprocess.run(["node", "-"], input=source[start:end] + harness,
                              capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), [[300, 40], [300, 20], [200, 10]])


class BuyOrderTests(unittest.TestCase):
    @unittest.skipIf(shutil.which("node") is None, "node not available")
    def test_buy_panel_lists_cheapest_delivered_first_then_unknown_postage(self):
        source = INDEX.read_text(encoding="utf-8")
        funcs = []
        for name in ("_buyOrderKey", "_sortBuyOptions"):
            start = source.index("function %s(" % name)
            end = source.index("\n}", start) + 2
            funcs.append(source[start:end])
        harness = """
const options = [
  {price: 68.99, postage: 0, link_only: false},
  {price: 48.40, postage: 17.82, link_only: false},
  {price: 10.00, postage: null, link_only: false},
  {price: null, link_only: true},
  {price: 48.35, postage: 9.95, link_only: false},
];
console.log(JSON.stringify(_sortBuyOptions(options).map(o => o.price)));
"""
        proc = subprocess.run(["node", "-"], input="\n".join(funcs) + harness,
                              capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout), [48.35, 48.40, 68.99, 10.00, None])


class ConfigurationSplitTests(unittest.TestCase):
    def setUp(self):
        self.prices = load_prices()
        self.folder = coin("s3_folder", "2026 $2 Bluey collection folder tube set")

    def fixture(self):
        return [
            # Genuine 5-coin sealed folder & tube sales.
            reviewed("s3_folder", "2026 BLUEY FOLDER & TUBE 5-COIN SET", 50.0, 20, listing_id="a"),
            reviewed("s3_folder", "2026 Bluey $2 Uncirculated 5 Coin Set Folder Tube RAM", 35.0, 40, listing_id="b"),
            reviewed("s3_folder", "2026 Bluey $2 UNC Collector Folder & 5 Coin Set in Sealed Tube", 30.0, 50, listing_id="c"),
            # Seven-coin sets, i.e. the set of $2 till coins bundled in.
            reviewed("s3_folder", "2026 Bluey FULL set $2 5-Coin Tube + 2*$2 Colour Till coin = 7", 59.0, 10, listing_id="d"),
            reviewed("s3_folder", "2026 Bluey $2 7-Coin Complete Set + 2 Coloured Till Coin + Folder", 60.0, 15, listing_id="e"),
            reviewed("s3_folder", "Sealed - 2026 $2 Bluey 7 Coin Set Tube & Folder + 2 Till Coins", 57.5, 25, listing_id="f"),
        ]

    def test_till_inclusive_sets_stay_visible_but_never_price_the_five_coin_set(self):
        out = self.prices._quality_filter_ebay(
            {"products": self.fixture()}, self.folder, now=NOW)
        self.assertEqual(len(out["products"]), 6)          # all still on the card
        self.assertEqual(out["median_price"], 35.0)        # 30, 35, 50 only
        self.assertEqual(out["estimate"]["basis_sales"], 3)
        self.assertEqual(out["estimate"]["basis_scope"], "like-for-like")

    def test_estimate_never_exceeds_the_evidence_on_the_card(self):
        out = self.prices._quality_filter_ebay(
            {"products": self.fixture()}, self.folder, now=NOW)
        shown_max = max((p["delivered_price"] if p["delivered_price"] is not None
                         else p["sale_price"]) for p in out["products"])
        self.assertLessEqual(out["estimate"]["value"], shown_max)

    def test_pair_rows_do_not_price_a_single_coin(self):
        rows = [
            reviewed("s1_bluey", "2024 $1 Bluey Dollarbuck Individual Coin Uncirculated", 8.0, 10, listing_id="a"),
            reviewed("s1_bluey", "2024 $1 Bluey Dollarbuck Individual Coin Uncirculated", 9.0, 20, listing_id="b"),
            reviewed("s1_bluey", "PAIR of Bingo & Bluey UNC Coins. 2024 $1 BLUEY DOLLARBUCK. 2x One Dollar Coins", 24.0, 15, listing_id="c"),
            reviewed("s1_bluey", "Both 'Bingo & Bluey' Coins. 2024 $1 BLUEY DOLLARBUCK. 2x One Dollar Coins", 20.0, 25, listing_id="d"),
        ]
        out = self.prices._quality_filter_ebay(
            {"products": rows}, coin("s1_bluey"), now=NOW)
        self.assertEqual(len(out["products"]), 4)
        self.assertEqual(out["median_price"], 8.5)


class RecencyTests(unittest.TestCase):
    def setUp(self):
        self.prices = load_prices()
        self.cricket = coin("s4_cricket_proof", "2027 $1 Bluey Cricket coloured silver proof coin")

    def test_recent_window_wins_when_the_market_has_fallen(self):
        rows = [sale("2027 $1 Bluey Cricket Coloured Silver Proof Coin", value, age,
                     listing_id="r%d" % index)
                for index, (value, age) in enumerate(
                    [(150.0, 2), (150.0, 6), (151.0, 11), (152.0, 18), (150.0, 25),
                     (200.0, 60), (205.0, 65), (210.0, 70), (215.0, 75), (220.0, 80)])]
        out = self.prices._quality_filter_ebay({"products": rows}, self.cricket, now=NOW)
        self.assertEqual(out["estimate"]["basis_days"], 30)
        self.assertEqual(out["estimate"]["basis_sales"], 5)
        self.assertEqual(out["median_price"], 150.0)
        self.assertGreater(out["estimate"]["window_median"], 160)

    def test_quiet_month_falls_back_to_the_quarter(self):
        rows = [sale("2027 $1 Bluey Cricket Coloured Silver Proof Coin", value, age,
                     listing_id="r%d" % index)
                for index, (value, age) in enumerate(
                    [(160.0, 4), (165.0, 35), (170.0, 45), (175.0, 55), (180.0, 65)])]
        out = self.prices._quality_filter_ebay({"products": rows}, self.cricket, now=NOW)
        self.assertEqual(out["estimate"]["basis_days"], 90)
        self.assertEqual(out["estimate"]["basis_sales"], 5)
        self.assertEqual(out["median_price"], 170.0)


class PublisherTests(unittest.TestCase):
    """The nightly publisher must not republish the defects it just repaired."""

    def setUp(self):
        import sys
        if str(ROOT / "scripts") not in sys.path:
            sys.path.insert(0, str(ROOT / "scripts"))
        import publish_sold
        self.publish_sold = publish_sold
        self.prices = load_prices()

    def test_carried_pasted_rows_are_deduped_and_postage_is_honest(self):
        title = "2026 Bluey FULL set $2 5-Coin Tube + 2*$2 Colour Till coin = 7"
        pasted = reviewed("s3_folder", title, 48.10, 20, shipping_price=0,
                          record_reason="item price excludes postage")
        ledger = sale(title, 48.10, 20, coin_id="s3_folder",
                      source_type="melbourne_confirmed_ledger",
                      record_status="AutoApproved", listing_id="manual-9")
        coins = {"s3_folder": {"products": [pasted, ledger]}}
        report = self.publish_sold.normalise_feed(coins, self.prices)
        rows = coins["s3_folder"]["products"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["record_status"], "AutoApproved")
        self.assertEqual(report["s3_folder"]["dropped"], 1)
        self.assertIsNone(rows[0].get("shipping_price"))


class CommittedFileTests(unittest.TestCase):
    """The published file itself must already satisfy the rules it is served by."""

    @classmethod
    def setUpClass(cls):
        cls.prices = load_prices()
        cls.data = json.loads((ROOT / "manual_ebay_sales.json").read_text(encoding="utf-8"))
        cls.coins = cls.data.get("coins") or {}

    def test_no_product_publishes_one_sale_twice(self):
        for cid, entry in self.coins.items():
            products = [row for row in entry.get("products") or [] if isinstance(row, dict)]
            identities = [self.prices._sale_identity(row) for row in products]
            identities = [key for key in identities if key is not None]
            self.assertEqual(len(identities), len(set(identities)),
                             "%s publishes a sale twice" % cid)

    def test_no_unstated_postage_is_stored_as_zero(self):
        offenders = [row.get("listing_id") or row.get("title")
                     for entry in self.coins.values()
                     for row in entry.get("products") or []
                     if row.get("shipping_price") == 0
                     and not self.prices._postage_was_stated(row)]
        self.assertEqual(offenders, [])

    def test_target_products_show_newest_first_and_price_from_like_for_like_sales(self):
        targets = ["s3_folder", "s3_folder_opened", "s3_folder_chase",
                   "s3_till_bluey", "s3_till_bingo", "s1_bluey"]
        catalogue = {item["id"]: item for item in self.prices.COINS}
        for cid in targets:
            self.prices._cache.clear()
            self.prices._last_fetch.clear()
            payload, _ = self.prices._build_payload(
                [catalogue[cid]],
                fetch_coin=lambda _coin: {"ebay": None, "coinxchange": None},
                deadline=1)
            ebay = payload[cid]["ebay"]
            stamps = [self.prices._sold_timestamp(row["date_sold"])
                      for row in ebay["products"]]
            self.assertEqual(stamps, sorted(stamps, reverse=True),
                             "%s sold list is not newest first" % cid)
            estimate = ebay.get("estimate")
            if estimate:
                shown = [row["delivered_price"] if row["delivered_price"] is not None
                         else row["sale_price"] for row in ebay["products"]]
                self.assertLessEqual(estimate["value"], max(shown),
                                     "%s estimate exceeds its own evidence" % cid)
                self.assertEqual(estimate["basis_days"],
                                 30 if estimate["recent_sales"] >= 5 else 90)


if __name__ == "__main__":
    unittest.main()

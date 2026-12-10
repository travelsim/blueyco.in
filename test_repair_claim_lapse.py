"""Selection rules for the one-time claim-lapse repair (2026-12-11).

Pure tests: plan_restores takes plain data, so no database or network is used.
"""
import importlib.util
import os
import unittest

ROOT = os.path.dirname(os.path.abspath(__file__))
SPEC = importlib.util.spec_from_file_location(
    "repair_claim_lapse", os.path.join(ROOT, "scripts", "repair_claim_lapse_2026_12.py"))
repair = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(repair)

TITLE = "2025 Bluey Camping coloured coin"


def snap(*ids, usable=True, held=(), title=TITLE):
    return {"usable": usable, "held": list(held),
            "kept": {lid: {"title": title, "price": 40} for lid in ids}}


def row(product="p1", status="likely_sold", claimed="2026-11-20", sold=None,
        source="browse_daily", title=TITLE):
    return {"product_id": product, "status": status, "date_sold": sold,
            "claimed_at": claimed, "source": source, "title": title}


class PlanRestoresTests(unittest.TestCase):
    def plan(self, snapshots, rows, excluded=None):
        return repair.plan_restores(snapshots, rows, excluded or {})

    def test_claimed_likely_sold_listing_still_live_is_restored(self):
        exact, revised, _ = self.plan({"p1": snap("1")}, {"1": row()})
        self.assertEqual([e["listing_id"] for e in exact], ["1"])
        self.assertEqual(exact[0]["price"], 40.0)
        self.assertEqual(revised, [])

    def test_revised_title_is_planned_separately(self):
        exact, revised, _ = self.plan({"p1": snap("1")}, {"1": row(title="old wording")})
        self.assertEqual(exact, [])
        self.assertEqual([e["listing_id"] for e in revised], ["1"])

    def test_history_that_is_not_a_lapsed_claim_is_never_restored(self):
        rows = {"1": row(status="confirmed_sold", sold="2026-11-23"),
                "2": row(status="excluded"),
                "3": row(product="p2"),
                "4": row(source="manual_upload"),
                "5": row(status="available"),
                "6": row(claimed=None)}
        exact, revised, report = self.plan({"p1": snap(*rows)}, rows)
        self.assertEqual(exact + revised, [])
        self.assertEqual([e["listing_id"] for e in report["sold_but_live"]], ["1"])
        self.assertEqual([e["listing_id"] for e in report["unclaimed_live"]], ["6"])

    def test_unusable_snapshot_never_restores(self):
        exact, revised, report = self.plan({"p1": snap("1", usable=False)}, {"1": row()})
        self.assertEqual(exact + revised, [])
        self.assertEqual([e["listing_id"] for e in report["unusable_live"]], ["1"])

    def test_id_seen_by_two_products_is_not_restored(self):
        exact, revised, _ = self.plan({"p1": snap("1"), "p2": snap("1")}, {"1": row()})
        self.assertEqual(exact + revised, [])

    def test_excluded_id_is_not_restored(self):
        exact, revised, _ = self.plan({"p1": snap("1")}, {"1": row()}, {"p1": {"1"}})
        self.assertEqual(exact + revised, [])

    def test_ambiguous_live_listing_is_reported_not_restored(self):
        exact, revised, report = self.plan({"p1": snap(held=["1"])}, {"1": row()})
        self.assertEqual(exact + revised, [])
        self.assertEqual([e["listing_id"] for e in report["ambiguous_live"]], ["1"])


if __name__ == "__main__":
    unittest.main()

"""Repair the committed sold-evidence file: duplicate sales and fake postage.

The published file carried two defects:

* every pasted sale was also published from the Melbourne ledger, so one real
  sale appeared twice (about 417 duplicate pairs across the catalogue);
* pasted rows stored shipping_price 0 with a reason saying postage was
  excluded. An unstated postage is unknown, not free.

This applies the same rules the API serves with (api/prices.py:
_normalise_sale_row and _dedupe_sales), writes the file back, then re-reads it
and prints what changed. Nothing is deleted blind: the ledger copy of each sale
is kept, the pasted duplicate is collapsed into it, and rows whose postage was
never stated get shipping_price null instead of 0.

Usage:
  python scripts/repair_sold_evidence.py            # dry run, prints the plan
  python scripts/repair_sold_evidence.py --write    # rewrite the committed file
  python scripts/repair_sold_evidence.py --restore-from prior.json --write
                                                    # also refill postage that an
                                                    # earlier carry-over dropped
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "api"))
import prices as api_prices  # noqa: E402


def restore_postage(coins, prior_path):
    """Refill postage dropped when a pasted copy was collapsed into a ledger row.

    The nightly carry-over used to drop a committed pasted row simply because a
    fresh ledger row described the same sale, taking the only stated postage
    with it. Only a row that currently has none is filled, and only from a sale
    of the same identity that actually stated one.
    """
    with open(prior_path, encoding="utf-8") as handle:
        prior = json.load(handle)
    stated = {}
    for cid, entry in (prior.get("coins") or {}).items():
        for row in entry.get("products") or []:
            if not isinstance(row, dict):
                continue
            amount = api_prices._postage_amount(row)
            key = api_prices._sale_identity(row)
            if amount is not None and key is not None:
                stated[(cid, key)] = amount
    restored = 0
    for cid, entry in coins.items():
        for row in entry.get("products") or []:
            if not isinstance(row, dict) or row.get("shipping_price") is not None:
                continue
            amount = stated.get((cid, api_prices._sale_identity(row)))
            if amount is not None:
                row["shipping_price"] = amount
                price = api_prices._sale_price_value(row)
                if price is not None:
                    row["delivered_price"] = round(price + amount, 2)
                restored += 1
    return restored


def repair(coins):
    """Return (repaired coins, per-product report)."""
    report = {}
    total_dropped = 0
    total_postage_nulled = 0
    for cid, entry in coins.items():
        original = [row for row in entry.get("products") or [] if isinstance(row, dict)]
        normalised = [api_prices._normalise_sale_row(row) for row in original]
        nulled = sum(1 for before, after in zip(original, normalised)
                     if before.get("shipping_price") != after.get("shipping_price"))
        kept, dropped = api_prices._dedupe_sales(normalised)
        entry["products"] = kept
        total_dropped += dropped
        total_postage_nulled += nulled
        if dropped or nulled:
            report[cid] = {"before": len(original), "after": len(kept),
                           "duplicates_collapsed": dropped,
                           "postage_set_null": nulled}
    return coins, report, total_dropped, total_postage_nulled


def readback(path):
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    coins = data.get("coins") or {}
    rows = [row for entry in coins.values() for row in entry.get("products") or []]
    duplicates = 0
    for entry in coins.values():
        products = entry.get("products") or []
        identities = [api_prices._sale_identity(row) for row in products]
        identities = [key for key in identities if key is not None]
        duplicates += len(products) - len(set(identities))
    fake_zero = [row for row in rows
                 if row.get("shipping_price") == 0
                 and not api_prices._postage_was_stated(row)]
    return {
        "products": len(coins),
        "rows": len(rows),
        "duplicate_rows": duplicates,
        "unstated_postage_stored_as_zero": len(fake_zero),
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=".")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--restore-from",
                        help="earlier committed manual_ebay_sales.json to refill postage from")
    args = parser.parse_args(argv)
    path = os.path.join(args.root, "manual_ebay_sales.json")
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    coins = data.get("coins") or {}
    before = sum(len(entry.get("products") or []) for entry in coins.values())
    restored = restore_postage(coins, args.restore_from) if args.restore_from else 0
    coins, report, dropped, nulled = repair(coins)
    after = sum(len(entry.get("products") or []) for entry in coins.values())
    for cid in sorted(report):
        item = report[cid]
        print("%-28s rows %3d -> %3d  duplicates %3d  postage->null %3d"
              % (cid, item["before"], item["after"],
                 item["duplicates_collapsed"], item["postage_set_null"]))
    print("total rows %d -> %d (collapsed %d duplicates, nulled %d unstated postage figures)"
          % (before, after, dropped, nulled))
    if restored:
        print("restored stated postage on %d rows the carry-over had dropped it from" % restored)
    if not args.write:
        print("dry run: nothing written (pass --write to apply)")
        return 0
    data["coins"] = coins
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, ensure_ascii=False)
    summary = readback(path)
    print("readback: %(rows)d rows across %(products)d products, "
          "%(duplicate_rows)d duplicate rows, "
          "%(unstated_postage_stored_as_zero)d unstated postage stored as zero" % summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())

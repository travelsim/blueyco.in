"""One-time repair: restore live listings wrongly moved to likely_sold.

From 29 Nov to 11 Dec 2026 the daily sweep treated a claimed listing as burned
once its 24 h offer cache had expired. Sweeps start 21-31 h apart, so most
claims had "lapsed" by the next run, and the still-live listing was then
counted as absent and moved to likely_sold (fixed in PR #170).

This restores only rows that a fresh tracking snapshot still shows live for
the same product, judged with the sweep's own gates:

  * the product's snapshot is usable (tracking-v1, complete, no invalid rows),
    and the item matches that product only and appears in no other snapshot;
  * the ledger row belongs to the same product, is likely_sold, was claimed,
    has no sale date and came from the daily sweep (source browse_daily);
  * the ID is not on the product's exclusion list.

It never touches confirmed_sold or excluded rows, never confirms or deletes a
sale and never writes offers: the next sweep republishes restored listings.
Rows whose stored title differs from the live title (a seller revision) are
planned separately and restored only with --include-revised-titles.

Usage (needs DATABASE_URL and BLUEY_NEON_BRANCH_ID, like the sweep):
  python scripts/repair_claim_lapse_2026_12.py --plan plan.json      # dry run
  python scripts/repair_claim_lapse_2026_12.py --plan plan.json --commit
  python scripts/repair_claim_lapse_2026_12.py --rollback rollback.json --commit
"""
import argparse
import concurrent.futures
import importlib.util
import json
import os
import sys
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLAN_MAX_AGE = timedelta(minutes=90)


def _load_daily_check():
    spec = importlib.util.spec_from_file_location(
        "bluey_daily_check_for_claim_repair", os.path.join(ROOT, "db", "daily_check.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


DAILY = _load_daily_check()


def _title(option):
    return str(option.get("title") or option.get("name") or "").strip()


def observe(base, pid):
    """One product's tracking snapshot, judged with the sweep's own gates."""
    try:
        payload, headers = DAILY.response_json(
            f"{base}/api/buy-options",
            json.dumps({"coinId": pid, "tracking": True}).encode(), timeout=60)
    except Exception as exc:
        return {"usable": False, "reason": type(exc).__name__, "kept": {}, "held": []}
    if not DAILY.tracking_mode_header(headers):
        return {"usable": False, "reason": "no tracking-v1 marker", "kept": {}, "held": []}
    options = payload.get("options") if isinstance(payload, dict) else None
    items, invalid = DAILY.ebay_items(options) if isinstance(options, list) else ({}, 0)
    kept, held = DAILY.partition_ambiguous_items(pid, items)
    complete = DAILY.complete_header(headers, "X-Buy-Options-Complete")
    usable = DAILY.snapshot_is_usable(True, complete, options, kept, invalid_items=invalid)
    return {
        "usable": usable,
        "reason": None if usable else DAILY.skip_reason(
            complete, options, kept, invalid_items=invalid, held=held),
        "kept": {lid: {"title": _title(o), "price": o.get("price")} for lid, o in kept.items()},
        "held": sorted(held),
    }


def plan_restores(snapshots, rows, excluded):
    """Choose ledger rows to restore. Pure: every input is plain data.

    snapshots: {pid: {"usable", "kept": {lid: {"title", "price"}}, "held"}}
    rows: {lid: {"product_id", "status", "date_sold", "claimed_at", "source",
                 "title", "price_aud", "last_seen_at"}}
    excluded: {pid: set of excluded IDs}
    Returns (exact, revised, report). Only usable snapshots can restore a row.
    """
    seen = {}
    for pid, snap in snapshots.items():
        for lid in snap["kept"]:
            seen.setdefault(lid, set()).add(pid)
    exact, revised = [], []
    report = {"sold_but_live": [], "ambiguous_live": [], "unusable_live": [],
              "unclaimed_live": []}
    for pid, snap in sorted(snapshots.items()):
        for lid, live in sorted(snap["kept"].items()):
            row = rows.get(lid)
            if row is None:
                continue
            if row["status"] == "confirmed_sold" or row["date_sold"] is not None:
                report["sold_but_live"].append({"listing_id": lid, "product_id": pid})
                continue
            if row["status"] != "likely_sold" or row["product_id"] != pid:
                continue
            if not snap["usable"]:
                report["unusable_live"].append({"listing_id": lid, "product_id": pid})
                continue
            if row["claimed_at"] is None:
                # Legacy rows keep the old path: the next sweep restores them.
                report["unclaimed_live"].append({"listing_id": lid, "product_id": pid})
                continue
            if (len(seen[lid]) > 1 or row["source"] != "browse_daily"
                    or lid in excluded.get(pid, ())):
                continue
            try:
                price = float(live["price"])
            except (TypeError, ValueError):
                continue
            entry = {"listing_id": lid, "product_id": pid, "price": price,
                     "stored_title": row["title"], "live_title": live["title"]}
            (exact if (row["title"] or "").strip() == live["title"] else revised).append(entry)
        for lid in snap["held"]:
            row = rows.get(lid)
            if row and row["status"] == "likely_sold" and row["product_id"] == pid:
                report["ambiguous_live"].append({"listing_id": lid, "product_id": pid})
    return exact, revised, report


def _connect(read_only):
    import psycopg
    db_url = os.environ.get("DATABASE_URL")
    branch = os.environ.get("BLUEY_NEON_BRANCH_ID")
    if not db_url or not branch:
        sys.exit("Neon DATABASE_URL and BLUEY_NEON_BRANCH_ID are required.")
    conn = psycopg.connect(db_url, connect_timeout=15)
    conn.read_only = read_only
    identity = conn.execute(
        "SELECT current_database(), current_setting('neon.branch_id', true)").fetchone()
    if identity != ("bluey", branch):
        conn.close()
        sys.exit("Neon database or branch identity mismatch; nothing changed.")
    # End the identity read so each transaction() block below is a real
    # BEGIN/COMMIT, not a savepoint inside a transaction close() discards.
    conn.commit()
    return conn


def build_plan(base, workers):
    prices, headers = DAILY.response_json(f"{base}/api/prices", timeout=30)
    if not DAILY.complete_header(headers, "X-Prices-Complete") or not isinstance(prices, dict):
        sys.exit("Prices discovery incomplete; nothing planned.")
    aliases = DAILY.BUY_OPTIONS_API.MERGED_INTO
    pids = sorted({aliases.get(pid, pid) for pid in prices} & set(DAILY.PRODUCTS))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        snapshots = dict(zip(pids, pool.map(lambda pid: observe(base, pid), pids)))
    ids = sorted({lid for snap in snapshots.values() for lid in [*snap["kept"], *snap["held"]]})
    conn = _connect(read_only=True)
    try:
        rows = {r[0]: {"product_id": r[1], "status": r[2], "date_sold": r[3],
                       "claimed_at": r[4], "source": r[5], "title": r[6]}
                for r in conn.execute(
                    "SELECT listing_id, product_id, status, date_sold, claimed_at, "
                    "source, title FROM listings WHERE listing_id = ANY(%s)",
                    (ids,)).fetchall()}
    finally:
        conn.close()
    excluded = {pid: set(map(str, v)) for pid, v in
                DAILY.BUY_OPTIONS_API.EXCLUDED_EBAY_ITEMS.items()}
    exact, revised, report = plan_restores(snapshots, rows, excluded)
    return {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "base": base,
        "products": len(pids),
        "usable_products": sum(1 for s in snapshots.values() if s["usable"]),
        "skipped": {pid: s["reason"] for pid, s in snapshots.items() if not s["usable"]},
        "exact": exact,
        "revised": revised,
        "report": report,
    }


def print_plan(plan):
    print(f"Products observed: {plan['products']}, usable snapshots: {plan['usable_products']}")
    for tier in ("exact", "revised"):
        by_product = {}
        for entry in plan[tier]:
            by_product[entry["product_id"]] = by_product.get(entry["product_id"], 0) + 1
        print(f"{tier} title, restorable: {len(plan[tier])}")
        for pid, count in sorted(by_product.items(), key=lambda kv: -kv[1]):
            print(f"  {pid}: {count}")
    for name, entries in plan["report"].items():
        print(f"report {name}: {len(entries)}")


def commit_plan(plan_path, include_revised):
    with open(plan_path, encoding="utf-8") as handle:
        plan = json.load(handle)
    age = datetime.now(timezone.utc) - datetime.fromisoformat(plan["created_at"])
    if age > PLAN_MAX_AGE:
        sys.exit(f"Plan is {age} old; build a fresh plan first. Nothing changed.")
    entries = plan["exact"] + (plan["revised"] if include_revised else [])
    if not entries:
        print("Nothing to restore.")
        return
    ids = [e["listing_id"] for e in entries]
    rollback_path = os.path.splitext(plan_path)[0] + ".rollback.json"
    conn = _connect(read_only=False)
    try:
        with conn.transaction():
            prior = conn.execute(
                "SELECT listing_id, price_aud, last_seen_at FROM listings "
                "WHERE listing_id = ANY(%s) AND status='likely_sold' "
                "AND claimed_at IS NOT NULL AND date_sold IS NULL "
                "AND source='browse_daily' FOR UPDATE", (ids,)).fetchall()
            with open(rollback_path, "w", encoding="utf-8") as handle:
                json.dump({"created_at": datetime.now(timezone.utc).isoformat(),
                           "rows": [{"listing_id": lid,
                                     "price_aud": None if p is None else str(p),
                                     "last_seen_at": seen.isoformat()}
                                    for lid, p, seen in prior]}, handle, indent=1)
            restored = conn.execute(
                "UPDATE listings l SET status='available', last_seen_at=now(), "
                "price_aud=v.price "
                "FROM unnest(%s::text[], %s::text[], %s::numeric[]) "
                "AS v(listing_id, product_id, price) "
                "WHERE l.listing_id=v.listing_id AND l.product_id=v.product_id "
                "AND l.status='likely_sold' AND l.claimed_at IS NOT NULL "
                "AND l.date_sold IS NULL AND l.source='browse_daily' "
                "RETURNING l.listing_id",
                (ids, [e["product_id"] for e in entries],
                 [e["price"] for e in entries])).fetchall()
    finally:
        conn.close()
    print(f"Restored {len(restored)} of {len(entries)} planned rows to available; "
          f"rollback file: {rollback_path}")


def commit_rollback(rollback_path):
    with open(rollback_path, encoding="utf-8") as handle:
        rows = json.load(handle)["rows"]
    conn = _connect(read_only=False)
    try:
        with conn.transaction():
            undone = conn.execute(
                "UPDATE listings l SET status='likely_sold', price_aud=v.price, "
                "last_seen_at=v.last_seen "
                "FROM unnest(%s::text[], %s::numeric[], %s::timestamptz[]) "
                "AS v(listing_id, price, last_seen) "
                "WHERE l.listing_id=v.listing_id AND l.status='available' "
                "AND l.date_sold IS NULL RETURNING l.listing_id",
                ([r["listing_id"] for r in rows], [r["price_aud"] for r in rows],
                 [r["last_seen_at"] for r in rows])).fetchall()
    finally:
        conn.close()
    print(f"Rolled back {len(undone)} of {len(rows)} rows to likely_sold.")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--base", default="https://blueyco.in")
    parser.add_argument("--plan", help="plan file to write (dry run) or apply (--commit)")
    parser.add_argument("--rollback", help="rollback file written by a committed repair")
    parser.add_argument("--commit", action="store_true")
    parser.add_argument("--include-revised-titles", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args(argv)
    if args.rollback:
        if not args.commit:
            sys.exit("Rollback writes; pass --commit.")
        commit_rollback(args.rollback)
        return
    if not args.plan:
        sys.exit("--plan is required.")
    if args.commit:
        commit_plan(args.plan, args.include_revised_titles)
        return
    plan = build_plan(args.base.rstrip("/"), args.workers)
    with open(args.plan, "w", encoding="utf-8") as handle:
        json.dump(plan, handle, indent=1, ensure_ascii=False)
    print_plan(plan)
    print(f"Dry run only; plan written to {args.plan}")


if __name__ == "__main__":
    main()

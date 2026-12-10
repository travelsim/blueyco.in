# Bluey active listing observations

The production listing ledger is Neon Postgres (`bluey` database). Do not use
the retired OCI database instructions or run schema creation against production.

## Daily observation

The sweep runs automatically from `.github/workflows/active-listing-sweep.yml`
(daily at 19:00 UTC, 06:00 AEDT) and can be started manually from the Actions
tab with an optional `product_ids` list. It uses the `DATABASE_URL` repository
secret and pins the expected Neon branch in the workflow.

To run it locally, run `scripts/run_neon_daily_check.ps1` from the repository
root. The wrapper obtains the current production connection through Vercel's
environment and supplies the expected Neon branch identity. It does not print
credentials. Python needs `psycopg` from the repository's pinned requirements.

The checker reads complete product snapshots from `https://blueyco.in`, then
uses a tracking-only route backed by eBay Browse API pagination (200 rows per
page, up to eBay's 10,000-result query ceiling). It validates every product
with the site's title matcher and accepts only canonical eBay item URLs with
an item ID, title and price. Any failed page, changing result total, malformed
row, title mismatch or duplicate ambiguity preserves that product's state, and
so does an empty snapshot or one where every match also fits another product;
the run log names the reason for each skip. A complete, trusted snapshot moves
listings it no longer contains to `likely_sold` for human review. A listing
that is in the snapshot is never moved, even when its history blocks a new
offer. It never confirms a sale. An eBay item ID is claimed once, ever
(2026-11-28): a claimed listing continues while its ledger row is still
`available`, however late the next sweep runs; once a trusted snapshot has
moved it to `likely_sold` the claim has lapsed, so a reappearing or recycled
ID is not republished, and a sold or excluded ID is never restored. The
24-hour offer cache only ages Where to Buy rows and never decides a claim.
Rows that predate the rule (`claimed_at IS NULL`) keep the old handling until
first published.
Manually supplied historical sales are not treated as observed active listings.

For a bounded live pilot, pass `-ProductIds s1_bluey,s1_bingo` to the wrapper.
Do not interpret an absent listing as a sale. A dated sold listing page or
other explicit sale evidence is required before import into confirmed history.

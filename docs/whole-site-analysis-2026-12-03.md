# blueyco.in whole-site analysis (3 Dec 2026)

Basis: repo `travelsim/blueyco.in` on `main` at 5550bff, plus this branch. Facts below were read from the files named. Anything not read is marked "not checked".

## 1. Structure

| Area | Files | Notes |
|---|---|---|
| Main app | `index.html` (vanilla JS, single page) | Coin tree, product cards, "More details" blocks, sold/price data |
| Other pages | `ballot/`, `blog/` (incl. `blog/impressions-2026/`), `distributors/`, `outlier-review/` | Each is a separate static HTML page |
| Catalogue data | `bluey-coins.draft.json` | 5 releases, 46 variants, 84 products (schema 1.2.0, updated 2 Dec 2026) |
| Generated data | `coin-pages.json`, `sitemap.xml`, `publish_manifest.json`, `price_history.json`, `ebay_cache.json`, `asking_estimates.json`, `retailer_prices.json`, `manual_ebay_sales.json`, `publication_holds.json` | Produced by scripts in `scripts/` |
| API | `api/`, `server.py`, `main.py`, `middleware.js`, `openapi.json`, `llms.txt`, `llms-full.txt` | Public JSON/API surface |
| Images | `coin-images/coin-faces/` (41 PNG + 41 WebP), `img/`, `frames/`, `sources/` | Faces are 560×560 RGBA transparent cutouts on `main` |
| Tests | 60+ `test_*.py` files | Run with `python -m unittest` |
| Scripts | `scripts/` (eBay, CoinXchange, Neon publish, WebP, face normaliser, page builder) | Publish and refresh jobs |

## 2. Coin catalogue

- 5 releases, 46 variants, 84 products.
- Identity status across the 46 variants:
  - 30 catalogue-derived
  - 8 provisional: compare against other unmarked and circulating coins (the folder variants)
  - 5 folder episode coins, provisional pending design and mark comparison
  - 2 matched by the official 2024 Australia Post FAQ
  - 1 provisional coloured Bluey (Impressions 2024 PNC identifies a coloured coin; the link to the separate coin is not definitive)
- Counting policy in the file: coins are the unit; production totals sum across products; mintage and production are different fields.

## 3. Where the 9 provisional variants stand

Full table in `docs/site-analysis-2026-12-03.md`. Summary:
- The 8 folder variants: the site names each design through its minisheet collection (Heelers, Grannies, Muffin & Socks, Stripe/Trixie/Nana, Rad & Frisky, Bluey & Friends, Bluey/Bingo & Friends, Mum & Dad). The folder product text describes tube states only, not designs.
- `mumdad` naming conflict: draft says "Chilli & Bandit", site says "Mum & Dad". Not changed.
- Coloured Bluey: site supports it (PNC product text). Mintage left as is.

Nothing in the draft was changed on this branch.

## 4. Known data issues

- Coin faces: 560 px on `main`. Sources at 1500 px exist for some coins. The 4-face upgrade (1024 px) is local commit `b23c5f2` on `fix-impressions-json-attributes`, not pushed.
- Shorthand "chase coin" wording: replaced with "coloured coin" in local commit `31ca592` on the same branch. Two test comments and the price-matching rule that looks for "chase" in titles still use the old word.
- Storage: no S3 config in the repo. R2 is not enabled on this Cloudflare account. Files live in the GitHub repo and the local task folder. This is an open decision for the owner, recorded here so it is not lost.

## 5. Open pull requests (GitHub, checked 3 Dec 2026)

| # | Branch | State | Topic |
|---|---|---|---|
| 153 | fix/active-offers-epn-tag | open | Tag stored eBay URLs with EPN campaign id |
| 119 | ui/review-dashboard-refresh-20261127 | open | Review dashboard UI |
| 94 | data/batch3-reviewed-20261124 | open | Publish reviewed batch 3 sold observations |
| 92 | test-count-85-target | open | Test target count |
| 78 | claude/beautiful-johnson-sao4ff | draft | Revenue audit, eager image loading |
| 67 | claude/test-scripts-coverage | draft | CoinXchange and EPN script tests |
| 66 | claude/security-review-live-api | draft | Security review |
| 64 | feat/coin-cards-clarity-pricing | open | Derived scarcity, folder states |
| 60 | feat/collection-quantities | open | Per-coin quantities |
| 4 | fixes-round2 | draft | Catalogue and price history (Aug) |

Not checked: whether each open PR is still correct against current `main`.

## 6. Scheduled jobs (from the automation list)

- Twice-daily eBay listings check (9:00 and 19:00 Sydney). A reduced-frequency window ends after the 4 Dec 2026 quota reset; a "restore hourly" automation is set for 4 Dec 09:30.
- Nightly sold-sales publish (9:00 PM Sydney).
- Listing tracker pilot (Bluey and Bingo).
- Outlier review decisions (webhook).

Not checked: whether each job ran on its last schedule.

## 7. Decisions taken on this run without asking

- Analysis documents go on branch `site-analysis-2026-12-03`, not `main`, so nothing deploys.
- No catalogue, price or face data was changed.
- Storage: no change. The repo remains the store until the owner chooses R2 or another option.

import json
import os
import re
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait
from http.server import BaseHTTPRequestHandler

# The legacy `server.py` holds the retailer catalogue, EPN affiliate wrapping and
# the per-retailer scrapers. Importing it keeps a single source of truth instead
# of duplicating ~500 lines of scraping logic into the serverless function.
def _repo_root():
    """Walk up from this file until server.py is found (works locally, on
    Vercel, and when the module is loaded by absolute spec)."""
    here = os.path.dirname(os.path.abspath(__file__))
    while True:
        if os.path.exists(os.path.join(here, 'server.py')):
            return here
        parent = os.path.dirname(here)
        if parent == here:
            return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        here = parent


_ROOT = _repo_root()
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import server as legacy  # noqa: E402

# The function runs with a 10s maxDuration (Hobby). Every retailer scrape runs
# concurrently and whatever has not returned by the deadline is replaced with a
# link-only option (or its manual price override), so the panel always responds
# inside budget with useful links.
DEADLINE = 7.0
MAX_WORKERS = 6
# Asking prices move and new listings appear, so the panel is rebuilt every
# half hour rather than serving a day-old list.
CACHE_TTL = 30 * 60
MAX_BODY_BYTES = 4096

_cache = {}
# Which source built the most recent panel for a coin: the Neon current-offer
# projection or the live scraper. Exposed in the response so the read path can
# be verified in production instead of inferred.
_projection = {}

# Audit 2026-11-13: eBay listings that belong to a different product (or cannot
# be tied to one). Keyed by coin id, value is the eBay item ids to drop.
EXCLUDED_EBAY_ITEMS = {
    's1_card_bingo': {'296857674494'},
    's1_10_coin_folder_opened': {'147300593732'},
    's3_folder_opened': {'147300593732'},
    's1_pnc_bluey': {'297694790286'},
    's1_card_bluey': {'178152522378'},
    's3_granny': {'198351768831'},
    's3_granny_privy': {'198351768831'},
    's3_sleepytime': {'198351768831'},
    's3_sleepytime_privy': {'198351768831'},
    's3_pin_babyrace': {'206286072326'},
    's3_pin_camping': {'206286072326'},
}

# Audit 2026-11-13: privy twins with identical search keywords show the same
# listings, so they are served from the primary product's panel.
MERGED_INTO = {
    's3_babyrace_privy': 's3_babyrace',
    's3_camping_privy': 's3_camping',
    's3_granny_privy': 's3_granny',
    's3_rain_privy': 's3_rain',
    's3_sleepytime_privy': 's3_sleepytime',
    # 2026 Impressions coins were renamed to their AusPost product numbers; old ids still resolve.
    's3_impressions_pnc_sleepytime': '76604949',
    's3_impressions_heelers_proof_pnc': '76604950',
    's3_impressions_heelers_silver_pnc': '76604951',
    's3_impressions_pnc_bluey_1_2': '76604956',
    's3_impressions_2coin_minisheet_boxed5': '76604957',
    's3_impressions_heelers_proof_2coin_minisheet': '76604958',
    's3_impressions_pnc_3coin': '76604959',
    's3_impressions_pnc_bingo_1_2': '76605600',
}


def _excluded(coin_id, option):
    banned = EXCLUDED_EBAY_ITEMS.get(coin_id)
    if not banned:
        return False
    match = re.search(r'/itm/(\d+)', option.get('url') or '')
    return bool(match and match.group(1) in banned)


_LISTING_URL = re.compile(r'/(itm|listing)/(\d+)')
_SOURCE_BY_PATH = {'itm': 'ebay', 'listing': 'etsy'}

# The scraper panel is independent of the published ledger, so an ID that is
# sold, excluded or otherwise closed can still come back from a retailer
# search. The blocked-id set is read from `listings` (read-only) and cached on
# the same half-hour boundary as the panel itself.
BLOCKED_TTL = CACHE_TTL
# A 10s function budget with a 7s scrape deadline leaves little room: the
# ledger read must never become the slowest thing in the panel.
BLOCKED_TIMEOUT_MS = 1500
# After a failed read, wait before trying again so a down database cannot add
# its connect delay to every request.
BLOCKED_RETRY_AFTER = 60
_blocked = {'ids': frozenset(), 'fetchedAt': 0.0, 'retryAt': 0.0, 'error': None}


def _fetch_blocked_ids(url):
    """Listing ids the ledger forbids serving as a current ask.

    Deliberately global, not per product: the panel shows a listing against a
    coin, and an ID that is sold, excluded or dated sold is history regardless
    of which product the scraper attached it to. `likely_sold` rows without a
    sold date stay visible so the grandfathering of unclaimed legacy rows is
    not widened into hiding stock that may still be live.
    """
    import psycopg
    with psycopg.connect(url, connect_timeout=2) as conn:
        # Neon's pooled endpoint rejects `options=-c statement_timeout=...` as a
        # startup parameter, so the timeout is set as a transaction-local
        # statement instead.
        conn.execute(f'SET LOCAL statement_timeout = {BLOCKED_TIMEOUT_MS}')
        rows = conn.execute(
            "SELECT listing_id FROM listings "
            "WHERE status IN ('excluded', 'confirmed_sold') "
            "OR date_sold IS NOT NULL").fetchall()
    return frozenset(str(row[0]) for row in rows)


def _blocked_listing_ids():
    """Blocked eBay ids, cached; fails open so the panel is never withheld.

    A missing DATABASE_URL, a refused connection, a timeout or any query error
    returns the last good set (or nothing) and logs. /api/buy-options must
    always answer from the scrapers exactly as it does today.
    """
    now = time.time()
    if _blocked['fetchedAt'] and now - _blocked['fetchedAt'] < BLOCKED_TTL:
        return _blocked['ids']
    if now < _blocked['retryAt']:
        return _blocked['ids']
    url = os.environ.get('DATABASE_URL')
    if not url:
        _blocked.update({'error': 'no_database_url'})
        return _blocked['ids']
    try:
        ids = _fetch_blocked_ids(url)
    except Exception as exc:
        _blocked.update({'error': type(exc).__name__, 'retryAt': now + BLOCKED_RETRY_AFTER})
        print(f"blocked listing read unavailable: {type(exc).__name__}")
        return _blocked['ids']
    _blocked.update({'ids': ids, 'fetchedAt': now, 'retryAt': 0.0, 'error': None})
    return ids


def _ledger_blocked(option, blocked):
    """True when an option is an eBay item the ledger marks closed."""
    if not blocked:
        return False
    key = _listing_key(option.get('url'))
    return bool(key and key[0] == 'ebay' and key[1] in blocked)


def ledger_status():
    """The ledger filter's own state, so enforcement is observable in production.

    A count and an error name only: a panel that is showing a closed id can be
    diagnosed from the response instead of inferred.
    """
    return {'source': 'listings', 'blocked': len(_blocked['ids']),
            'error': _blocked['error']}


def _listing_key(url):
    """(marketplace, listing id) from an eBay or Etsy URL, for cross-source dedupe.

    IDs are only compared inside their own marketplace namespace, so an Etsy
    listing can never be mistaken for an eBay item that happens to share digits.
    """
    match = _LISTING_URL.search(url or '')
    return ((_SOURCE_BY_PATH[match.group(1)], match.group(2)) if match else None)


def _manual():
    """Manual retailer price overrides, tolerating the serverless cwd."""
    for candidate in (
        'retailer_prices.json',
        '/var/task/retailer_prices.json',
        os.path.join(_ROOT, 'retailer_prices.json'),
    ):
        try:
            with open(candidate, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            continue
    return {}


def _fallback(retailer, keywords, coin_id, manual):
    """Manual override if present, otherwise a plain search link.

    eBay URLs are routed through the shared EPN affiliate wrapper (a
    no-op for other retailers, and for eBay when no campaign is
    configured), so buy-options links never ship untagged.
    """
    entry = (manual.get(coin_id) or {}).get(retailer['id'])
    # eBay links are generated from the coin's tightened query; old hand-written
    # eBay search URLs were loose (some pointed at sold pages), so eBay manual
    # entries are honoured only when they pin a verified live item URL.
    ebay_item = retailer.get('id') == 'ebay' and bool(
        entry and re.search(r'/itm/\d+', entry.get('url') or ''))
    if entry and (retailer.get('id') != 'ebay' or ebay_item):
        q = urllib.parse.quote(keywords)
        checked_at = entry.get('checkedAt')
        try:
            checked_at = float(checked_at)
        except (TypeError, ValueError):
            checked_at = 0
        age = time.time() - checked_at
        fresh_manual_price = checked_at > 0 and 0 <= age <= 7 * 24 * 3600
        price = entry.get('price') if fresh_manual_price else None
        postage = entry.get('postage') if price is not None else None
        try:
            postage = float(postage) if postage is not None else None
        except (TypeError, ValueError):
            postage = None
        return [{
            'retailer_id': retailer['id'],
            'name': retailer['name'],
            'price': price,
            'postage': postage,
            'available': entry.get('available', True) if price is not None else None,
            'price_type': 'asking' if price is not None else None,
            'checkedAt': checked_at if price is not None else None,
            'subtitle': entry.get('subtitle') if price is not None else None,
            'url': legacy.affiliate_url(
                entry.get('url') or retailer['search_url'].replace('{q}', q),
                coin_id=coin_id, source='ebay_search'),
            'link_only': price is None,
        }]
    return legacy._link_only_option(retailer, keywords, coin_id=coin_id)


def _scrape(retailer, keywords, coin_id):
    try:
        kind = retailer.get('type')
        if kind == 'shopify':
            return legacy._shopify_options(retailer, keywords)
        if kind == 'jsonld':
            return legacy._jsonld_options(retailer, keywords)
        if kind == 'coinxchange':
            return legacy._coinxchange_buy_options(retailer, keywords, coin_id=coin_id)
        if kind == 'ebay_live':
            return legacy._ebay_live_options(retailer, keywords, coin_id=coin_id)
        if kind == 'cashconverters':
            return legacy._cashconverters_options(retailer, keywords)
        return []
    except Exception as e:
        print(f"buy-options scrape fail [{retailer.get('id')}]: {e}")
        return []


def postage_reference():
    """Delivery location every eBay postage figure is calculated for.

    Postage is destination dependent, so the response names the reference
    postcode instead of letting the UI present it as a national rate.
    """
    return {'country': legacy._ebay_reference_country(),
            'postcode': legacy._ebay_reference_postcode()}


def get_buy_options(coin_id, keywords, tracking=False, tracking_details=False):
    if tracking:
        retailer = next((r for r in legacy.RETAILERS if r.get('id') == 'ebay'), None)
        if retailer is None:
            return ([], False, False) if tracking_details else ([], False)
        result = legacy._ebay_live_tracking_options(
            retailer, keywords, coin_id, **({'details': True} if tracking_details else {}))
        options, complete = result[:2]
        filtered = [option for option in options if not _excluded(coin_id, option)]
        return (filtered, complete, result[2]) if tracking_details else (filtered, complete)

    now = time.time()
    hit = _cache.get(coin_id)
    if hit and now - hit['fetchedAt'] < CACHE_TTL:
        return hit['options'], True

    manual = _manual()
    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
    retailers = list(legacy.RETAILERS)
    futures = {pool.submit(_scrape, r, keywords, coin_id): r for r in retailers}
    done, pending = wait(futures, timeout=DEADLINE)
    pool.shutdown(wait=False, cancel_futures=True)

    options = []
    complete = not pending
    for future, retailer in futures.items():
        results = []
        if future in done:
            try:
                results = future.result() or []
            except Exception as e:
                print(f"buy-options error [{retailer['id']}]: {e}")
        manual_entry = (manual.get(coin_id) or {}).get(retailer['id']) or {}
        # A verified live eBay item URL replaces a generic link-only result;
        # useAsLinkOnly does the same for a coin-specific search URL.
        manual_item = retailer.get('id') == 'ebay' and bool(
            re.search(r'/itm/\d+', manual_entry.get('url') or ''))
        if (results and all(option.get('link_only') or option.get('price') is None for option in results)
                and (manual_item or manual_entry.get('useAsLinkOnly') is True)):
            results = _fallback(retailer, keywords, coin_id, manual)
        if not results:
            # Unfinished or failed scrape still yields an actionable link.
            options.extend(_fallback(retailer, keywords, coin_id, manual))
            continue
        for option in results:
            if option.get('price') is not None:
                option.setdefault('price_type', 'asking')
        options.extend(results)

    priced = sorted(
        legacy._dedupe_listings([o for o in options if not o.get('link_only') and o.get('price') is not None]),
        key=legacy._buy_total_sort_key,
    )
    link_only = [o for o in options if o.get('link_only') or o.get('price') is None]

    priced = [o for o in priced if not _excluded(coin_id, o)]
    link_only = [o for o in link_only if not _excluded(coin_id, o)]
    final = priced[:10] + link_only
    # Blend the independent, expiring current-offer projection into the live
    # panel. It is separate from the historical sales ledger.
    if os.environ.get('DATABASE_URL') and not tracking:
        try:
            from api import active_offers
            with active_offers.connect() as conn:
                stored = active_offers.current_offers(conn, coin_id)
            _projection[coin_id] = {'source': 'active_offers', 'stored': len(stored)}
            retailer_names = {'ebay': 'eBay', 'etsy': 'Etsy'}
            for lid, title, price, postage, url, source in stored:
                option = {'retailer_id': source,
                          'name': retailer_names.get(source, 'eBay'), 'title': title,
                          'price': float(price), 'postage': float(postage) if postage is not None else None,
                          'available': True, 'price_type': 'asking',
                          # Stored offer URLs are scraped as-is, so route them
                          # through the same EPN wrapper as every other eBay link:
                          # an untagged URL earns no affiliate commission.
                          'url': legacy.affiliate_url(url, coin_id=coin_id, source=source),
                          'link_only': False, 'offer_source': 'active_offers'}
                if not _excluded(coin_id, option) and not any(
                        _listing_key(o.get('url')) == (source, str(lid)) for o in final):
                    final.insert(0, option)
        except Exception as exc:
            _projection[coin_id] = {'source': 'scraper', 'error': type(exc).__name__}
            print(f"active offer read unavailable: {type(exc).__name__}")
    else:
        _projection[coin_id] = {'source': 'scraper', 'error': 'projection_disabled'}
    # Applied last so neither a retailer scrape nor a stored projection can
    # serve an ID the ledger has closed.
    blocked = _blocked_listing_ids()
    if blocked:
        final = [o for o in final if not _ledger_blocked(o, blocked)]
    # Stored offers are blended in above, so order the whole panel again:
    # cheapest delivered total first, unknown postage after, links last.
    priced_final = sorted((o for o in final if not o.get('link_only') and o.get('price') is not None),
                          key=legacy._buy_total_sort_key)
    final = priced_final + [o for o in final if o.get('link_only') or o.get('price') is None]
    if complete:
        _cache[coin_id] = {'options': final, 'fetchedAt': now}
    return final, complete


class handler(BaseHTTPRequestHandler):
    def do_POST(self):
        try:
            length = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY_BYTES:
            self._json(413, {'error': 'Request body too large.'})
            return
        try:
            body = json.loads(self.rfile.read(length) or b'{}')
        except (json.JSONDecodeError, ValueError):
            self._json(400, {'error': 'Invalid JSON.'})
            return

        coin_id = str(body.get('coinId', ''))
        coin = legacy.COIN_BY_ID.get(coin_id)
        if not coin:
            self._json(400, {'error': 'Unknown coinId.'})
            return
        coin_id = MERGED_INTO.get(coin_id, coin_id)
        coin = legacy.COIN_BY_ID[coin_id]
        tracking = body.get('tracking') is True

        try:
            if tracking:
                options, complete, absences = get_buy_options(
                    coin_id, coin['search'], tracking=True, tracking_details=True)
            else:
                options, complete = get_buy_options(coin_id, coin['search'])
                absences = False
        except Exception as e:
            print(f"buy-options handler error: {e}")
            self._json(500, {'error': 'Could not load retailer prices.'})
            return

        reference = postage_reference()
        payload = {'options': options,
                   'postage_reference': reference,
                   'postage_reference_postcode': reference['postcode']}
        projection = _projection.get(coin_id)
        if projection and not tracking:
            payload['projection'] = projection
        if not tracking:
            payload['ledger'] = ledger_status()
        self._json(200, payload, complete=complete, tracking=tracking, absences=absences)

    def do_GET(self):
        self._json(405, {'error': 'Use POST with a JSON body containing coinId.'})

    def _json(self, status, payload, complete=True, tracking=False, absences=False):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Buy-Options-Complete', 'true' if complete else 'false')
        if tracking:
            self.send_header('X-Buy-Options-Mode', 'tracking-v1')
            self.send_header('X-Buy-Options-Absences', 'true' if absences else 'false')
        self.end_headers()
        self.wfile.write(data)

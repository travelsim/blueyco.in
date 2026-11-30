import json
import math
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
import urllib.request
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, wait

# ── CONFIG ───────────────────────────────────────────────────────────────────
RAPIDAPI_KEY = os.environ.get('RAPIDAPI_KEY', '')
RAPIDAPI_HOST = 'ebay-average-selling-price.p.rapidapi.com'
RAPIDAPI_URL = f'https://{RAPIDAPI_HOST}/findCompletedItems'


def _env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {'1', 'true', 'yes', 'on'}


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


def _env_float(name, default):
    try:
        value = float(os.environ.get(name, default))
        return value if math.isfinite(value) else default
    except (TypeError, ValueError):
        return default


# Live refresh is opt-in. Normal Vercel requests use the committed snapshot.
RAPIDAPI_LIVE_REFRESH = _env_bool('RAPIDAPI_LIVE_REFRESH')
RAPIDAPI_REFRESH_LIMIT = min(max(_env_int('RAPIDAPI_REFRESH_LIMIT', 5), 0), 5)
RAPIDAPI_MIN_INTERVAL = max(_env_float('RAPIDAPI_MIN_INTERVAL', 1.2), 1.2)

EBAY_LIVE_HOST = 'real-time-ebay.p.rapidapi.com'
EBAY_LIVE_URL = f'https://{EBAY_LIVE_HOST}/search'

# Simple in-memory cache (persists for the lifetime of the serverless instance)
_cache = {}
_last_fetch = {}
_rapidapi_lock = threading.Lock()
_rapidapi_request_lock = threading.Lock()
_last_rapidapi_request = 0.0

# The function has a 10s maxDuration (Hobby). Normal requests use the durable
# snapshot; explicit live refreshes are bounded and serialized. The legacy
# worker settings below remain for the injected fetcher used by tests/tools.
UPSTREAM_TIMEOUT = 5
FETCH_DEADLINE = 7.5
MAX_WORKERS = 20
CACHE_TTL = 6 * 3600         # full snapshot
PARTIAL_CACHE_TTL = 5 * 60   # partial snapshot: retry soon

# ── HELPER FUNCTIONS (extracted and cleaned from server.py) ──────────────────

def _http_get(url, accept='text/html', timeout=UPSTREAM_TIMEOUT):
    req = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': accept,
        'Accept-Language': 'en-AU,en;q=0.9',
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', errors='replace')

def _parse_price(raw):
    if raw is None:
        return None
    s = str(raw).strip()
    has_decimal = '.' in s
    cleaned = re.sub(r'[^\d.]', '', s)
    if not cleaned:
        return None
    try:
        val = float(cleaned)
    except ValueError:
        return None
    if not has_decimal and val > 200:
        val = val / 100
    return round(val, 2) if val > 0 else None

def _scrape_coinxchange(search_term):
    """Fetch completed CoinXchange records through the ordinary HTML parser."""
    try:
        legacy = _legacy()
        return legacy._scrape_coinxchange(search_term, sold_only=True) if legacy else None
    except Exception as e:
        print(f"CoinXchange fetch failed: {type(e).__name__}")
        return None


def _scrape_coinxchange_all(coin):
    """Sold CoinXchange records for the catalogue query plus seller-wording variants.

    Returns None when the primary request fails (so callers keep older data);
    a failed variant is skipped. Records are de-duplicated before the strict gate.
    """
    primary = coin.get('ebay_kw') or coin.get('search') or ''
    rows = _scrape_coinxchange(primary)
    if rows is None:
        return None
    legacy = _legacy()
    variants = legacy._query_variants(coin.get('id')) if legacy else []
    rows = list(rows)
    for query in variants:
        extra = _scrape_coinxchange(query)
        if extra:
            rows += extra
    return legacy._query_dedupe(rows, ('title', 'price', 'url', 'sold_date')) if legacy else rows


def _legacy():
    here = os.path.dirname(os.path.abspath(__file__))
    for root in (os.path.dirname(here), here):
        if os.path.exists(os.path.join(root, 'server.py')):
            if root not in sys.path:
                sys.path.insert(0, root)
            import server
            return server
    return None


def _summarise(listings):
    """Summarise CoinXchange listings for /api/prices.

    Keep both the dynamic server naming (count/listings) and the broader
    /api/prices naming (total_results/products) so frontend consumers can use
    either shape without breaking if this serverless fallback is enabled.
    """
    prices = [l['price'] for l in listings if l.get('price')]
    if not prices:
        return None
    top_listings = listings[:10]
    return {
        'average_price': round(sum(prices) / len(prices), 2),
        'min_price': min(prices),
        'max_price': max(prices),
        'count': len(prices),
        'listings': top_listings,
        'total_results': len(prices),
        'products': top_listings,
    }

def _wait_for_rapidapi_slot(max_wait=None):
    """Reserve a request start without allowing concurrent RapidAPI calls."""
    global _last_rapidapi_request
    with _rapidapi_lock:
        now = time.monotonic()
        delay = RAPIDAPI_MIN_INTERVAL - (now - _last_rapidapi_request)
        if delay > 0:
            if max_wait is not None and delay > max_wait:
                return False
            time.sleep(delay)
        _last_rapidapi_request = time.monotonic()
        return True


def _fetch_ebay(coin, timeout=UPSTREAM_TIMEOUT, keywords=None):
    if not RAPIDAPI_KEY:
        return None

    try:
        timeout = max(0.1, float(timeout))
    except (TypeError, ValueError):
        timeout = UPSTREAM_TIMEOUT
    payload = json.dumps({
        'keywords': keywords or coin['ebay_kw'],
        'max_search_results': '60',
        'site_id': '15',
        'remove_outliers': 'true',
    }).encode()

    req = urllib.request.Request(
        RAPIDAPI_URL,
        data=payload,
        headers={
            'Content-Type': 'application/json',
            'x-rapidapi-host': RAPIDAPI_HOST,
            'x-rapidapi-key': RAPIDAPI_KEY,
        },
        method='POST',
    )
    with _rapidapi_request_lock:
        if not _wait_for_rapidapi_slot(max_wait=timeout):
            return None
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read())
                return _tag_ebay_urls({
                    "products": data.get("products", [])[:20],
                    "average_price": data.get("average_price"),
                    "total_results": data.get("total_results", 0),
                }, coin.get('id', ''))
        except Exception as e:
            # Keep upstream response details, URLs, and credentials out of logs.
            print(f"eBay fetch failed for {coin.get('id', 'unknown')}: {type(e).__name__}")
            return None

# ── COIN CATALOGUE (embedded for serverless) ─────────────────────────────────
COINS = [
    {'id': 's1_bluey', 'ebay_kw': '2024 $1 Bluey Dollarbuck till coin', 'search': '2024 $1 Bluey Dollarbuck till coin'},
    {'id': 's1_bingo', 'ebay_kw': '2024 $1 Bingo Dollarbuck till coin', 'search': '2024 $1 Bingo Dollarbuck till coin'},
    {'id': 's1_proof_silver', 'ebay_kw': '2024 $1 Bluey Dollarbucks fine silver coloured proof', 'search': '2024 $1 Bluey Dollarbucks fine silver coloured proof'},
    {'id': 's1_proof_coloured', 'ebay_kw': '2024 $1 Bluey Dollarbucks coloured proof coin', 'search': '2024 $1 Bluey Dollarbucks coloured proof coin'},
    {'id': 's1_10_coin_folder_set', 'ebay_kw': '2024 $1 Bluey folder tube set sealed unopened', 'search': '2024 $1 Bluey folder tube set sealed unopened'},
    {'id': 's1_10_coin_folder_opened', 'ebay_kw': '2024 $1 Bluey folder tube set opened', 'search': '2024 $1 Bluey folder tube set opened'},
    {'id': 's1_coloured_insert_variant', 'ebay_kw': '2024 $1 Bluey special coloured coin folder tube set', 'search': '2024 $1 Bluey special coloured coin folder tube set'},
    {'id': 's0_2020_stamp_pack', 'ebay_kw': '2020 Bluey MyStamps stamp pack Australia Post', 'search': '2020 Bluey MyStamps stamp pack Australia Post'},
    {'id': 's1_auspost_stamp_pack', 'ebay_kw': '2024 Bluey MyStamps pack 12 house shaped stamps', 'search': '2024 Bluey MyStamps pack 12 house shaped stamps'},
    # 2024 Australia Post release: Item 76602869, issued 1 November 2024,
    # 20 x 65c festive MyStamps, RRP $15.00. Renamed from s2_xmas_stamp_pack,
    # which wrongly implied a 2025 product; no 2025 stamp pack exists.
    {'id': 's1_xmas_stamp_pack_2024', 'ebay_kw': '2024 Bluey Christmas stamp pack 76602869 Australia Post', 'search': '2024 Bluey Christmas stamp pack 76602869 Australia Post'},
    {'id': 's1_impressions_pnc_colour', 'ebay_kw': '2024 Bluey limited edition coloured coin PNC', 'search': '2024 Bluey limited edition coloured coin PNC'},
    {'id': 's1_impressions_pnc_2coin', 'ebay_kw': '2024 Bluey limited edition 2 coin PNC', 'search': '2024 Bluey limited edition 2 coin PNC'},
    {'id': 's1_impressions_pnc_3coin', 'ebay_kw': '2024 Bluey limited edition 3 coin PNC envelope privy', 'search': '2024 Bluey limited edition 3 coin PNC envelope privy'},
    {'id': 's1_impressions_pnc_silver', 'ebay_kw': '2024 Bluey limited edition silver proof prestige PNC', 'search': '2024 Bluey limited edition silver proof prestige PNC'},
    {'id': 's1_impressions_2coin_privy_minisheet_bluey', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Bluey', 'search': '2024 Bluey limited edition 2 coin minisheet collection Bluey'},
    {'id': 's1_impressions_2coin_privy_minisheet_heelers', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Heelers', 'search': '2024 Bluey limited edition 2 coin minisheet collection Heelers'},
    {'id': 's1_impressions_2coin_privy_minisheet_blueybingofriends', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Bluey Bingo Friends', 'search': '2024 Bluey limited edition 2 coin minisheet collection Bluey Bingo Friends'},
    {'id': 's1_impressions_2coin_privy_minisheet_stripes', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Stripe Trixie Nana', 'search': '2024 Bluey limited edition 2 coin minisheet collection Stripe Trixie Nana'},
    {'id': 's1_impressions_2coin_privy_minisheet_bingo', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Bingo', 'search': '2024 Bluey limited edition 2 coin minisheet collection Bingo'},
    {'id': 's1_impressions_2coin_privy_minisheet_mumdad', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Mum Dad', 'search': '2024 Bluey limited edition 2 coin minisheet collection Mum Dad'},
    {'id': 's1_impressions_2coin_privy_minisheet_grannies', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Grannies', 'search': '2024 Bluey limited edition 2 coin minisheet collection Grannies'},
    {'id': 's1_impressions_2coin_privy_minisheet_radfrisky', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Rad Frisky', 'search': '2024 Bluey limited edition 2 coin minisheet collection Rad Frisky'},
    {'id': 's1_impressions_2coin_privy_minisheet_blueyfriends', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Bluey Friends', 'search': '2024 Bluey limited edition 2 coin minisheet collection Bluey Friends'},
    {'id': 's1_impressions_2coin_privy_minisheet_muffinsocks', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection Muffin Socks', 'search': '2024 Bluey limited edition 2 coin minisheet collection Muffin Socks'},
    {'id': 's1_impressions_2coin_privy_minisheet_set', 'ebay_kw': '2024 Bluey limited edition 2 coin minisheet collection set slipcase', 'search': '2024 Bluey limited edition 2 coin minisheet collection set slipcase'},
    {'id': 's1_coloured_bluey', 'ebay_kw': '2024 Bluey coloured uncirculated dollarbuck coin card', 'search': '2024 Bluey coloured uncirculated dollarbuck coin card'},
    {'id': 's1_coloured_heelers', 'ebay_kw': '2024 Bluey Heelers coloured uncirculated dollarbuck', 'search': '2024 Bluey Heelers coloured uncirculated dollarbuck'},
    {'id': 's1_coloured_grannies', 'ebay_kw': '2024 Bluey Grannies coloured uncirculated dollarbuck', 'search': '2024 Bluey Grannies coloured uncirculated dollarbuck'},
    {'id': 's1_three_coin_set', 'ebay_kw': '2024 Bluey Dollarbucks coloured three coin set', 'search': '2024 Bluey Dollarbucks coloured three coin set'},
    {'id': 's1_card_bluey', 'ebay_kw': '2024 Bluey $1 privy mark coin in card', 'search': '2024 Bluey $1 privy mark coin in card'},
    {'id': 's1_card_heelers', 'ebay_kw': '2024 Bluey The Heelers $1 privy mark coin card', 'search': '2024 Bluey The Heelers $1 privy mark coin card'},
    {'id': 's1_card_bingo', 'ebay_kw': '2024 Bluey Bingo $1 privy mark coin card', 'search': '2024 Bluey Bingo $1 privy mark coin card'},
    {'id': 's1_card_muffinsocks', 'ebay_kw': '2024 Bluey Muffin Socks $1 privy mark coin card', 'search': '2024 Bluey Muffin Socks $1 privy mark coin card'},
    {'id': 's1_card_stripes', 'ebay_kw': '2024 Bluey Stripe Trixie Nana $1 privy mark coin card', 'search': '2024 Bluey Stripe Trixie Nana $1 privy mark coin card'},
    {'id': 's1_card_radfrisky', 'ebay_kw': '2024 Bluey Rad Frisky $1 privy mark coin card', 'search': '2024 Bluey Rad Frisky $1 privy mark coin card'},
    {'id': 's1_card_blueyfriends', 'ebay_kw': '2024 Bluey and Friends $1 privy mark coin card', 'search': '2024 Bluey and Friends $1 privy mark coin card'},
    {'id': 's1_card_blueybingofriends', 'ebay_kw': '2024 Bluey Bingo Friends $1 privy mark coin card', 'search': '2024 Bluey Bingo Friends $1 privy mark coin card'},
    {'id': 's1_card_mumdad', 'ebay_kw': '2024 Bluey Mum Dad $1 privy mark coin card', 'search': '2024 Bluey Mum Dad $1 privy mark coin card'},
    {'id': 's1_card_grannies', 'ebay_kw': '2024 Bluey Grannies $1 privy mark coin card', 'search': '2024 Bluey Grannies $1 privy mark coin card'},
    {'id': 's1_pnc_bluey', 'ebay_kw': '2024 Bluey postal numismatic cover PNC', 'search': '2024 Bluey postal numismatic cover PNC'},
    {'id': 's1_pnc_family', 'ebay_kw': '2024 Bluey Her Family postal numismatic cover PNC', 'search': '2024 Bluey Her Family postal numismatic cover PNC'},
    {'id': 's1_pnc_bingo', 'ebay_kw': '2024 Bluey Bingo PNC', 'search': '2024 Bluey Bingo PNC'},
    {'id': 's1_pnc_muffinsocks', 'ebay_kw': '2024 Bluey Muffin Socks postal numismatic cover PNC', 'search': '2024 Bluey Muffin Socks postal numismatic cover PNC'},
    {'id': 's1_pnc_stripes', 'ebay_kw': '2024 Bluey Nana Striped Trixie postal numismatic cover PNC envelope privymark', 'search': '2024 Bluey Nana Striped Trixie postal numismatic cover PNC envelope privymark'},
    {'id': 's1_pnc_radfrisky', 'ebay_kw': '2024 Bluey Rad Frisky postal numismatic cover PNC', 'search': '2024 Bluey Rad Frisky postal numismatic cover PNC'},
    {'id': 's1_pnc_blueyfriends', 'ebay_kw': '2024 Bluey Friends postal numismatic cover PNC', 'search': '2024 Bluey Friends postal numismatic cover PNC'},
    {'id': 's1_pnc_blueybingofriends', 'ebay_kw': '2024 Bluey Bingo Friends postal numismatic cover PNC', 'search': '2024 Bluey Bingo Friends postal numismatic cover PNC'},
    {'id': 's1_pnc_mumdad', 'ebay_kw': '2024 Bluey Mum Dad PNC', 'search': '2024 Bluey Mum Dad PNC'},
    {'id': 's1_pnc_grannies', 'ebay_kw': '2024 Bluey Grannies postal numismatic cover PNC', 'search': '2024 Bluey Grannies postal numismatic cover PNC'},
    {'id': 's1_pnc_set_ten', 'ebay_kw': '2024 Bluey PNC set all 10 postal numismatic covers', 'search': '2024 Bluey PNC set all 10 postal numismatic covers'},
    # Further 2024 $1 PNCs + 5th Anniversary proof from RAM 2024-25 Annual
    # Report Appendix E Table 13 (codes 11624-11645; 11635/11637 are distinct
    # records from the 11428/11430 envelope PNCs, not dedupes).
    {'id': 's2_xmas_unc', 'ebay_kw': '2025 $1 Bluey Christmas coloured uncirculated coin', 'search': '2025 $1 Bluey Christmas coloured uncirculated coin'},
    {'id': 's2_xmas_silv', 'ebay_kw': '2025 $1 Bluey Christmas silver proof coin', 'search': '2025 $1 Bluey Christmas silver proof coin'},
    {'id': 's3_rain', 'ebay_kw': '2026 $2 Bluey Rain Privy Mark coin in card', 'search': '2026 $2 Bluey Rain Privy Mark coin in card'},
    {'id': 's3_sleepytime', 'ebay_kw': '2026 $2 Bluey Sleepytime Privy Mark coin in card', 'search': '2026 $2 Bluey Sleepytime Privy Mark coin in card'},
    {'id': 's3_camping', 'ebay_kw': '2026 $2 Bluey Camping Privy Mark coin in card', 'search': '2026 $2 Bluey Camping Privy Mark coin in card'},
    {'id': 's3_babyrace', 'ebay_kw': '2026 $2 Bluey Baby Race Privy Mark coin in card', 'search': '2026 $2 Bluey Baby Race Privy Mark coin in card'},
    {'id': 's3_granny', 'ebay_kw': '2026 $2 Bluey Granny Mobile Privy Mark coin in card', 'search': '2026 $2 Bluey Granny Mobile Privy Mark coin in card'},
    {'id': 's3_rain_privy', 'ebay_kw': '2026 $2 Bluey Rain Privy Mark coin in card', 'search': '2026 $2 Bluey Rain Privy Mark coin in card'},
    {'id': 's3_sleepytime_privy', 'ebay_kw': '2026 $2 Bluey Sleepytime Privy Mark coin in card', 'search': '2026 $2 Bluey Sleepytime Privy Mark coin in card'},
    {'id': 's3_camping_privy', 'ebay_kw': '2026 $2 Bluey Camping Privy Mark coin in card', 'search': '2026 $2 Bluey Camping Privy Mark coin in card'},
    {'id': 's3_babyrace_privy', 'ebay_kw': '2026 $2 Bluey Baby Race Privy Mark coin in card', 'search': '2026 $2 Bluey Baby Race Privy Mark coin in card'},
    {'id': 's3_granny_privy', 'ebay_kw': '2026 $2 Bluey Granny Mobile Privy Mark coin in card', 'search': '2026 $2 Bluey Granny Mobile Privy Mark coin in card'},
    {'id': 's3_proof_ab', 'ebay_kw': '2026 $2 Bluey coloured proof aluminium bronze coin', 'search': '2026 $2 Bluey coloured proof aluminium bronze coin'},
    {'id': 's3_proof_silv', 'ebay_kw': '2026 $2 Bluey coloured silver proof coin', 'search': '2026 $2 Bluey coloured silver proof coin'},
    {'id': 's3_maxicard_pack', 'ebay_kw': '2026 Bluey maxicard pack Australia Post', 'search': '2026 Bluey maxicard pack Australia Post'},
    {'id': 's3_stamp_pack', 'ebay_kw': '2026 Bluey MyStamps star shaped stamp pack 2336509 Australia Post', 'search': '2026 Bluey MyStamps star shaped stamp pack 2336509 Australia Post'},
    {'id': 's3_sleepytime_insert', 'ebay_kw': '2026 $2 Bluey Sleepytime Coloured Insert coin', 'search': '2026 $2 Bluey Sleepytime Coloured Insert coin'},
    {'id': 's3_till_bluey', 'ebay_kw': '2026 $2 Bluey coloured till coin circulation', 'search': '2026 $2 Bluey coloured till coin circulation'},
    {'id': 's3_till_bingo', 'ebay_kw': '2026 $2 Bingo coloured till coin circulation', 'search': '2026 $2 Bingo coloured till coin circulation'},
    {'id': 's3_pnc_bluey', 'ebay_kw': '2026 Bluey For Real Life PNC Australia Post', 'search': '2026 Bluey For Real Life PNC Australia Post'},
    {'id': 's3_pnc_bingo', 'ebay_kw': '2026 Bingo Hooray PNC Australia Post', 'search': '2026 Bingo Hooray PNC Australia Post'},
    {'id': 's3_pin_babyrace', 'ebay_kw': '2026 Bluey Baby Race stamp pin cover', 'search': '2026 Bluey Baby Race stamp pin cover'},
    {'id': 's3_pin_camping', 'ebay_kw': '2026 Bluey Camping stamp pin cover', 'search': '2026 Bluey Camping stamp pin cover'},
    {'id': 's3_pin_granny', 'ebay_kw': '2026 Bluey Granny Mobile stamp pin cover', 'search': '2026 Bluey Granny Mobile stamp pin cover'},
    {'id': 's3_pin_rain', 'ebay_kw': '2026 Bluey Rain stamp pin cover', 'search': '2026 Bluey Rain stamp pin cover'},
    {'id': 's3_pin_sleepytime', 'ebay_kw': '2026 Bluey Sleepy Time stamp pin cover', 'search': '2026 Bluey Sleepy Time stamp pin cover'},
    # Series 4 — 2027 Cricket episode collectible coins (RAM launch prices).
    {'id': 's4_cricket_unc', 'ebay_kw': '2027 $1 Bluey Cricket coloured uncirculated coin', 'search': '2027 $1 Bluey Cricket coloured uncirculated coin'},
    {'id': 's4_cricket_proof', 'ebay_kw': '2027 $1 Bluey Cricket coloured silver proof coin', 'search': '2027 $1 Bluey Cricket coloured silver proof coin'},
    {'id': 's3_folder', 'ebay_kw': '2026 $2 Bluey collection folder tube set', 'search': '2026 $2 Bluey collection folder tube set'},
    # Frontend catalogue states 2 and 3 of the same RAM product (11956). They
    # ship as separate cards in index.html and previously had no backend entry,
    # so they could never show a price or a sold record.
    {'id': 's3_folder_opened', 'ebay_kw': '2026 $2 Bluey folder tube set opened', 'search': '2026 $2 Bluey folder tube set opened'},
    {'id': 's3_folder_chase', 'ebay_kw': '2026 $2 Bluey folder tube set coloured sleepytime', 'search': '2026 $2 Bluey folder tube set coloured sleepytime'},
    # 2026 Impressions Release 1 (Australia Post); mirrors server.py COINS.
    {'id': '76604957', 'ebay_kw': '2026 Bluey two coin minisheet collection boxed set of 5', 'search': '2026 Bluey two coin minisheet collection boxed set of 5'},
    {'id': '76604959', 'ebay_kw': '2026 Bluey three coin PNC', 'search': '2026 Bluey three coin PNC'},
    {'id': '76604956', 'ebay_kw': '2026 Bluey $1 and $2 two coin PNC', 'search': '2026 Bluey $1 and $2 two coin PNC'},
    {'id': '76605600', 'ebay_kw': '2026 Bingo $1 and $2 two coin PNC', 'search': '2026 Bingo $1 and $2 two coin PNC'},
    {'id': '76604958', 'ebay_kw': '2026 Heelers Proof 2 coin minisheet collection', 'search': '2026 Heelers Proof 2 coin minisheet collection'},
    {'id': '76604951', 'ebay_kw': '2026 Heelers Silver Proof PNC', 'search': '2026 Heelers Silver Proof PNC'},
    {'id': '76604950', 'ebay_kw': '2026 Heelers Proof PNC coloured', 'search': '2026 Heelers Proof PNC coloured'},
    {'id': '76604949', 'ebay_kw': '2026 Bluey Sleepytime PNC coloured', 'search': '2026 Bluey Sleepytime PNC coloured'},
    # Series 1 tube sets — these ship in the frontend catalogue and in
    # server.py; they were missing here so they never received live prices.
]

# Seller usernames stay out of public responses: CoinXchange `seller` keys and
# eBay seller-box lines ("<username> 100% positive (2K)") inside raw_listing_text.
_SELLER_BOX = re.compile(r'(?m)^(?!\[seller\])\S+(?= \d+(?:\.\d+)?% positive \()')


def _strip_seller_names(value):
    if isinstance(value, dict):
        return {k: _strip_seller_names(v) for k, v in value.items() if k != 'seller'}
    if isinstance(value, list):
        return [_strip_seller_names(v) for v in value]
    if isinstance(value, str):
        return _SELLER_BOX.sub('[seller]', value)
    return value


# ── MAIN HANDLER (Vercel Python runtime, current format) ────────────────────
# Vercel's current Python serverless runtime requires a class-based handler
# that inherits from BaseHTTPRequestHandler, NOT a v1-style `def handler(request)`.
# See: https://vercel.com/docs/functions/serverless-functions/runtimes/python
from http.server import BaseHTTPRequestHandler

def _trim_and_strip_payload(payload):
    stripped = _strip_seller_names(payload)
    if not isinstance(stripped, dict):
        return stripped
    asking = _get_asking_estimates()
    for cid, entry in stripped.items():
        if not isinstance(entry, dict):
            continue
        if asking:
            estimate = asking.get(cid)
            if isinstance(estimate, dict):
                entry['asking'] = estimate
        ebay = entry.get('ebay')
        if isinstance(ebay, dict):
            ebay.pop('manual_import', None)
            ebay.pop('import_metadata', None)
            ebay.pop('response_url', None)
            # Verified outlier sales stay in the payload: Recent Sales
            # displays outliers/historical_outliers while Market Value
            # medians are computed pre-trim from outlier-free sales only.
            # No historical cap: every verified sale reaches the API.
    return stripped


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._respond()

    def do_HEAD(self):
        self._respond(head=True)

    def do_POST(self):
        self._respond()

    def _respond(self, head=False):
        try:
            payload, complete = _build_payload()
        except Exception as e:
            # Surface the error so it's visible in Vercel logs
            print(f"handler error: {e}")
            self.send_response(500)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({'error': str(e)}).encode())
            return

        max_age = CACHE_TTL if complete else PARTIAL_CACHE_TTL
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', f'public, max-age=300, s-maxage={max_age}, stale-while-revalidate=600')
        self.send_header('X-Prices-Complete', 'true' if complete else 'false')
        self.end_headers()
        if not head:
            self.wfile.write(json.dumps(_trim_and_strip_payload(payload)).encode())


def _load_base_cache():
    for candidate in ('ebay_cache.json', '/var/task/ebay_cache.json', os.path.join(os.path.dirname(__file__), '..', 'ebay_cache.json')):
        try:
            with open(candidate, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            continue
    return {}


def _load_manual_ebay_sales(data=None):
    if data is None:
        data = _load_sold_publication()
    coins = data.get('coins')
    return coins if isinstance(coins, dict) else {}


def _load_sold_publication():
    for candidate in (
        'manual_ebay_sales.json',
        '/var/task/manual_ebay_sales.json',
        os.path.join(os.path.dirname(__file__), '..', 'manual_ebay_sales.json'),
    ):
        try:
            with open(candidate, 'r', encoding='utf-8') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except Exception:
            continue
    return {}


_ASKING_ESTIMATES = None


def _get_asking_estimates():
    """Live fixed-price ask figures per product, or {} when unavailable.

    Written by scripts/refresh_asking_estimates.py. A missing or malformed
    file must never break /api/prices: the card simply falls back to sold
    evidence, which is the behaviour before this file existed.
    """
    global _ASKING_ESTIMATES
    if _ASKING_ESTIMATES is None:
        estimates = {}
        for candidate in (
            'asking_estimates.json',
            '/var/task/asking_estimates.json',
            os.path.join(os.path.dirname(__file__), '..', 'asking_estimates.json'),
        ):
            try:
                with open(candidate, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                products = data.get('products') if isinstance(data, dict) else None
                estimates = products if isinstance(products, dict) else {}
                break
            except Exception:
                continue
        _ASKING_ESTIMATES = estimates
    return _ASKING_ESTIMATES


def _load_manual():
    # Vercel deploys from the project root, but the working directory at
    # function runtime is the project root too — try both paths.
    for candidate in ('retailer_prices.json', '/var/task/retailer_prices.json', os.path.join(os.path.dirname(__file__), '..', 'retailer_prices.json')):
        try:
            with open(candidate, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            continue
    return {}


def _has_value(value):
    return value not in (None, '', 0, [], {})


def _usable_ebay(data):
    if not isinstance(data, dict) or data.get('error'):
        return False
    return any(_has_value(data.get(key)) for key in (
        'average_price', 'median_price', 'products', 'historical_products', 'results',
    ))


def _usable_coinxchange(data):
    return isinstance(data, dict) and isinstance(data.get('products'), list) and bool(data.get('fetchedAt'))


DEFAULT_EPN_CAMPAIGN_ID = '5339153744'
DEFAULT_EPN_CUSTOM_ID   = '5339153744'

def _affiliate_url(raw_url, coin_id='', source='ebay'):
    """Serverless mirror of server.affiliate_url (same params, same guards).

    Reads EPN_CAMPAIGN_ID live from the environment so Vercel config and
    tests take effect without a module reload. Defaults to verified campaign
    ID 5339153744 and Custom ID 5339153744 so outbound affiliate tracking is active.
    """
    campaign = os.environ.get('EPN_CAMPAIGN_ID')
    if campaign is None:
        campaign = DEFAULT_EPN_CAMPAIGN_ID
    if not raw_url or not raw_url.startswith('https://www.ebay.com.au'):
        return raw_url
    if not campaign:
        return raw_url
    custom_id = os.environ.get('EPN_CUSTOM_ID')
    if custom_id is None:
        custom_id = DEFAULT_EPN_CUSTOM_ID
    if 'campid=' in raw_url or 'mkevt=' in raw_url:
        if 'customid=blueycoin' in raw_url:
            raw_url = re.sub(r'customid=blueycoin[a-zA-Z0-9_-]*', f'customid={custom_id}', raw_url)
        if 'mkcid=1' not in raw_url:
            sep = '&' if '?' in raw_url else '?'
            return f"{raw_url}{sep}mkcid=1"
        return raw_url
    separator = '&' if '?' in raw_url else '?'
    return (
        f"{raw_url}{separator}"
        f"mkrid=705-53470-19255-0&siteid=15"
        f"&mkcid=1"
        f"&campid={campaign}"
        f"&customid={custom_id}"
        f"&toolid=10001&mkevt=1"
    )


def _tag_ebay_urls(ebay_data, coin_id):
    """Tag outbound eBay URLs in one served eBay payload (copied, not mutated).

    Covers upstream sold-listing product links and the upstream manual
    search URL (response_url). Non-eBay values pass through untouched.
    """
    if not isinstance(ebay_data, dict):
        return ebay_data
    tagged = dict(ebay_data)
    if isinstance(tagged.get('response_url'), str):
        tagged['response_url'] = _affiliate_url(
            tagged['response_url'], coin_id=coin_id, source='ebay_search')
    products = tagged.get('products')
    if isinstance(products, list):
        tagged_products = []
        for product in products:
            if isinstance(product, dict) and isinstance(product.get('link'), str):
                product = dict(product)
                product['link'] = _affiliate_url(
                    product['link'], coin_id=coin_id, source='ebay_sold')
            tagged_products.append(product)
        tagged['products'] = tagged_products
    history = tagged.get('historical_products')
    if isinstance(history, list):
        tagged['historical_products'] = [
            {**item, 'link': _affiliate_url(item.get('link'), coin_id=coin_id, source='ebay_sold')}
            if isinstance(item, dict) and isinstance(item.get('link'), str) else item
            for item in history
        ]
    return tagged


_TITLE_STOP_WORDS = {
    'a', 'and', 'au', 'australia', 'australian', 'coin', 'coins', 'dollar',
    'dollars', 'for', 'in', 'new', 'of', 'the',
    'unc', 'uncirculated', 'with',
}
_NUMBER_WORDS = {
    'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
    'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
    'twenty': 20, 'fifty': 50,
}
_NAMED_VARIANT_TOKENS = {
    'bingo', 'muffin', 'muffinsocks', 'socks', 'stripe', 'stripes', 'trixie',
    'nana', 'rad', 'frisky', 'friend', 'friends', 'mum', 'dad', 'family',
    'granny', 'grannies', 'rain', 'camping', 'cricket', 'sleepytime', 'sleeptime', 'heelers',
    'sleepy', 'baby', 'race',
}
_NAME_FAMILIES = (
    {'muffin', 'muffinsocks', 'socks'}, {'stripe', 'stripes', 'trixie', 'nana'},
    {'rad', 'frisky'}, {'friend', 'friends'}, {'mum', 'dad'},
    {'granny', 'grannies'}, {'sleepytime', 'sleepy', 'sleeptime'}, {'baby', 'race'},
)
_BUNDLE_TOKENS = {
    'set', 'sets', 'folder', 'folders', 'tube', 'tubes', 'bundle', 'bundles',
    'collection', 'collections', 'bag', 'bags', 'roll', 'rolls', 'lot', 'lots',
    'bulk', 'case', 'album', 'albums', 'pack', 'packs', 'pair', 'pairs',
}
# All spellings of the colour finish mean the same coin, so they are matched as
# one family: a US-spelled title is neither rejected as an unrequested variant
# nor required to repeat the exact spelling used by the query.
_COLOUR_TOKENS = frozenset({'coloured', 'colored', 'colour', 'color'})
# A colour query that also names a metal or a postal/proof packaging already
# constrains the product; those titles routinely omit "coloured", so the finish
# is not required to be repeated there.
_COLOUR_IMPLIED_TOKENS = frozenset({'silver', 'proof', 'pnc', 'postal', 'privy'})


def _sold_timestamp(value):
    if not value:
        return None
    for fmt in ('%d %b %Y', '%d %B %Y', '%b %d, %Y', '%B %d, %Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(str(value).strip(), fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    return None


def _title_tokens(value):
    return set(re.findall(r'[a-z0-9]+', str(value or '').lower()))


def _expected_quantity(keywords):
    words = re.findall(r'\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty)\s*(?:-|\s)?\s*(?:coin|coins|piece|pieces|pcs)\b', str(keywords or '').lower())
    if not words:
        return 1
    value = words[-1]
    return int(value) if value.isdigit() else _NUMBER_WORDS[value]


def _product_quantity(title):
    text = str(title or '').lower()
    # "2x2" is the standard coin-flip holder size, not a quantity: a single
    # coin sold "in a 2x2" is one coin. Strip the holder notation before
    # reading quantities, or single coins never reach a product's estimate.
    text = re.sub(r'\b2\s*[x×]\s*2\b', ' ', text)
    if re.search(r'\bpairs?\b', text):
        return 2
    if re.search(r'\bboth\b', text) and 'bluey' in text and 'bingo' in text:
        return 2
    match = re.search(r'\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty)\s*(?:-|\s)?\s*(?:coin|coins|piece|pieces|pcs)\b', text)
    if match:
        value = match.group(1)
        return int(value) if value.isdigit() else _NUMBER_WORDS[value]
    match = re.search(r'\b(?:bag|roll|pack)\s+of\s+(\d+)\b', text)
    if match:
        return int(match.group(1))
    # "2x 2026" and "4x $2" are lots. The decimal guard keeps a stamp price
    # like "$1.50 x 12" from being read as fifty of something.
    match = re.search(r'(?<![\d.])(\d+)\s*[x×]\s*(?=\$?\s*\d|one|two|three)', text)
    if match:
        return int(match.group(1))
    # "4xUNC" has no space before the word.
    match = re.search(r'(?<![\d.])(\d+)\s*[x×](?=[a-z])', text)
    if match:
        return int(match.group(1))
    return 1


def _product_matches_coin(product, coin, now=None, max_age_days=90, require_colour=False):
    """Conservative sold-record gate: date, identity tokens and product quantity.

    ``require_colour`` is set only by the live-listing gate. Sold records keep
    their existing matching so a deployed change cannot silently move a
    published median; tightening the sold side is a separate, measured change.
    """
    now = time.time() if now is None else now
    title = str(product.get('title') or '')
    sold_at = _sold_timestamp(product.get('date_sold'))
    age = None if sold_at is None else now - sold_at
    if not title or age is None or age < 0:
        return False
    if max_age_days is not None and age > max_age_days * 24 * 3600:
        return False

    query = str(coin.get('ebay_kw') or '')
    query_tokens = _title_tokens(query)
    title_tokens = _title_tokens(title)
    years = {token for token in query_tokens if re.fullmatch(r'20\d{2}', token)}
    if years and not years.issubset(title_tokens):
        return False

    # Bundles and sets are distinct products unless the query itself asks for one.
    if (title_tokens & _BUNDLE_TOKENS) - query_tokens:
        return False

    for variant in {'proof', 'silver', 'privy', 'postal', 'pnc', 'card', 'sealed', 'unopened', 'opened', 'special'}:
        if variant in title_tokens and variant not in query_tokens:
            return False
    if require_colour:
        # Colour is a distinguishing finish, not a decoration: a plain coin's
        # title may not claim it...
        if title_tokens & _COLOUR_TOKENS and not query_tokens & _COLOUR_TOKENS:
            return False
    else:
        # Sold records keep the exact pre-existing gate, so this change cannot
        # move a published median by itself.
        for variant in ('coloured', 'colored'):
            if variant in title_tokens and variant not in query_tokens:
                return False
    # ...and the formats the query asks for must be present in the title.
    for group in (('proof',), ('silver',), ('privy', 'privymark'), ('pnc', 'postal'), ('maxicard',), ('sealed', 'unopened'), ('special',)):
        if set(group) & query_tokens and not set(group) & title_tokens:
            return False
    # A coloured product must be matched by a title that actually says so.
    # Without this a plain "Bluey Dollarbuck" title also matches the coloured
    # Bluey, Heelers and Grannies cards, so every plain snapshot looks ambiguous.
    if (require_colour and query_tokens & _COLOUR_TOKENS
            and not query_tokens & _COLOUR_IMPLIED_TOKENS
            and not title_tokens & _COLOUR_TOKENS):
        return False
    diff = (title_tokens & _NAMED_VARIANT_TOKENS) - (query_tokens & _NAMED_VARIANT_TOKENS)
    unrequested_names = {t for t in diff if not any(t in fam and (fam & query_tokens) for fam in _NAME_FAMILIES)}
    if unrequested_names:
        return False

    identity = query_tokens - _TITLE_STOP_WORDS - years - {'1', '2'}
    # Permit common spelling of Sleepytime as two words while still requiring
    # the distinctive product concept to be present.
    if 'sleepytime' in identity and {'sleepy', 'time'}.issubset(title_tokens):
        title_tokens.add('sleepytime')
    hits = len(identity & title_tokens)
    if hits < min(2, len(identity)):
        return False

    expected = _expected_quantity(query)
    if _product_quantity(title) != expected:
        return False
    return True


def _product_matches_live_listing(title, coin, now=None):
    """Strict live tracker gate shared by discovery and the ledger checker."""
    title = str(title or '')
    if not title or not isinstance(coin, dict):
        return False
    query = str(coin.get('ebay_kw') or '')
    expected = _expected_quantity(query)
    for pattern in (
        r'(?i)\b(\d+)\s*[x×]',
        r'(?i)\b(\d+)\s*(?:individual\s+)?coins?\b',
    ):
        match = re.search(pattern, title)
        if match and int(match.group(1)) != expected:
            return False
    tokens = _title_tokens(title)
    query_tokens = _title_tokens(query)
    # Stamp-and-pin covers and maxicards are distinct from loose coins and PNCs.
    if 'pin' in tokens and 'pin' not in query_tokens:
        return False
    if 'maxicard' in tokens and 'maxicard' not in query_tokens:
        return False
    if (tokens & {'graded', 'pcgs', 'ngc', 'pmg'}) - query_tokens:
        return False
    # A Bluey and Bingo lot cannot be attached to either single-coin product.
    if ({'bluey', 'bingo'} <= tokens and
            re.search(r'(?i)\b(?:bluey\s*(?:\+|&|and)\s*bingo|bingo\s*(?:\+|&|and)\s*bluey)\b', title)):
        return False
    live_coin = dict(coin)
    live_coin['ebay_kw'] = re.sub(r'(?i)\btill\b', '', query).strip()
    normalized_title = re.sub(r'(?i)\bdollarbucks\b', 'Dollarbuck', title)
    now = time.time() if now is None else now
    as_of = datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%d')
    return _product_matches_coin(
        {'title': normalized_title, 'date_sold': as_of}, live_coin,
        now=now, max_age_days=None, require_colour=True)


def _price_domain_bounds(coin):
    """Permissible market price envelope (min_aud, max_aud) for coin type."""
    if not isinstance(coin, dict):
        return (1.0, 500.0)
    cid = coin.get('id', '')
    kw = (coin.get('ebay_kw') or coin.get('search') or '').lower()
    if 'till' in kw or cid in ('s1_bluey', 's1_bingo', 's3_till_bluey', 's3_till_bingo'):
        return (1.0, 60.0)
    if 'silver' in kw or 'prestige' in kw or cid in (
        's1_proof_silver', 's1_impressions_pnc_silver', 's2_xmas_silv', 's3_proof_silv', 's4_cricket_proof'
    ):
        return (50.0, 3000.0)
    if 'proof' in kw or 'insert' in kw or cid in (
        's1_proof_coloured', 's3_proof_ab', 's1_coloured_insert_variant', 's3_sleepytime_insert'
    ):
        return (20.0, 800.0)
    if any(t in kw for t in ('folder', 'tube', 'set', 'collection', 'pack')):
        return (15.0, 600.0)
    if 'pnc' in kw or 'postal' in kw or 'pin' in kw:
        return (8.0, 450.0)
    return (5.0, 300.0)


def _filter_price_outliers(products, coin=None):
    """Filter out statistical and domain outliers from a list of normalized products."""
    if not products:
        return [], []
    min_bound, max_bound = _price_domain_bounds(coin or {})
    domain_valid = []
    outliers = []
    for p in products:
        price = p.get('sale_price')
        if price is None:
            price = p.get('price')
        try:
            val = float(price)
        except (TypeError, ValueError):
            outliers.append(p)
            continue
        if min_bound <= val <= max_bound:
            domain_valid.append(p)
        else:
            outliers.append(p)

    if len(domain_valid) < 3:
        return domain_valid, outliers

    sorted_products = sorted(domain_valid, key=lambda x: float(x.get('sale_price') or x.get('price') or 0))
    prices = [float(p.get('sale_price') or p.get('price')) for p in sorted_products]
    n = len(prices)
    q1 = prices[n // 4]
    q3 = prices[(3 * n) // 4]
    iqr = q3 - q1
    mid = n // 2
    med = prices[mid] if n % 2 else (prices[mid - 1] + prices[mid]) / 2.0

    if iqr > 0.05 * med:
        stat_lower = max(0.0, q1 - 2.0 * iqr)
        stat_upper = q3 + 2.0 * iqr
    else:
        stat_lower = med * 0.3
        stat_upper = med * 3.0

    stat_lower = max(stat_lower, med * 0.3)
    stat_upper = min(stat_upper, med * 3.5)

    final_valid = []
    for p in domain_valid:
        val = float(p.get('sale_price') or p.get('price'))
        if stat_lower <= val <= stat_upper:
            final_valid.append(p)
        else:
            outliers.append(p)

    return final_valid, outliers


# Explicit ordinary-coin disclaimers seen in reviewed CSV titles. A row carrying
# one of these is an uncoloured circulation coin, never a finish product.
_NON_COLOUR_DISCLAIMERS = (
    'non-colour', 'non-coloured', 'noncolor', 'non-colored',
    'not coloured', 'not colored', 'uncoloured', 'uncolored',
)

# Product queries that describe a finish (privy/coloured/proof/silver/PNC)
# rather than an ordinary circulation coin.
_FINISH_FORMAT_TOKENS = ('privy', 'coloured', 'colored', 'proof', 'silver', 'pnc')


def _reviewed_format_mismatch(title, coin):
    """True when a reviewed row's title disclaims the product's finish.

    Reviewed CSV rows keep the reviewer's catalog mapping without the strict
    title matcher, so an explicit "Non-Colour" disclaimer in the title is the
    only thing stopping an ordinary coin from entering a privy/coloured/proof
    product median. Hold such rows deterministically instead of relying on the
    IQR band to catch them by luck. The IQR filter itself is unchanged.
    """
    query = (coin.get('ebay_kw') or coin.get('search') or '').lower()
    if not any(token in query for token in _FINISH_FORMAT_TOKENS):
        return False
    text = str(title or '').lower()
    return any(disclaimer in text for disclaimer in _NON_COLOUR_DISCLAIMERS)


_PUBLICATION_HOLDS = None


def _get_publication_holds():
    """IDs in publication_holds.json, held from every projection path."""
    global _PUBLICATION_HOLDS
    if _PUBLICATION_HOLDS is None:
        holds = {}
        for candidate in (
            'publication_holds.json',
            '/var/task/publication_holds.json',
            os.path.join(os.path.dirname(__file__), '..', 'publication_holds.json'),
        ):
            try:
                with open(candidate, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                raw = data.get('holds') if isinstance(data, dict) else None
                holds = dict(raw) if isinstance(raw, dict) else {}
                break
            except Exception:
                continue
        _PUBLICATION_HOLDS = holds
    return _PUBLICATION_HOLDS


def _sale_ids(product):
    link = product.get('link') or product.get('url') or ''
    ebay_id = re.search(r'/itm/(?:[^/?#]+/)?([0-9]{12})(?:[/?#]|$)', str(link))
    ids = {str(product.get('listing_id') or ''), str(product.get('item_id') or '')}
    if ebay_id:
        ids.add(ebay_id.group(1))
    ids.discard('')
    return ids


def _published_ledger_row(product):
    return (product.get('source_type') == 'melbourne_confirmed_ledger'
            and product.get('record_status') == 'AutoApproved')


def _sold_postage(product):
    for key in ('shipping_price', 'postage'):
        try:
            amount = float(str(product.get(key)).strip().removeprefix('A$').removeprefix('$').replace(',', ''))
        except ValueError:
            continue
        if math.isfinite(amount) and amount >= 0:
            return amount
    return None


# ── SOLD EVIDENCE: POSTAGE, DEDUPE, CONFIGURATION, ESTIMATE ──────────────────
# A pasted sale row used to carry shipping_price 0 together with a reason
# saying postage was excluded. That is a fabricated free-postage figure: an
# unstated postage is unknown, not zero. Every row now states postage only when
# the sale itself said so, and the public payload keeps delivered_price null in
# step so the client renders its dagger marker instead of an inflated total.
_FREE_POSTAGE_RE = re.compile(
    r'\bfree\s+(?:exp(?:ress)?|post(?:age)?|ship(?:ping)?|deliv(?:ery)?)\b'
    r'|\bpostage\s+included\b|\bincludes\s+postage\b', re.IGNORECASE)
_EXCLUDES_POSTAGE_RE = re.compile(
    r'\bexclud(?:es|ing|ed)?\s+postage\b|\bpostage\s+(?:excluded|extra|not\s+included)\b'
    r'|\bplus\s+postage\b|\bnot\s+includ(?:ed|ing)\s+postage\b', re.IGNORECASE)


def _postage_was_stated(product):
    """True only when this sale itself said what postage was.

    Ledger rows are evidence-checked by scripts/publish_sold.verified_postage,
    so a ledger 0 is a stated zero. A pasted row is stated only when its own
    text says free postage (or explicitly includes it).
    """
    if _published_ledger_row(product):
        return True
    text = ' '.join(str(product.get(key) or '') for key in
                    ('title', 'price_basis', 'import_source'))
    if _EXCLUDES_POSTAGE_RE.search(text):
        return False
    return bool(_FREE_POSTAGE_RE.search(text))


def _postage_amount(product):
    """Stated postage, or None when the sale did not state one."""
    amount = _sold_postage(product)
    if amount == 0 and not _postage_was_stated(product):
        return None
    return amount


_SALE_TITLE_NOISE = re.compile(r'\s+')


def _normal_sale_title(value):
    text = str(value or '').lower()
    text = re.sub(r'[^a-z0-9]+', ' ', text)
    return _SALE_TITLE_NOISE.sub(' ', text).strip()


def _sale_day(product):
    stamp = _sold_timestamp(product.get('date_sold') or product.get('sold_date'))
    if stamp is None:
        return None
    return datetime.fromtimestamp(stamp, timezone.utc).date().isoformat()


def _sale_price_value(product):
    try:
        return round(float(str(product.get('sale_price', product.get('price'))).replace('$', '').replace(',', '').strip()), 2)
    except (TypeError, ValueError):
        return None


def _sale_identity(product):
    """The sale this row describes, independent of the row that carries it.

    Same listing id is the same sale; otherwise the same normalised title,
    sale price and sale date is the same sale. Pasted rows carry no listing id,
    so the second rule is what pairs them with their ledger twin.
    """
    title = _normal_sale_title(product.get('title'))
    price = _sale_price_value(product)
    day = _sale_day(product)
    if not title or price is None or day is None:
        return None
    return (title, price, day)


def _sale_dedupe_key(product):
    identity = _sale_identity(product)
    if identity is None:
        ids = _sale_ids(product)
        return ('ids',) + tuple(sorted(ids)) if ids else None
    return identity


def _prefer_sale_row(current, candidate):
    """Choose which of two copies of one sale is kept: the ledger row wins."""
    current_ledger = _published_ledger_row(current)
    candidate_ledger = _published_ledger_row(candidate)
    if candidate_ledger != current_ledger:
        return candidate if candidate_ledger else current
    current_postage = current.get('shipping_price')
    candidate_postage = candidate.get('shipping_price')
    if (candidate_postage is not None) != (current_postage is not None):
        return candidate if candidate_postage is not None else current
    return current


def _merge_sale_rows(keep, others):
    """Fill gaps on the kept row from the copies being dropped."""
    merged = dict(keep)
    if not _sale_ids(merged):
        for other in others:
            if _sale_ids(other):
                merged['listing_id'] = other.get('listing_id') or merged.get('listing_id')
                merged['link'] = other.get('link') or merged.get('link')
                break
    if _postage_amount(merged) is None:
        for other in others:
            amount = _postage_amount(other)
            if amount is not None:
                merged['shipping_price'] = amount
                price = _sale_price_value(merged)
                if price is not None:
                    merged['delivered_price'] = round(price + amount, 2)
                break
    if not merged.get('link'):
        for other in others:
            if other.get('link'):
                merged['link'] = other['link']
                break
    return merged


def _dedupe_sales(rows):
    """One row per real sale, ledger copy kept, gaps filled from the duplicate.

    Returns (rows, dropped) where dropped counts the rows collapsed away.
    """
    groups = {}
    order = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = _sale_dedupe_key(row)
        if key is None:
            order.append((None, [row]))
            continue
        if key not in groups:
            groups[key] = []
            order.append((key, groups[key]))
        groups[key].append(row)
    out = []
    dropped = 0
    for key, members in order:
        if key is None:
            out.extend(members)
            continue
        keep = members[0]
        for candidate in members[1:]:
            keep = _prefer_sale_row(keep, candidate)
        others = [row for row in members if row is not keep]
        dropped += len(others)
        out.append(_merge_sale_rows(keep, others))
    return out, dropped


def _normalise_sale_row(product):
    """One published row with postage stated only when the sale stated it."""
    postage = _postage_amount(product)
    if postage == _sold_postage(product):
        return product
    row = dict(product)
    row['shipping_price'] = None
    row.pop('delivered_price', None)
    reason = str(row.get('record_reason') or '')
    if reason:
        row['record_reason'] = _EXCLUDES_POSTAGE_RE.sub(
            'postage not stated in the sold listing', reason)
    return row


_PACKAGING_CHASE_RE = re.compile(r'\bchase\b|\bsleepy\s?time\b|\bsleeptime\b', re.IGNORECASE)
_PACKAGING_OPENED_RE = re.compile(r'\bopened\b|\bopen\s+tube\b|\bunsealed\b', re.IGNORECASE)


def _sold_configuration(product):
    """(packaging, coins) read from a sold listing's own title.

    A folder/tube sale that never says "opened" describes the factory-sealed
    product: sellers only mention the state when it is not sealed.
    """
    title = str(product.get('title') or '')
    if _PACKAGING_CHASE_RE.search(title):
        packaging = 'chase'
    elif _PACKAGING_OPENED_RE.search(title):
        packaging = 'opened'
    else:
        packaging = 'sealed'
    return packaging, _product_quantity(title)


# A sale of the plain 5-coin tube and folder states the five coins and adds
# nothing else. "+2 till coins", "= 7", "2x coloured" are different products:
# they are the set of $2 till coins bundled with the folder, and they sell for
# more than the folder's own five coins.
_FIVE_COIN_RE = re.compile(
    r'\b5[\s-]*(?:coin|coins|piece|pieces)\b|\bfive[\s-]*(?:coin|coins|piece|pieces)\b'
    r'|\b5\s*[x×]\s*(?:\$?\d|coin)', re.IGNORECASE)
_EXTRA_COIN_RE = re.compile(
    r'\btill\b|\b(?:2|two)\s*[x×*]\s*(?:\$?\d|colou?red)|\+\s*2\b|=\s*7\b'
    r'|\b7[\s-]*coins?\b|\bseven[\s-]*coins?\b', re.IGNORECASE)


# The catalogue product each card prices, expressed as the sale configuration
# it must be priced from. A sale that does not match stays visible in the sold
# history, but it never sets that product's estimate.
_EXPECTED_CONFIGURATION = {
    's3_folder':        {'mode': 'plain5', 'packaging': 'sealed'},
    's3_folder_opened': {'mode': 'plain5', 'packaging': 'opened'},
    's3_folder_chase':  {'mode': 'chase'},
    's3_till_bluey':    {'mode': 'single'},
    's3_till_bingo':    {'mode': 'single'},
    's1_bluey':         {'mode': 'single'},
    's1_bingo':         {'mode': 'single'},
    's4_cricket_proof': {'mode': 'single'},
}


def _plain_five_coin(title):
    return bool(_FIVE_COIN_RE.search(title)) and not _EXTRA_COIN_RE.search(title)


def _like_for_like(product, coin):
    """True when this sale is the same configuration as the catalogue product."""
    expected = _EXPECTED_CONFIGURATION.get(coin.get('id') if isinstance(coin, dict) else None)
    if not expected:
        return True
    title = str(product.get('title') or '')
    mode = expected['mode']
    if mode == 'plain5':
        packaging = _sold_configuration(product)[0]
        return packaging == expected['packaging'] and _plain_five_coin(title)
    if mode == 'chase':
        # The chase page prices the chase collection itself; the market sells
        # it complete with the folder's till coins, so only the chase coin and
        # the folder have to match.
        return bool(_PACKAGING_CHASE_RE.search(title))
    return _product_quantity(title) == 1


def _same_packaging(product, coin):
    expected = _EXPECTED_CONFIGURATION.get(coin.get('id') if isinstance(coin, dict) else None)
    if not expected or 'packaging' not in expected:
        return True
    return _sold_configuration(product)[0] == expected['packaging']


def _median_of(values):
    ordered = sorted(values)
    if not ordered:
        return None
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2.0


# Recent evidence wins: a monthly window is used when it holds enough sales,
# otherwise the quarter. A falling market must not be hidden by launch prices.
ESTIMATE_RECENT_DAYS = 30
ESTIMATE_RECENT_MIN_SALES = 5
ESTIMATE_WINDOW_DAYS = 90
ESTIMATE_DISPLAY_CAP = 20


def _sale_value(product):
    if product.get('delivered_price') is not None:
        return product['delivered_price']
    return product.get('sale_price')


def _estimate_from_sales(products, coin, now=None):
    """The estimate the card shows, with the evidence behind it.

    Median of deduped, like-for-like, postage-aware sales: the trailing 30 days
    when they hold at least ESTIMATE_RECENT_MIN_SALES sales, otherwise the
    trailing 90 days. The figure can never exceed the highest price shown in
    the card's own sold list.
    """
    now = time.time() if now is None else now
    eligible = []
    for product in products:
        if product.get('value_eligible') is False:
            continue
        value = _sale_value(product)
        if value is None:
            continue
        stamp = _sold_timestamp(product.get('date_sold'))
        if stamp is None:
            continue
        eligible.append((stamp, product))
    if not eligible:
        return None
    like_for_like = [(stamp, product) for stamp, product in eligible
                     if _like_for_like(product, coin)]
    if like_for_like:
        pool, scope = like_for_like, 'like-for-like'
    else:
        # Never invent a figure from nothing: widen to the same packaging state
        # first, then to every eligible sale, and say which one was used.
        same_packaging = [(stamp, product) for stamp, product in eligible
                          if _same_packaging(product, coin)]
        pool, scope = (same_packaging, 'same-packaging') if same_packaging else (eligible, 'all-sales')
    day = 24 * 3600
    recent = [(stamp, product) for stamp, product in pool
              if 0 <= now - stamp <= ESTIMATE_RECENT_DAYS * day]
    window = [(stamp, product) for stamp, product in pool
              if 0 <= now - stamp <= ESTIMATE_WINDOW_DAYS * day]
    if len(recent) >= ESTIMATE_RECENT_MIN_SALES:
        chosen, basis = recent, ESTIMATE_RECENT_DAYS
    else:
        chosen, basis = window, ESTIMATE_WINDOW_DAYS
    if not chosen:
        return None
    value = _median_of([_sale_value(product) for _, product in chosen])
    shown = sorted(eligible, key=lambda item: item[0], reverse=True)[:ESTIMATE_DISPLAY_CAP]
    shown_max = max((_sale_value(product) for _, product in shown), default=None)
    if shown_max is not None:
        value = min(value, shown_max)
    if value is None:
        return None
    recent_values = [_sale_value(product) for _, product in recent]
    window_values = [_sale_value(product) for _, product in window]
    return {
        'value': round(value, 2),
        'basis_days': basis,
        'basis_sales': len(chosen),
        'basis_scope': scope,
        'like_for_like': bool(like_for_like),
        'recent_days': ESTIMATE_RECENT_DAYS,
        'recent_sales': len(recent),
        'recent_median': round(_median_of(recent_values), 2) if recent_values else None,
        'window_days': ESTIMATE_WINDOW_DAYS,
        'window_sales': len(window),
        'window_median': round(_median_of(window_values), 2) if window_values else None,
    }


def _quality_filter_ebay(data, coin, now=None, suppressed_ids=(), ledger_ids=()):
    """Keep older matched sales as history; use only recent sales for current stats. Stats use delivered totals (sale_price + shipping)."""
    if not isinstance(data, dict):
        return data
    now = time.time() if now is None else now
    current_products = []
    historical_products = []
    # Prefer the current product snapshot when one item ID appears in both
    # current and historical data; a refreshed sale can supersede a stale copy.
    # Duplicates are resolved after normalisation by _dedupe_sales, which keeps
    # the ledger copy and carries across any postage only the pasted copy held.
    inputs = list(data.get('products') or []) + list(data.get('historical_products') or [])
    for product in inputs:
        if not isinstance(product, dict):
            continue
        # Publication holds outrank every projection path: a held row is
        # excluded from products, medians and history alike. It stays in
        # the committed file and Melbourne evidence as the durable record.
        ids = _sale_ids(product)
        if ids.intersection(_get_publication_holds()) or ids.intersection(suppressed_ids):
            continue
        if ids.intersection(ledger_ids) and not _published_ledger_row(product):
            continue
        # The CSV importer accepts only rows James has marked Retained and
        # keeps their explicit catalog ID. Preserve that reviewed mapping even
        # when the strict API title matcher rejects a legitimate packaging or
        # product-name variant; the checks below still enforce date, currency,
        # positive price, duplicate and 90-day rules.
        reviewed_csv_match = (
            product.get('coin_id') == coin.get('id')
            and (
                (product.get('source_type')
                 in {'user_imported_csv', 'user_pasted_search'}
                 and product.get('record_status') == 'Retained')
                or _published_ledger_row(product)
            )
        )
        if reviewed_csv_match:
            sold_at = _sold_timestamp(product.get('date_sold'))
            if not product.get('title') or sold_at is None or sold_at > now:
                continue
            if _reviewed_format_mismatch(product.get('title'), coin):
                continue
        elif not _product_matches_coin(product, coin, now=now, max_age_days=None):
            continue
        currency = str(product.get('currency') or '').strip().lower()
        if currency not in {'au', 'aud', 'a$'}:
            continue
        try:
            sale_price = float(str(product.get('sale_price')).replace('$', '').replace(',', '').strip())
        except (TypeError, ValueError):
            continue
        if not math.isfinite(sale_price) or sale_price <= 0:
            continue
        postage = _postage_amount(product)
        normalized = {**product, 'sale_price': sale_price, 'shipping_price': postage,
                      'delivered_price': round(sale_price + postage, 2) if postage is not None else None}
        if postage is None and product.get('shipping_price') == 0:
            # Unstated postage is unknown, never zero: the client shows its
            # dagger marker off a null shipped price.
            normalized['shipping_price'] = None
            normalized['delivered_price'] = None
        age = now - (_sold_timestamp(product.get('date_sold')) or now)
        (current_products if age <= 90 * 24 * 3600 else historical_products).append(normalized)
    current_products, _ = _dedupe_sales(current_products)
    # A sale that appears in both the current and the historical snapshot is
    # one sale: the current copy wins and the stale copy is dropped.
    current_keys = {key for key in (_sale_dedupe_key(row) for row in current_products)
                    if key is not None}
    current_ids = set()
    for row in current_products:
        current_ids |= _sale_ids(row)
    historical_products = [
        row for row in historical_products
        if _sale_dedupe_key(row) not in current_keys
        and not (_sale_ids(row) & current_ids)]
    historical_products, _ = _dedupe_sales(historical_products)
    current_products.sort(key=lambda p: _sold_timestamp(p.get('date_sold')) or 0, reverse=True)
    historical_products.sort(key=lambda p: _sold_timestamp(p.get('date_sold')) or 0, reverse=True)
    valid_current, current_outliers = _filter_price_outliers(current_products, coin)
    valid_historical, historical_outliers = _filter_price_outliers(historical_products, coin)
    # Reviewer recent-only rows stay visible in Recent Sales but never
    # feed Market Value stats; only value-eligible sales set medians.
    market_products = [p for p in current_products if p.get('value_eligible', True) is not False]
    valid_market = valid_current
    if len(market_products) != len(current_products):
        valid_market, _ = _filter_price_outliers(market_products, coin)
    prices = [p['delivered_price'] if p['delivered_price'] is not None else p['sale_price']
              for p in valid_market]
    # The estimate is the like-for-like median of recent evidence; min/max and
    # average keep describing every current sale the card displays.
    estimate = _estimate_from_sales(valid_market, coin, now=now)
    result = dict(data)
    result['products'] = valid_current
    result['outliers'] = current_outliers
    result['historical_products'] = valid_historical
    result['historical_outliers'] = historical_outliers
    result['historical_count'] = len(valid_historical)
    result['raw_results'] = data.get('total_results', data.get('results'))
    result['results'] = result['total_results'] = len(valid_current)
    result['matched_results'] = len(valid_current)
    result['estimate'] = estimate
    if prices:
        ordered = sorted(prices)
        mid = len(ordered) // 2
        median = ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2
        result.update({
            'average_price': round(sum(prices) / len(prices), 2),
            'median_price': round(estimate['value'], 2) if estimate else round(median, 2),
            'min_price': min(prices),
            'max_price': max(prices),
        })
    else:
        for key in ('average_price', 'median_price', 'min_price', 'max_price'):
            result[key] = None
    return result


def _quality_filter_coinxchange(data, coin, now=None):
    """Normalize CoinXchange sold rows and reuse the strict sold-record gate."""
    if not isinstance(data, dict):
        return None
    fetched_at = data.get('fetchedAt')
    if not fetched_at:
        return None
    raw = list(data.get('products', data.get('listings', [])) or []) + list(data.get('historical_products') or [])
    normalized = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        normalized.append({
            **item,
            'title': item.get('title'),
            'sale_price': item.get('sale_price', item.get('price')),
            # Parser accepts only CoinXchange's explicit AU $ price label.
            'currency': item.get('currency') or 'AUD',
            'date_sold': item.get('date_sold', item.get('sold_date')),
        })
    filtered = _quality_filter_ebay({'products': normalized}, coin, now=now)
    products = filtered['products']
    prices = [p['delivered_price'] if p['delivered_price'] is not None else p['sale_price']
              for p in products]
    ordered = sorted(prices)
    mid = len(ordered) // 2
    median = ordered[mid] if len(ordered) % 2 else (
        (ordered[mid - 1] + ordered[mid]) / 2 if ordered else None)
    def _row(p):
        return {
            'price': p['sale_price'],
            'title': p.get('title'),
            'url': p.get('url'),
            'sold_date': p.get('date_sold'),
            'postage': p['shipping_price'],
            'delivered_price': p['delivered_price'],
            'currency': 'AUD',
        }
    listings = [_row(p) for p in products]
    # Matched sales older than 90 days stay available for the value-trend
    # chart; they never feed the current median above.
    historical = [_row(p) for p in filtered.get('historical_products') or []]
    return {
        'source': 'CoinXchange',
        'currency': 'AUD',
        'fetchedAt': fetched_at,
        'candidate_results': len(raw),
        'matched_results': len(products),
        'results': len(products),
        'count': len(products),
        'products': listings,
        'historical_products': historical,
        'listings': listings[:10],
        'search_url': data.get('search_url'),
        'average_price': round(sum(prices) / len(prices), 2) if prices else None,
        'median_price': round(median, 2) if median is not None else None,
        'min_price': min(prices) if prices else None,
        'max_price': max(prices) if prices else None,
    }


def _tag_manual_ebay(manual_entry, coin_id):
    """Tag the manual eBay search URL in one coin's manual entry (copied)."""
    if not isinstance(manual_entry, dict):
        return manual_entry
    ebay_entry = manual_entry.get('ebay')
    if not isinstance(ebay_entry, dict) or not isinstance(ebay_entry.get('url'), str):
        return manual_entry
    tagged = dict(manual_entry)
    tagged_ebay = dict(ebay_entry)
    tagged_ebay['url'] = _affiliate_url(
        tagged_ebay['url'], coin_id=coin_id, source='ebay_search')
    tagged['ebay'] = tagged_ebay
    return tagged


def _apply_fetched(result, fetched, coin, suppressed_ids=(), ledger_ids=()):
    """Merge only usable upstream data, preserving a durable fallback."""
    if not isinstance(fetched, dict):
        return
    ebay = fetched.get('ebay')
    if _usable_ebay(ebay):
        ebay = dict(ebay)
        ebay['fetchedAt'] = time.time()
        previous = result.get('ebay') or {}
        # A live refresh replaces current summaries but must not erase earlier
        # RapidAPI completed-sale observations that remain useful as history.
        ebay['historical_products'] = list(previous.get('historical_products') or []) + list(previous.get('products') or [])
        result['ebay'] = _quality_filter_ebay(
            ebay, coin, suppressed_ids=suppressed_ids, ledger_ids=ledger_ids)
    coinxchange = _quality_filter_coinxchange(fetched.get('coinxchange'), coin)
    if _usable_coinxchange(coinxchange):
        if not coinxchange.get('fetchedAt'):
            coinxchange['fetchedAt'] = time.time()
        result['coinxchange'] = coinxchange


def _cached_snapshot(coins, base_cache, manual, manual_ebay_sales=None,
                     suppressed_ids=(), ledger_ids=()):
    snapshot = {}
    manual_ebay_sales = manual_ebay_sales or {}
    for coin in coins:
        cid = coin['id']
        cached = base_cache.get(cid, {})
        if not isinstance(cached, dict):
            cached = {}
        cached_ebay = cached.get('ebay') or {}
        if not isinstance(cached_ebay, dict):
            cached_ebay = {}
        imported_ebay = manual_ebay_sales.get(cid) or {}
        if isinstance(imported_ebay, dict) and isinstance(imported_ebay.get('products'), list):
            ebay = {**imported_ebay, **cached_ebay}
            ebay['products'] = (
                list(imported_ebay.get('products') or [])
                + list(cached_ebay.get('products') or [])
            )
            ebay['manual_import'] = imported_ebay.get('import_metadata')
            if imported_ebay.get('response_url'):
                ebay['response_url'] = imported_ebay['response_url']
            fetched_values = []
            for source in (cached_ebay, imported_ebay):
                try:
                    fetched_values.append(float(source.get('fetchedAt')))
                except (TypeError, ValueError):
                    continue
            if fetched_values:
                ebay['fetchedAt'] = max(fetched_values)
            else:
                # An imported sale is itself evidence: date the snapshot from the
                # newest imported record so the page treats it as a real fetch.
                stamps = [_sold_timestamp(p.get('date_sold')) for p in imported_ebay['products']]
                stamps = [s for s in stamps if s]
                if stamps:
                    ebay['fetchedAt'] = max(stamps)
        else:
            ebay = cached_ebay
        ebay = _quality_filter_ebay(
            ebay, coin, suppressed_ids=suppressed_ids, ledger_ids=ledger_ids)
        coinxchange = _quality_filter_coinxchange(cached.get('coinxchange'), coin)
        manual_entry = manual.get(cid)
        if not isinstance(manual_entry, dict):
            manual_entry = {}
        if not isinstance((manual_entry.get('ebay') or {}).get('url'), str):
            live_search = 'https://www.ebay.com.au/sch/i.html?' + urllib.parse.urlencode({
                '_nkw': coin.get('ebay_kw', coin.get('search', 'Bluey coin')),
                'LH_BIN': '1',
                '_sop': '15',
            })
            manual_entry = {
                **manual_entry,
                'ebay': {'price': None, 'available': True, 'url': live_search},
            }
        snapshot[cid] = {
            'ebay': _tag_ebay_urls(ebay, cid),
            'coinxchange': coinxchange,
            'manual': _tag_manual_ebay(manual_entry, cid),
        }
    return snapshot


def _rapidapi_refresh_ids(coins):
    """Choose one bounded batch per cache window for explicit live refresh."""
    if not (RAPIDAPI_KEY and RAPIDAPI_LIVE_REFRESH and RAPIDAPI_REFRESH_LIMIT):
        return set()
    if not coins:
        return set()
    batch_size = RAPIDAPI_REFRESH_LIMIT
    batch_count = (len(coins) + batch_size - 1) // batch_size
    batch = int(time.time() // CACHE_TTL) % batch_count
    start = batch * batch_size
    return {
        coins[index]['id']
        for index in range(start, min(start + batch_size, len(coins)))
    }


def _fetch_coin(coin, fetch_ebay=False, fetch_coinxchange=False):
    cid = coin['id']

    # eBay data is opt-in for callers outside the main cache-first path.
    ebay_data = None
    if fetch_ebay and RAPIDAPI_KEY:
        try:
            ebay_data = _fetch_ebay(coin)
        except Exception as e:
            print(f"eBay fetch failed for {cid}: {type(e).__name__}")

    coinxchange_data = None
    if fetch_coinxchange:
        try:
            raw_listings = _scrape_coinxchange_all(coin)
            if raw_listings is not None:
                coinxchange_data = {
                    'products': raw_listings,
                    'fetchedAt': time.time(),
                    'search_url': 'https://www.coinxchange.com.au/buy?' + urllib.parse.urlencode({
                        'search': coin.get('ebay_kw') or coin.get('search') or '',
                    }),
                }
        except Exception as e:
            print(f"CoinXchange fetch failed for {cid}: {type(e).__name__}")
    return {'ebay': ebay_data, 'coinxchange': coinxchange_data}


def _build_payload(coins=None, fetch_coin=None, deadline=None):
    """Return (snapshot, complete) with a durable, cache-first production path.

    A custom fetcher is retained for focused tests and local diagnostics. The
    deployed handler never uses that path: it serves the committed snapshot and
    only performs a bounded, sequential eBay refresh when explicitly enabled.
    """
    coins = COINS if coins is None else coins
    deadline = FETCH_DEADLINE if deadline is None else deadline
    now = time.time()

    # Return cached snapshot if still fresh
    if 'full' in _cache and now < _last_fetch.get('full', 0):
        return _cache['full'], _cache.get('complete', True)

    base_cache = _load_base_cache()
    manual = _load_manual()
    publication = _load_sold_publication()
    manual_ebay_sales = _load_manual_ebay_sales(publication)
    suppressed_ids = frozenset(publication.get('suppressed_listing_ids', ()))
    ledger_ids = {lid for entry in manual_ebay_sales.values()
                  if isinstance(entry, dict)
                  for row in entry.get('products') or ()
                  if isinstance(row, dict) and _published_ledger_row(row)
                  for lid in _sale_ids(row)}
    snapshot = _cached_snapshot(coins, base_cache, manual, manual_ebay_sales,
                                suppressed_ids, ledger_ids)
    if fetch_coin is None:
        refresh_ids = _rapidapi_refresh_ids(coins)
        complete = True

        if refresh_ids:
            refresh_started = time.monotonic()
            attempted = 0
            for coin in coins:
                if coin['id'] not in refresh_ids:
                    continue
                remaining = deadline - (time.monotonic() - refresh_started)
                if remaining <= 0.1:
                    complete = False
                    break
                attempted += 1
                try:
                    ebay_data = _fetch_ebay(
                        coin,
                        timeout=min(UPSTREAM_TIMEOUT, remaining),
                    )
                    if _usable_ebay(ebay_data):
                        ebay_data = dict(ebay_data)
                        ebay_data['fetchedAt'] = time.time()
                        previous = snapshot[coin['id']].get('ebay') or {}
                        ebay_data['historical_products'] = (
                            list(ebay_data.get('historical_products') or [])
                            + list(previous.get('historical_products') or [])
                            + list(previous.get('products') or [])
                        )
                        if previous.get('manual_import'):
                            ebay_data['manual_import'] = previous['manual_import']
                        snapshot[coin['id']]['ebay'] = _tag_ebay_urls(
                            _quality_filter_ebay(ebay_data, coin, suppressed_ids=suppressed_ids,
                                                 ledger_ids=ledger_ids), coin['id'])
                except Exception as e:
                    print(f"eBay refresh failed for {coin['id']}: {type(e).__name__}")
            if attempted < len(refresh_ids):
                complete = False

        _cache['full'] = snapshot
        _cache['complete'] = complete
        _last_fetch['full'] = now + (CACHE_TTL if complete else PARTIAL_CACHE_TTL)
        return snapshot, complete

    # Explicit fetchers retain the old deadline-bounded path for tests and
    # diagnostics. Its merge step below still preserves cached data on errors.
    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
    futures = {pool.submit(fetch_coin, coin): coin for coin in coins}
    done, pending = wait(futures, timeout=deadline)
    # Don't block on stragglers; their sockets time out on their own.
    pool.shutdown(wait=False, cancel_futures=True)

    for future, coin in futures.items():
        cid = coin['id']
        result = snapshot[cid]
        if future in done:
            try:
                fetched = future.result()
                _apply_fetched(result, fetched, coin, suppressed_ids, ledger_ids)
            except Exception as e:
                print(f"fetch failed for {cid}: {type(e).__name__}")

    complete = not pending
    if pending:
        print(f"prices: {len(pending)}/{len(coins)} coins unfinished at {deadline}s deadline")

    # Save to in-memory cache (stores expiry time)
    _cache['full'] = snapshot
    _cache['complete'] = complete
    _last_fetch['full'] = now + (CACHE_TTL if complete else PARTIAL_CACHE_TTL)
    return snapshot, complete

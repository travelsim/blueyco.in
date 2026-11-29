import base64
import json
import os
import re
import random
import time
import threading
import urllib.request
import urllib.error
import urllib.parse
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

# ── CONFIG ───────────────────────────────────────────────────────────────────
RAPIDAPI_KEY  = os.environ.get('RAPIDAPI_KEY', '')
RAPIDAPI_HOST = 'ebay-average-selling-price.p.rapidapi.com'
RAPIDAPI_URL  = f'https://{RAPIDAPI_HOST}/findCompletedItems'

EBAY_LIVE_HOST = 'real-time-ebay.p.rapidapi.com'
EBAY_LIVE_URL  = f'https://{EBAY_LIVE_HOST}/search'

# eBay Partner Network (EPN) affiliate config
# Default verified EPN Campaign ID and Custom ID
DEFAULT_EPN_CAMPAIGN_ID = '5339153744'
DEFAULT_EPN_CUSTOM_ID   = '5339153744'
EPN_CAMPAIGN_ID = os.environ.get('EPN_CAMPAIGN_ID', DEFAULT_EPN_CAMPAIGN_ID)
EPN_CUSTOM_ID   = os.environ.get('EPN_CUSTOM_ID', DEFAULT_EPN_CUSTOM_ID)
EPN_TRACKING_ID = EPN_CUSTOM_ID

def affiliate_url(raw_url: str, coin_id: str = '', source: str = 'ebay') -> str:
    """Wrap an eBay AU URL with EPN affiliate tracking parameters.

    Returns the original URL unchanged if no campaign is configured or the
    URL is not an eBay AU link. Never double-tags: a URL that already
    carries EPN parameters has its customid normalized and is returned.
    """
    if not raw_url or not raw_url.startswith('https://www.ebay.com.au'):
        return raw_url
    campaign_id = EPN_CAMPAIGN_ID if EPN_CAMPAIGN_ID is not None else os.environ.get('EPN_CAMPAIGN_ID', DEFAULT_EPN_CAMPAIGN_ID)
    if not campaign_id:
        return raw_url
    custom_id = EPN_CUSTOM_ID if EPN_CUSTOM_ID is not None else os.environ.get('EPN_CUSTOM_ID', DEFAULT_EPN_CUSTOM_ID)
    if not custom_id:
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
        f"&campid={campaign_id}"
        f"&customid={custom_id}"
        f"&toolid=10001&mkevt=1"
    )

# eBay's own Browse API (OAuth2 client-credentials grant — application-level
# auth, no user login). Preferred over the RapidAPI reseller above when
# configured, since it's eBay's sanctioned public API rather than a paid
# third-party proxy. Covers active/Buy-It-Now listings only — eBay does not
# expose sold/completed-listing search on this free tier.
EBAY_CLIENT_ID     = os.environ.get('EBAY_CLIENT_ID', '')
EBAY_CLIENT_SECRET = os.environ.get('EBAY_CLIENT_SECRET', '')
EBAY_OAUTH_URL     = 'https://api.ebay.com/identity/v1/oauth2/token'
EBAY_OAUTH_SCOPE   = 'https://api.ebay.com/oauth/api_scope'
EBAY_BROWSE_URL    = 'https://api.ebay.com/buy/browse/v1/item_summary/search'
EBAY_MARKETPLACE   = 'EBAY_AU'
# eBay only returns a CALCULATED shipping cost when the request says where the
# item would be delivered. Without it a listing comes back with only
# SELLER_ARRANGED_LOCAL_PICKUP and no cost, which is indistinguishable from
# free postage. Every Browse call therefore declares one reference delivery
# location (overridable per deployment). The figure is postage to that
# postcode, never a national rate: the same item quotes differently elsewhere.
DEFAULT_EBAY_REFERENCE_COUNTRY  = 'AU'
DEFAULT_EBAY_REFERENCE_POSTCODE = '3000'


def _ebay_reference_country():
    """Two-letter country for the reference delivery location."""
    value = re.sub(r'[^A-Za-z]', '', os.environ.get('EBAY_REFERENCE_COUNTRY') or '')
    return value.upper()[:2] or DEFAULT_EBAY_REFERENCE_COUNTRY


def _ebay_reference_postcode():
    """Postcode for the reference delivery location (digits only)."""
    value = re.sub(r'[^0-9]', '', os.environ.get('EBAY_REFERENCE_POSTCODE') or '')
    return value[:10] or DEFAULT_EBAY_REFERENCE_POSTCODE


def _ebay_enduserctx_headers():
    """Browse API contextual-location header for the reference delivery postcode."""
    location = f'country={_ebay_reference_country()},zip={_ebay_reference_postcode()}'
    return {'X-EBAY-C-ENDUSERCTX': f'contextualLocation={urllib.parse.quote(location, safe="")}'}

CACHE_FILE         = 'ebay_cache.json'
MANUAL_PRICES_FILE = 'retailer_prices.json'
MANUAL_EBAY_SALES_FILE = 'manual_ebay_sales.json'
# Bargain tag: landed ask at least this far below the coin's sold-item median,
# and only when the sold sample is big enough to trust.
BARGAIN_DISCOUNT_PCT = 15
BARGAIN_MIN_SALES    = 3
REFRESH_SECS       = 14 * 24 * 3600   # 2 weeks
CHECK_SECS         = 24 * 3600         # check daily whether refresh needed
BUY_CACHE_TTL      = 30 * 60             # retailer panel cache: 30 min
MAX_BODY_BYTES     = 4_096
RATE_LIMIT_RPM     = 10
RATE_WINDOW_SECS   = 60

STATIC_FILES = {
    '/':                                                ('index.html',  'text/html; charset=utf-8'),
    '/index.html':                                      ('index.html',  'text/html; charset=utf-8'),
    '/favicon.svg':                                     ('favicon.svg', 'image/svg+xml'),
    '/robots.txt':                                      ('robots.txt', 'text/plain; charset=utf-8'),
    '/sitemap.xml':                                     ('sitemap.xml', 'application/xml; charset=utf-8'),
    '/llms.txt':                                        ('llms.txt', 'text/markdown; charset=utf-8'),
    '/auth.md':                                         ('auth.md', 'text/markdown; charset=utf-8'),
    '/openapi.json':                                    ('openapi.json', 'application/openapi+json; charset=utf-8'),
    '/.well-known/api-catalog':                         ('.well-known/api-catalog', 'application/linkset+json'),
    '/.well-known/openid-configuration':                ('.well-known/openid-configuration', 'application/json'),
    '/.well-known/oauth-authorization-server':         ('.well-known/oauth-authorization-server', 'application/json'),
    '/.well-known/oauth-protected-resource':            ('.well-known/oauth-protected-resource', 'application/json'),
    '/.well-known/jwks.json':                           ('.well-known/jwks.json', 'application/json'),
    '/.well-known/http-message-signatures-directory':   ('.well-known/http-message-signatures-directory', 'application/json'),
    '/.well-known/agent-card.json':                     ('.well-known/agent-card.json', 'application/json'),
    '/.well-known/mcp/server-card.json':                ('.well-known/mcp/server-card.json', 'application/json'),
    '/.well-known/agent-skills/index.json':             ('.well-known/agent-skills/index.json', 'application/json'),
    '/.well-known/agent-skills/bluey-pricing/SKILL.md': ('.well-known/agent-skills/bluey-pricing/SKILL.md', 'text/markdown; charset=utf-8'),
    '/.well-known/agent-skills/auth/SKILL.md':          ('.well-known/agent-skills/auth/SKILL.md', 'text/markdown; charset=utf-8'),
    '/.well-known/acp.json':                            ('.well-known/acp.json', 'application/json'),
    '/.well-known/ucp':                                 ('.well-known/ucp', 'application/json'),
    '/.well-known/ai-catalog.json':                     ('.well-known/ai-catalog.json', 'application/json'),
    '/.well-known/poppy.json':                          ('.well-known/poppy.json', 'application/json'),
}

# ── PRICING CATALOGUE (81 IDs: 76 current items + 5 historical IDs) ────────────────────────────────────
COINS = [
    # Series 1 - 2024 Dollarbucks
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

    # Series 2 - 2025 Christmas
    {'id': 's2_xmas_unc', 'ebay_kw': '2025 $1 Bluey Christmas coloured uncirculated coin', 'search': '2025 $1 Bluey Christmas coloured uncirculated coin'},
    {'id': 's2_xmas_silv', 'ebay_kw': '2025 $1 Bluey Christmas silver proof coin', 'search': '2025 $1 Bluey Christmas silver proof coin'},

    # Series 3 - 2026 Bluey $2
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
    # Series 4 — 2027 Cricket episode collectible coins.
    {'id': 's4_cricket_unc', 'ebay_kw': '2027 $1 Bluey Cricket coloured uncirculated coin', 'search': '2027 $1 Bluey Cricket coloured uncirculated coin'},
    {'id': 's4_cricket_proof', 'ebay_kw': '2027 $1 Bluey Cricket coloured silver proof coin', 'search': '2027 $1 Bluey Cricket coloured silver proof coin'},
    {'id': 's3_folder', 'ebay_kw': '2026 $2 Bluey collection folder tube set', 'search': '2026 $2 Bluey collection folder tube set'},
    {'id': 's3_folder_opened', 'ebay_kw': '2026 $2 Bluey folder tube set opened', 'search': '2026 $2 Bluey folder tube set opened'},
    {'id': 's3_folder_chase', 'ebay_kw': '2026 $2 Bluey folder tube set coloured sleepytime', 'search': '2026 $2 Bluey folder tube set coloured sleepytime'},
    # 2026 Impressions Release 1 (Australia Post). Without these entries the
    # buy-options endpoint answers "Unknown coinId" for the Where to Buy panel.
    {'id': '76604957', 'ebay_kw': '2026 Bluey two coin minisheet collection boxed set of 5', 'search': '2026 Bluey two coin minisheet collection boxed set of 5'},
    {'id': '76604959', 'ebay_kw': '2026 Bluey three coin PNC', 'search': '2026 Bluey three coin PNC'},
    {'id': '76604956', 'ebay_kw': '2026 Bluey $1 and $2 two coin PNC', 'search': '2026 Bluey $1 and $2 two coin PNC'},
    {'id': '76605600', 'ebay_kw': '2026 Bingo $1 and $2 two coin PNC', 'search': '2026 Bingo $1 and $2 two coin PNC'},
    {'id': '76604958', 'ebay_kw': '2026 Heelers Proof 2 coin minisheet collection', 'search': '2026 Heelers Proof 2 coin minisheet collection'},
    {'id': '76604951', 'ebay_kw': '2026 Heelers Silver Proof PNC', 'search': '2026 Heelers Silver Proof PNC'},
    {'id': '76604950', 'ebay_kw': '2026 Heelers Proof PNC coloured', 'search': '2026 Heelers Proof PNC coloured'},
    {'id': '76604949', 'ebay_kw': '2026 Bluey Sleepytime PNC coloured', 'search': '2026 Bluey Sleepytime PNC coloured'},

]
COIN_BY_ID = {c['id']: c for c in COINS}

# ── RETAILERS (Buy Now panel) ─────────────────────────────────────────────────
RETAILERS = [
    {
        'id':         'ebay',
        'name':       'eBay AU',
        'base_url':   'https://www.ebay.com.au',
        'search_url': 'https://www.ebay.com.au/sch/i.html?_nkw={q}&LH_BIN=1&_sop=15',
        'type':       'ebay_live',
    },
    {
        'id':         'coinxchange_buy',
        'name':       'CoinXchange',
        'base_url':   'https://www.coinxchange.com.au',
        'search_url': 'https://www.coinxchange.com.au/buy?search={q}',
        'type':       'coinxchange',
    },
]

# ── IN-MEMORY STATE ──────────────────────────────────────────────────────────
_lock       = threading.Lock()
_cache      = {}   # coinId → {'ebay': {...}, 'coinxchange': {...}}
_buy_cache  = {}   # coinId → {'options': [...], 'fetchedAt': float}
_start_time = time.monotonic()  # for health check uptime

# eBay Browse API application access token — client-credentials tokens are
# valid for ~2 h and shared across all requests, so it's minted once and
# reused rather than re-fetched per search.
_ebay_token_lock = threading.Lock()
_ebay_token      = {'value': None, 'expires_at': 0}

# Note: _load_price_history() is called below, right after the function
# definition, so the in-memory list is populated before the request
# handler can serve /api/price-history on a cold start.

# ── BUY-OPTIONS CONCURRENCY CONTROLS ─────────────────────────────────────────
# Hard cap on simultaneous retailer fan-outs. Each scrape can hold a thread for
# up to (n_retailers × per-retailer timeout) seconds, so a small limit prevents
# thread/socket exhaustion from concurrent cache-miss floods.
_BUY_OPTIONS_MAX_CONCURRENT = 3
_buy_options_sem = threading.Semaphore(_BUY_OPTIONS_MAX_CONCURRENT)
# Per-coin in-flight set for single-flight deduplication. A second request for
# a coin whose scrape is already running is rejected immediately (503) instead
# of blocking — blocking would pin threads for the full scrape duration, which
# is exactly the resource exhaustion we are guarding against.
_inflight_lock = threading.Lock()
_inflight: set = set()   # coinIds currently being scraped


class _BusyError(Exception):
    """Raised when scrape capacity is exhausted or coin scrape already in flight."""

# ── RATE LIMITING ────────────────────────────────────────────────────────────
_rate_lock    = threading.Lock()
_rate_buckets = {}

def _client_ip(headers, socket_address):
    """Return the best visitor IP available behind Cloudflare/Render proxies."""
    cf_ip = (headers.get('CF-Connecting-IP') or '').strip()
    if cf_ip:
        return cf_ip

    forwarded_for = (headers.get('X-Forwarded-For') or '').strip()
    if forwarded_for:
        first = forwarded_for.split(',')[0].strip()
        if first:
            return first

    real_ip = (headers.get('X-Real-IP') or '').strip()
    if real_ip:
        return real_ip

    return socket_address[0]

def _is_rate_limited(ip):
    now = time.monotonic()
    with _rate_lock:
        b = _rate_buckets.get(ip)
        if b is None or now - b['window_start'] >= RATE_WINDOW_SECS:
            _rate_buckets[ip] = {'window_start': now, 'count': 1}
            return False
        b['count'] += 1
        return b['count'] > RATE_LIMIT_RPM

# ── CACHE PERSISTENCE ────────────────────────────────────────────────────────
def _load_cache():
    try:
        with open(CACHE_FILE, 'r') as f:
            data = json.load(f)
        # Normalize fetchedAt to float — some entries may have string timestamps
        # from manual edits or older cache formats.
        for coin_id, sources in data.items():
            if not isinstance(sources, dict):
                continue
            for source, entry in sources.items():
                if isinstance(entry, dict) and 'fetchedAt' in entry:
                    ts = entry['fetchedAt']
                    if isinstance(ts, str):
                        try:
                            entry['fetchedAt'] = float(ts)
                        except ValueError:
                            entry['fetchedAt'] = 0.0  # force re-fetch
        with _lock:
            _cache.update(data)
        print(f'Cache loaded: {len(data)} coins')
    except (FileNotFoundError, json.JSONDecodeError):
        pass

def _save_cache():
    with _lock:
        snapshot = dict(_cache)
    try:
        with open(CACHE_FILE, 'w') as f:
            json.dump(snapshot, f)
    except Exception as e:
        print(f'Cache save error: {e}')


# ── PRICE HISTORY (persisted snapshots) ──────────────────────────────────────
PRICE_HISTORY_FILE = 'price_history.json'
PRICE_HISTORY_MAX_DAYS = 365   # keep one year of daily snapshots
_price_history = []            # list[dict]; each item is {date, coins: {coinId: {...}}}

def _load_price_history():
    global _price_history
    try:
        with open(PRICE_HISTORY_FILE, 'r') as f:
            data = json.load(f)
        if isinstance(data, list):
            _price_history = data
        else:
            _price_history = []
    except (FileNotFoundError, json.JSONDecodeError):
        _price_history = []

def _save_price_history_to_disk():
    try:
        with open(PRICE_HISTORY_FILE, 'w') as f:
            json.dump(_price_history, f)
    except Exception as e:
        print(f'Price history save error: {e}')

def _save_price_snapshot():
    """Capture today's avg/min/max/sales for every coin in the cache.

    Called after each successful eBay refresh cycle. Deduplicates per-day:
    re-running on the same date overwrites the existing snapshot so partial
    refreshes can complete the picture without polluting the timeline.
    """
    global _price_history
    today = time.strftime('%Y-%m-%d')
    coins_snapshot = {}
    with _lock:
        for cid, sources in _cache.items():
            ebay = sources.get('ebay') or {}
            if not isinstance(ebay, dict) or not ebay.get('average_price'):
                continue
            coins_snapshot[cid] = {
                'avg':  ebay.get('average_price'),
                'min':  ebay.get('min_price'),
                'max':  ebay.get('max_price'),
                'cnt':  ebay.get('total_results', 0) or ebay.get('results', 0),
            }
    if not coins_snapshot:
        return  # no data yet — wait for the first successful fetch
    # overwrite-or-append today's entry
    _price_history = [h for h in _price_history if h.get('date') != today]
    _price_history.append({'date': today, 'coins': coins_snapshot})
    # bound to last N days
    _price_history = sorted(_price_history, key=lambda h: h['date'])[-PRICE_HISTORY_MAX_DAYS:]
    _save_price_history_to_disk()

# Load persisted price history on import so /api/price-history works
# before the background refresh worker has had a chance to run.
_load_price_history()

# ── GENERIC HELPERS ──────────────────────────────────────────────────────────
def _http_get(url, accept='text/html', timeout=12):
    req = urllib.request.Request(url, headers={
        'User-Agent':      'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept':          accept,
        'Accept-Language': 'en-AU,en;q=0.9',
    })
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', errors='replace')


def _abs_url(url, base):
    if not url:
        return None
    url = str(url).strip()
    if url.startswith('http'):
        return url
    return base.rstrip('/') + '/' + url.lstrip('/')


def _parse_price(raw):
    """Parse price; handles dollars or cents (Shopify stores price in cents as int)."""
    if raw is None:
        return None
    s = str(raw).strip()
    # If original had no decimal point and value > 200, treat as cents → divide by 100.
    # Coins here range ~$10–$1000+. In cents: 1000–100000+.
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


class _TextLinearizer(HTMLParser):
    """Flattens HTML into one text-node-per-line (roughly mirroring a
    browser's rendered text), with the innermost enclosing <a href> tracked
    per line. Used to parse listing pages by line position instead of by
    brittle, changeable CSS class names."""
    SKIP_TAGS = {'script', 'style', 'noscript', 'svg'}

    def __init__(self):
        super().__init__()
        self._skip_depth = 0
        self._href_stack = []
        self.lines = []
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP_TAGS:
            self._skip_depth += 1
        if tag == 'a':
            self._href_stack.append(dict(attrs).get('href'))

    def handle_endtag(self, tag):
        if tag in self.SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
        if tag == 'a' and self._href_stack:
            self._href_stack.pop()

    def handle_data(self, data):
        if self._skip_depth:
            return
        text = data.strip()
        if text:
            self.lines.append(text)
            self.hrefs.append(self._href_stack[-1] if self._href_stack else None)


def _linearize_html(html):
    p = _TextLinearizer()
    p.feed(html)
    return p.lines, p.hrefs


class _LDParser(HTMLParser):
    """Extracts application/ld+json script block contents."""
    def __init__(self):
        super().__init__()
        self._on  = False
        self._buf = []
        self.blocks = []

    def handle_starttag(self, tag, attrs):
        if tag == 'script' and ('type', 'application/ld+json') in attrs:
            self._on, self._buf = True, []

    def handle_endtag(self, tag):
        if tag == 'script' and self._on:
            self._on = False
            self.blocks.append(''.join(self._buf))

    def handle_data(self, data):
        if self._on:
            self._buf.append(data)


def _extract_ld_product(node, base):
    if not isinstance(node, dict):
        return None
    t = node.get('@type', '')
    if isinstance(t, list):
        t = t[0] if t else ''
    if t not in ('Product', 'product'):
        return None
    offers = node.get('offers', {})
    if isinstance(offers, list):
        offers = offers[0] if offers else {}
    price     = _parse_price(offers.get('price'))
    avail_str = offers.get('availability', '')
    available = ('InStock' in str(avail_str)) if avail_str else True
    url       = _abs_url(node.get('url', ''), base)
    name      = node.get('name', '')
    return {'name': name, 'price': price, 'available': available, 'url': url}


def _ld_products(html, base):
    p = _LDParser()
    p.feed(html)
    results = []
    for block in p.blocks:
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        nodes = []
        if isinstance(data, list):
            nodes = data
        elif isinstance(data, dict):
            t = data.get('@type', '')
            if t == 'ItemList':
                nodes = [i.get('item', i) for i in data.get('itemListElement', [])]
            elif t == 'Product':
                nodes = [data]
        for n in nodes:
            prod = _extract_ld_product(n, base)
            if prod and prod['price']:
                results.append(prod)
    return results


# ── EBAY REFRESH ─────────────────────────────────────────────────────────────
def _fetch_ebay(coin):
    payload = json.dumps({
        'keywords':           coin['ebay_kw'],
        'excluded_keywords':  '',
        'max_search_results': '60',
        'category_id':        '9355',
        'site_id':            '15',
        'remove_outliers':    'true',
    }).encode()
    req = urllib.request.Request(
        RAPIDAPI_URL, data=payload,
        headers={
            'Content-Type':    'application/json',
            'x-rapidapi-host': RAPIDAPI_HOST,
            'x-rapidapi-key':  RAPIDAPI_KEY,
        },
        method='POST',
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


# ── COINXCHANGE MARKET PRICE SCRAPER ─────────────────────────────────────────
# ── COINXCHANGE MARKET PRICE SCRAPER ─────────────────────────────────────────
# CoinXchange's listing cards are server-rendered twice per item (a mobile
# layout and a desktop layout, toggled by CSS), so the page is linearized to
# text and parsed by fixed line position relative to well-known anchor lines
# ("Sold <date>" for sold listings, the "AU $<price>" line for active ones)
# rather than by CSS class, then deduplicated. This also distinguishes a
# listing's real price ("AU $12.00") from its postage cost
# ("+AU $12.00 postage"), which a plain dollar-amount regex cannot.
_CX_BASE = 'https://www.coinxchange.com.au'
_CX_MIN_INTERVAL = 1.2
_CX_CACHE_TTL_SOLD = 6 * 3600
_CX_CACHE_TTL_ACTIVE = 15 * 60
_cx_request_lock = threading.Lock()
_cx_cache_lock = threading.Lock()
_cx_cache = {}
_cx_last_request = 0.0


def _cx_is_feedback(s):
    return s == '(No feedback)' or bool(re.match(r'^\(\d+\)$', s))


def _cx_dedupe(records, keys):
    seen, out = set(), []
    for r in records:
        k = tuple(r.get(x) for x in keys)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _cx_parse_sold(lines, hrefs):
    """Parse a sold_items=true&sort=3 page into sold listings (for market-price stats)."""
    n, i, records = len(lines), 0, []
    while i < n:
        if lines[i].startswith('Sold '):
            date = lines[i][5:].strip()
            seller = lines[i + 1] if i + 1 < n else ''
            j = i + 2
            k = j + 1 if (j < n and _cx_is_feedback(lines[j])) else j
            if k < n and re.match(r'^\d+%$', lines[k]):
                k += 1

            p_idx = i - 1
            postage = 0.0
            if p_idx >= 0 and lines[p_idx].startswith('+AU $'):
                postage_match = re.search(r'\$([\d,.]+)', lines[p_idx])
                postage = _parse_price(postage_match.group(1)) if postage_match else None
            price = title = href = None
            if p_idx >= 0 and (lines[p_idx] == 'Free postage' or re.match(r'^\+AU \$[\d,.]+ postage$', lines[p_idx])):
                p_idx -= 1
            if p_idx >= 0 and lines[p_idx] == 'Buy It Now':
                p_idx -= 1
            if p_idx >= 0 and re.match(r'^AU \$[\d,.]+$', lines[p_idx]):
                price = _parse_price(lines[p_idx].replace('AU $', ''))
                p_idx -= 1
            if p_idx >= 0 and lines[p_idx] == 'Promoted':
                p_idx -= 1
            if p_idx >= 0 and not _cx_is_feedback(lines[p_idx]) and not re.match(r'^\d+%$', lines[p_idx]):
                title = lines[p_idx]
                href = hrefs[p_idx]

            if title and price:
                records.append({
                    'price': price, 'title': title, 'url': _abs_url(href, _CX_BASE) if href else None,
                    'sold_date': date, 'seller': seller, 'postage': postage, 'currency': 'AUD',
                })
            i = k
        else:
            i += 1
    return _cx_dedupe(records, ['title', 'price', 'sold_date', 'seller'])


def _cx_parse_active(lines, hrefs):
    """Parse a plain (unfiltered) search page into currently-buyable listings."""
    n, i, records = len(lines), 0, []
    while i < n:
        if re.match(r'^AU \$[\d,.]+$', lines[i]):
            price = _parse_price(lines[i].replace('AU $', ''))
            p = i - 1
            if p >= 0 and lines[p] == 'Promoted':
                p -= 1
            title = href = None
            if p >= 0 and not _cx_is_feedback(lines[p]) and not re.match(r'^\d+%$', lines[p]):
                title = lines[p]
                href = hrefs[p]

            f = i + 1
            postage = None
            if f < n and lines[f] == 'Buy It Now':
                f += 1
            if f < n and (lines[f] == 'Free postage' or re.match(r'^\+AU \$[\d,.]+ postage$', lines[f])):
                if lines[f] == 'Free postage':
                    postage = 0.0
                if lines[f].startswith('+AU $'):
                    postage_match = re.search(r'\$([\d,.]+)', lines[f])
                    postage = _parse_price(postage_match.group(1)) if postage_match else None
                f += 1
            seller = lines[f] if f < n else None
            f += 1
            if f < n and _cx_is_feedback(lines[f]):
                f += 1
            if f < n and re.match(r'^\d+%$', lines[f]):
                f += 1

            if title and price and seller:
                records.append({'price': price, 'title': title, 'url': _abs_url(href, _CX_BASE) if href else None,
                                'postage': postage, 'currency': 'AUD', 'seller': seller})
            i = f
        else:
            i += 1
    return _cx_dedupe(records, ['title', 'price', 'url'])


def _scrape_coinxchange(search_term, sold_only=True):
    """
    Scrape CoinXchange listings.
    sold_only=True  -> recently sold prices, used for market-price stats.
    sold_only=False -> currently active/buyable listings, used for the Buy-Now panel.
    Returns list of {'price': float, 'title': str, 'url': str, ...}.
    """
    key = (str(search_term).strip().lower(), bool(sold_only))
    ttl = _CX_CACHE_TTL_SOLD if sold_only else _CX_CACHE_TTL_ACTIVE
    now = time.time()
    with _cx_cache_lock:
        cached = _cx_cache.get(key)
        if cached and now - cached['fetchedAt'] < ttl:
            return list(cached['listings'])

    params = {'search': search_term}
    if sold_only:
        params['sort'] = '3'
        params['filter[show_only][sold_items]'] = 'true'
    url = f'{_CX_BASE}/buy?{urllib.parse.urlencode(params)}'
    try:
        # User directly authorized bounded CoinXchange collection while
        # acknowledging the site's automated-access terms. No WAF, CAPTCHA,
        # login, proxy or other access-control bypass is used.
        global _cx_last_request
        with _cx_request_lock:
            delay = _CX_MIN_INTERVAL - (time.monotonic() - _cx_last_request)
            if delay > 0:
                time.sleep(delay)
            _cx_last_request = time.monotonic()
            html = _http_get(url, timeout=7)
    except Exception as e:
        print(f'CoinXchange fetch failed: {type(e).__name__}')
        return None

    lines, hrefs = _linearize_html(html)
    listings = _cx_parse_sold(lines, hrefs) if sold_only else _cx_parse_active(lines, hrefs)
    # Preserve the marketplace's sold-order (most recent first) for sale
    # evidence; active asks are sorted by lowest current price for buy-now.
    listings = listings[:15] if sold_only else sorted(listings, key=lambda x: x['price'])[:15]
    with _cx_cache_lock:
        _cx_cache[key] = {'fetchedAt': time.time(), 'listings': list(listings)}
    return listings


def _summarise(listings):
    prices = [l['price'] for l in listings if l.get('price')]
    if not prices:
        return None
    return {
        'average_price': round(sum(prices) / len(prices), 2),
        'min_price':     min(prices),
        'max_price':     max(prices),
        'count':         len(prices),
        'listings':      listings[:10],
    }


# ── ADAPTIVE REFRESH FREQUENCY ────────────────────────────────────────────────
def _salty_refresh_secs(coin_id):
    """Adaptive refresh interval based on eBay sales volume.

    Hot coins (50+ completed sales): refresh every 6 hours.
    Active coins (10–49 sales):      refresh every 24 hours.
    Quiet coins (<10 sales):         refresh every 7 days.
    Coins with no data yet:          refresh every 7 days (catch-up mode).
    """
    with _lock:
        entry = _cache.get(coin_id, {}).get('ebay')
    if not entry:
        return 7 * 24 * 3600
    total = entry.get('total_results', 0)
    if total >= 50:
        return 6 * 3600
    elif total >= 10:
        return 24 * 3600
    else:
        return 7 * 24 * 3600


# ── NEEDS-REFRESH HELPER ──────────────────────────────────────────────────────
def _stale(coin_id, source):
    with _lock:
        entry = _cache.get(coin_id, {}).get(source)
    if not entry:
        return True
    ts = entry.get('fetchedAt', 0)
    if isinstance(ts, str):
        try:
            ts = float(ts)
        except ValueError:
            return True
    refresh_secs = _salty_refresh_secs(coin_id) if source == 'ebay' else REFRESH_SECS
    return (time.time() - ts) > refresh_secs


# ── BACKGROUND REFRESH THREAD ─────────────────────────────────────────────────
def _refresh_worker():
    _load_cache()
    _load_price_history()
    while True:
        refreshed = 0
        for coin in COINS:
            cid = coin['id']

            # ── eBay ──
            if RAPIDAPI_KEY and _stale(cid, 'ebay'):
                try:
                    result = _fetch_ebay(coin)
                    with _lock:
                        _cache.setdefault(cid, {})['ebay'] = {
                            **result, 'fetchedAt': time.time()
                        }
                    _save_cache()
                    refreshed += 1
                    print(f'eBay OK: {cid}')
                except Exception as e:
                    print(f'eBay FAIL {cid}: {e}')
                time.sleep(5)

        if refreshed:
            print(f'Refresh cycle complete: {refreshed} update(s).')
            _save_price_snapshot()   # record today’s state once per cycle
        time.sleep(CHECK_SECS)


# ── RETAILER BUY-PANEL SCRAPING ───────────────────────────────────────────────
def _shopify_options(retailer, keywords):
    q   = urllib.parse.quote(keywords)
    api = f'{retailer["base_url"]}/search.json?q={q}&type=product'
    try:
        body = _http_get(api, accept='application/json')
        data = json.loads(body)
    except Exception:
        return []
    items = []
    for p in data.get('results', [])[:5]:
        price = _parse_price(p.get('price'))
        href  = _abs_url(p.get('url', ''), retailer['base_url']) \
                or retailer['search_url'].replace('{q}', q)
        items.append({
            'retailer_id': retailer['id'],
            'name':        retailer['name'],
            'price':       price,
            'available':   bool(p.get('available', True)),
            'url':         href,
            'link_only':   price is None,
        })
    return sorted(items, key=lambda x: (x['price'] is None, x['price'] or 9999))


def _jsonld_options(retailer, keywords):
    q   = urllib.parse.quote(keywords)
    url = retailer['search_url'].replace('{q}', q)
    try:
        html = _http_get(url)
    except Exception:
        return []
    items = []
    for prod in _ld_products(html, retailer['base_url']):
        items.append({
            'retailer_id': retailer['id'],
            'name':        retailer['name'],
            'price':       prod['price'],
            'available':   prod['available'],
            'url':         prod['url'] or url,
            'link_only':   False,
        })
    return sorted(items[:3], key=lambda x: x['price'] or 9999)


def _cashconverters_options(retailer, keywords):
    """
    Query Cash Converters' public search JSON API for matching listings.
    Unlike eBay/Gumtree this endpoint has no bot-detection at all — a plain
    request with a basic User-Agent returns clean structured JSON, no HTML
    scraping needed. Cash Converters is a real secondhand retailer with
    limited stock, so a narrow per-coin query often legitimately returns
    zero results (not a matching bug) — that's fine, it just means nothing
    of that specific coin is in stock right now.
    """
    # Cash Converters prohibits automated access without express written
    # permission. Keep the user-clicked search option; do not fetch its API.
    return _link_only_option(retailer, keywords)


# ── ALTERNATE SEARCH QUERIES ─────────────────────────────────────────────────
# Wording real sellers use on eBay AU / CoinXchange for the same product (taken
# from observed sold and active listing titles, 8 Oct 2026). Each coin is searched
# with its catalogue query first, then these, and results are merged and de-duplicated.
# Every result must still pass the strict per-query title gate, so a wider net does
# not admit other products. Series words that sellers rarely use stay out of here.
MAX_ACTIVE_QUERIES = 3   # primary + 2 variants for live buy-panel lookups (time-bounded)
QUERY_VARIANTS = {
    's0_2020_stamp_pack': ['2020 Bluey MyStamps stamp pack', '2020 Bluey stamp pack', 'Bluey 2020 MyStamps pack'],
    's1_auspost_stamp_pack': ['2024 Bluey MyStamps Pack of 12', '2024 Bluey MyStamps'],
    's1_proof_silver': ['2024 $1 Bluey Fine Silver Coloured Proof Coin',
                        'Royal Australian Mint 2024 Bluey $1 Fine Silver Proof Coin'],
    's1_10_coin_folder_set': ['2024 $1 Bluey folder tube set sealed unopened',
                              '2024 $1 Blueyfolder tube set sealed unopened',
                              '2024 Bluey $1 10x Coin Tube Folder Sealed UNC'],
    's1_10_coin_folder_opened': ['2024 $1 Bluey folder tube set opened',
                                 '2024 Bluey folder and opened coin tube',
                                 '2024 Bluey $1 ten coin set opened'],
    's1_coloured_insert_variant': ['2024 Bluey special coloured coin',
                                  '2024 Bluey special coloured coin folder',
                                  '2024 Bluey special lucky coin'],
    's1_three_coin_set': ['2024 Bluey Dollarbucks $1 X 3 coin Coloured RAM set UNC'],
    's1_impressions_2coin_privy_minisheet_bluey': ['2024 Bluey 2-Coin and Minisheet Collection Bluey', 'Bluey 2024 Limited Edition 2-Coin Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_heelers': ['2024 Bluey 2-Coin and Minisheet Collection Heelers', 'Bluey Heelers 2-Coin Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_blueybingofriends': ['2024 Bluey Bingo Friends 2-Coin Minisheet Collection', 'Bluey Bingo and Friends Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_stripes': ['2024 Bluey Stripe Trixie Nana Minisheet Collection', 'Bluey Nana Stripe and Trixie 2-Coin Minisheet'],
    's1_impressions_2coin_privy_minisheet_bingo': ['2024 Bluey Bingo 2-Coin Minisheet Collection', 'Bluey Bingo Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_mumdad': ['2024 Bluey Mum Dad Minisheet Collection', 'Bluey Chilli Bandit 2-Coin Minisheet'],
    's1_impressions_2coin_privy_minisheet_grannies': ['2024 Bluey Grannies 2-Coin Minisheet Collection', 'Bluey Grannies Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_radfrisky': ['2024 Bluey Rad Frisky Minisheet Collection', 'Bluey Uncle Rad Frisky 2-Coin Minisheet'],
    's1_impressions_2coin_privy_minisheet_blueyfriends': ['2024 Bluey Friends 2-Coin Minisheet Collection', 'Bluey and Friends Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_muffinsocks': ['2024 Bluey Muffin Socks 2-Coin Minisheet Collection', 'Bluey Muffin and Socks Minisheet Collection'],
    's1_impressions_2coin_privy_minisheet_set': ['2024 Bluey Minisheet Collection Set Slipcase', 'Bluey 2-Coin Minisheet Complete Set'],
    's1_impressions_pnc_colour': ['2024 Bluey Coloured Coin Postal Numismatic Cover PNC',
                                  '2024 $1 Coloured Bluey Limited Edition PNC',
                                  'Royal Australian Mint 2024 Bluey Bucks Limited Edition Coloured Coin $1 PNC'],
    's1_card_bingo': ['2024 $1 Bluey Dollarbucks Bingo Envelope Privymark Carded Coin'],
    's1_card_blueyfriends': ['2024 $1 Bluey Dollarbucks Bluey And Friends Envelope Privymark Carded Coin'],
    's1_card_blueybingofriends': ['2024 $1 Bluey Dollarbucks Bluey Bingo and Friends Envelope Privymark Coin'],
    's1_card_mumdad': ['2024 $1 Bluey Dollarbucks Mum And Dad Envelope Privymark Carded Coin'],
    's1_card_grannies': ['2024 $1 Bluey Dollarbucks The Grannies Envelope Privymark Carded Coin'],
    's1_card_stripes': ['2024 $1 Bluey Dollarbucks Uncle Stripe Aunty Trixie Envelope Privymark Coin',
                        '2024 Bluey Dollarbucks $1 Privy Mark Coin-in-Card Stripe Trixie and Nana'],
    's1_pnc_bluey': ['2024 Bluey PNC', '2024 $1 Bluey PNC envelope privymark', '2024 Bluey postal numismatic cover'],
    's1_pnc_radfrisky': ['2024 Bluey Rad Frisky PNC', '2024 Bluey Uncle Rad Frisky PNC', '2024 Bluey Rad and Frisky PNC'],
    's1_pnc_blueybingofriends': ['2024 Bluey Bingo Friends PNC', '2024 Bluey Bingo and Friends PNC'],
    's1_pnc_set_ten': ['2024 Bluey PNC set all 10', '2024 Bluey PNC complete set 10', '2024 Bluey PNC set 10 covers'],
    's2_xmas_unc': ['2025 Australia $1 One Dollar Bluey Coloured Christmas Uncirculated Coin',
                    '2025 $1 Coloured Uncirculated Coin Bluey Christmas',
                    'Bluey Christmas 2025 Dollar Buck $1 One Coloured Coin'],
    's2_xmas_silv': ['2025 $1 Bluey Christmas Coloured Fine Silver Proof Coin'],
    's1_xmas_stamp_pack_2024': ['2024 Bluey Christmas stamp pack', '2024 Bluey stamp pack Christmas', 'Bluey Christmas stamp pack 2024'],
    's3_till_bluey': ['2026 $2 Bluey Coloured Coin', '2026 Bluey $2 Coloured Coin Bluey till'],
    's3_till_bingo': ['2026 $2 Bingo Coloured Coin'],
    's3_proof_ab': ['2026 Bluey $2 Coloured AlBr Proof Coin', 'Bluey 2026 $2 Coloured Proof Coin'],
    's3_proof_silv': ['2026 $2 Fine Silver Bluey Coloured Proof Coin', '2026 Bluey Silver Proof Coin'],
    's3_sleepytime': ['2026 Bluey Sleepytime Privy Mark Coin in Card',
                      'Bluey coin sleepytime privy',
                      '2026 Bluey Sleepy Time Privy Mark'],
    's3_sleepytime_privy': ['2026 Bluey Sleepytime Privy Mark Coin in Card',
                            'Bluey coin sleepytime privy',
                            '2026 Bluey Sleepy Time Privy Mark'],
    's3_camping': ['2026 Bluey Camping Privy Mark Coin in Card',
                   '2026 Bluey Camping Privy Mark',
                   'Bluey coin camping privy'],
    's3_camping_privy': ['2026 Bluey Camping Privy Mark Coin in Card',
                         '2026 Bluey Camping Privy Mark',
                         'Bluey coin camping privy'],
    's3_babyrace': ['2026 Bluey Baby Race Privy Mark Coin in Card',
                    '2026 Bluey Baby Race Privy Mark',
                    'Bluey coin baby race privy'],
    's3_babyrace_privy': ['2026 Bluey Baby Race Privy Mark Coin in Card',
                          '2026 Bluey Baby Race Privy Mark',
                          'Bluey coin baby race privy'],
    's3_granny': ['2026 Bluey Granny Mobile Privy Mark Coin in Card',
                  '2026 Bluey Granny Mobile Privy Mark',
                  'Bluey coin granny mobile privy'],
    's3_granny_privy': ['2026 Bluey Granny Mobile Privy Mark Coin in Card',
                        '2026 Bluey Granny Mobile Privy Mark',
                        'Bluey coin granny mobile privy'],
    's3_rain': ['2026 Bluey Rain Privy Mark Coin in Card',
                '2026 Bluey Rain Privy Mark',
                'Bluey coin rain privy'],
    's3_rain_privy': ['2026 Bluey Rain Privy Mark Coin in Card',
                      '2026 Bluey Rain Privy Mark',
                      'Bluey coin rain privy'],
    's3_maxicard_pack': ['2026 Bluey maxicard pack', '2026 Bluey maxicard set', '2026 Bluey prepaid maxicard'],
    's3_folder': ['2026 Bluey $2 UNC Collector Folder tube',
                  '2026 Bluey Tube Folder Set',
                  '2026 Bluey 5 coin folder and tube set'],
    's3_sleepytime_insert': ['2026 Bluey Rare Coloured Sleepytime Coin'],
    's3_pnc_bingo': ['Bluey 2026 Bingo Hooray PNC'],
    '76604949': ['Bluey Sleepytime Limited Edition PNC',
                 '2026 Bluey Sleepytime postal numismatic cover',
                 'Bluey Sleepytime PNC'],
    '76604950': ['Heelers Proof PNC', 'Bluey Heelers Proof PNC'],
    '76604956': ['Bluey 2-coin PNC', 'Bluey $1 $2 2 coin PNC'],
    '76604957': ['Bluey boxed set of 5 minisheet collection', 'Bluey minisheet collection boxed set of 5'],
    '76604959': ['Bluey three coin PNC', 'Bluey 3-coin PNC', 'Bluey 3 coin PNC'],
    '76605600': ['Bingo 2-coin PNC', 'Bingo $1 $2 2 coin PNC'],
}


def _query_variants(coin_id, limit=None):
    out = list(QUERY_VARIANTS.get(coin_id) or [])
    return out[:limit] if limit is not None else out


def _query_dedupe(rows, keys=('title', 'price', 'url', 'sold_date')):
    seen, out = set(), []
    for r in rows:
        k = tuple(str(r.get(x) or '').lower() for x in keys)
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    return out


def _coinxchange_quantity(text):
    s = str(text or '').lower()
    if re.search(r'\bpair\b|\bpairs\b|\bboth\s+(?:bluey|bingo)\b', s):
        return 2
    denominated = re.findall(r'\$\d+\s*coins?\b', s)
    if len(denominated) >= 2:   # '$2 Coin & ... $2 Coin' is a bundle of that many coins
        return len(denominated)
    match = re.search(r'(?<![$\d])\b(\d+|one|two|three|four|five|six|seven|eight|nine|ten|twenty|fifty)\s*x?\s*(?:-|\s)?\s*(?:coin|coins|piece|pieces|pcs)\b', s)
    if match:
        return int(match.group(1)) if match.group(1).isdigit() else {
            'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
            'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
            'twenty': 20, 'fifty': 50,
        }[match.group(1)]
    match = re.search(r'\b(?:bag|roll|pack|set)\s+of\s+(\d+)\b', s)
    if match:
        return int(match.group(1))
    match = re.search(r'\b(\d+)\s*[x\u00d7]\s*(?:\$?\d|one|two|three)\b', s)
    if match:
        return int(match.group(1))
    # 'Boxed Set 5' / 'Boxed Set of 5' counts the coins inside, not the $2 face.
    match = re.search(r'\b(?:boxed|box)\s+(?:set\s+)?(?:of\s+)?(\d+)\b', s)
    if match:
        return int(match.group(1))
    return 1


# Product-format words the query asks for must appear in the listing title too:
# without this a "silver proof" query accepts plain uncirculated listings.
_REQUIRED_VARIANTS = (
    ('proof',), ('silver',), ('privy', 'privymark'), ('pnc', 'postal'), ('maxicard',),
    ('sealed', 'unopened'), ('special',),
)


def _required_format_groups(keywords):
    """Format groups the catalogue query demands, whatever a variant drops.

    Seller-wording variants widen the search net, but each result is gated
    only against its own variant. A variant that omits e.g. 'silver' must
    not widen the gate back to the cheaper product (Oct 2026: a plain
    $899 coloured proof matched the silver proof coin through a
    silver-less variant). Callers enforce these catalogue-level groups
    on every candidate regardless of variant.
    """
    tokens = set(re.findall(r'[a-z0-9]+', str(keywords or '').lower()))
    return [group for group in _REQUIRED_VARIANTS if set(group) & tokens]
# Listings that are never the collectable itself.
_JUNK_TITLE_TOKENS = {
    'replica', 'reproduction', 'fake', 'empty', 'sticker', 'stickers', 'poster',
    'plush', 'toy', 'lego', 'magnet', 'keyring', 'damaged',
}
_BUNDLE_TOKENS = {'set', 'sets', 'folder', 'folders', 'tube', 'tubes', 'bundle', 'bundles', 'collection', 'collections', 'bag', 'bags', 'roll', 'rolls', 'lot', 'lots', 'bulk', 'case', 'album', 'albums', 'pack', 'packs', 'pair', 'pairs'}
_NAMED_VARIANTS = (
    'bingo', 'muffin', 'muffinsocks', 'socks', 'stripe', 'stripes', 'trixie',
    'nana', 'rad', 'frisky', 'friend', 'friends', 'mum', 'dad', 'family',
    'granny', 'grannies', 'rain', 'camping', 'cricket', 'sleepytime',
    'sleepy', 'baby', 'race', 'heelers',
)
# Spelling/plural variants of one character or episode: a query naming any
# member must not exclude the others from eBay results.
_NAME_FAMILIES = (
    {'muffin', 'muffinsocks', 'socks'}, {'stripe', 'stripes', 'trixie', 'nana'},
    {'rad', 'frisky'}, {'friend', 'friends'}, {'mum', 'dad', 'chilli', 'bandit'},
    {'granny', 'grannies'}, {'sleepytime', 'sleepy'}, {'baby', 'race'},
)


def _ebay_query(keywords):
    """Keywords plus eBay minus-terms for formats and characters the coin is not.

    Keeps a Cricket silver proof search from returning the uncirculated coin
    (and vice versa) and one character's coin from returning another's.
    """
    tokens = set(re.findall(r'[a-z0-9]+', str(keywords or '').lower()))
    negatives = [t for t in ('proof', 'silver', 'privy', 'lot', 'bulk', 'replica') if t not in tokens]
    if not tokens & {'pnc', 'postal'}:
        negatives.append('pnc')
    if _coinxchange_quantity(keywords) == 1 and not tokens & {'set', 'folder', 'pack'}:
        negatives.append('set')
    if tokens & {'folder', 'tube'}:
        # Tube/folder sets come sealed, opened, or with the special coloured coin.
        if 'special' not in tokens:
            negatives.append('special')
        if 'opened' in tokens:
            negatives += ['sealed', 'unopened']
    negatives += [
        t for t in _NAMED_VARIANTS
        if t not in tokens and not any(t in fam and fam & tokens for fam in _NAME_FAMILIES)
    ]
    return f"{keywords} -({','.join(negatives)})" if negatives else str(keywords)


def _coinxchange_title_matches(title, keywords, allow_coloured=False, expected_years=None):
    title_tokens = set(re.findall(r'[a-z0-9]+', str(title or '').lower()))
    query_tokens = set(re.findall(r'[a-z0-9]+', str(keywords or '').lower()))
    if title_tokens & _JUNK_TITLE_TOKENS:
        return False
    # Every tracked product is a Bluey issue; broad queries such as 'till coin
    # 2026 coloured' otherwise match other series' coins.
    if not any(t.startswith('bluey') for t in title_tokens):
        return False
    # Bundles are different products unless the query itself asks for one.
    if (title_tokens & _BUNDLE_TOKENS) - query_tokens:
        return False
    for group in _REQUIRED_VARIANTS:
        if set(group) & query_tokens and not set(group) & title_tokens:
            return False
    years = {token for token in query_tokens if re.fullmatch(r'20\d{2}', token)}
    if not title_tokens or (years and not years.issubset(title_tokens)):
        return False
    # A year-less variant (e.g. 'Bluey 2-coin PNC') must not admit a title that
    # explicitly states a different year. Titles that omit the year still pass.
    if expected_years:
        title_years = {token for token in title_tokens if re.fullmatch(r'20\d{2}', token)}
        if title_years and not (title_years & expected_years):
            return False
    unrequested = {'proof', 'silver', 'privy', 'privymark', 'envelope', 'postal', 'pnc', 'card', 'sealed', 'unopened', 'opened', 'special'}
    # Impressions coins are coloured; sellers write 'Coloured' on nearly every
    # listing, so when the query allows it the word is descriptive, not a variant.
    if allow_coloured or 'coloured' in query_tokens or 'colored' in query_tokens:
        unrequested -= {'coloured', 'colored'}
    else:
        unrequested |= {'coloured', 'colored'}
    # PNC covers commonly mention the envelope privy mark even when the
    # query uses only PNC; those words identify the same product format.
    if query_tokens & {'pnc', 'postal'} and title_tokens & {'pnc', 'postal'}:
        unrequested -= {'privy', 'privymark', 'envelope', 'postal', 'pnc'}
    for variant in unrequested:
        if variant in title_tokens and variant not in query_tokens:
            return False
    named_variants = set(_NAMED_VARIANTS)
    # Sellers sometimes truncate Friends to Fr in the Bluey, Bingo & Friends PNC.
    if query_tokens & {'pnc', 'postal'} and 'bingo' in query_tokens and not query_tokens & {'friend', 'friends'}:
        if 'fr' in title_tokens or title_tokens & {'friend', 'friends'}:
            return False
    diff = (title_tokens & named_variants) - (query_tokens & named_variants)
    if any(t for t in diff if not any(t in fam and (fam & query_tokens) for fam in _NAME_FAMILIES)):
        return False
    if query_tokens & {'pnc', 'postal'}:
        expected_names = query_tokens & named_variants
        if expected_names and not any(
            name in title_tokens or any(name in fam and fam & title_tokens for fam in _NAME_FAMILIES)
            for name in expected_names
        ):
            return False
    stop = {'a', 'and', 'au', 'australia', 'australian', 'coin', 'coins', 'dollar',
            'dollars', 'for', 'in', 'new', 'of', 'the', 'unc', 'uncirculated', 'with'}
    identity = query_tokens - stop - years - {'1', '2'}
    title_tokens |= {t + 's' for t in title_tokens if t.startswith('dollarbuck')}
    if allow_coloured and 'till' in title_tokens:
        title_tokens.add('coloured')  # 2026 till coins are the coloured ones, however titled
    if 'sleepytime' in identity and {'sleepy', 'time'}.issubset(title_tokens):
        title_tokens.add('sleepytime')
    if 'sleepy' in identity and 'sleepytime' in title_tokens:
        title_tokens.add('sleepy')
    if 'time' in identity and 'sleepytime' in title_tokens:
        title_tokens.add('time')
    if len(identity & title_tokens) < min(2, len(identity)):
        return False
    return _coinxchange_quantity(title) == _coinxchange_quantity(keywords)


def _coinxchange_buy_options(retailer, keywords, coin_id=None):
    # Till coins are listed as plain '2026 $2 Bluey ... Coloured Coin': drop the
    # words sellers rarely use (as the eBay path does) before searching/matching.
    # The catalogue query is tried first, then seller-wording variants, until
    # enough matching asks are found.
    expected_years = {t for t in re.findall(r'[a-z0-9]+', str(keywords or '').lower()) if re.fullmatch(r'20\d{2}', t)}
    queries = [keywords] + _query_variants(coin_id, MAX_ACTIVE_QUERIES - 1)
    page_url = None
    matched = []
    required = _required_format_groups(keywords)
    for query in queries:
        orig_tokens = set(re.findall(r'[a-z0-9]+', str(query or '').lower()))
        # The 2026 till coins are the coloured ones; for other years 'coloured' is a different product.
        allow_coloured = _allow_coloured(query, coin_id)
        kw = _browse_keywords(query)
        if page_url is None:
            page_url = retailer['search_url'].replace('{q}', urllib.parse.quote(kw))
        listings = _scrape_coinxchange(kw, sold_only=False) or []
        for listing in listings:
            if not _coinxchange_title_matches(listing.get('title'), kw, allow_coloured,
                                                      expected_years=expected_years):
                continue
            listing_tokens = set(re.findall(r'[a-z0-9]+', str(listing.get('title') or '').lower()))
            if not all(set(group) & listing_tokens for group in required):
                continue
            matched.append(listing)
        matched = _query_dedupe(matched, ('title', 'price', 'url'))
        if len(matched) >= 10:
            break
    matched.sort(key=lambda l: (l.get('price') is None, l.get('price') or 0))
    if not matched:
        return [{'retailer_id': retailer['id'], 'name': retailer['name'],
                 'price': None, 'available': True, 'url': page_url, 'link_only': True}]
    return [{
        'retailer_id': retailer['id'],
        'name':        retailer['name'],
        'price':       l['price'],
        'available':   True,
        'url':         l.get('url') or page_url,
        'title':        l.get('title'),
        'currency':     'AUD',
        'price_type':   'asking',
        'postage':      l.get('postage'),
        'landed_price': round(l['price'] + l['postage'], 2) if l.get('price') is not None and l.get('postage') is not None else None,
        'link_only':   l['price'] is None,
    } for l in sorted(matched, key=_buy_total_sort_key)[:10]]


def _get_ebay_token(timeout=10):
    """Mint (or reuse) an eBay OAuth2 application access token via the
    client-credentials grant. Raises on failure — callers treat that as
    'Browse API unavailable' and fall back accordingly."""
    with _ebay_token_lock:
        if _ebay_token['value'] and time.time() < _ebay_token['expires_at'] - 60:
            return _ebay_token['value']

    creds = base64.b64encode(f'{EBAY_CLIENT_ID}:{EBAY_CLIENT_SECRET}'.encode()).decode()
    body  = urllib.parse.urlencode({
        'grant_type': 'client_credentials',
        'scope':      EBAY_OAUTH_SCOPE,
    }).encode()
    req = urllib.request.Request(EBAY_OAUTH_URL, data=body, headers={
        'Authorization': f'Basic {creds}',
        'Content-Type':  'application/x-www-form-urlencoded',
    }, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read())

    token = data['access_token']
    with _ebay_token_lock:
        _ebay_token['value']      = token
        _ebay_token['expires_at'] = time.time() + data.get('expires_in', 7200)
    return token


def _ebay_oauth_http_error_summary(error):
    """Return only bounded, non-secret OAuth error fields suitable for logs."""
    details = []
    try:
        payload = json.loads(error.read(8192).decode('utf-8', 'replace'))
    except Exception:
        payload = {}

    if isinstance(payload, dict):
        for field in ('error', 'error_description'):
            value = payload.get(field)
            if not isinstance(value, str):
                continue
            for secret in (EBAY_CLIENT_ID, EBAY_CLIENT_SECRET):
                if secret:
                    value = value.replace(secret, '[redacted]')
            value = ' '.join(''.join(
                char if char.isprintable() else ' ' for char in value
            ).split())[:240]
            if value:
                details.append(f'{field}={value!r}')

    status = getattr(error, 'code', 'unknown')
    return f'HTTP {status}' + (f'; {"; ".join(details)}' if details else '')


def _ebay_postage(item):
    """Cheapest known postage from a Browse item's shippingOptions.

    0.0 when any option is free; None when eBay gives no fixed cost (calculated
    or missing), so the caller must not assume free postage.
    """
    costs = []
    for option in item.get('shippingOptions') or []:
        if not isinstance(option, dict):
            continue
        if option.get('shippingCostType') == 'FREE':
            return 0.0
        cost = (option.get('shippingCost') or {}).get('value')
        if cost not in (None, ''):
            try:
                costs.append(round(float(cost), 2))
            except (TypeError, ValueError):
                continue
    return min(costs) if costs else None


def _market_median(coin_id):
    """Sold-item median for a coin from manual_ebay_sales.json or cache (includes postage). Delivered total = sale_price + shipping_price. The stored median_price is item-price only and is not returned directly; the median is recomputed from delivered totals.

    Excludes multi-coin bundles, sets, lots, and price outliers so the median reflects
    genuine individual coin sales, eliminating the set/bundle skew (e.g. median ~$12.95
    vs mean $44.67 skew in the raw s1_bluey sample).
    None unless the sample has at least BARGAIN_MIN_SALES matched sales.
    """
    entry = {}
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), MANUAL_EBAY_SALES_FILE)
        with open(path, 'r', encoding='utf-8') as f:
            entry = (json.load(f).get('coins') or {}).get(coin_id) or {}
    except (OSError, json.JSONDecodeError, AttributeError):
        entry = {}

    # stored median_price is item-price only (excludes postage) - not used when including postage

    coin = COIN_BY_ID.get(coin_id)
    if not coin:
        return None

    # Gather candidate completed sales from manual imports and cache
    candidates = list(entry.get('products') or [])
    cached_entry = {}
    with _lock:
        cached_entry = _cache.get(coin_id, {}).get('ebay') or {}
    if not cached_entry:
        try:
            cache_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), CACHE_FILE)
            with open(cache_path, 'r', encoding='utf-8') as cf:
                cached_entry = (json.load(cf).get(coin_id) or {}).get('ebay') or {}
        except (OSError, json.JSONDecodeError):
            cached_entry = {}

    candidates += list(cached_entry.get('products') or [])
    candidates += list(cached_entry.get('historical_products') or [])

    kw = coin.get('ebay_kw') or coin.get('search') or ''
    allow_coloured = _allow_coloured(kw, coin_id)

    valid_prices = []
    seen = set()
    for p in candidates:
        if not isinstance(p, dict):
            continue
        _item = _parse_price(p.get('sale_price') or p.get('price'))
        # Unknown postage is not free postage: use the stated delivered total
        # when postage is known, otherwise the item price alone.
        _ship_raw = p.get('shipping_price', p.get('postage'))
        _ship = _parse_price(_ship_raw) if _ship_raw not in (None, '') else None
        price = round(_item + _ship, 2) if _item and _ship else _item
        if not price or price <= 0:
            continue
        title = p.get('title') or ''
        # One row per real sale: the same title, price and date is one sale even
        # when a pasted row and a ledger row both carry it.
        key = (title.strip().lower(), price, str(p.get('date_sold') or '').lstrip('0'))
        if key in seen:
            continue
        seen.add(key)

        if not _coinxchange_title_matches(title, kw, allow_coloured=allow_coloured):
            continue

        cid = coin_id
        kw_lower = kw.lower()
        if 'till' in kw_lower or cid in ('s1_bluey', 's1_bingo', 's3_till_bluey', 's3_till_bingo'):
            min_b, max_b = 1.0, 60.0
        elif 'silver' in kw_lower or cid in ('s1_proof_silver', 's1_impressions_pnc_silver', 's2_xmas_silv', 's3_proof_silv', 's4_cricket_proof'):
            min_b, max_b = 50.0, 3000.0
        elif 'proof' in kw_lower or cid in ('s1_proof_coloured', 's3_proof_ab', 's1_coloured_insert_variant', 's3_sleepytime_insert'):
            min_b, max_b = 20.0, 800.0
        elif 'folder' in kw_lower or 'tube' in kw_lower or 'set' in kw_lower:
            min_b, max_b = 15.0, 600.0
        elif 'pnc' in kw_lower or 'postal' in kw_lower or 'pin' in kw_lower:
            min_b, max_b = 8.0, 450.0
        else:
            min_b, max_b = 5.0, 300.0

        if not (min_b <= price <= max_b):
            continue

        valid_prices.append(price)

    if len(valid_prices) < BARGAIN_MIN_SALES:
        return None

    valid_prices.sort()
    mid = len(valid_prices) // 2
    med = valid_prices[mid] if len(valid_prices) % 2 else (valid_prices[mid - 1] + valid_prices[mid]) / 2.0
    return round(float(med), 2)


def _deal_fields(item_price, postage, market_median):
    """Landed cost and discount against the market median.

    The median includes postage (delivered total), so a bargain needs known postage and a
    landed price at least BARGAIN_DISCOUNT_PCT below it. Unknown postage gives
    no bargain rather than a guess.
    """
    landed = round(item_price + postage, 2) if postage is not None else None
    fields = {'postage': postage, 'landed_price': landed, 'market_median': market_median,
              'discount_pct': None, 'is_bargain': False}
    if landed is None or market_median is None:
        return fields
    discount = (market_median - landed) / market_median * 100
    fields['discount_pct'] = round(discount, 1)
    fields['is_bargain'] = discount >= BARGAIN_DISCOUNT_PCT
    return fields


def _ebay_browse_search_page(keywords, limit=200, offset=0, sort='price', timeout=12):
    """Return one Browse API page, its total, and whether it parsed safely."""
    if not (EBAY_CLIENT_ID and EBAY_CLIENT_SECRET):
        return [], None, False

    try:
        token = _get_ebay_token(timeout=timeout)
    except Exception as e:
        print(f'eBay OAuth token error: {type(e).__name__}')
        return [], None, False

    params = urllib.parse.urlencode({
        'q': keywords,
        'limit': str(limit),
        'offset': str(offset),
        'filter': 'buyingOptions:{FIXED_PRICE}',
        'sort': sort,
    })
    req = urllib.request.Request(f'{EBAY_BROWSE_URL}?{params}', headers={
        'Authorization': f'Bearer {token}',
        'X-EBAY-C-MARKETPLACE-ID': EBAY_MARKETPLACE,
        'Accept': 'application/json',
        **_ebay_enduserctx_headers(),
    })
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                data = json.loads(response.read())
            break
        except urllib.error.HTTPError as e:
            if e.code == 401:
                with _ebay_token_lock:
                    _ebay_token['value'] = None
            retryable = e.code == 429 or 500 <= e.code <= 599
            error_name = str(e.code)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            retryable = True
            error_name = type(e).__name__
        except (ValueError, TypeError) as e:
            print(f'eBay Browse API invalid response: {type(e).__name__}')
            return [], None, False
        if not retryable or attempt == 2:
            print(f'eBay Browse API error at offset {offset}: {error_name}')
            return [], None, False
        time.sleep(random.uniform(0.02, 0.08) * (attempt + 1))

    if not isinstance(data, dict):
        return [], None, False
    try:
        total = int(data['total'])
    except (KeyError, TypeError, ValueError):
        return [], None, False
    # eBay omits itemSummaries entirely when a query matches nothing; that is a
    # valid empty page, not a malformed response. A missing list with a
    # non-zero total is still treated as a failure.
    summaries = data.get('itemSummaries')
    if summaries is None and total == 0:
        summaries = []
    if not isinstance(summaries, list):
        return [], None, False
    if total < 0 or offset > total or (not summaries and offset < total):
        return [], total, False

    items = []
    for it in summaries:
        if not isinstance(it, dict):
            return [], total, False
        price = _parse_price((it.get('price') or {}).get('value'))
        if price is None:
            return [], total, False
        condition = it.get('condition') or ''
        items.append({
            'price': price,
            'postage': _ebay_postage(it),
            'title': it.get('title') or '',
            'url': it.get('itemWebUrl'),
            'subtitle': condition[:40] if condition else None,
        })
    return items, total, True


def _ebay_browse_search(keywords, limit=5):
    """
    Query eBay's own Browse API for active Buy It Now listings.
    Returns list of {'price', 'title', 'url', 'subtitle'}. Requires
    EBAY_CLIENT_ID/EBAY_CLIENT_SECRET; returns [] if unset or on any error.
    """
    items, total, ok = _ebay_browse_search_page(keywords, limit, 0)
    if not ok:
        return []
    # Browse returns at most `limit` rows. A full page (or an explicit larger
    # total) cannot prove that the listing search was exhaustive.
    search_truncated = len(items) >= limit or total > len(items)
    for item in items:
        item['_search_truncated'] = search_truncated
    return items


def _ebay_rapidapi_search(keywords):
    """
    Query the RapidAPI real-time-ebay reseller for active Buy It Now
    listings. Returns list of {'price', 'title', 'url', 'subtitle'}.
    Requires RAPIDAPI_KEY; returns [] if unset or on any error.
    """
    if not RAPIDAPI_KEY:
        return []

    q   = urllib.parse.quote(keywords)
    url = f'{EBAY_LIVE_URL}?query={q}&region=15&buyNow=true&sortBy=price_asc'
    req = urllib.request.Request(url, headers={
        'x-rapidapi-host': EBAY_LIVE_HOST,
        'x-rapidapi-key':  RAPIDAPI_KEY,
        'Accept':          'application/json',
    })
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read())
    except Exception as e:
        print(f'eBay live API error: {e}')
        return []

    # Normalise across known response shapes
    results = (
        data.get('results') or
        data.get('items')   or
        data.get('data', {}).get('results') or
        []
    )

    search_truncated = len(results) >= 5
    items = []
    for p in results[:5]:
        # Price may be nested {"value": "32.50"} or a plain string/number
        raw_price = p.get('price') or p.get('currentPrice') or p.get('buyItNowPrice')
        if isinstance(raw_price, dict):
            raw_price = raw_price.get('value') or raw_price.get('amount')
        price = _parse_price(raw_price)
        if not price:
            continue

        link = p.get('link') or p.get('url') or p.get('itemUrl') or p.get('itemWebUrl')
        condition = str(p.get('condition') or p.get('conditionDisplayName') or '')

        items.append({
            'price':    price,
            'title':    str(p.get('title') or ''),
            'url':      link,
            'subtitle': condition[:40] if condition else None,
            '_search_truncated': search_truncated,
        })
    return items


def _browse_keywords(keywords):
    """Browse query: drop words sellers rarely use and pluralise Dollarbuck.

    'coin' is kept after a quantity ('3 coin', 'ten coin') so set sizes survive.
    """
    drop = {'till', 'coin', 'circulation'}
    qty = {'1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '20', '50', 'x',
           'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten', 'twenty', 'fifty'}
    words, prev = [], ''
    for w in str(keywords or '').split():
        lw = w.lower()
        keep_coin = lw == 'coin' and (prev in qty or bool(re.fullmatch(r'\d+x?', prev)))
        if lw not in drop or keep_coin:
            words.append('Dollarbucks' if lw == 'dollarbuck' else w)
        prev = lw
    return ' '.join(words)


def _buy_total_sort_key(option):
    """Known delivery totals first; unknown postage is never treated as free."""
    price = option.get('price')
    shipping = option.get('postage')
    if not isinstance(price, (int, float)):
        return (2, float('inf'))
    if not isinstance(shipping, (int, float)) or shipping < 0:
        return (1, price)
    return (0, price + shipping)


def _listing_key(option):
    """Identity of one marketplace listing.

    Search variants return the same item with a different query string in the
    URL, so the eBay item number is used when present and the query string is
    stripped otherwise.
    """
    url = str(option.get('url') or '')
    match = re.search(r'/itm/(\d+)', url)
    if match:
        return (option.get('retailer_id'), 'itm', match.group(1))
    if not url:
        # No link to compare: keep anonymous rows distinct rather than merging
        # unrelated retailers that only share a name.
        return (option.get('retailer_id'), 'anon', option.get('name'), option.get('price'))
    return (option.get('retailer_id'), 'url', url.split('?', 1)[0])


def _dedupe_listings(options):
    """Keep the first (best-sorted) row for each distinct listing."""
    seen = set()
    unique = []
    for option in options:
        key = _listing_key(option)
        if key in seen:
            continue
        seen.add(key)
        unique.append(option)
    return unique


# 2026 Impressions Release 1 coin products; their search also matches stamp & pin covers.
_IMPRESSIONS_COIN_IDS = frozenset({
    '76604957',
    '76604959',
    '76604956',
    '76605600',
    '76604958',
    '76604951',
    '76604950',
    '76604949',
})


def _allow_coloured(keywords, coin_id=None):
    """Whether 'coloured' is descriptive rather than a variant for this query.

    The 2026 till coins are the coloured ones, and every Impressions coin is
    coloured too. Sellers write 'Coloured' on nearly every listing, so a gate
    that treats the word as an unrequested variant blocks real listings.
    """
    tokens = set(re.findall(r'[a-z0-9]+', str(keywords or '').lower()))
    if 'till' in tokens and '2026' in tokens:
        return True
    if coin_id in _IMPRESSIONS_COIN_IDS:
        return True
    return 'coloured' in tokens or 'colored' in tokens


def _ebay_live_options(retailer, keywords, coin_id=''):
    """
    Fetch active eBay AU Buy It Now listings from eBay's Browse API.
    RAPIDAPI_KEY belongs to the completed-sales service, not the unconfigured
    real-time-ebay host; trying to reuse it there produced HTTP 404s. If
    Browse API credentials are unavailable, return an affiliate search link.
    """
    expected_years = {t for t in re.findall(r'[a-z0-9]+', str(keywords or '').lower()) if re.fullmatch(r'20\d{2}', t)}
    # Impressions PNC titles usually omit the year, which the year gate would
    # reject; the stamp & pin exclusion below keeps the covers out instead.
    if coin_id in _IMPRESSIONS_COIN_IDS:
        keywords = re.sub(r'20\d{2}', ' ', keywords).strip()
    # Cheapest-first over a wide page, then keep only titles that really are
    # this coin; the 5 cheapest raw results are usually other products.
    # The Browse 'q' parameter is capped in length, so the exclusion list from
    # _ebay_query() (used for the search link) is not sent; the title gate below
    # does that filtering.
    # Till/circulation coins are listed as just '2024 Bluey $1 Dollarbucks', so
    # 'till'/'coin' in the query would hide them; match on the cleaned keywords.
    # Seller-wording variants widen the net; each result is gated against the
    # query that found it.
    items = []
    seen_listings = set()
    required = _required_format_groups(keywords)
    for query in [keywords] + _query_variants(coin_id, MAX_ACTIVE_QUERIES - 1):
        browse_kw = _browse_keywords(query)
        for it in _ebay_browse_search(browse_kw, limit=100):
            title = re.sub(r'(?i)(?<![a-z])dollarbuck(?![a-z])', 'Dollarbucks', it.get('title') or '')
            if not _coinxchange_title_matches(title, browse_kw,
                                              allow_coloured=_allow_coloured(query, coin_id),
                                              expected_years=expected_years):
                continue
            title_tokens = set(re.findall(r'[a-z0-9]+', str(title).lower()))
            # 2026 Impressions coins: 'PNC' also matches the stamp & pin covers.
            if coin_id in _IMPRESSIONS_COIN_IDS and title_tokens & {'stamp', 'pin'}:
                continue
            if not all(set(group) & title_tokens for group in required):
                continue
            # A listing shows once even when several search variants find it.
            key = _listing_key({'retailer_id': retailer['id'], 'url': it.get('url')})
            if key in seen_listings:
                continue
            seen_listings.add(key)
            items.append(it)
        if len(items) >= 10:
            break
    if not items:
        return _link_only_option(retailer, keywords, coin_id=coin_id)

    q = urllib.parse.quote(keywords)
    market_median = _market_median(coin_id)
    out = []
    search_truncated = len(items) >= 10 or any(
        bool(it.get('_search_truncated')) for it in items)
    for it in items:
        url = it.get('url')
        safe_link = url if url and str(url).startswith('http') else retailer['search_url'].replace('{q}', q)
        out.append({
            'retailer_id': retailer['id'],
            'name':        retailer['name'],
            'price':       it['price'],
            'price_type':  'asking',
            'available':   True,
            'url':         affiliate_url(safe_link, coin_id=coin_id, source='ebay_buy'),
            'link_only':   False,
            'title':       it.get('title') or '',
            'subtitle':    it.get('subtitle'),
            '_search_truncated': search_truncated,
            '_tracking_url': safe_link,
            **_deal_fields(it['price'], it.get('postage'), market_median),
        })

    return sorted(out, key=_buy_total_sort_key)[:10]


def _ebay_live_tracking_options(retailer, keywords, coin_id='', details=False, page_budget=6):
    """Fetch all paginated, product-matched eBay results for durable tracking.

    Returns (items, complete). Any failed page or Browse API's 10,000-result
    ceiling marks the snapshot incomplete. An empty complete result is valid.
    """
    expected_years = {t for t in re.findall(r'[a-z0-9]+', str(keywords or '').lower())
                      if re.fullmatch(r'20\d{2}', t)}
    if coin_id in _IMPRESSIONS_COIN_IDS:
        keywords = re.sub(r'20\d{2}', ' ', keywords).strip()
    required = _required_format_groups(keywords)
    # Tracking writes durable product associations, so use the same strict
    # catalogue matcher as sold-history ingestion after the broad search gate.
    # Import lazily: api.prices imports server in serverless deployments.
    try:
        from api import prices as api_prices
        product = next((p for p in api_prices.COINS if p.get('id') == coin_id), None)
    except Exception:
        product = None
        api_prices = None
    if not product:
        return ([], False, False) if details else ([], False)
    found = {}
    complete = True
    absences = True
    pages = 0
    # Stay inside the 10s function limit while still giving each query one
    # page: a 1s ceiling was short enough to drop real results entirely.
    deadline = time.monotonic() + 8.0 if details else None
    for query in [keywords] + _query_variants(coin_id, MAX_ACTIVE_QUERIES - 1):
        browse_kw = _browse_keywords(query)
        offset = 0
        total = None
        query_seen = set()
        while total is None or offset < total:
            if details and pages >= page_budget:
                absences = False
                print(f'partial {coin_id}: page budget at offset {offset}')
                break
            kwargs = {}
            if details:
                remaining = deadline - time.monotonic()
                if remaining < 1.5:
                    absences = False
                    print(f'partial {coin_id}: time budget at offset {offset}')
                    break
                kwargs = {'timeout': min(6.0, remaining)}
            page, page_total, ok = _ebay_browse_search_page(
                browse_kw, limit=200, offset=offset, sort='newlyListed', **kwargs)
            pages += 1
            if not ok:
                complete = False
                break
            if total is None:
                total = page_total
            elif page_total != total:
                absences = False
                print(f'partial {coin_id}: total drift at offset {offset}')
            if total > 10000:
                absences = False
                total = 10000
            if offset + len(page) < total and len(page) != 200:
                absences = False
                print(f'partial {coin_id}: short page at offset {offset}')
                total = offset + len(page)
            for it in page:
                title = re.sub(r'(?i)(?<![a-z])dollarbuck(?![a-z])',
                               'Dollarbucks', it.get('title') or '')
                if not _coinxchange_title_matches(
                        title, browse_kw,
                        allow_coloured=_allow_coloured(query, coin_id),
                        expected_years=expected_years):
                    continue
                title_tokens = set(re.findall(r'[a-z0-9]+', title.lower()))
                if coin_id in _IMPRESSIONS_COIN_IDS and title_tokens & {'stamp', 'pin'}:
                    continue
                if not all(set(group) & title_tokens for group in required):
                    continue
                if not api_prices._product_matches_live_listing(title, product):
                    continue
                item_url = str(it.get('url') or '')
                parsed = urllib.parse.urlsplit(item_url)
                host = (parsed.hostname or '').lower()
                if (host not in {'ebay.com.au', 'www.ebay.com.au'}
                        or not re.fullmatch(r'/itm/(?:[^/]+/)?[0-9]{5,20}/?', parsed.path)
                        or not title.strip() or it.get('price') is None):
                    complete = False
                    break
                key = _listing_key({'retailer_id': retailer['id'], 'url': it.get('url')})
                if not key:
                    complete = False
                    continue
                if key in query_seen:
                    # A duplicate across pages means the result set shifted
                    # during pagination; do not infer absences from that run.
                    absences = False
                    print(f'partial {coin_id}: duplicate {key} at offset {offset}')
                    continue
                query_seen.add(key)
                option = {
                    'retailer_id': retailer['id'],
                    'name': retailer['name'],
                    'price': it['price'],
                    # Carried into the active-offer projection: a tracking
                    # snapshot without postage would publish a bare item price.
                    'postage': it.get('postage'),
                    'price_type': 'asking',
                    'available': True,
                    'url': item_url,
                    'link_only': False,
                    'title': it.get('title') or '',
                    'subtitle': it.get('subtitle'),
                }
                previous = found.get(key)
                if previous and (previous['title'] != option['title']
                                 or previous['price'] != option['price']):
                    complete = False
                    break
                found[key] = option
            if not complete:
                break
            if total == 0 or offset + len(page) >= total:
                break
            offset += 200
        if not complete:
            break
    result = sorted(found.values(), key=_buy_total_sort_key)
    return (result, complete, absences and complete) if details else (result, complete)


def _link_only_option(retailer, keywords, coin_id=''):
    q = urllib.parse.quote(_ebay_query(keywords) if retailer.get('id') == 'ebay' else keywords)
    raw_url = retailer['search_url'].replace('{q}', q)
    aff_url = affiliate_url(raw_url, coin_id=coin_id, source='ebay_search')
    return [{'retailer_id': retailer['id'], 'name': retailer['name'],
              'price': None, 'available': True,
              'url': aff_url, 'link_only': True}]


def _manual_price_is_fresh(entry):
    """Manual retailer prices require an explicit recent checkedAt timestamp."""
    try:
        checked_at = float(entry.get('checkedAt'))
    except (AttributeError, TypeError, ValueError):
        return False
    age = time.time() - checked_at
    return 0 <= age <= 7 * 24 * 3600


def _load_manual():
    try:
        with open(MANUAL_PRICES_FILE, 'r') as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def get_buy_options(coin_id, keywords):
    # Fast path: valid cached result.
    with _lock:
        cached = _buy_cache.get(coin_id)
    if cached and (time.time() - cached['fetchedAt']) < BUY_CACHE_TTL:
        return cached['options']

    # Single-flight deduplication: if another thread is already scraping this
    # coin, reject immediately rather than blocking. Blocking would pin the
    # caller's thread for the full scrape duration (up to n_retailers × 12 s),
    # which is the same resource exhaustion we are trying to prevent.
    with _inflight_lock:
        if coin_id in _inflight:
            raise _BusyError()
        _inflight.add(coin_id)

    # Global concurrency cap: reject immediately if all scrape slots are taken.
    if not _buy_options_sem.acquire(blocking=False):
        with _inflight_lock:
            _inflight.discard(coin_id)
        raise _BusyError()

    try:
        # Re-check cache now that we hold a semaphore slot (another thread may
        # have just finished the same coin while we acquired the slot).
        with _lock:
            cached = _buy_cache.get(coin_id)
        if cached and (time.time() - cached['fetchedAt']) < BUY_CACHE_TTL:
            return cached['options']

        manual  = _load_manual()
        options = []

        for r in RETAILERS:
            rid = r['id']

            # Manual prices only count as current when recently verified.
            if (coin_id in manual and rid in manual[coin_id]
                    and _manual_price_is_fresh(manual[coin_id][rid])):
                m = manual[coin_id][rid]
                q = urllib.parse.quote(keywords)
                try:
                    postage = float(m['postage']) if m.get('postage') is not None else None
                except (TypeError, ValueError):
                    postage = None
                options.append({
                    'retailer_id': rid,
                    'name':        r['name'],
                    'price':       m.get('price'),
                    'postage':     postage,
                    'available':   m.get('available', True),
                    'price_type':  'asking' if m.get('price') is not None else None,
                    'checkedAt':   m.get('checkedAt'),
                    'subtitle':    m.get('subtitle'),
                    'url':         affiliate_url(
                        m.get('url') or r['search_url'].replace('{q}', q),
                        coin_id=coin_id, source='ebay_search'),
                    'link_only':   m.get('price') is None,
                })
                continue

            try:
                if r['type'] == 'shopify':
                    results = _shopify_options(r, keywords)
                elif r['type'] == 'jsonld':
                    results = _jsonld_options(r, keywords)
                elif r['type'] == 'coinxchange':
                    results = _coinxchange_buy_options(r, keywords, coin_id=coin_id)
                elif r['type'] == 'ebay_live':
                    results = _ebay_live_options(r, keywords, coin_id=coin_id)
                elif r['type'] == 'cashconverters':
                    results = _cashconverters_options(r, keywords)
                else:
                    results = []
            except Exception as e:
                print(f'Buy-panel scrape fail [{rid}]: {e}')
                results = []

            options.extend(results if results else _link_only_option(r, keywords, coin_id=coin_id))

        priced    = sorted(_dedupe_listings([o for o in options if not o['link_only'] and o['price'] is not None]),
                           key=_buy_total_sort_key)
        for option in priced:
            option.setdefault('price_type', 'asking')
        link_only = [o for o in options if o['link_only'] or o['price'] is None]

        final = priced[:10] + link_only
        with _lock:
            _buy_cache[coin_id] = {'options': final, 'fetchedAt': time.time()}
        return final
    finally:
        _buy_options_sem.release()
        with _inflight_lock:
            _inflight.discard(coin_id)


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


# ── REQUEST HANDLER ──────────────────────────────────────────────────────────
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _json(self, status, body, extra_headers=None):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(payload)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.path == '/api/prices':
            with _lock:
                snapshot = dict(_cache)
            self._json(200, _strip_seller_names(snapshot))
            return

        if self.path.startswith('/api/price-history'):
            # /api/price-history            → all snapshots for all coins
            # /api/price-history?coinId=X&days=90 → filtered
            from urllib.parse import urlparse, parse_qs
            qs = parse_qs(urlparse(self.path).query)
            coin_id = (qs.get('coinId') or [''])[0]
            try:
                days = int((qs.get('days') or ['0'])[0])
            except ValueError:
                days = 0
            # filter history list
            hist = list(_price_history)
            if days > 0:
                hist = hist[-days:]
            if coin_id:
                hist = [
                    {'date': h['date'], **(h.get('coins', {}).get(coin_id) or {})}
                    for h in hist if coin_id in (h.get('coins') or {})
                ]
            self._json(200, _strip_seller_names({
                'snapshots': hist,
                'count':     len(hist),
                'coinId':    coin_id or None,
            }))
            return

        if self.path in ('/health', '/healthz'):
            self._json(200, {
                'status': 'ok',
                'cache_count': len(_cache),
                'uptime_seconds': int(time.monotonic() - _start_time),
            })
            return

        if self.path in ('/', '/index.html'):
            accept = self.headers.get('Accept', '')
            if 'text/markdown' in accept:
                entry = ('llms.txt', 'text/markdown; charset=utf-8')
            else:
                entry = STATIC_FILES.get(self.path)
        else:
            entry = STATIC_FILES.get(self.path)

        if entry is None:
            self.send_response(404)
            self.end_headers()
            return
        fname, ctype = entry
        if not os.path.isabs(fname):
            fname = os.path.join(os.path.dirname(__file__), fname)
        try:
            with open(fname, 'rb') as f:
                data = f.read()
        except FileNotFoundError:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        if ctype.startswith('text/html'):
            self.send_header('X-Robots-Tag', 'index, follow')
            self.send_header('Link', '</.well-known/api-catalog>; rel="api-catalog", </openapi.json>; rel="service-desc", </llms.txt>; rel="service-doc", </sitemap.xml>; rel="sitemap", </auth.md>; rel="describedby", </.well-known/ai-catalog.json>; rel="ai-catalog"')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        if self.path == '/api/affiliate-redirect':
            length = int(self.headers.get('Content-Length', 0))
            if length > MAX_BODY_BYTES:
                self._json(413, {'error': 'Request body too large.'})
                return
            try:
                self.connection.settimeout(5)
                try:
                    raw = self.rfile.read(length)
                finally:
                    self.connection.settimeout(None)
                body = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                self._json(400, {'error': 'Invalid JSON.'})
                return
            except OSError:
                self._json(400, {'error': 'Request read timed out.'})
                return
            url = str(body.get('url', ''))
            coin_id = str(body.get('coinId', ''))
            source = str(body.get('source', 'ebay'))
            aff = affiliate_url(url, coin_id=coin_id, source=source)
            self._json(200, {'url': aff, 'is_affiliate': aff != url})
            return

        if self.path != '/api/buy-options':
            self.send_response(404)
            self.end_headers()
            return

        if _is_rate_limited(_client_ip(self.headers, self.client_address)):
            self._json(429, {'error': 'Too many requests.'})
            return

        length = int(self.headers.get('Content-Length', 0))
        if length > MAX_BODY_BYTES:
            self._json(413, {'error': 'Request body too large.'})
            return
        try:
            self.connection.settimeout(5)
            try:
                raw = self.rfile.read(length)
            finally:
                self.connection.settimeout(None)
            body = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            self._json(400, {'error': 'Invalid JSON.'})
            return
        except OSError:
            self._json(400, {'error': 'Request read timed out.'})
            return

        coin_id = str(body.get('coinId', ''))
        if not coin_id or coin_id not in COIN_BY_ID:
            self._json(400, {'error': 'Unknown coinId.'})
            return
        keywords = COIN_BY_ID[coin_id]['search']

        try:
            self._json(200, {'options': get_buy_options(coin_id, keywords)})
        except _BusyError:
            self._json(503, {'error': 'Server busy, please try again shortly.'},
                       extra_headers={'Retry-After': '10'})


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    print(f'Bluey Coin Tracker — http://0.0.0.0:{port}')
    if not RAPIDAPI_KEY:
        print('WARNING: RAPIDAPI_KEY not set — eBay data will not auto-refresh.')
    threading.Thread(target=_refresh_worker, daemon=True).start()
    ThreadingHTTPServer(('0.0.0.0', port), Handler).serve_forever()

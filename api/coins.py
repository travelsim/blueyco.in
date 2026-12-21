"""Serve the full catalogue index at /coins.

vercel.json rewrites /coins to /api/coins. Before this page existed the 79
product pages were reachable only through sitemap.xml: the homepage builds its
coin tree in JavaScript, so a crawler that does not render saw ten internal
links and none of them was a product. This page is plain server-rendered HTML
that links every product, so discovery no longer depends on JavaScript or on
Google reprocessing the sitemap.

Pages come from coin-pages.json, built by scripts/build_coin_pages.js.
"""
import html
import json
import os
import re
from http.server import BaseHTTPRequestHandler

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ORIGIN = 'https://blueyco.in'
TITLE = 'All Bluey coins and collectables — full price guide'
DESCRIPTION = ('Every Bluey coin, stamp pack and cover in the guide, grouped by release, '
               'each linking to its own page with mintage, issue quantity and market prices.')

_cache = {}


def _read(name):
    if name not in _cache:
        for candidate in (os.path.join(ROOT, name), os.path.join('/var/task', name), name):
            try:
                with open(candidate, 'r', encoding='utf-8') as f:
                    _cache[name] = f.read()
                break
            except OSError:
                continue
        else:
            raise FileNotFoundError(name)
    return _cache[name]


def load_pages():
    data = json.loads(_read('coin-pages.json'))
    return data.get('pages') or []


def _e(value):
    return html.escape(str(value), quote=True)


def _group(pages):
    """Pages in catalogue order, kept in their release groups."""
    groups = []
    for page in sorted(pages, key=lambda p: p.get('position') or 0):
        label = page.get('seriesLabel') or 'Bluey'
        if not groups or groups[-1][0] != label:
            groups.append((label, []))
        groups[-1][1].append(page)
    return groups


def _price(page):
    value = page.get('mintPrice')
    if value in (None, ''):
        return ''
    return '<span class="price">A$%s at issue</span>' % _e(value)


def _list_html(pages):
    parts = []
    for label, items in _group(pages):
        parts.append('<section class="group"><h2>%s</h2><ul>' % _e(label))
        for page in items:
            parts.append(
                '<li><a href="%s">%s</a>%s</li>'
                % (_e(page['url']), _e(page['name']), _price(page))
            )
        parts.append('</ul></section>')
    return '\n'.join(parts)


def structured_data(pages):
    items = [{
        '@type': 'ListItem',
        'position': i + 1,
        'name': page['name'],
        'url': ORIGIN + page['url'],
    } for i, page in enumerate(sorted(pages, key=lambda p: p.get('position') or 0))]
    doc = {
        '@context': 'https://schema.org',
        '@type': 'CollectionPage',
        'name': TITLE,
        'description': DESCRIPTION,
        'url': ORIGIN + '/coins',
        'isPartOf': {'@type': 'WebSite', 'name': 'Blueycoin', 'url': ORIGIN + '/'},
        'mainEntity': {'@type': 'ItemList', 'numberOfItems': len(items), 'itemListElement': items},
    }
    return json.dumps(doc, ensure_ascii=False)


def render_page(pages):
    canonical = ORIGIN + '/coins'
    return '''<!DOCTYPE html>
<html lang="en-AU">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<meta name="description" content="{description}">
<meta name="robots" content="index, follow, max-image-preview:large">
<link rel="canonical" href="{canonical}">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Blueycoin">
<meta property="og:locale" content="en_AU">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{canonical}">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="sitemap" type="application/xml" href="/sitemap.xml">
<script type="application/ld+json">{ld}</script>
<style>
  :root {{ --navy:#3d3a63; --accent:#e8935a; --bg:#fbf7ee; --muted:#7c79a0; --white:#fff; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--navy); font:16px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif; }}
  header, main, footer {{ max-width:900px; margin:0 auto; padding:0 20px; }}
  header {{ padding-top:28px; }}
  header a.brand {{ color:var(--navy); font-weight:700; text-decoration:none; letter-spacing:.02em; }}
  nav.crumbs {{ color:var(--muted); font-size:.9rem; margin:14px 0 0; }}
  nav.crumbs a {{ color:var(--muted); }}
  h1 {{ font-size:1.9rem; line-height:1.2; margin:14px 0 8px; }}
  p.lede {{ color:var(--muted); margin:0 0 24px; max-width:60ch; }}
  section.group {{ margin:0 0 26px; }}
  h2 {{ font-size:1.05rem; text-transform:uppercase; letter-spacing:.06em; color:var(--muted); margin:0 0 10px; }}
  ul {{ list-style:none; margin:0; padding:0; border-top:1px solid rgba(61,58,99,.12); }}
  li {{ display:flex; justify-content:space-between; gap:16px; padding:9px 2px; border-bottom:1px solid rgba(61,58,99,.12); }}
  li a {{ color:var(--navy); text-decoration:none; font-weight:600; }}
  li a:hover {{ color:var(--accent); }}
  .price {{ color:var(--muted); white-space:nowrap; font-size:.9rem; }}
  footer {{ padding:24px 20px 48px; color:var(--muted); font-size:.85rem; }}
  footer a {{ color:var(--muted); }}
  @media (max-width:520px) {{ li {{ flex-direction:column; gap:2px; }} h1 {{ font-size:1.55rem; }} }}
</style>
</head>
<body>
<header>
  <a class="brand" href="/">Blueycoin</a>
  <nav class="crumbs" aria-label="Breadcrumb"><a href="/">Home</a> &rsaquo; <span>All coins</span></nav>
  <h1>{title}</h1>
  <p class="lede">{description}</p>
</header>
<main id="main-content">
{body}
</main>
<footer>
  <p><a href="/">Back to the coin tree and dashboard</a> · <a href="/how-we-earn">How we earn</a> · <a href="/llms.txt">Agent and developer index</a></p>
  <p>Blueycoin is an independent, fan-run collector guide. Not affiliated with Ludo Studio, BBC Studios, the ABC or the Royal Australian Mint.</p>
</footer>
</body>
</html>
'''.format(
        title=_e(TITLE),
        description=_e(DESCRIPTION),
        canonical=_e(canonical),
        ld=structured_data(pages).replace('</', '<\\/'),
        body=_list_html(pages),
    )


class handler(BaseHTTPRequestHandler):
    def _send(self, status, body, content_type='text/html; charset=utf-8', extra=None):
        data = body.encode('utf-8') if isinstance(body, str) else body
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            pages = load_pages()
        except (OSError, ValueError):
            self._send(503, 'Catalogue index is unavailable.', 'text/plain; charset=utf-8',
                       {'Cache-Control': 'no-store'})
            return
        self._send(200, render_page(pages), extra={
            'Cache-Control': 'public, max-age=0, s-maxage=3600, stale-while-revalidate=86400',
            'X-Robots-Tag': 'index, follow',
        })

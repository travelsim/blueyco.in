#!/usr/bin/env python3
"""Build WebP siblings for every local image the site references.

The catalogue images ship as camera-sized PNGs (several over 1 MB), which made
the mobile homepage 18 MB. This writes a WebP next to each referenced file at a
sensible display size; index.html prefers the WebP and falls back to the
original on error.

Run after adding or replacing an image:  python scripts/build_webp.py
"""
import json
import os
import re
import sys

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ORIGIN = 'https://blueyco.in'
MAX_EDGE = 640
QUALITY = 78
DIRS = ('coin-images', 'img', 'frames')

LOCAL_IMAGE = re.compile(r'(?:^|[\'"(\s])((?:coin-images|img|frames)/[^"\'()\s]+?\.(?:png|jpe?g))', re.I)


def referenced_images():
    """Every local image path mentioned in the page or in coin-pages.json."""
    found = set()
    with open(os.path.join(ROOT, 'index.html'), 'r', encoding='utf-8') as f:
        for match in LOCAL_IMAGE.finditer(f.read()):
            found.add(match.group(1).replace('\\', '/'))
    # Shop frame photos are referenced through FRAME_PHOTOS entries, not literal paths.
    with open(os.path.join(ROOT, 'index.html'), 'r', encoding='utf-8') as f:
        page = f.read()
    for name in re.findall(r"file:\s*'([^']+\.(?:png|jpe?g))'", page, re.I):
        found.add('frames/' + name)
    manifest_path = os.path.join(ROOT, 'coin-pages.json')
    if os.path.isfile(manifest_path):
        with open(manifest_path, 'r', encoding='utf-8') as f:
            data = json.load(f)
        for page in data.get('pages') or []:
            src = ((page.get('image') or {}).get('src') or '').lstrip('/')
            if re.match(r'^(?:coin-images|img|frames)/.*\.(?:png|jpe?g)$', src, re.I):
                found.add(src)
    # Bare coin faces are referenced through computed names in the coin tree,
    # so add the whole folder explicitly.
    faces = os.path.join(ROOT, 'coin-images', 'coin-faces')
    if os.path.isdir(faces):
        for name in sorted(os.listdir(faces)):
            if re.search(r'\.(?:png|jpe?g)$', name, re.I):
                found.add('coin-images/coin-faces/' + name)
    return sorted(found)


def webp_path(src):
    base, _ = os.path.splitext(src)
    return base + '.webp'


def convert(src):
    source = os.path.join(ROOT, src)
    if not os.path.isfile(source):
        return None
    target = os.path.join(ROOT, webp_path(src))
    if os.path.isfile(target) and os.path.getmtime(target) >= os.path.getmtime(source):
        return (src, os.path.getsize(source), os.path.getsize(target), True)
    with Image.open(source) as im:
        im.load()
        if im.mode in ('RGBA', 'LA', 'P'):
            im = im.convert('RGBA')
            # Keep the alpha channel: the bare coin faces are cut out of their
            # studio background, and flattening them back onto white would
            # bring the square white plate into the coin tree.
            has_alpha = im.getchannel('A').getextrema()[0] < 255
            if not has_alpha:
                flat = Image.new('RGB', im.size, (255, 255, 255))
                flat.paste(im, mask=im.split()[-1])
                im = flat
        else:
            im = im.convert('RGB')
        im.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        im.save(target, 'WEBP', quality=QUALITY, method=6)
    return (src, os.path.getsize(source), os.path.getsize(target), False)


def main():
    images = referenced_images()
    if not images:
        print('no referenced images found', file=sys.stderr)
        return 1
    before = after = 0
    made = skipped = 0
    for src in images:
        result = convert(src)
        if result is None:
            print('missing: %s' % src, file=sys.stderr)
            continue
        _, src_bytes, out_bytes, existed = result
        before += src_bytes
        after += out_bytes
        if existed:
            skipped += 1
        else:
            made += 1
    print('%d referenced images: %d written, %d already current' % (len(images), made, skipped))
    print('original %.1f MB -> webp %.1f MB (%.0f%% smaller)'
          % (before / 1e6, after / 1e6, (1 - after / before) * 100 if before else 0))
    return 0


if __name__ == '__main__':
    sys.exit(main())

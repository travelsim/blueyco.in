#!/usr/bin/env python3
"""Normalise the bare coin renders used by the coin tree.

The Royal Australian Mint renders in coin-images/coin-faces/ arrive at
different scales (coin diameter 250-272 px on a 560 px canvas) and with a soft
studio shadow. Dropped straight into the tree, every coin looked a slightly
different size and the white surround read as a grey halo against the card.

This script finds each coin's rim, removes everything outside it (shadow and
white surround), and re-centres the coin at one common diameter with a
transparent background, so every coin renders the same size on any surface.
It writes PNGs in place; run scripts/build_webp.py afterwards for the WebP
siblings.

Usage:
  python scripts/normalise_coin_faces.py [--check]

Idempotent: a face that already has transparency at its corners is skipped.
"""
import argparse
import os
import sys

import numpy as np
from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FACES = os.path.join(ROOT, 'coin-images', 'coin-faces')
CANVAS = 560
OUT_RADIUS = 258.0  # coin edge at 258 px on a 560 px canvas: 92% of the frame
ANGLES = np.linspace(0, 2 * np.pi, 720, endpoint=False)


def _bilinear(img, xs, ys):
    h, w = img.shape
    x0 = np.clip(np.floor(xs).astype(int), 0, w - 2)
    y0 = np.clip(np.floor(ys).astype(int), 0, h - 2)
    fx = xs - x0
    fy = ys - y0
    return (img[y0, x0] * (1 - fx) * (1 - fy) + img[y0, x0 + 1] * fx * (1 - fy)
            + img[y0 + 1, x0] * (1 - fx) * fy + img[y0 + 1, x0 + 1] * fx * fy)


def find_rim(rgb):
    """Return (cx, cy, r) for the coin's milled edge.

    Every Mint render is centred on the 560 px canvas, so the search runs from
    the frame centre. At each radius it measures the share of the circle that
    is pure white: the coin covers nearly all of the ring up to its rim, then
    the surround (and its soft shadow, where present) opens up. The first
    radius where more than half the ring is white is the rim. This ignores the
    coin's decorative inner rings and the shadow, which a plain gradient fit
    mistakes for the edge on bright coins.
    """
    white = rgb.min(axis=2) >= 248
    cx = cy = CANVAS / 2
    radii = np.arange(220, CANVAS / 2 - 2, 0.25)
    xs = np.clip((cx + np.outer(radii, np.cos(ANGLES))).astype(int), 0, CANVAS - 1)
    ys = np.clip((cy + np.outer(radii, np.sin(ANGLES))).astype(int), 0, CANVAS - 1)
    fraction = white[ys, xs].mean(axis=1)
    above = np.flatnonzero(fraction > 0.5)
    if not len(above):
        return (cx, cy, radii[-1]), 0.0
    return (cx, cy, float(radii[above[0]])), float(fraction[above[0]])


def already_normalised(im):
    if im.mode != 'RGBA':
        return False
    alpha = im.getchannel('A')
    return alpha.getpixel((0, 0)) == 0 and alpha.getpixel((CANVAS - 1, CANVAS - 1)) == 0


def normalise(path):
    with Image.open(path) as raw:
        raw.load()
        if already_normalised(raw):
            return None
        rgb = np.asarray(raw.convert('RGB')).astype(np.float64)
        (cx, cy, r), _ = find_rim(rgb)

        # Map the detected rim onto the standard output radius, centred.
        scale = OUT_RADIUS / r
        src = raw.convert('RGBA')
        a = 1.0 / scale
        data = (a, 0, cx - (CANVAS / 2) * a, 0, a, cy - (CANVAS / 2) * a)
        out = src.transform((CANVAS, CANVAS), Image.AFFINE, data, resample=Image.BICUBIC)

        # Cut everything outside the rim (shadow and studio white). The mask
        # sits a hair inside the rim so no white fringe survives the resize.
        yy, xx = np.mgrid[0:CANVAS, 0:CANVAS]
        dist = np.hypot(xx + 0.5 - CANVAS / 2, yy + 0.5 - CANVAS / 2)
        alpha = np.clip((OUT_RADIUS - 0.6 - dist) / 1.0 + 0.5, 0, 1)
        alpha = (alpha * 255).astype(np.uint8)
        arr = np.array(out)
        arr[:, :, 3] = np.minimum(arr[:, :, 3], alpha)
        out = Image.fromarray(arr, 'RGBA')
        out.save(path, 'PNG', optimize=True)
        return cx, cy, r


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--check', action='store_true', help='report rim geometry only')
    args = parser.parse_args()
    if not os.path.isdir(FACES):
        print('missing folder: %s' % FACES, file=sys.stderr)
        return 1
    changed = skipped = 0
    for name in sorted(os.listdir(FACES)):
        if not name.lower().endswith('.png'):
            continue
        path = os.path.join(FACES, name)
        with Image.open(path) as im:
            if args.check:
                (cx, cy, r), score = find_rim(np.asarray(im.convert('RGB')).astype(np.float64))
                print('%-42s centre %.1f,%.1f  rim %.2f  score %.1f' % (name, cx, cy, r, score))
                continue
            if already_normalised(im):
                skipped += 1
                continue
        result = normalise(path)
        if result:
            changed += 1
            print('%-42s rim %.1f,%.1f r=%.2f -> normalised' % (name, *result))
        else:
            skipped += 1
    if not args.check:
        print('%d normalised, %d already transparent' % (changed, skipped))
    return 0


if __name__ == '__main__':
    sys.exit(main())

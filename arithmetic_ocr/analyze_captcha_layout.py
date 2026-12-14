"""Analyse the captcha layout: frame, horizontal lines, and character slots."""
import glob

import numpy as np
from PIL import Image

files = sorted(glob.glob(r"captcha\*.jpg"))[:8]

for f in files:
    gray = np.array(Image.open(f).convert("L"))
    h, w = gray.shape
    ink = gray < 150  # binary: True = dark ink

    # Frame: ink bbox
    ys, xs = np.where(ink)
    if len(xs) == 0:
        print(f, "no ink"); continue
    x0, x1, y0, y1 = xs.min(), xs.max(), ys.min(), ys.max()
    print(f"\n=== {f}  size {w}x{h}  ink bbox x[{x0},{x1}] y[{y0},{y1}] ===")

    # Column profile of the RAW image (before line removal)
    col = ink[y0:y1+1, x0:x1+1].sum(axis=0)
    # Row profile
    row = ink[y0:y1+1, x0:x1+1].sum(axis=1)

    # horizontal line removal: a row-pixel belongs to a line if it's part of a
    # long horizontal run. Simplest probe: rows with unusually many ink pixels
    # relative to neighbours (lines span the width).
    # Report rows that have > 40% ink across the interior (candidate lines).
    interior_w = x1 - x0 + 1
    line_rows = [y for y in range(y0, y1+1) if row[y - y0] > 0.4 * interior_w]
    print("candidate horizontal-line rows (y):", line_rows)

    # Column profile after suppressing those line rows
    keep_rows = np.ones(y1 - y0 + 1, dtype=bool)
    for y in line_rows:
        keep_rows[y - y0] = False
    clean = ink[y0:y1+1, x0:x1+1][keep_rows]
    col_clean = clean.sum(axis=0)

    # Find vertical gaps (columns with no ink) in the cleaned profile
    seg = []
    in_seg = False
    start = 0
    for x in range(len(col_clean)):
        if col_clean[x] > 0:
            if not in_seg:
                start, in_seg = x, True
        else:
            if in_seg:
                seg.append((start, x-1)); in_seg = False
    if in_seg:
        seg.append((start, len(col_clean)-1))
    print("character segments (x offsets from bbox left):", seg)

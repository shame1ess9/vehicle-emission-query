"""Segmentation v2: detect horizontal lines by long horizontal runs, project the
remaining columns, and report the segment distribution across all images."""
import glob
import numpy as np
from PIL import Image
from collections import Counter


def binarize(path):
    return np.array(Image.open(path).convert("L")) < 128


def frame_bounds(ink):
    h, w = ink.shape
    rowf = ink.mean(axis=1)
    colf = ink.mean(axis=0)
    top = bottom = left = right = 0
    while top < h and rowf[top] > 0.85: top += 1
    bottom = h - 1
    while bottom > top and rowf[bottom] > 0.85: bottom -= 1
    while left < w and colf[left] > 0.85: left += 1
    right = w - 1
    while right > left and colf[right] > 0.85: right -= 1
    return top, bottom + 1, left, right + 1


def is_line_row(row, min_span_fraction=0.55):
    """True if this row contains a horizontal dark run spanning >= fraction of width."""
    w = len(row)
    best = 0
    run = 0
    for v in row:
        if v:
            run += 1
            best = max(best, run)
        else:
            run = 0
    return best >= min_span_fraction * w


def segments(ink):
    top, bottom, left, right = frame_bounds(ink)
    inner = ink[top:bottom, left:right]
    h, w = inner.shape
    line_rows = np.array([is_line_row(inner[y]) for y in range(h)])
    # column projection excluding line rows
    col = inner[~line_rows].sum(axis=0)
    segs = []
    in_seg = False
    start = 0
    for x in range(w):
        if col[x] > 0:
            if not in_seg:
                start, in_seg = x, True
        else:
            if in_seg:
                segs.append((start + left, x - 1 + left))
                in_seg = False
    if in_seg:
        segs.append((start + left, w - 1 + left))
    return segs, line_rows.sum()


files = sorted(glob.glob(r"captcha\*.jpg"))
counts = Counter()
examples = {}
for f in files:
    ink = binarize(f)
    segs, nlines = segments(ink)
    counts[len(segs)] += 1
    examples.setdefault(len(segs), []).append((f.split("\\")[-1], segs))

print("segment-count distribution over", len(files), "images:")
for k in sorted(counts):
    print(f"  {k} segments: {counts[k]} images")

print("\nexample boundaries per segment count:")
for k in sorted(examples):
    f, segs = examples[k][0]
    print(f"  [{k} segs] {f}: {segs}")

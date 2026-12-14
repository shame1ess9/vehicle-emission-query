"""Segment a captcha image into its 5 character slots.

Steps: grayscale -> binarize -> remove frame -> remove long horizontal lines
-> column projection -> split into character segments.
"""
import numpy as np
from PIL import Image


def to_ink(path_or_array, threshold=128):
    gray = np.array(Image.open(path_or_array).convert("L")) if isinstance(path_or_array, str) else path_or_array
    return gray < threshold


def remove_frame(ink):
    """Drop the rectangular frame border by trimming rows/cols that are ~fully inked."""
    h, w = ink.shape
    row_frac = ink.mean(axis=1)
    col_frac = ink.mean(axis=0)
    # frame rows/cols are nearly 100% inked and at the edges
    top = 0
    while top < h and row_frac[top] > 0.85:
        top += 1
    bottom = h - 1
    while bottom > top and row_frac[bottom] > 0.85:
        bottom -= 1
    left = 0
    while left < w and col_frac[left] > 0.85:
        left += 1
    right = w - 1
    while right > left and col_frac[right] > 0.85:
        right -= 1
    return ink[top:bottom + 1, left:right + 1], (top, left)


def remove_horizontal_lines(ink, min_run=45):
    """Remove horizontal line pixels: dark runs longer than min_run in a row."""
    h, w = ink.shape
    out = ink.copy()
    for y in range(h):
        row = ink[y]
        x = 0
        while x < w:
            if row[x]:
                start = x
                while x < w and row[x]:
                    x += 1
                if x - start >= min_run:
                    out[y, start:x] = False
            else:
                x += 1
    return out


def segment(path, min_gap=1, min_width=4):
    ink = to_ink(path)
    inner, (dy, dx) = remove_frame(ink)
    clean = remove_horizontal_lines(inner)

    # column projection -> character segments
    col = clean.sum(axis=0)
    w = len(col)
    segs = []
    in_seg = False
    gap = 0
    start = 0
    for x in range(w):
        if col[x] > 0:
            if not in_seg:
                start = x
                in_seg = True
                gap = 0
        else:
            if in_seg:
                gap += 1
                if gap > min_gap:
                    if x - gap - start >= min_width:
                        segs.append((start + dx, x - gap + dx, dy, dy + inner.shape[0]))
                    in_seg = False
            else:
                gap = 0
    if in_seg and w - start >= min_width:
        segs.append((start + dx, w - 1 + dx, dy, dy + inner.shape[0]))
    return clean, inner, segs


if __name__ == "__main__":
    import glob
    import os
    files = sorted(glob.glob(r"captcha\*.jpg"))[:6]
    for f in files:
        clean, inner, segs = segment(f)
        print(f"\n=== {os.path.basename(f)}  segments: {segs}")
        # render the cleaned image (frame removed, lines removed) as ASCII
        h, w = clean.shape
        scale = max(1, 96 // w)
        small = np.array(Image.fromarray((~clean).astype(np.uint8) * 255).resize(
            (w * scale, max(1, h * scale // 2)), Image.Resampling.NEAREST))
        for y in range(small.shape[0]):
            row = "".join("#" if small[y, x] < 128 else " " for x in range(small.shape[1]))
            if row.strip():
                print(row)

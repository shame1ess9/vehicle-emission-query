"""Segmentation v4: split wide connected components at vertical-projection valleys."""
import glob
import numpy as np
import cv2
from collections import Counter


def clean(path):
    gray = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    den = cv2.medianBlur(gray, 3)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = bw.shape
    rowf = (bw > 0).mean(axis=1); colf = (bw > 0).mean(axis=0)
    top = 0
    while top < h and rowf[top] > 0.85: top += 1
    bottom = h - 1
    while bottom > top and rowf[bottom] > 0.85: bottom -= 1
    left = 0
    while left < w and colf[left] > 0.85: left += 1
    right = w - 1
    while right > left and colf[right] > 0.85: right -= 1
    inner = bw[top:bottom + 1, left:right + 1]
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1))
    horiz = cv2.morphologyEx(inner, cv2.MORPH_OPEN, hk)
    cleaned = cv2.subtract(inner, horiz)
    cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return cleaned, (top, left)


def split_component(sub):
    """Split a binary component image into pieces at column-projection valleys."""
    h, w = sub.shape
    col = sub.sum(axis=0)
    # smooth and find local minima that drop to a low value
    pieces = []
    in_piece = False
    start = 0
    for x in range(w):
        if col[x] > 0:
            if not in_piece:
                start, in_piece = x, True
        else:
            if in_piece:
                pieces.append((start, x - 1))
                in_piece = False
    if in_piece:
        pieces.append((start, w - 1))
    return pieces


def segment(path):
    cleaned, (dy, dx) = clean(path)
    h, w = cleaned.shape
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cleaned, connectivity=4)
    comps = []
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if ch < 12 or area < 40:
            continue
        if cw > 55:
            # try to split
            sub = (labels == i)[y:y + ch, x:x + cw].astype(np.uint8) * 255
            for (s, e) in split_component(sub):
                if e - s + 1 >= 5:
                    comps.append((x + s + dx, y + dy, e - s + 1, ch, area))
        else:
            comps.append((x + dx, y + dy, cw, ch, area))
    comps.sort(key=lambda c: c[0])
    return comps


files = sorted(glob.glob(r"captcha\*.jpg"))
counts = Counter()
for f in files:
    comps = segment(f)
    counts[len(comps)] += 1

print("component-count distribution over", len(files), "images:")
for k in sorted(counts):
    print(f"  {k} components: {counts[k]} images")

print("\nexamples:")
for f in files[:8]:
    print(f"  {f.split(chr(92))[-1]}: {[(c[0], c[1], c[2], c[3]) for c in segment(f)]}")

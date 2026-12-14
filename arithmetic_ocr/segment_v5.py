"""Segmentation v5: valley-based splitting (allow non-zero valleys) + glyph extraction."""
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


def find_split_points(col, n):
    """Find n split points at the lowest valleys of the column profile."""
    col = np.array(col, dtype=float)
    if len(col) < 3:
        return []
    # smooth
    k = 5
    smooth = np.convolve(col, np.ones(k) / k, mode="same")
    # candidate valleys: local minima
    valleys = []
    for x in range(2, len(smooth) - 2):
        if smooth[x] <= smooth[x - 1] and smooth[x] <= smooth[x + 1] and smooth[x] <= smooth[x - 2] and smooth[x] <= smooth[x + 2]:
            valleys.append((x, smooth[x]))
    if not valleys:
        return []
    # pick the n lowest valleys, sorted by x
    valleys.sort(key=lambda t: t[1])
    pts = sorted(x for x, _ in valleys[:n])
    return pts


def segment(path, want=5):
    cleaned, (dy, dx) = clean(path)
    h, w = cleaned.shape
    col = cleaned.sum(axis=0)
    # If a single merged blob, split at valleys into `want` pieces
    pts = find_split_points(col, want - 1)
    bounds = [0] + pts + [w - 1]
    glyphs = []
    for i in range(len(bounds) - 1):
        a, b = bounds[i], bounds[i + 1]
        if b - a >= 4:
            glyphs.append((a + dx, dy, b - a + 1, h))
    return glyphs, cleaned


files = sorted(glob.glob(r"captcha\*.jpg"))
counts = Counter()
for f in files:
    glyphs, _ = segment(f, want=5)
    counts[len(glyphs)] += 1
print("glyph-count distribution (target 5):")
for k in sorted(counts):
    print(f"  {k} glyphs: {counts[k]} images")

print("\nexample glyph x-ranges:")
for f in files[:6]:
    g, _ = segment(f, want=5)
    print(f"  {f.split(chr(92))[-1]}: {[(x, x2) for x, _, x2, _ in g]}")

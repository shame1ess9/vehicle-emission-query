"""Segmentation v3 using OpenCV: denoise, remove lines, connected components."""
import glob
import numpy as np
import cv2
from collections import Counter


def segment(path):
    gray = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return None
    # 1. denoise (salt-pepper + mild blur)
    den = cv2.medianBlur(gray, 3)
    # 2. binarize (Otsu)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # 3. remove frame: drop rows/cols that are >85% white-after-inv (i.e. dark)
    h, w = bw.shape
    rowf = (bw > 0).mean(axis=1)
    colf = (bw > 0).mean(axis=0)
    top = bottom = left = right = 0
    while top < h and rowf[top] > 0.85: top += 1
    bottom = h - 1
    while bottom > top and rowf[bottom] > 0.85: bottom -= 1
    while left < w and colf[left] > 0.85: left += 1
    right = w - 1
    while right > left and colf[right] > 0.85: right -= 1
    inner = bw[top:bottom + 1, left:right + 1]
    ih, iw = inner.shape
    # 4. remove horizontal lines (long horizontal structures)
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1))
    horiz = cv2.morphologyEx(inner, cv2.MORPH_OPEN, hk)
    cleaned = cv2.subtract(inner, horiz)
    # 5. remove small specks (noise)
    cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    # 6. connected components
    n, labels, stats, _ = cv2.connectedComponentsWithStats(cleaned, connectivity=8)
    comps = []
    for i in range(1, n):
        x, y, cw, ch, area = stats[i]
        if ch >= 12 and area >= 40:  # keep character-sized blobs
            comps.append((x + left, y + top, cw, ch, area))
    comps.sort(key=lambda c: c[0])
    return comps, cleaned, inner


files = sorted(glob.glob(r"captcha\*.jpg"))
counts = Counter()
for f in files:
    comps, cleaned, inner = segment(f)
    if comps is None:
        continue
    counts[len(comps)] += 1

print("connected-component count distribution over", len(files), "images:")
for k in sorted(counts):
    print(f"  {k} components: {counts[k]} images")

print("\nexamples (x,y,w,h,area):")
for f in files[:6]:
    comps, _, _ = segment(f)
    print(f"  {f.split(chr(92))[-1]}: {comps}")

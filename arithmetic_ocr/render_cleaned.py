"""Render the denoised + line-removed binary for a few images, to inspect separation."""
import numpy as np
import cv2
import glob


def render_ascii(bw, label):
    h, w = bw.shape
    scale = max(1, 110 // w)
    small = cv2.resize(bw, (w * scale, max(1, h * scale)), interpolation=cv2.INTER_NEAREST)
    print(f"--- {label}  ({w}x{h} -> {small.shape[1]}x{small.shape[0]}) ---")
    for y in range(small.shape[0]):
        row = "".join("#" if small[y, x] else " " for x in range(small.shape[1]))
        print(row)


for f in sorted(glob.glob(r"captcha\*.jpg"))[:4]:
    gray = cv2.imread(f, cv2.IMREAD_GRAYSCALE)
    den = cv2.medianBlur(gray, 3)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # frame strip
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
    render_ascii(cleaned, f.split("\\")[-1])
    print()

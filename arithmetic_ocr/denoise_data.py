"""Denoise all labeled images (remove noise + lines + frame), save with ASCII
names (cv2.imwrite mangles Chinese paths), and build clean CSVs."""
import csv
import numpy as np
import cv2
from pathlib import Path
from PIL import Image


def clean(img_path):
    gray = np.array(Image.open(img_path).convert("L"))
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
    return 255 - cleaned  # 0=ink, 255=bg


def process(csv_in, out_dir, csv_out, prefix):
    out_dir = Path(out_dir)
    out_dir.mkdir(exist_ok=True)
    rows = list(csv.DictReader(Path(csv_in).open(encoding="utf-8-sig")))
    out_rows = []
    for idx, r in enumerate(rows):
        src = Path(r["filename"])
        if not src.is_file():
            print("skip missing", src)
            continue
        clean_img = clean(src)
        name = f"{prefix}_{idx:04d}.png"
        Image.fromarray(clean_img).save(out_dir / name)
        out_rows.append((f"{out_dir}/{name}", r["expression"]))
    with Path(csv_out).open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f); w.writerow(["filename", "expression"]); w.writerows(out_rows)
    print(f"{csv_in}: {len(out_rows)} clean images -> {out_dir} + {csv_out}")


process("train_final.csv", "clean_train", "train_clean.csv", "tr")
process("val_final.csv", "clean_val", "val_clean.csv", "va")

"""Render denoised training images to check operator visibility."""
import csv
import numpy as np
from PIL import Image

rows = list(csv.DictReader(open("train_clean.csv", encoding="utf-8")))
for r in rows[:5]:
    a = np.array(Image.open(r["filename"]))
    h, w = a.shape
    # downsample
    im = Image.fromarray(a).resize((90, max(1, int(h * 90 / w * 0.6))), Image.Resampling.NEAREST)
    print(f"--- {r['filename'].split('/')[-1]}  label={r['expression']}  ({w}x{h}) ---")
    for y in range(im.height):
        row = "".join("#" if im.getpixel((x, y)) < 128 else " " for x in range(im.width))
        if row.strip():
            print(row)
    print()

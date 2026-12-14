"""Augment the denoised training images (rotation/scale/translation) to enlarge
the training set for better generalization."""
import csv
import random
from pathlib import Path

import numpy as np
from PIL import Image

SRC = Path("train_clean.csv")
OUT = Path("aug2")
OUT.mkdir(exist_ok=True)
PER = 12
SEED = 20241206


def augment(img, rng):
    a = img.copy()
    # scale
    if rng.random() < 0.7:
        s = rng.uniform(0.85, 1.15)
        a = a.resize((max(1, int(a.width * s)), max(1, int(a.height * s))), Image.Resampling.BILINEAR)
    # rotation
    if rng.random() < 0.7:
        a = a.rotate(rng.uniform(-4, 4), resample=Image.Resampling.BILINEAR, expand=True, fillcolor=255)
    return a


rng = random.Random(SEED)
rows = list(csv.DictReader(SRC.open(encoding="utf-8")))
out_rows = []
for idx, r in enumerate(rows):
    img = Image.open(r["filename"])
    for i in range(PER):
        aug = augment(img, rng)
        name = f"aug_{idx:04d}_{i:02d}.png"
        aug.save(OUT / name)
        out_rows.append((f"aug2/{name}", r["expression"]))

with Path("train_aug2.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"]); w.writerows(out_rows)
print(f"wrote {len(out_rows)} augmented images to {OUT} + train_aug2.csv")

"""Normalize all labels to 'a op b = ?' format (append =? where missing), then
rebuild train/val and re-denoise CSVs."""
import csv
import random
from pathlib import Path


def normalize_label(lab):
    lab = lab.strip()
    if not (lab.endswith("=") or lab.endswith("?")):
        lab = lab + "=?"
    return lab


# 1. fix labeled_captcha.csv (200 raw)
raw = list(csv.DictReader(Path("labeled_captcha.csv").open(encoding="utf-8")))
for r in raw:
    r["expression"] = normalize_label(r["expression"])
with Path("labeled_captcha.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"])
    for r in raw:
        w.writerow([r["filename"], r["expression"]])
print("fixed labeled_captcha.csv:", len(raw), "labels")

# 2. rebuild train/val split
scr = list(csv.DictReader(Path("labels.csv").open(encoding="utf-8-sig")))
random.Random(20241206).shuffle(raw)
val = raw[:40]
train = raw[40:] + scr
with Path("train_final.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"])
    for r in train:
        w.writerow([r["filename"], r["expression"]])
with Path("val_final.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"])
    for r in val:
        w.writerow([r["filename"], r["expression"]])
print(f"train: {len(train)}, val: {len(val)}")
print("sample train labels:", [r['expression'] for r in train[:5]])
print("sample val labels:", [r['expression'] for r in val[:5]])

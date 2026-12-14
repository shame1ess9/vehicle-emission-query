"""Verify labels, check coverage, and build train/val split."""
import csv
import random
from collections import Counter
from pathlib import Path

# 200 raw captcha labels (already normalized) + 54 screenshots
raw = list(csv.DictReader(Path("labeled_captcha.csv").open(encoding="utf-8")))
scr = list(csv.DictReader(Path("labels.csv").open(encoding="utf-8-sig")))

def expr_stats(rows):
    digits = Counter(); ops = Counter()
    for r in rows:
        e = r["expression"]
        # e like "3+9", "7*4", "2-1"
        import re
        m = re.match(r"([0-9]+)([+\-*/])([0-9]+)", e)
        if m:
            digits[m[1]] += 1; digits[m[3]] += 1; ops[m[2]] += 1
    return digits, ops

d, o = expr_stats(raw)
print(f"raw captcha labels: {len(raw)}")
print("  digit counts:", " ".join(f"{k}:{d[k]}" for k in sorted(d)))
print("  operator counts:", dict(o))

ds, os_ = expr_stats(scr)
print(f"screenshot labels: {len(scr)}")

# split raw: 160 train + 40 val (seeded)
random.Random(20241206).shuffle(raw)
val = raw[:40]
train_raw = raw[40:]

# train = train_raw (160) + screenshots (54)
train = train_raw + scr

with Path("train_final.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"])
    for r in train:
        w.writerow([r["filename"], r["expression"]])
with Path("val_final.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"])
    for r in val:
        w.writerow([r["filename"], r["expression"]])

print(f"train: {len(train)} (160 raw + 54 screenshots), val: {len(val)} (raw)")
print("val expressions:", [r['expression'] for r in val])

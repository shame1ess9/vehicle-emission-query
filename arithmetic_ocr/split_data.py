"""Split by original expression: 44 train (augmented) + 10 val (real)."""
import csv
import random
from pathlib import Path

rows = list(csv.DictReader(Path("labels.csv").open(encoding="utf-8-sig")))
random.Random(42).shuffle(rows)
val = rows[:10]
train = rows[10:]

train_exprs = {(Path(r["filename"]).stem, r["expression"]) for r in train}

# filter augmented.csv (all 54) to train expressions only
aug = list(csv.DictReader(Path("augmented.csv").open(encoding="utf-8")))
aug_train = [r for r in aug if (Path(r["filename"]).stem.rsplit("_", 1)[0], r["expression"]) in train_exprs]

with Path("train_aug.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"]); w.writerows(
        [[r["filename"], r["expression"]] for r in aug_train])
with Path("val_real.csv").open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f); w.writerow(["filename", "expression"]); w.writerows(
        [[r["filename"], r["expression"]] for r in val])

print(f"train augmented: {len(aug_train)} images ({len(train)} expressions)")
print(f"val real: {len(val)} images")
print("val labels:", [r["expression"] for r in val])

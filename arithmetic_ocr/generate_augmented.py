"""Augment the 54 labeled screenshots into a large training set that matches the
real captcha style (add noise + horizontal lines + rotation + scale)."""
import csv
import random
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, ImageDraw

LABELS = Path("labels.csv")
OUT_DIR = Path("augmented")
CSV_OUT = Path("augmented.csv")
PER_IMAGE = 40
SEED = 20241206


def add_noise(gray, rng):
    a = np.array(gray)
    h, w = a.shape
    n = int(h * w * rng.uniform(0.02, 0.05))
    for _ in range(n):
        a[rng.randrange(h), rng.randrange(w)] = rng.randint(0, 255)
    return Image.fromarray(a)


def add_lines(gray, rng):
    img = gray.copy()
    draw = ImageDraw.Draw(img)
    for _ in range(rng.randint(1, 3)):
        y = rng.randint(4, img.height - 5)
        draw.line([(0, y), (img.width, y)], fill=rng.randint(30, 120), width=rng.choice([1, 1, 2]))
    return img


def augment(path, rng):
    with Image.open(path) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")

    # scale (resize a bit)
    if rng.random() < 0.7:
        s = rng.uniform(0.85, 1.15)
        gray = gray.resize((max(1, int(gray.width * s)), max(1, int(gray.height * s))),
                           Image.Resampling.BILINEAR)
    # rotation
    if rng.random() < 0.7:
        gray = gray.rotate(rng.uniform(-3, 3), resample=Image.Resampling.BILINEAR,
                           expand=True, fillcolor=255)
    # noise + lines to match the real captcha
    gray = add_noise(gray, rng)
    gray = add_lines(gray, rng)
    return gray


def main():
    rng = random.Random(SEED)
    OUT_DIR.mkdir(exist_ok=True)
    rows = []
    with LABELS.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            src = Path(r["filename"])
            label = r["expression"]
            if not src.is_file():
                print("skip missing", src)
                continue
            base = src.stem
            for i in range(PER_IMAGE):
                img = augment(src, rng)
                name = f"{base}_{i:02d}.png"
                img.save(OUT_DIR / name)
                rows.append((f"augmented/{name}", label))
    with CSV_OUT.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["filename", "expression"])
        w.writerows(rows)
    print(f"wrote {len(rows)} augmented images to {OUT_DIR} and {CSV_OUT}")


if __name__ == "__main__":
    main()

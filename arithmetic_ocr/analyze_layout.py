"""Analyse the fixed layout of the real screenshots: find character-slot
boundaries by aggregating per-column ink across all images."""
import glob
from collections import Counter

from PIL import Image, ImageOps

files = sorted(glob.glob(r"图像\*.png"))
widths = []
col_ink = Counter()

for f in files:
    with Image.open(f) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")
        w, h = gray.size
        widths.append(w)
        px = gray.load()
        for x in range(w):
            if any(px[x, y] < 200 for y in range(h)):
                col_ink[x] += 1

print("image widths:", Counter(widths))
maxw = max(col_ink) + 1
print(f"columns with ink (aggregate over {len(files)} images):")
# Print a profile line: digit = number of images with ink in that column.
line = []
for x in range(maxw):
    c = col_ink.get(x, 0)
    line.append("9" if c >= 0.9 * len(files) else ("X" if c else "."))
profile = "".join(line)
print(profile)

# Find runs of gap (no ink) columns, to locate slot separators.
print("\ngap runs (columns with 0 ink across all images):")
in_gap = False
start = None
for x in range(maxw):
    has = col_ink.get(x, 0) > 0
    if not has and not in_gap:
        start = x
        in_gap = True
    elif has and in_gap:
        print(f"  gap x={start}..{x-1} (width {x-start})")
        in_gap = False
if in_gap:
    print(f"  gap x={start}..{maxw-1} (width {maxw-start})")

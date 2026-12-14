"""Find character slots inside the frame, after normalising the frame away."""
import glob
from collections import Counter

from PIL import Image, ImageOps

files = sorted(glob.glob(r"图像\*.png"))
col_ink = Counter()
interior_widths = []

for f in files:
    with Image.open(f) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")
        # Crop to ink bbox (this is the frame extent).
        bbox = gray.point(lambda v: 255 if v < 245 else 0).getbbox()
        if bbox is None:
            continue
        crop = gray.crop(bbox)
        # Strip the rectangular frame border (~4px) from each side.
        m = 5
        interior = crop.crop((m, m, crop.width - m, crop.height - m))
        w, h = interior.size
        interior_widths.append(w)
        px = interior.load()
        # Project ink onto columns.
        for x in range(w):
            if any(px[x, y] < 200 for y in range(h)):
                col_ink[x] += 1

print("interior widths:", sorted(set(interior_widths)))
maxw = max(col_ink) + 1
profile = "".join("9" if col_ink.get(x, 0) >= 0.9 * len(files) else ("X" if col_ink.get(x, 0) else ".") for x in range(maxw))
print("column ink profile (normalised to frame interior):")
print(profile)
print()
print("gap runs (no ink in any image):")
in_gap, start = False, None
for x in range(maxw):
    has = col_ink.get(x, 0) > 0
    if not has and not in_gap:
        start, in_gap = x, True
    elif has and in_gap:
        print(f"  gap x={start}..{x-1} (width {x-start})")
        in_gap = False
if in_gap:
    print(f"  gap x={start}..{maxw-1} (width {maxw-start})")

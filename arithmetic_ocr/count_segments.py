"""Count character segments per image via within-image column gaps."""
import glob
from collections import Counter

from PIL import Image, ImageOps

files = sorted(glob.glob(r"图像\*.png"))
seg_counts = Counter()

for f in files:
    with Image.open(f) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")
        bbox = gray.point(lambda v: 255 if v < 245 else 0).getbbox()
        if bbox is None:
            continue
        crop = gray.crop(bbox)
        m = 5
        interior = crop.crop((m, m, crop.width - m, crop.height - m))
        w, h = interior.size
        px = interior.load()
        # per-column: is there ink?
        cols = [any(px[x, y] < 200 for y in range(h)) for x in range(w)]
        # find segments of consecutive ink columns, ignore tiny gaps (<2px)
        segments = []
        in_seg = False
        start = 0
        gap = 0
        for x in range(w):
            if cols[x]:
                if not in_seg:
                    start = x
                    in_seg = True
            else:
                if in_seg:
                    gap += 1
                    if gap >= 2:
                        segments.append((start, x - gap))
                        in_seg = False
                        gap = 0
                else:
                    gap = 0
        if in_seg:
            segments.append((start, w - 1))
        seg_counts[len(segments)] += 1

print("segments-per-image distribution (count -> num images):")
for k in sorted(seg_counts):
    print(f"  {k} segments: {seg_counts[k]} images")

# Also show a couple of examples
print("\nexamples:")
for f in files[:3]:
    with Image.open(f) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")
        bbox = gray.point(lambda v: 255 if v < 245 else 0).getbbox()
        crop = gray.crop(bbox)
        m = 5
        interior = crop.crop((m, m, crop.width - m, crop.height - m))
        w, h = interior.size
        px = interior.load()
        cols = [any(px[x, y] < 200 for y in range(h)) for x in range(w)]
        segs = []
        in_seg = False; start = 0; gap = 0
        for x in range(w):
            if cols[x]:
                if not in_seg: start = x; in_seg = True
            else:
                if in_seg:
                    gap += 1
                    if gap >= 2: segs.append((start, x - gap)); in_seg = False; gap = 0
                else: gap = 0
        if in_seg: segs.append((start, w - 1))
        print("  ", f.split("\\")[-1], "interior w", w, "segments", segs)

"""Diagnostic: render a few images as ASCII art to inspect their content."""
import glob
import os
from PIL import Image, ImageOps

files = sorted(glob.glob(r"图像\*.png"))[:4]

for f in files:
    with Image.open(f) as im:
        rgba = ImageOps.exif_transpose(im).convert("RGBA")
        white = Image.new("RGBA", rgba.size, "white")
        gray = Image.alpha_composite(white, rgba).convert("L")
        w, h = gray.size
        # Bounding box of ink
        bounds = gray.point(lambda v: 255 if v < 245 else 0).getbbox()
        print("=" * 60)
        print(os.path.basename(f), "size", (w, h), "ink bbox", bounds)
        # Downsample to ~80 cols wide for ASCII
        scale = 80 / w
        small = gray.resize((max(1, int(w * scale)), max(1, int(h * scale * 0.5))), Image.Resampling.BILINEAR)
        px = small.load()
        sw, sh = small.size
        for y in range(sh):
            row = "".join("#" if px[x, y] < 140 else ("." if px[x, y] < 220 else " ") for x in range(sw))
            if row.strip():
                print(row)

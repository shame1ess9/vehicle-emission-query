"""Render one real image at near-native resolution as ASCII."""
import sys
from PIL import Image, ImageOps

path = r"图像\屏幕截图 2026-12-04 163130.png"
with Image.open(path) as im:
    rgba = ImageOps.exif_transpose(im).convert("RGBA")
    white = Image.new("RGBA", rgba.size, "white")
    gray = Image.alpha_composite(white, rgba).convert("L")
    w, h = gray.size
    print("size", (w, h))
    px = gray.load()
    # 1 char per pixel, but mark shades so shapes are readable
    for y in range(h):
        row = ""
        for x in range(w):
            v = px[x, y]
            row += "#" if v < 120 else ("+" if v < 180 else ("." if v < 235 else " "))
        print(row)

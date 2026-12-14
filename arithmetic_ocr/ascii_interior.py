"""Render the frame-stripped interior of one image, binary, to inspect gaps."""
from PIL import Image, ImageOps

f = r"图像\屏幕截图 2026-12-04 163130.png"
with Image.open(f) as im:
    rgba = ImageOps.exif_transpose(im).convert("RGBA")
    white = Image.new("RGBA", rgba.size, "white")
    gray = Image.alpha_composite(white, rgba).convert("L")
    bbox = gray.point(lambda v: 255 if v < 245 else 0).getbbox()
    crop = gray.crop(bbox)
    for m in (3, 5, 7):
        interior = crop.crop((m, m, crop.width - m, crop.height - m))
        w, h = interior.size
        px = interior.load()
        print(f"=== strip m={m}, size {w}x{h} ===")
        # binary ink (v<200)
        for y in range(h):
            row = "".join("#" if px[x, y] < 200 else " " for x in range(w))
            if row.strip():
                print(row)
        print()

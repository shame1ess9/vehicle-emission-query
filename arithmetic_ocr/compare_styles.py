"""Compare a screenshot vs a raw captcha at the same scale, to check style match."""
import numpy as np
from PIL import Image

def render(path, title, out_w=110):
    gray = np.array(Image.open(path).convert("L"))
    h, w = gray.shape
    scale = out_w / w
    im = Image.fromarray(gray).resize((out_w, max(1, int(h * scale * 0.6))), Image.Resampling.BILINEAR)
    small = np.array(im)
    print(f"--- {title}  ({w}x{h}) ---")
    for y in range(small.shape[0]):
        row = "".join("#" if small[y, x] < 120 else ("+" if small[y, x] < 200 else " ") for x in range(small.shape[1]))
        print(row)
    print()

render(r"图像\屏幕截图 2026-12-04 163130.png", "screenshot (label 1-2=?)")
render(r"captcha\cap_00.jpg", "raw captcha cap_00")
render(r"captcha\cap_00002.jpg", "raw captcha cap_00002 (looks like 1+?=?)")

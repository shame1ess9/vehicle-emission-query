"""Prepare a clean, numbered contact sheet for labeling.

For each raw captcha: denoise + remove frame + remove horizontal lines, then
compose a grid image with index numbers so the user can label by order.
"""
import glob
import numpy as np
import cv2
from PIL import Image, ImageDraw, ImageFont

FILES = sorted(glob.glob(r"captcha\*.jpg"))[:200]
CLEAN_DIR = __import__("pathlib").Path("clean")
CLEAN_DIR.mkdir(exist_ok=True)


def clean(img_path):
    gray = cv2.imread(img_path, cv2.IMREAD_GRAYSCALE)
    den = cv2.medianBlur(gray, 3)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = bw.shape
    rowf = (bw > 0).mean(axis=1); colf = (bw > 0).mean(axis=0)
    top = 0
    while top < h and rowf[top] > 0.85: top += 1
    bottom = h - 1
    while bottom > top and rowf[bottom] > 0.85: bottom -= 1
    left = 0
    while left < w and colf[left] > 0.85: left += 1
    right = w - 1
    while right > left and colf[right] > 0.85: right -= 1
    inner = bw[top:bottom + 1, left:right + 1]
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1))
    horiz = cv2.morphologyEx(inner, cv2.MORPH_OPEN, hk)
    cleaned = cv2.subtract(inner, horiz)
    cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return cleaned  # 255 = ink, 0 = bg


order = []
for i, f in enumerate(FILES):
    c = clean(f)
    # save as black-on-white PNG for easy reading
    disp = 255 - c
    path = CLEAN_DIR / f"clean_{i:03d}.png"
    cv2.imwrite(str(path), disp)
    order.append(f)

with open("label_order.txt", "w", encoding="utf-8") as fo:
    for f in order:
        fo.write(f + "\n")

# Build the contact sheet: grid of 10 cols, each cell has number + image.
cols, rows = 10, 20
cell_w, cell_h = 230, 70
sheet = Image.new("L", (cols * cell_w, rows * cell_h), 255)
draw = ImageDraw.Draw(sheet)
try:
    font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 20)
except Exception:
    font = ImageFont.load_default()

for i, f in enumerate(FILES):
    disp = Image.fromarray(255 - clean(f))
    disp = disp.resize((200, 50), Image.Resampling.NEAREST)
    r, c = divmod(i, cols)
    x, y = c * cell_w, r * cell_h
    draw.text((x + 4, y + 12), str(i + 1), fill=0, font=font)
    sheet.paste(disp, (x + 40, y + 10))

sheet.save("contact_sheet.png")
print(f"clean images: {len(FILES)} in {CLEAN_DIR}")
print("contact sheet: contact_sheet.png  (grid 10x20, numbered 1..%d)" % len(FILES))
print("order saved: label_order.txt")

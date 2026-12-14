"""Download 100 fresh captcha, predict with the position model, and build a
contact sheet showing each denoised image + its predicted expression/result."""
import csv
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFont

import arithmetic_ocr as ocr
import train_position as tp

URL = "https://hdvquery.vecc.org.cn/prod-api/dbjgApi/kaptcha"
RAW = Path("captcha_new"); RAW.mkdir(exist_ok=True)
CLEAN = Path("clean_new"); CLEAN.mkdir(exist_ok=True)
N = 100


def download():
    headers = {"User-Agent": "Mozilla/5.0", "Accept": "image/webp,image/*,*/*;q=0.8"}
    for i in range(N):
        p = RAW / f"cap_{i:03d}.jpg"
        if p.exists():
            continue
        req = urllib.request.Request(URL, headers=headers)
        p.write_bytes(urllib.request.urlopen(req, timeout=25).read())
        time.sleep(0.4)
    print(f"downloaded {len(list(RAW.glob('*.jpg')))} images")


def clean(img_path):
    gray = np.array(Image.open(img_path).convert("L"))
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
    return 255 - cleaned


def compute(a, op, b):
    return a + b if op == "+" else (a - b if op == "-" else a * b)


OP_INV = {0: "+", 1: "-", 2: "*"}


def main():
    download()

    model = tp.PositionNet()
    model.load_state_dict(torch.load("model_pos.pt", map_location="cpu"))
    model.eval()

    preds = []
    files = sorted(RAW.glob("*.jpg"))
    with torch.no_grad():
        for f in files:
            clean_img = clean(f)
            name = f.stem + ".png"
            Image.fromarray(clean_img).save(CLEAN / name)
            d1, op, d2 = model(ocr.image_tensor(CLEAN / name).unsqueeze(0))
            a, o, b = d1.argmax(1).item(), op.argmax(1).item(), d2.argmax(1).item()
            opc = OP_INV[o]
            expr = f"{a}{opc}{b}"
            preds.append((name, expr, compute(a, opc, b)))

    # save predictions CSV
    with open("predictions_new.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f); w.writerow(["filename", "expression", "result"])
        for name, expr, res in preds:
            w.writerow([f"clean_new/{name}", expr, res])

    # contact sheet: grid of denoised image + predicted text
    cols, rows = 10, 10
    cell_w, cell_h = 220, 78
    sheet = Image.new("L", (cols * cell_w, rows * cell_h), 255)
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.truetype(r"C:\Windows\Fonts\arial.ttf", 16)
        font2 = ImageFont.truetype(r"C:\Windows\Fonts\arialbd.ttf", 20)
    except Exception:
        font = font2 = ImageFont.load_default()

    for i, (name, expr, res) in enumerate(preds):
        disp = Image.open(CLEAN / name).resize((180, 42), Image.Resampling.NEAREST)
        r, c = divmod(i, cols)
        x, y = c * cell_w, r * cell_h
        draw.text((x + 6, y + 8), f"{i+1}: {expr} = {res}", fill=0, font=font2)
        sheet.paste(disp, (x + 8, y + 30))

    sheet.save("predictions_new.png")
    print(f"predicted {len(preds)} images -> predictions_new.png + predictions_new.csv")


if __name__ == "__main__":
    main()

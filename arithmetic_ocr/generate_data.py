"""Generate synthetic arithmetic-expression images for training.

Renders expressions like ``12+7=?`` with a variety of fonts, sizes, rotations
and noise so the recognizer learns digit/operator *shapes* instead of
memorising a handful of screenshots.

The real screenshots are windowed/framed (a thin rectangular border around a
large equation), so most synthetic images are rendered inside a matching frame
to close the domain gap. Output layout is compatible with arithmetic_ocr.py.
"""

import csv
import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT_DIR = Path(r"C:\Windows\Fonts")
FONTS = [
    "arial.ttf", "arialbd.ttf",
    "calibri.ttf", "calibrib.ttf",
    "consola.ttf", "consolab.ttf",
    "times.ttf", "timesbd.ttf",
    "tahoma.ttf", "tahomabd.ttf",
    "verdana.ttf", "verdanab.ttf",
    "segoeui.ttf", "seguisb.ttf",
    "cambriab.ttf", "georgia.ttf", "georgiab.ttf",
    "DINNextLTPro-Regular.ttf", "DINNextLTPro-Medium.ttf", "DINNextLTPro-Bold.ttf",
]

OPERATORS = ["+", "-", "*", "/"]
OUT_DIR = Path(__file__).with_name("synthetic")
CSV_PATH = Path(__file__).with_name("synthetic.csv")
COUNT = 6000
SEED = 20241204


def make_expression(rng):
    def operand():
        if rng.random() < 0.85:
            return str(rng.randint(0, 9))
        return str(rng.randint(10, 99))

    a, b = operand(), operand()
    op = rng.choice(OPERATORS)
    return f"{a}{op}{b}=?"


def render(text, font_path, rng):
    # Larger font to match the real screenshots (big equation inside a frame).
    size = rng.randint(36, 72)
    font = ImageFont.truetype(str(font_path), size)

    dummy = ImageDraw.Draw(Image.new("L", (1, 1)))
    bbox = dummy.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]

    pad = rng.randint(10, 24)
    w = text_w + pad * 2
    h = text_h + pad * 2

    ink = rng.randint(0, 60)
    base = rng.randint(240, 255)
    image = Image.new("L", (w, h), base)
    draw = ImageDraw.Draw(image)
    draw.text((pad - bbox[0], pad - bbox[1]), text, font=font, fill=ink)

    # Draw a rectangular frame (screenshot window border), matching the real
    # screenshots. Occasionally leave it out so the model also handles clean
    # images.
    if rng.random() < 0.85:
        border_ink = rng.randint(0, 90)
        thickness = rng.randint(2, 5)
        draw.rectangle(
            [thickness // 2, thickness // 2, w - 1 - thickness // 2, h - 1 - thickness // 2],
            outline=border_ink, width=thickness,
        )

    if rng.random() < 0.6:
        angle = rng.uniform(-2.5, 2.5)
        image = image.rotate(angle, resample=Image.Resampling.BILINEAR,
                             expand=True, fillcolor=base)
    if rng.random() < 0.4:
        noise = rng.uniform(0, 5)
        image = image.point(lambda v: max(0, min(255, round(v + rng.uniform(-noise, noise)))))
    if rng.random() < 0.25:
        image = image.filter(ImageFilter.GaussianBlur(rng.uniform(0.3, 0.7)))
    return image


def main():
    rng = random.Random(SEED)
    OUT_DIR.mkdir(exist_ok=True)
    font_paths = [FONT_DIR / name for name in FONTS]
    font_paths = [p for p in font_paths if p.is_file()]
    if not font_paths:
        raise SystemExit("No usable fonts found")

    with CSV_PATH.open("w", encoding="utf-8", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["filename", "expression"])
        for i in range(COUNT):
            text = make_expression(rng)
            image = render(text, rng.choice(font_paths), rng)
            name = f"synth_{i:05d}.png"
            image.save(OUT_DIR / name)
            writer.writerow([f"synthetic/{name}", text])
    print(f"Wrote {COUNT} synthetic images to {OUT_DIR} and labels to {CSV_PATH}")


if __name__ == "__main__":
    main()

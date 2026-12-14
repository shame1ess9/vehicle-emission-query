"""Test EasyOCR on the denoised captcha images."""
import csv
import re
import easyocr

reader = easyocr.Reader(["en"], gpu=False, verbose=False)

rows = list(csv.DictReader(open("val_clean.csv", encoding="utf-8")))
pat = re.compile(r"([0-9]+)\s*([+\-*/×xX])\s*([0-9]+)")

exact = 0
n = 0
for r in rows[:10]:
    gt = r["expression"]
    result = reader.readtext(r["filename"], detail=0, allowlist="0123456789+-*xX=?")
    joined = "".join(result).replace("x", "*").replace("X", "*")
    m = pat.search(joined.replace("=", "").replace("?", ""))
    pred = f"{m[1]}{m[2]}{m[3]}" if m else f"<{joined}>"
    gt_core = gt.replace("=?", "")
    ok = pred == gt_core
    exact += ok
    n += 1
    print(f"  gt={gt}  ocr={joined!r}  pred={pred}  {'OK' if ok else ''}")

print(f"exact: {exact}/{n}")

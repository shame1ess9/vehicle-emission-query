"""Diagnose: check denoised images and the model's decode on the TRAIN set."""
import csv
import torch
import arithmetic_ocr as ocr

# 1. check a few denoised images + their tensors
import numpy as np
from PIL import Image
for name in ["clean_train/tr_0000.png", "clean_train/tr_0001.png", "clean_train/tr_0002.png"]:
    im = Image.open(name)
    a = np.array(im)
    print(f"{name}: size {a.shape}, unique {np.unique(a)[:6]}, ink fraction {(a < 128).mean():.3f}")

print()

# 2. model decode on train set
model = ocr.ArithmeticRecognizer()
ocr.load_weights(model, __import__("pathlib").Path("model_clean.pt"))
model.eval()

rows = list(csv.DictReader(open("train_clean.csv", encoding="utf-8")))
print("training samples:", len(rows))
correct = 0
with torch.inference_mode():
    for r in rows[:20]:
        img = ocr.image_tensor(r["filename"])
        logits = model(img.unsqueeze(0))
        pred = ocr.decode(logits)[0]
        exp = r["expression"]
        ok = pred == exp
        correct += ok
        print(f"  gt={exp:8s} pred={pred!r:12s} {'OK' if ok else ''}")
print(f"train exact (first 20): {correct}/20")

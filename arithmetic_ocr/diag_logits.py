"""Diagnostic: inspect raw model logits for a few images."""
import torch
import arithmetic_ocr as ocr

model = ocr.ArithmeticRecognizer()
ocr.load_weights(model, __import__("pathlib").Path("model.pt"))
model.eval()

import glob, os
files = sorted(glob.glob(r"图像\*.png"))
for f in files[:3]:
    t = ocr.image_tensor(f).unsqueeze(0)
    with torch.inference_mode():
        logits = model(t)
    probs = logits.log_softmax(-1)
    argmax = logits.argmax(-1)[0].tolist()
    chars = "".join(ocr.ALPHABET[i - 1] if i else "_" for i in argmax)
    top_p = probs.max(-1).values[0].tolist()
    print(os.path.basename(f))
    print("  argmax:", chars)
    print("  top-p :", " ".join(f"{p:.2f}" for p in top_p))
    # per-timestep top2
    top2 = logits.topk(2, dim=-1)
    for step in range(0, 40, 5):
        vals = top2.values[0, step].tolist()
        idxs = top2.indices[0, step].tolist()
        lab = [(ocr.ALPHABET[i-1] if i else "blank", round(v, 2)) for v, i in zip(vals, idxs)]
        print(f"    t={step:02d}:", lab)

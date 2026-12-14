"""Evaluate the position model: exact accuracy AND answer(result) accuracy."""
import csv
import re
import unicodedata
import torch
import train_position as tp

model = tp.PositionNet()
model.load_state_dict(torch.load("model_pos.pt", map_location="cpu"))
model.eval()

def compute(a, op, b):
    if op == "+": return a + b
    if op == "-": return a - b
    if op == "*": return a * b
    return None

val = tp.load_samples("val_clean.csv")
exact = ans = 0
rows = []
with torch.no_grad():
    for path, lab in val:
        m = tp.EXPR.fullmatch(lab)
        gt = (int(m[1]), m[2], int(m[3]))
        d1, op, d2 = model(tp.ocr.image_tensor(path).unsqueeze(0))
        p1 = d1.argmax(1).item(); po = tp.OP_IDS_INV if False else None
        po = op.argmax(1).item(); p2 = d2.argmax(1).item()
        op_char = ["+", "-", "*"][po]
        pred = (p1, op_char, p2)
        if pred == gt:
            exact += 1
        if compute(*pred) == compute(*gt):
            ans += 1
        rows.append((lab, f"{p1}{op_char}{p2}", compute(*pred), compute(*gt)))

n = len(val)
print(f"exact: {exact}/{n} = {exact/n:.1%}")
print(f"answer correct: {ans}/{n} = {ans/n:.1%}")
print("\nwrong-answer examples (gt -> pred):")
for lab, pred, pr, gr in rows:
    if pr != gr:
        print(f"  {lab} -> {pred}  (gt result {gr}, pred result {pr})")

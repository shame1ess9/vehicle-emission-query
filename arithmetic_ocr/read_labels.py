"""Read the filled labeling table and validate the labels."""
import re
from openpyxl import load_workbook

wb = load_workbook("标注表_文本格式.xlsx")
ws = wb["标注"]

order = open("label_order.txt", encoding="utf-8").read().splitlines()

labels = {}   # filename -> expression
blank = []    # 编号 with blank label
for i in range(1, 201):
    val = ws.cell(row=i + 1, column=2).value
    fname = order[i - 1]
    if val is None or str(val).strip() == "" or str(val).strip() in ("?", "？"):
        blank.append(i)
        continue
    labels[fname] = str(val).strip()

print(f"labeled: {len(labels)} | blank/skipped: {len(blank)}")
print("blank 编号:", blank)

# validate expression format
pat = re.compile(r"([+-]?[0-9]+)\s*([+\-*/×÷])\s*([+-]?[0-9]+)")
bad = []
for fname, lab in labels.items():
    if not pat.fullmatch(lab):
        bad.append((fname, lab))
print("invalid labels:", bad)

# show a sample
for i, (fname, lab) in enumerate(list(labels.items())[:10]):
    print(f"  {fname} -> {lab}")

# save as CSV (normalize operators)
import csv
alias = str.maketrans({"×": "*", "÷": "/", "−": "-", "–": "-", "加": "+", "减": "-", "乘": "*", "除": "/"})
import unicodedata
with open("labeled_captcha.csv", "w", encoding="utf-8", newline="") as f:
    w = csv.writer(f)
    w.writerow(["filename", "expression"])
    for fname, lab in labels.items():
        norm = unicodedata.normalize("NFKC", lab).translate(alias).replace(" ", "")
        w.writerow([fname, norm])
print("saved labeled_captcha.csv")

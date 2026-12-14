"""独立评估：用 read_captcha.py(v2, 3采样投票) 跑一批验证码，和人工标签对比对错。"""
import csv
import re

import read_captcha

_ALIAS = str.maketrans({"×": "*", "÷": "/", "−": "-", "–": "-", "加": "+", "减": "-", "乘": "*", "除": "/"})


def true_answer(expr):
    expr = expr.translate(_ALIAS).replace("=?", "").replace("?", "")
    m = re.match(r"(\d+)([+\-*/])(\d+)", expr)
    if not m:
        return None
    a, op, b = int(m[1]), m[2], int(m[3])
    return str(a + b if op == "+" else (a - b if op == "-" else a * b))


def basename(p):
    return p.replace("\\", "/").split("/")[-1]


labels = {}
with open("arithmetic_ocr/labeled_captcha.csv", encoding="utf-8") as f:
    for r in csv.DictReader(f):
        labels[basename(r["filename"])] = r["expression"]

files = ["cap_00000", "cap_00001", "cap_00002", "cap_00003", "cap_00004", "cap_00005"]

ok = 0
for name in files:
    path = f"arithmetic_ocr/captcha/{name}.jpg"
    label = labels.get(name + ".jpg", "?")
    want = true_answer(label) if label != "?" else None
    try:
        final, raw = read_captcha.read_one(path, n=3)
        m = re.search(r"([0-9]+[+\-×x*][0-9]+)=(-?[0-9]+)", final)
        got = m.group(2) if m else None
        good = (got is not None and want is not None and got == want)
        ok += good
        print(f"{name}: 标签={label}->{want}  模型={final}  {'✅对' if good else '❌错'}  采样={raw}")
    except Exception as e:
        print(f"{name}: ERROR {e}")

print(f"\n正确 {ok}/{len(files)}")

"""Check the seeded 80/20 split coverage of digits and operators."""
import random
import arithmetic_ocr as ocr

samples, _ = ocr.scan_labels(__import__("pathlib").Path("labels.csv"))
random.Random(42).shuffle(samples)
count = max(1, round(len(samples) * 0.2))
val, train = samples[:count], samples[count:]

def coverage(rows):
    digits = set()
    ops = set()
    for _, label in rows:
        m = ocr.EXPRESSION.fullmatch(label)
        digits.update(m[1]); digits.update(m[3]); ops.add(m[2])
    return digits, ops

td, to = coverage(train)
vd, vo = coverage(val)
print(f"train={len(train)} val={len(val)}")
print("train digits:", "".join(sorted(td)))
print("val   digits:", "".join(sorted(vd)))
print("digits only in val (model never saw in train):", "".join(sorted(vd - td)))
print("train ops:", "".join(sorted(to)))
print("val   ops:", "".join(sorted(vo)))
print("ops only in val:", "".join(sorted(vo - to)))
print()
print("validation labels:")
for _, lab in val:
    print("  ", lab)

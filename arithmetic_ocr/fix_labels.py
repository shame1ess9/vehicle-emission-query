"""One-off helper: convert labels.csv from GBK to UTF-8 and fix the header.

The original file was GBK-encoded and its header was `filename,` (the second
column name was empty). This script rewrites it as UTF-8 with the header
`filename,expression` that arithmetic_ocr.py expects.
"""
from pathlib import Path

csv_path = Path(__file__).with_name("labels.csv")
raw = csv_path.read_bytes()

text = raw.decode("gbk")
# Normalize line endings and split the header off the first line.
text = text.replace("\r\n", "\n").replace("\r", "\n")
lines = text.split("\n")
header = lines[0].rstrip(",").strip()
assert header == "filename", f"unexpected header: {header!r}"
body = lines[1:]
# Drop trailing empty lines.
while body and not body[-1].strip():
    body.pop()

out = ["filename,expression"] + body
csv_path.write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"Rewrote {csv_path} ({len(body)} label rows) as UTF-8 with header filename,expression")

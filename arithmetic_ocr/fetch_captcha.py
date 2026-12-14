"""Download a small batch of captcha images and render them as ASCII."""
import time
import urllib.request
from pathlib import Path

from PIL import Image

URL = "https://hdvquery.vecc.org.cn/prod-api/dbjgApi/kaptcha"
OUT = Path(__file__).with_name("captcha")
OUT.mkdir(exist_ok=True)

N = 8
for i in range(N):
    req = urllib.request.Request(URL, headers={
        "User-Agent": "Mozilla/5.0",
        "Accept": "image/webp,image/*,*/*;q=0.8",
    })
    data = urllib.request.urlopen(req, timeout=25).read()
    path = OUT / f"cap_{i:02d}.jpg"
    path.write_bytes(data)
    print(f"saved {path} ({len(data)} bytes)")
    time.sleep(0.4)

print("\n=== render as ASCII ===\n")
for i in range(N):
    path = OUT / f"cap_{i:02d}.jpg"
    with Image.open(path) as im:
        gray = im.convert("L")
        w, h = gray.size
        px = gray.load()
        print(f"--- cap_{i:02d}.jpg  {w}x{h} ---")
        for y in range(h):
            row = "".join("#" if px[x, y] < 120 else ("+" if px[x, y] < 200 else " ") for x in range(w))
            print(row)
        print()

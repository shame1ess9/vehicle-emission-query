"""Download a batch of captcha images at a gentle rate for training data."""
import sys
import time
import urllib.request
from pathlib import Path

URL = "https://hdvquery.vecc.org.cn/prod-api/dbjgApi/kaptcha"
OUT = Path(__file__).with_name("captcha")
OUT.mkdir(exist_ok=True)

N = int(sys.argv[1]) if len(sys.argv) > 1 else 400
DELAY = 0.4  # seconds between requests; keep it gentle

headers = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "image/webp,image/*,*/*;q=0.8",
}

ok = 0
for i in range(N):
    path = OUT / f"cap_{i:05d}.jpg"
    if path.exists():
        ok += 1
        continue
    try:
        req = urllib.request.Request(URL, headers=headers)
        data = urllib.request.urlopen(req, timeout=25).read()
        path.write_bytes(data)
        ok += 1
    except Exception as e:
        print(f"fail {i}: {e!r}")
    time.sleep(DELAY)

print(f"done. total images in {OUT}: {ok}")

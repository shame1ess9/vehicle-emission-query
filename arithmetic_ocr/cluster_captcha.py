"""Cluster the denoised captcha images and check whether clusters are pure."""
import glob
import numpy as np
import cv2
from scipy.cluster.vq import kmeans2


def clean(img_path):
    gray = cv2.imread(img_path, cv2.IMREAD_GRAYSCALE)
    den = cv2.medianBlur(gray, 3)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    h, w = bw.shape
    rowf = (bw > 0).mean(axis=1); colf = (bw > 0).mean(axis=0)
    top = 0
    while top < h and rowf[top] > 0.85: top += 1
    bottom = h - 1
    while bottom > top and rowf[bottom] > 0.85: bottom -= 1
    left = 0
    while left < w and colf[left] > 0.85: left += 1
    right = w - 1
    while right > left and colf[right] > 0.85: right -= 1
    inner = bw[top:bottom + 1, left:right + 1]
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (60, 1))
    horiz = cv2.morphologyEx(inner, cv2.MORPH_OPEN, hk)
    cleaned = cv2.subtract(inner, horiz)
    cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return cleaned


files = sorted(glob.glob(r"captcha\*.jpg"))
feats = []
for f in files:
    c = clean(f)
    r = cv2.resize(c, (100, 25), interpolation=cv2.INTER_AREA).astype(np.float32).flatten()
    r /= (np.linalg.norm(r) + 1e-6)
    feats.append(r)
X = np.array(feats)
print("features:", X.shape)

K = 200
cent, label = kmeans2(X, K, minit="points", seed=42)
print("cluster label counts (top 20):")
cnt = np.bincount(label, minlength=K)
for k in np.argsort(-cnt)[:20]:
    print(f"  cluster {k}: {cnt[k]} images")

# save labels for later
np.save("cluster_labels.npy", label)
print("saved cluster_labels.npy")


def render_glyph(c, title):
    h, w = c.shape
    scale = max(1, 90 // w)
    small = cv2.resize(c, (w * scale, max(1, h * scale)), interpolation=cv2.INTER_NEAREST)
    print(f"--- {title} ---")
    for y in range(small.shape[0]):
        print("".join("#" if small[y, x] else " " for x in range(small.shape[1])))
    print()


# render members of the 5 largest clusters to eyeball purity
for k in np.argsort(-cnt)[:5]:
    members = [i for i, l in enumerate(label) if l == k][:3]
    print(f"===== cluster {k} ({cnt[k]} imgs), members {[files[m].split(chr(92))[-1] for m in members]} =====")
    for m in members:
        render_glyph(clean(files[m]), files[m].split("\\")[-1])

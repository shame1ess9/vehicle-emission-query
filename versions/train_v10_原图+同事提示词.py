import argparse
import base64
import http.client
import io
import json
import re
import ssl
import subprocess
import unicodedata
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

import easyocr

# ===== EasyOCR 初始化（模块级，只初始化一次）=====
_reader = easyocr.Reader(['ch_sim', 'en'], gpu=False)

# 运算符归一化：中文/全角/常见 OCR 误读 都映射到 + - * /
_ALIAS = str.maketrans({
    "×": "*", "÷": "/", "−": "-", "–": "-", "—": "-",
    "x": "*", "X": "*", "＊": "*", "／": "/",
    "加": "+", "减": "-", "乘": "*", "除": "/",
})


def compress_spacing(cleaned, keep_ratio=0.12):
    """压缩过大的字符间距，让 '数字 运算符 数字 = ?' 更连贯，方便 OCR 整行识别。"""
    col = (cleaned > 0).any(axis=0)
    w = len(col)
    keep = []
    x = 0
    while x < w:
        if col[x]:
            keep.append(x)
            x += 1
        else:
            start = x
            while x < w and not col[x]:
                x += 1
            gap = x - start
            if gap > 3:
                # 只保留一小部分空白，把字符拉近
                n = max(1, int(gap * keep_ratio))
                keep.extend(range(start, start + n))
            else:
                keep.extend(range(start, x))
    return cleaned[:, keep]


def denoise_captcha(img_bytes):
    """去掉验证码里的噪点和横线、压紧字符间距，返回干净 PNG 字节。"""
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    # 截图一般只有 80x36，太小 OCR 认不准，放大 3 倍
    if img.width < 120:
        img = img.resize((img.width * 3, img.height * 3), Image.Resampling.LANCZOS)

    gray = np.array(img)
    den = cv2.medianBlur(gray, 3)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # 去掉最外层边框
    h, w = bw.shape
    rowf = (bw > 0).mean(axis=1)
    colf = (bw > 0).mean(axis=0)
    top = 0
    while top < h and rowf[top] > 0.85:
        top += 1
    bottom = h - 1
    while bottom > top and rowf[bottom] > 0.85:
        bottom -= 1
    left = 0
    while left < w and colf[left] > 0.85:
        left += 1
    right = w - 1
    while right > left and colf[right] > 0.85:
        right -= 1
    inner = bw[top:bottom + 1, left:right + 1]
    if inner.shape[1] < 20:
        raise RuntimeError("去噪后的验证码区域太窄，可能没截到验证码")

    # 去掉横线（长横向结构），保留短横线（比如等号）
    kw = max(20, min(60, inner.shape[1] // 2))
    hk = cv2.getStructuringElement(cv2.MORPH_RECT, (kw, 1))
    horiz = cv2.morphologyEx(inner, cv2.MORPH_OPEN, hk)
    cleaned = cv2.subtract(inner, horiz)
    # 去掉孤立小噪点
    cleaned = cv2.morphologyEx(cleaned, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))

    # 去掉长斜线 / 曲线干扰（只擦特别长的整条线，避免误伤数字笔画）
    try:
        lines = cv2.HoughLinesP(cleaned, 1, np.pi / 180, threshold=50,
                                minLineLength=90, maxLineGap=6)
        if lines is not None:
            for line in lines:
                pts = np.array(line).reshape(-1)
                x1, y1, x2, y2 = int(pts[0]), int(pts[1]), int(pts[2]), int(pts[3])
                cv2.line(cleaned, (x1, y1), (x2, y2), 0, thickness=1)
    except cv2.error:
        pass

    # 压紧字符间距（温和一点，避免把字符压坏）
    cleaned = compress_spacing(cleaned, keep_ratio=0.4)

    disp = 255 - cleaned  # 黑字白底
    buf = io.BytesIO()
    Image.fromarray(disp).save(buf, format="PNG")
    return buf.getvalue()


def parse_captcha(raw):
    """把 OCR 文本解析成算式，返回答案（如 '3+5=?' -> '8'）。"""
    text = unicodedata.normalize("NFKC", raw or "").translate(_ALIAS)
    text = re.sub(r"\s+", "", text)
    m = re.search(r"(\d+)\s*([+\-*/])\s*(\d+)", text)
    if not m:
        raise RuntimeError(f"无法从 OCR 结果解析算式：{raw!r}")
    a, op, b = int(m.group(1)), m.group(2), int(m.group(3))
    if op == "/" and b == 0:
        raise RuntimeError("除数为 0")
    result = a + b if op == "+" else (a - b if op == "-" else (a * b if op == "*" else a // b))
    return str(result)


def ocr_captcha(img_bytes):
    clean = denoise_captcha(img_bytes)
    with open("captcha-debug-denoised.png", "wb") as f:
        f.write(clean)
    result = _reader.readtext(clean, detail=0)
    return "".join(result)


# 同事给的提示词：运算符只有 + 和 ×，× 常被干扰线遮成空白/米字，默认乘号
QWEN_PROMPT = ("读出这张验证码图片里的算式。注意：运算符只有加号和乘号两种，"
               "乘号常被干扰线遮挡成空白或米字形，空白处默认是乘号。"
               "只输出算式和结果，格式如：7×0=0")


def _extract_and_compute(raw):
    """从 Qwen 返回文本里取最后一个 '数字 运算符 数字'，自己算答案。"""
    text = unicodedata.normalize("NFKC", raw or "")
    text = text.translate(_ALIAS)  # ×→*、加→+、乘→* 等
    matches = re.findall(r"(\d+)\s*([+\-*/])\s*(\d+)", text)
    if not matches:
        raise RuntimeError(f"没解析出算式：{raw!r}")
    a, op, b = matches[-1]
    a, b = int(a), int(b)
    if op == "+":
        return str(a + b)
    if op == "-":
        return str(a - b)
    if op == "*":
        return str(a * b)
    if b == 0:
        raise RuntimeError("除数为 0")
    return str(a // b)


def solve_captcha_qwen(img_bytes):
    """用 Qwen 视觉模型解验证码（同事的提示词 + 原图 + 自己算答案）。"""
    if img_bytes[:3] == b"\xff\xd8\xff":
        image_url = "data:image/jpeg;base64," + base64.b64encode(img_bytes).decode("ascii")
    else:
        image_url = "data:image/png;base64," + base64.b64encode(img_bytes).decode("ascii")
    payload = {
        "model": "Qwen3.6-35B-A3B-FP8",
        "temperature": 0,
        "max_tokens": 1024,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": QWEN_PROMPT},
                {"type": "image_url", "image_url": {"url": image_url}},
            ],
        }],
    }
    tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls_context.check_hostname = False
    tls_context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection("nk.yubosoft.com", 8446, timeout=90, context=tls_context)
    try:
        connection.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": "Bearer not-needed", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        response_body = response.read()
        if response.status != 200:
            raise RuntimeError(f"Qwen 接口返回 HTTP {response.status}。")
    finally:
        connection.close()
    try:
        raw = json.loads(response_body)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise RuntimeError("Qwen 接口返回了无法读取的响应。") from error
    if not isinstance(raw, str):
        raise RuntimeError("Qwen 返回内容不是文字。")
    # 去掉闭合的思考块；未闭合的保留，因为答案常在其中
    text = re.sub(r"<think\b[^>]*>.*?</think\s*>", "", raw, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", "", text)
    answer = _extract_and_compute(text)
    print("Qwen 原始返回:", repr(raw[-160:]))
    return answer


# ===== 算式解析 =====

def get_captcha(page):
    verification = page.get_by_placeholder("验证码", exact=True)
    verification.wait_for(state="visible")

    captcha_img = None

    # 1) 先尝试带关键词的选择器
    for selector in [
        "img[src*='captcha']", "img[src*='code']", "img[src*='verify']",
        "input[placeholder='验证码'] ~ img", "input[placeholder='验证码'] + img",
    ]:
        loc = page.locator(selector).first
        if loc.count() > 0 and loc.is_visible():
            captcha_img = loc
            print("命中选择器:", selector)
            break

    # 2) 兜底：页面上只有一个可见 img 就用它（blob: 情况）
    if captcha_img is None:
        imgs = page.locator("img")
        visible_imgs = [imgs.nth(i) for i in range(imgs.count())
                        if imgs.nth(i).is_visible()]
        if len(visible_imgs) == 1:
            captcha_img = visible_imgs[0]
            print("使用页面上唯一的可见 img 作为验证码")

    # 3) 再兜底：按尺寸筛选
    if captcha_img is None:
        imgs = page.locator("img")
        for i in range(imgs.count()):
            loc = imgs.nth(i)
            box = loc.bounding_box()
            if box and 40 <= box["width"] <= 200 and 20 <= box["height"] <= 80:
                captcha_img = loc
                print(f"按尺寸匹配到验证码 img #{i}")
                break

    if captcha_img is None:
        raise RuntimeError("页面上找不到验证码图片")

    # 优先拿原图：前端把接口 blob 挂到 img 上，直接从页面取全分辨率原图，
    # 比截那个 80x36 的缩小图清晰得多。
    img_bytes = None
    src = captcha_img.get_attribute("src") or ""
    if src.startswith("blob:"):
        try:
            b64 = page.evaluate(
                """async (src) => {
                    const resp = await fetch(src);
                    const blob = await resp.blob();
                    const buf = await blob.arrayBuffer();
                    let bin = '';
                    const bytes = new Uint8Array(buf);
                    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
                    return btoa(bin);
                }""",
                src,
            )
            img_bytes = base64.b64decode(b64)
            print("已获取全分辨率验证码原图, 大小:", len(img_bytes))
        except Exception as error:
            print("获取原图失败，改用截图:", error)
    elif src.startswith("data:image"):
        try:
            img_bytes = base64.b64decode(src.split(",", 1)[1])
            print("已从 data URL 获取验证码原图, 大小:", len(img_bytes))
        except Exception as error:
            print("解析 data URL 失败，改用截图:", error)

    if not img_bytes:
        img_bytes = captcha_img.screenshot()

    with open("captcha-debug.png", "wb") as f:
        f.write(img_bytes)
    print("验证码图片已保存 captcha-debug.png, 大小:", len(img_bytes))

    # 去噪图只用于调试/EasyOCR 兜底；Qwen 用原图（同事验证过原图最准）
    try:
        clean_png = denoise_captcha(img_bytes)
        with open("captcha-debug-denoised.png", "wb") as f:
            f.write(clean_png)
    except Exception as error:
        print("去噪失败，直接用原图:", error)
        clean_png = img_bytes

    # 首选 Qwen 视觉模型（发原图），失败再用本地 EasyOCR 兜底
    try:
        answer = solve_captcha_qwen(img_bytes)
        print("Qwen 识别答案:", answer)
        return answer
    except Exception as error:
        print("Qwen 识别失败，改用 EasyOCR:", error)

    raw = "".join(_reader.readtext(clean_png, detail=0))
    print("OCR 原始结果:", repr(raw))
    return parse_captcha(raw)


def refresh_captcha(page):
    """点击验证码图片触发前端刷新。"""
    for selector in ["img[src*='blob']", "img[src*='captcha']", "input[placeholder='验证码'] ~ img"]:
        loc = page.locator(selector).first
        if loc.count() > 0 and loc.is_visible():
            loc.click()
            return True
    return False


def recognize_first_page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        page.goto("http://hdvquery.vecc.org.cn/#/")
        code = get_captcha(page)
        print(code)
        browser.close()


def extract_stage(image_path):
    ocr_script = Path(__file__).resolve().with_name("extract-stage.ps1")
    result = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-ExecutionPolicy",
            "RemoteSigned",
            "-File",
            str(ocr_script),
            "-ImagePath",
            str(image_path),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    stage = result.stdout.strip()
    if result.returncode != 0 or not stage:
        raise RuntimeError(result.stderr.strip() or "OCR 没有返回排放阶段。")
    return stage


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.goto("http://hdvquery.vecc.org.cn/#/")
        plate = input("请输入测试车牌号：").strip()
        page.get_by_placeholder("请输入车牌号", exact=True).fill(plate)

        # 验证码识别 + 自动重试（识别错了就刷新再试）
        ok = False
        for attempt in range(1, 6):
            try:
                captcha_code = get_captcha(page)
            except RuntimeError as error:
                print(f"[第{attempt}次] {error}")
                refresh_captcha(page)
                continue
            print(f"[第{attempt}次] 填答案:", repr(captcha_code))
            page.get_by_placeholder("验证码", exact=True).fill(captcha_code)
            page.get_by_role("button", name="查询").click()

            result_heading = page.get_by_text("查询结果", exact=True)
            try:
                result_heading.wait_for(state="visible", timeout=5000)
                ok = True
                break
            except PlaywrightTimeoutError:
                print(f"[第{attempt}次] 未出现查询结果，验证码可能错了，刷新重试...")
                refresh_captcha(page)

        if not ok:
            print("重试多次仍未出现查询结果。")
            input("按回车关闭浏览器")
            browser.close()
            return

        image_path = Path(__file__).resolve().with_name("result-preview.png")
        page.screenshot(path=image_path)
        try:
            stage = extract_stage(image_path)
            print(f"排放阶段：{stage}")
        except (OSError, RuntimeError) as error:
            print(f"提取失败，截图已保存在 {image_path}。")
            print(error)

        input("按回车关闭浏览器")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--first-page-ocr", action="store_true", help="识别首页验证码")
    args = parser.parse_args()
    if args.first_page_ocr:
        try:
            recognize_first_page()
        except (OSError, RuntimeError, http.client.HTTPException) as error:
            parser.exit(1, f"首页识别失败：{error}\n")
    else:
        main()

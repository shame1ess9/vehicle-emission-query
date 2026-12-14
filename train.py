import argparse
import base64
import http.client
import io
import json
import re
import ssl
import subprocess
import unicodedata
from collections import Counter
from pathlib import Path

import cv2
import numpy as np
from PIL import Image
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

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
            
                n = max(1, int(gap * keep_ratio))
                keep.extend(range(start, start + n))
            else:
                keep.extend(range(start, x))
    return cleaned[:, keep]


def denoise_captcha(img_bytes):
    """去掉验证码里的噪点和横线、压紧字符间距，返回干净 PNG 字节。"""
    img = Image.open(io.BytesIO(img_bytes)).convert("L")
   
    if img.width < 120:
        img = img.resize((img.width * 3, img.height * 3), Image.Resampling.LANCZOS)

    gray = np.array(img)
    den = cv2.medianBlur(gray, 3)
    _, bw = cv2.threshold(den, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)

    # 去掉最外层框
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

    disp = 255 - cleaned  
    buf = io.BytesIO()
    Image.fromarray(disp).save(buf, format="PNG")
    return buf.getvalue()


QWEN_PROMPT = """你是算术验证码识别器。图中是一道算式：两个数字之间的运算符，末尾是"=?"，另有长干扰线斜穿整图。

运算符全集：加、减、乘。每种都有两种形态——数学符号（+、-、×）或汉字（加、减、乘）。

按以下步骤判定（必须先描述字形，再下结论）：
1. 找出两个数字（被干扰线穿过的数字，把干扰线从数字笔画里剥掉再认）
2. 观察两数之间的字形，逐项检查（按顺序，命中即停）：
   - 只有一个独立的空心矩形框（框内空白、旁边没有其他笔画部件）→ 减号占位框，「×」——这不是加字的口！
   - 复合字形：左边带撇/钩的「力」+ 右边「口」，两部件连体 → 汉字「加」
   - 独立短横杠（长度明显短于穿图长斜线、两端不与数字相连）→ 减号「-」或汉字「减」（减字左边有两点水）
   - 细而干净的十字 → 加号「+」
   - 字形含贯穿竖笔+斜向交叉（米字核心）→ 「×」或汉字「乘」
   - 两数之间完全空白（什么笔画都没有）→ 按乘号处理
3. 穿过数字或整图的长斜线是干扰线，不是减号，别算进运算符；干扰线穿过空心框时框仍是乘号占位框
4. 计算结果

输出格式（严格遵守，最后一行必须是）：
结果: <算式>=<答案>
若字形确实无法辨认，给两个候选：结果: 算式=最可能答案（备选 算式=次可能答案）"""


def _compute_expr(expr):
    """把 '7×0' 这种算式算成答案。"""
    text = unicodedata.normalize("NFKC", expr or "").translate(_ALIAS)
    m = re.match(r"(\d+)([+\-*/])(\d+)", text.replace(" ", ""))
    if not m:
        raise RuntimeError(f"无法解析算式：{expr!r}")
    a, op, b = int(m[1]), m[2], int(m[3])
    if op == "+":
        return str(a + b)
    if op == "-":
        return str(a - b)
    if op == "*":
        return str(a * b)
    if b == 0:
        raise RuntimeError("除数为 0")
    return str(a // b)


def _qwen_chat(img_bytes, prompt, temperature):
    """调 Qwen 视觉接口，返回模型原始回复文本。"""
    if img_bytes[:3] == b"\xff\xd8\xff":
        image_url = "data:image/jpeg;base64," + base64.b64encode(img_bytes).decode("ascii")
    else:
        image_url = "data:image/png;base64," + base64.b64encode(img_bytes).decode("ascii")
    payload = {
        "model": "Qwen3.6-35B-A3B-FP8",
        "temperature": temperature,
        "max_tokens": 2048,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": image_url}}]}],
    }
    tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tls_context.check_hostname = False
    tls_context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection("nk.yubosoft.com", 8446, timeout=120, context=tls_context)
    try:
        connection.request(
            "POST",
            "/v1/chat/completions",
            body=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": "Bearer not-needed", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise RuntimeError(f"Qwen 接口返回 HTTP {response.status}。")
    finally:
        connection.close()
    try:
        content = json.loads(body)["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise RuntimeError("Qwen 接口返回了无法读取的响应。") from error
    return content


def _ask_qwen(img_bytes, temperature):
    """发一次 Qwen 请求，返回 (算式, 模型算的答案) 或 (None, None)。"""
    content = _qwen_chat(img_bytes, QWEN_PROMPT, temperature)
    content = re.sub(r"<think\b[^>]*>.*?</think\s*>", "", content, flags=re.S | re.I)
    m = re.findall(r"([0-9]+\s*[+\-×x*]\s*[0-9]+)\s*=\s*(-?[0-9]+)", content)
    if not m:
        return None, None
    return m[-1][0].replace(" ", ""), m[-1][1]


def solve_captcha_qwen(img_bytes, samples=3):
    """3 次采样 + 多数投票（同事 v2 方案），最后自己算答案。"""
    votes = []
    for _ in range(samples):
        expr, _ans = _ask_qwen(img_bytes, 0.7)
        if expr:
            votes.append(expr)
    if not votes:
        raise RuntimeError("Qwen 多次采样都没解析出算式")
    majority = Counter(votes).most_common(1)[0][0]
    print("Qwen 采样:", votes, "-> 多数:", majority)
    return _compute_expr(majority)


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

    # 去噪图只用于调试（Qwen 用原图）
    try:
        with open("captcha-debug-denoised.png", "wb") as f:
            f.write(denoise_captcha(img_bytes))
    except Exception as error:
        print("去噪失败:", error)

    # Qwen 视觉模型识别
    try:
        answer = solve_captcha_qwen(img_bytes)
    except Exception as error:
        raise RuntimeError(f"Qwen 识别失败：{error}") from error
    print("Qwen 识别答案:", answer)

    # 提交前确认验证码没被前端刷新
    src_now = captcha_img.get_attribute("src") or ""
    if src_now != src:
        raise RuntimeError("识别期间验证码被刷新了，重新识别")
    return answer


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


def _stage_by_glyph(image_path):
    """按列投影的字形分段判断排放阶段（国V/国IV/国VI/国III...），比 OCR 字符串可靠。"""
    im = Image.open(image_path).convert("L")
    a = np.array(im)
    if a.shape[0] < 390 or a.shape[1] < 1045:
        raise RuntimeError(f"结果截图尺寸不对: {a.shape}")
    crop = a[336:384, 930:1045]
    col = (crop < 200).sum(axis=0)
    segs = []
    in_seg = False
    start = 0
    for x, v in enumerate(col):
        if v > 0 and not in_seg:
            start, in_seg = x, True
        elif v == 0 and in_seg:
            segs.append(x - start)
            in_seg = False
    if in_seg:
        segs.append(len(col) - start)
    segs = [w for w in segs if w >= 3]  # 去掉噪点
    if len(segs) < 2:
        raise RuntimeError(f"没找到排放阶段字形: {segs}")
    # 第一个宽度在 12~35 的段是"国"字框
    idx = next((i for i, w in enumerate(segs) if 12 <= w <= 35), None)
    if idx is None:
        raise RuntimeError(f"没找到'国'框: {segs}")
    rest = segs[idx + 1:]
    if not rest:
        return "国?"
    if len(rest) == 1:
        return "国V" if rest[0] >= 9 else "国I"
    if len(rest) == 2:
        w0, w1 = rest
        if w0 < 8 and w1 >= 9:
            return "国IV"
        if w0 >= 9 and w1 < 8:
            return "国VI"
        if w0 < 8 and w1 < 8:
            return "国II"
    if len(rest) == 3:
        return "国III"
    return "国?"


STAGE_PROMPT = """你是车辆"排放阶段"识别器。

下面这张图，是车辆查询结果页里「排放阶段」一栏的局部截图。图中显示的是「国」字加罗马数字，代表排放阶段。

排放阶段可能的取值：国III（国三）、国IV（国四）、国V（国五）、国VI（国六）。

请仔细看图中「国」字后面跟的罗马数字，判断它是国几。
只输出「国」加罗马数字的最终结果（例如：国V），不要输出任何解释、推理过程或多余文字。"""


def _stage_by_qwen(image_path):
    """用 Qwen 视觉模型读排放阶段（字形判断失败时的兜底）。"""
    im = Image.open(image_path).convert("RGB")
    crop = im.crop((900, 320, 1090, 405))
    buf = io.BytesIO()
    crop.save(buf, format="PNG")
    raw = _qwen_chat(buf.getvalue(), STAGE_PROMPT, 0.2)
    raw = re.sub(r"<think\b[^>]*>.*?(?:</think\s*>|$)", "", raw, flags=re.S | re.I).strip()
    m = re.search(r"国\s*([IVX]+)", raw)
    if not m:
        raise RuntimeError(f"Qwen 没读出排放阶段: {raw!r}")
    roman = m.group(1)
    if roman not in ("I", "II", "III", "IV", "V", "VI"):
        raise RuntimeError(f"Qwen 返回了非法阶段: {roman}")
    return "国" + roman


def extract_stage(image_path):
    """先按字形判断（最准），失败再用 Qwen 兜底。"""
    try:
        return _stage_by_glyph(image_path)
    except Exception as error:
        print("字形判断失败，改用 Qwen:", error)
    return _stage_by_qwen(image_path)


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        # 自动关掉前端弹窗：验证码错时前端会 alert()，不处理会卡住后续操作
        page.on("dialog", lambda dialog: dialog.accept())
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
                result_heading.wait_for(state="visible", timeout=8000)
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

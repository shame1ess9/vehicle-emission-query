import argparse
import base64
import http.client
import json
import ssl
import subprocess
import re
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright

import easyocr

# ===== EasyOCR 初始化（模块级，只初始化一次）=====
_reader = easyocr.Reader(['ch_sim', 'en'], gpu=False)


def ocr_captcha(img_bytes):
    result = _reader.readtext(img_bytes, detail=0)
    return "".join(result)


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

    img_bytes = captcha_img.screenshot()
    with open("captcha-debug.png", "wb") as f:
        f.write(img_bytes)
    print("验证码截图已保存 captcha-debug.png, 大小:", len(img_bytes))

    raw = ocr_captcha(img_bytes)
    print("OCR 原始结果:", repr(raw))
    return parse_captcha(raw)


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

        # get_captcha 现在直接返回算好的答案，例如 "6"
        captcha_code = get_captcha(page)
        print("FILL:", repr(captcha_code))
        page.get_by_placeholder("验证码", exact=True).fill(captcha_code)

        page.get_by_role("button", name="查询").click()

        result_heading = page.get_by_text("查询结果", exact=True)
        try:
            result_heading.wait_for(state="visible", timeout=8000)
        except PlaywrightTimeoutError:
            print("8秒内未出现查询结果，可能验证码识别错误或者网页报错")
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
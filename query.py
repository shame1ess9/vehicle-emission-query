import argparse
import base64
import http.client
import json
import ssl
import subprocess
from pathlib import Path
import re

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError, sync_playwright


def get_captcha(page):
    
        verification = page.get_by_placeholder("验证码", exact=True)
        verification.wait_for(state="visible")
        box = verification.bounding_box()

        screenshot = page.screenshot()
        image_url = "data:image/png;base64," + base64.b64encode(screenshot).decode("ascii")
        payload = {
        "model": "Qwen3.6-35B-A3B-FP8",
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "现在这个图片里面有个简单数学题形式的验证码，请识别并直接输出这个数学题的答案。只输出答案本身，禁止输出 <think> 标签或任何思考过程。",},
                {"type": "image_url", "image_url": {"url": image_url}},
            ],
        }],
        "max_tokens": 2048,
        "chat_template_kwargs": {"enable_thinking": False},
    }
        tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls_context.check_hostname = False
        tls_context.verify_mode = ssl.CERT_NONE
        connection = http.client.HTTPSConnection(
        "nk.yubosoft.com", 8446, timeout=90, context=tls_context
    )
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
            text = json.loads(response_body)["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as error:
            raise RuntimeError("Qwen 接口返回了无法读取的响应。") from error
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("Qwen 没有返回可显示的识别文字。")
        return text.strip()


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
        # 自动识别验证码
        captcha_code = get_captcha(page)
        print("RAW:", repr(captcha_code))   # 先确认原始内容

        # 1) 删 <think>...</think>（跨行、大小写不敏感、允许标签带属性）
        text = re.sub(r"<think\b[^>]*>.*?</think\s*>", "", captcha_code,
                      flags=re.S | re.I)
        # 2) 只有 <think> 没闭合的情况
        text = re.sub(r"<think\b[^>]*>.*$", "", text, flags=re.S | re.I)
        # 3) 去掉任何残留标签
        text = re.sub(r"<[^>]+>", "", text)

        # 4) 无条件提取最后一个整数/小数作为答案（数学题答案）
        nums = re.findall(r"-?\d+(?:\.\d+)?", text)
        if nums:
            display_text = nums[-1]
        else:
            # 没有数字就退回去掉空白后的文本
            display_text = re.sub(r"[\s\u3000]+", "", text).strip()

        print("FILL:", repr(display_text))
        page.get_by_placeholder("验证码", exact=True).fill(display_text)

        # 自动点击查询按钮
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
    parser.add_argument("--first-page-ocr", action="store_true", help="用 Qwen 识别首页普通文字")
    args = parser.parse_args()
    if args.first_page_ocr:
        try:
            recognize_first_page()
        except (OSError, RuntimeError, http.client.HTTPException) as error:
            parser.exit(1, f"首页识别失败：{error}\n")
    else:
        main()

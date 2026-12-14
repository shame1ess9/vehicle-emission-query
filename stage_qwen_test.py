"""测试：用 Qwen 读结果页的"排放阶段"。"""
import base64
import io
import json
import ssl
import urllib.request

from PIL import Image

PROMPT = """你是车辆"排放阶段"识别器。

下面这张图，是车辆查询结果页里「排放阶段」一栏的局部截图。图中显示的是「国」字加罗马数字，代表排放阶段。

排放阶段可能的取值：国III（国三）、国IV（国四）、国V（国五）、国VI（国六）。

请仔细看图中「国」字后面跟的罗马数字，判断它是国几。
只输出「国」加罗马数字的最终结果（例如：国V），不要输出任何解释、推理过程或多余文字。"""


def ask_qwen(img_bytes, model="Qwen3.6-35B-A3B-FP8", temperature=0.2, prompt=PROMPT):
    image_url = "data:image/png;base64," + base64.b64encode(img_bytes).decode()
    body = {
        "model": model,
        "temperature": temperature,
        "max_tokens": 2048,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]}],
    }
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(
        "https://nk.yubosoft.com:8446/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    d = json.loads(urllib.request.urlopen(req, timeout=120, context=ctx).read())
    return d["choices"][0]["message"]["content"] or ""


def read_stage(png_path, full_page=False, box=(900, 320, 1090, 405)):
    import re
    im = Image.open(png_path).convert("RGB")
    if full_page:
        probe = im
        prompt = ("这是一张车辆查询结果页截图。请找到\"排放阶段\"这一项，读出它的值"
                  "（格式是\"国\"+罗马数字，如国III/国IV/国V/国VI）。"
                  "只输出结果，不要解释或思考过程。")
    else:
        probe = im.crop(box)
        prompt = PROMPT
    buf = io.BytesIO()
    probe.save(buf, format="PNG")
    raw = ask_qwen(buf.getvalue(), prompt=prompt)
    clean = re.sub(r"<think\b[^>]*>.*?(?:</think\s*>|$)", "", raw, flags=re.S | re.I).strip()
    return raw, clean, probe.size


if __name__ == "__main__":
    for full in (False, True):
        raw, clean, size = read_stage("result-preview.png", full_page=full)
        tag = "整页" if full else "裁剪"
        print(f"[{tag}] size={size}  RAW={raw[:200]!r}  CLEAN={clean!r}")


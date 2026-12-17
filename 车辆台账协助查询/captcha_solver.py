"""算术验证码识别：调用单位内部 Qwen 视觉接口，同图采样多次后由程序计算答案。

识别逻辑借用自「实习项目1/versions/train_v15_字形+Qwen兜底.py」：
- 使用同一份 QWEN_PROMPT（写明了 +、-、× 与汉字「加减乘」的字形判定规则）；
- 同一张图采样多次（默认 3 次，温度 0.7）取多数，降低偶发误读；
- 模型只负责读出算式，答案由 compute_answer 自己计算，不信任模型给出的结果。
"""
from __future__ import annotations

import base64
import http.client
import json
import re
import ssl
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from captcha_config import CaptchaConfig, load_config

__all__ = ["CaptchaError", "QWEN_PROMPT", "SHORT_PROMPT", "compute_answer", "solve_captcha", "make_solver"]

# 运算符归一化：中文/全角/常见 OCR 误读 都映射到 + - * /
_ALIAS = str.maketrans({
    "×": "*", "÷": "/", "−": "-", "–": "-", "—": "-",
    "x": "*", "X": "*", "＊": "*", "／": "/",
    "加": "+", "减": "-", "乘": "*", "除": "/",
})

# 与 train_v15 完全一致的提示词（只用于识别验证码，不做其他用途）。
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


# 短提示词：不要求模型描述字形，只要一行结果。实测单次调用更快（约 6.5s vs 9.5s），
# 20 张样本的准确率还略高（13/20 vs 9/20）。可在 captcha_config.json 用 prompt 切回 long。
SHORT_PROMPT = """你是算术验证码识别器。图中是一道算式：两个数字之间的运算符，末尾是"=?"，另有长干扰线斜穿整图。
运算符是加、减、乘之一（数学符号 + - × 或汉字 加 减 乘）；符号规则：空心矩形框或无笔画按乘号、细十字按加号、短横按减号，长斜线是干扰线。
只输出一行，不要任何解释，不要描述过程：结果: <算式>=<答案>"""


class CaptchaError(RuntimeError):
    """验证码识别失败：接口不可用、模型没有给出算式，或算式无法计算。"""


def compute_answer(expr: str) -> str:
    """把 '7×0' 这类算式算成答案字符串（可能是负数）。"""
    text = unicodedata.normalize("NFKC", expr or "").translate(_ALIAS)
    match = re.match(r"(\d+)([+\-*/])(\d+)", text.replace(" ", ""))
    if not match:
        raise CaptchaError("验证码算式无法解析")
    first, operator, second = int(match[1]), match[2], int(match[3])
    if operator == "+":
        return str(first + second)
    if operator == "-":
        return str(first - second)
    if operator == "*":
        return str(first * second)
    if second == 0:
        raise CaptchaError("验证码算式除数为 0")
    return str(first // second)


def _tls_context(config: CaptchaConfig) -> ssl.SSLContext:
    """默认按配置校验证书；内网自签证书场景可在配置里关闭校验。"""
    context = ssl.create_default_context(cafile=config.ca_file or None)
    if not config.verify_tls:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _chat(img_bytes: bytes, config: CaptchaConfig, temperature: float,
          prompt: str = QWEN_PROMPT) -> str:
    """向 Qwen 视觉接口发一次请求，返回模型原始回复（可能带 <think> 段）。"""
    if img_bytes[:3] == b"\xff\xd8\xff":
        image_url = "data:image/jpeg;base64," + base64.b64encode(img_bytes).decode("ascii")
    else:
        image_url = "data:image/png;base64," + base64.b64encode(img_bytes).decode("ascii")
    payload = {
        "model": config.model,
        "temperature": temperature,
        "max_tokens": config.max_tokens,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": image_url}}]}],
    }
    parts = urlsplit(config.endpoint)
    if parts.scheme != "https" or not parts.hostname:
        raise CaptchaError("验证码识别接口地址无效")
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    connection = http.client.HTTPSConnection(
        parts.hostname, parts.port or 443, timeout=config.timeout_seconds, context=_tls_context(config))
    try:
        connection.request(
            "POST", parts.path + ("?" + parts.query if parts.query else ""),
            body=json.dumps(payload).encode("utf-8"), headers=headers)
        response = connection.getresponse()
        body = response.read()
        if response.status != 200:
            raise CaptchaError(f"验证码识别接口返回 HTTP {response.status}")
    except CaptchaError:
        raise
    except Exception as error:
        raise CaptchaError(f"验证码识别接口连接失败：{type(error).__name__}") from None
    finally:
        connection.close()
    try:
        return json.loads(body)["choices"][0]["message"]["content"] or ""
    except (ValueError, KeyError, IndexError, TypeError):
        raise CaptchaError("验证码识别接口返回了无法读取的响应") from None


def _ask_once(img_bytes: bytes, config: CaptchaConfig):
    """一次采样，返回算式字符串；模型没给出可解析算式时返回 None。"""
    prompt = SHORT_PROMPT if getattr(config, "prompt", "short") != "long" else QWEN_PROMPT
    try:
        content = _chat(img_bytes, config, config.temperature, prompt)
    except CaptchaError:
        return None
    content = re.sub(r"<think\b[^>]*>.*?</think\s*>", "", content, flags=re.S | re.I)
    # 汉字运算符（加/减/乘）也算：模型常把「×」写成「乘」，compute_answer 会统一归一化。
    found = re.findall(r"([0-9]+\s*[+\-×x*加减乘]\s*[0-9]+)\s*=\s*(-?[0-9]+)", content)
    if not found:
        return None
    return found[-1][0].replace(" ", "")


def solve_captcha(img_bytes: bytes, config: CaptchaConfig | None = None) -> str:
    """识别验证码图片并返回答案字符串；全部采样都失败时抛出 CaptchaError。"""
    config = config or load_config()
    samples = max(1, int(config.samples))
    if config.parallel_samples and samples > 1:
        # 同一张图并行多次采样：互不依赖，只是取多数，速度约快 3 倍。
        with ThreadPoolExecutor(max_workers=samples) as pool:
            results = list(pool.map(lambda _: _ask_once(img_bytes, config), range(samples)))
    else:
        results = [_ask_once(img_bytes, config) for _ in range(samples)]
    votes = [item for item in results if item]
    if not votes:
        raise CaptchaError("模型没有识别出算式")
    majority = Counter(votes).most_common(1)[0][0]
    return compute_answer(majority)


def make_solver(config: CaptchaConfig | None = None):
    """返回一个「图片字节 -> 答案字符串」的可调用对象，供工作流注入（便于测试替换）。"""
    config = config or load_config()
    return lambda img_bytes: solve_captcha(img_bytes, config)

# 通用算术验证码识别（nk.yubosoft.com:8446 视觉链路）v2
# 改进: max_tokens=2048(think 要走完) + 3 采样(temp=0.7)结果多数投票
# 用法: python read_captcha.py 图片1.jpg 图片2.jpg ...
import json, base64, re, ssl, sys, glob, urllib.request, tempfile, os
from collections import Counter

# 会话绑定的验证码图需要带 Cookie/Referer 下载:
#   HEADERS = {"Cookie": "你浏览器里的会话Cookie", "Referer": "https://hdvquery.../查询页"}
HEADERS = {}

PROMPT = """你是算术验证码识别器。图中是一道算式：两个数字之间的运算符，末尾是"=?"，另有长干扰线斜穿整图。

运算符全集：加、减、乘。每种都有两种形态——数学符号（+、-、×）或汉字（加、减、乘）。

按以下步骤判定（必须先描述字形，再下结论）：
1. 找出两个数字（被干扰线穿过的数字，把干扰线从数字笔画里剥掉再认）
2. 观察两数之间的字形，逐项检查（按顺序，命中即停）：
   - 只有一个独立的空心矩形框（框内空白、旁边没有其他笔画部件）→ 乘号占位框，「×」——这不是加字的口！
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

CTX = ssl.create_default_context()
CTX.check_hostname = False
CTX.verify_mode = ssl.CERT_NONE

URL = "https://nk.yubosoft.com:8446/v1/chat/completions"


def ask(path, temperature):
    if path.startswith("http://") or path.startswith("https://"):
        req = urllib.request.Request(path, headers=HEADERS)
        data = urllib.request.urlopen(req, timeout=30).read()
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            f.write(data)
            path = f.name
    b64 = base64.b64encode(open(path, "rb").read()).decode()
    body = {"model": "Qwen3.6-35B-A3B-FP8", "temperature": temperature, "max_tokens": 2048,
            "messages": [{"role": "user", "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64}}]}]}
    req = urllib.request.Request(URL, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    d = json.loads(urllib.request.urlopen(req, timeout=120, context=CTX).read())
    c = d["choices"][0]["message"]["content"] or ""
    c = re.sub(r"<think>.*?</think>", "", c, flags=re.S).strip()
    m = re.findall(r"([0-9]+\s*[+\-×x*]\s*[0-9]+)\s*=\s*(-?[0-9]+)", c)
    return (m[-1][0].replace(" ", ""), m[-1][1]) if m else (None, None)


def read_one(path, n=3):
    votes, raw = [], []
    for i in range(n):
        expr, ans = ask(path, 0.7)
        if ans is not None:
            votes.append((expr, ans))
        raw.append(f"{expr}={ans}")
    if not votes:
        return "无有效结果", raw
    (expr, ans), cnt = Counter(votes).most_common(1)[0]
    tag = f"[{cnt}/{len(votes)}票]" if cnt < len(votes) else ""
    return f"{expr}={ans} {tag}".strip(), raw


if __name__ == "__main__":
    paths = sys.argv[1:] or sorted(glob.glob("*.jpg") + glob.glob("*.vecc"))
    for p in paths:
        try:
            final, raw = read_one(p)
            print(f"{p.split('/')[-1]:14s} -> {final:20s}  采样: {raw}")
        except Exception as e:
            print(f"{p.split('/')[-1]:14s} -> ERROR: {e}")
        finally:
            if p.startswith("http"):
                pass  # 临时文件留在 %TEMP%,不追删避免误删用这个

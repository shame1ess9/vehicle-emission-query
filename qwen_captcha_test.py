import json
import base64
import re
import ssl
import urllib.request

ctx = ssl.create_default_context()
ctx.check_hostname = False
ctx.verify_mode = ssl.CERT_NONE

b64 = base64.b64encode(open('captcha.jpg', 'rb').read()).decode()
body = {
    'model': 'Qwen3.6-35B-A3B-FP8',
    'temperature': 0,
    'max_tokens': 400,
    'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': '读出这张验证码图片里的算式。注意：运算符只有加号和乘号两种，乘号常被干扰线遮挡成空白或米字形，空白处默认是乘号。只输出算式和结果，格式如：7×0=0'},
        {'type': 'image_url', 'image_url': {'url': 'data:image/jpeg;base64,' + b64}}]}]
}
req = urllib.request.Request(
    'https://nk.yubosoft.com:8446/v1/chat/completions',
    data=json.dumps(body).encode(),
    headers={'Content-Type': 'application/json'},
)
d = json.loads(urllib.request.urlopen(req, timeout=90, context=ctx).read())
c = re.sub(r'<think>.*?</think>', '', d['choices'][0]['message']['content'], flags=re.S).strip()
print('RAW:', repr(d['choices'][0]['message']['content']))
print('答：', c)

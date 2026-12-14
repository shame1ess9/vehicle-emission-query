"""Fetch HTML, extract webpack js chunk manifest, download chunks, grep captcha."""
import re
import urllib.request

BASE = "https://hdvquery.vecc.org.cn"
html = urllib.request.urlopen(BASE + "/", timeout=30).read().decode("utf-8", "replace")

# The js chunk hash map is the object right before '[c]+".js"'.
idx = html.find("static/js/")
tail = html[idx:idx + 60000]
m = re.search(r'\{[^{}]*\}\[c\]\+"\.js"', tail)
jsmap = dict(re.findall(r'"([a-zA-Z0-9_\-]+)":"([0-9a-f]{8})"', m.group(0))) if m else {}
print("js chunk map size:", len(jsmap))

keywords = re.compile(r"(captchaImage|captcha|验证码|驗證碼|verifyCode|checkCode|kaptcha|codeImg|getCode|mathCode|yzm)", re.I)

for name, h in sorted(jsmap.items()):
    url = f"{BASE}/static/js/{name}.{h}.js"
    try:
        js = urllib.request.urlopen(url, timeout=30).read().decode("utf-8", "replace")
    except Exception as e:
        print("FAIL", name, repr(e)); continue
    for kw in keywords.finditer(js):
        s = max(0, kw.start() - 90)
        ctx = js[s:kw.end() + 140].replace("\n", " ")
        print(f"[{name}] ...{ctx}...")
        print("-" * 80)

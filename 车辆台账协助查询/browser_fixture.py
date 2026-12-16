"""仅监听 127.0.0.1 的开发验收页。只接受固定模拟 VIN，绝不转发请求或记录表单。"""
import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import parse_qs

DEMO_VIN = "DEMGAS00000000001"
DEMO_FORM = """<html><body><form name="frmVin" method="post" action="/form">
<input name="vin"><input name="fdjh"><p>本页仅为合成演示，不要输入真实车辆资料。</p>
<a href="javascript:document.frmVin.submit();">查询</a></form></body></html>"""
# 自动识别验证码流程的演示表单：多一个验证码输入框和图片（1x1 空白 PNG）。
DEMO_FORM_CAPTCHA = """<html><body><form name="frmVin" method="post" action="/form">
<input name="vin"><input name="fdjh"><input name="vaild">
<p>本页仅为合成演示，不要输入真实车辆资料。</p>
<img id="vaild" src="/kaptcha.jpg" width="98" height="32" alt="">
<a href="javascript:document.frmVin.submit();">查询</a></form></body></html>"""
DEMO_CAPTCHA = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
DEMO_RESULT = """<html><body><h1>重型燃气车环保信息随车清单</h1>
<p>VIN码：DEMGAS00000000001</p><h2>第一部分 车辆信息</h2><table>
<tr><td>车辆型号</td><td>DEMO-GAS-01</td></tr>
<tr><td>商标</td><td>模拟牌</td></tr><tr><td>排放阶段</td><td>国五</td></tr></table>
<h2>第二部分 发动机信息</h2><table><tr><td>发动机型号</td><td>DEMO-E</td></tr>
<tr><td>制造商名称</td><td>模拟发动机厂</td></tr></table>
<input name="private" value="DO-NOT-COPY-CONTROLS"><script>window.demo='DO-NOT-COPY-SCRIPT';</script>
</body></html>"""


# 测试夹具：只有人工确认后的合成 POST 才能触发；不代表真实站点响应。
DEMO_RESPONSES = {
    "100001": (200, "<script>alert('没有信息')</script>"),
    "100002": (200, "<script>alert('没有该车辆信息！')</script>"),
    "100003": (200, "<script>alert('网络超时，可能没有信息。内部编号 123456')</script>"),
    "100004": (200, "<h1>车辆查询</h1><article role='status' id='sample-box'>没有信息。</article>"
                    "<article role='alert' style='display:none'>不可复制的隐藏文字</article>"),
    "100005": (403, "<script>alert('没有信息')</script>"),
    "100006": (200, "<script>confirm('没有信息')</script>"),
    "100007": (200, "<script>alert('验证码错误：没有信息')</script>"),
    "100008": (200, "<script>alert('没有信息');alert('网络异常')</script>"),
    "100009": (200, "<h1>车辆查询</h1><div role='alert' style='opacity:0'>没有信息</div>"),
    # 该站短提示也可能由 JavaScript Unicode 转义产生。验证码仍由操作员输入。
    "100012": (200, r"<script>alert('\u8f66\u8f86\u672a\u4fe1\u606f\u516c\u5f00\uff01')</script>"),
    "100013": (200, "<script>alert(' 车辆未信息公开! ')</script>"),
    "100014": (200, "<script>alert('接口超时：车辆未信息公开！')</script>"),
    "100015": (200, "<script>alert('验证码错误！')</script>"),
    "100016": (200, "<script>alert('服务维护中')</script>"),
    "100017": (200, "<script>alert('验证码错误！车辆未信息公开！')</script>"),
    "999999": (429, "<script>alert('没有信息')</script>"),
}


class DemoHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _html(self, code, html, attachment=None):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if attachment:
            self.send_header("Content-Disposition", attachment)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # 超时测试中浏览器可能已关闭。

    def _image(self, code, body):
        self.send_response(code)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _form(self):
        # captcha=True 的演示站点使用带验证码的合成表单，其它测试继续用原表单。
        return DEMO_FORM_CAPTCHA if getattr(self.server, "captcha", False) else DEMO_FORM

    def do_GET(self):
        if self.path == "/kaptcha.jpg":
            self._image(200, DEMO_CAPTCHA)
        elif self.path == "/cross":
            self._html(200, self._form().replace('action="/form"', 'action="https://invalid.invalid/"'))
        elif self.path == "/ve/vin/index":
            # 模拟新版正式入口的空 action（由浏览器解析为本页），不模拟真实验证码。
            self._html(200, self._form().replace('action="/form"', 'action=""'))
        elif self.path == "/bad":
            self._html(429, "限流演示")
        else:
            self._html(200, self._form())

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        if size > 2048:
            self._html(413, "过长")
            return
        data = parse_qs(self.rfile.read(size).decode("ascii"))
        self.server.count += 1
        if data.get("vin") != [DEMO_VIN]:
            self._html(200, '未查询到')
        elif data.get("fdjh") == ["100010"]:
            self._html(200, DEMO_RESULT, 'attachment; filename="synthetic.jsp"')
        elif data.get("fdjh") == ["100011"]:
            # 等验收线程确认已超时，再释放响应，避免受机器调度影响的固定睡眠。
            self.server.slow_post_received.set()
            self.server.release_slow_response.wait(12)
            self._html(200, DEMO_RESULT)
        elif data.get("fdjh") == ["000000"]:
            self._html(200, "<script>alert('验证码错误')</script>请重新确认")
        else:
            suffix = data.get("fdjh", [None])[0]
            code, html = DEMO_RESPONSES.get(suffix, (200, DEMO_RESULT))
            self._html(code, html)


@contextmanager
def demo_site(captcha: bool = False):
    """分配临时端口，不监听公司网卡。返回根网址和计数器；captcha=True 使用带验证码的演示表单。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), DemoHandler)
    server.count = 0
    server.captcha = captcha
    server.slow_post_received = Event()
    server.release_slow_response = Event()
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", server
    finally:
        server.release_slow_response.set()
        server.shutdown()
        server.server_close()
        thread.join()

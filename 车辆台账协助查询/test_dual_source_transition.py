"""两个模拟端口的跨源结果验收；不接触真实域名、令牌或车辆。"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
import tempfile
import tkinter as tk
import unittest

from app import Dashboard
from browser_fixture import DEMO_CAPTCHA, DEMO_FORM, DEMO_FORM_CAPTCHA, DEMO_RESULT, DEMO_VIN
from browser_policy import BrowserSessionError
from browser_session import BrowserSession
from controller import Controller
from test_local_integration import wait_for
from test_vehicle_data import contents
from vehicle_workbook import write_book

FORM_PATH = "/ve/vin/index"
RESULT_PATH = "/VinXxgkTmp.jsp"
SYNTHETIC_RESULT = RESULT_PATH + "?fixture=synthetic-only"


class QuietHandler(BaseHTTPRequestHandler):
    """不记录模拟请求内容，仅读取响应测试所需的方法和路径。"""

    def log_message(self, fmt, *args):
        pass

    def send_html(self, value: str, *, referrer_policy: str = "") -> None:
        body = value.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if referrer_policy:
            self.send_header("Referrer-Policy", referrer_policy)
        self.end_headers()
        self.wfile.write(body)

    def send_png(self, body: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def run_fixture(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def receive_result():
    hits = []

    class ResultHandler(QuietHandler):
        def do_GET(self) -> None:
            hits.append(("GET", self.path))
            self.send_html(DEMO_RESULT, referrer_policy="unsafe-url")

        def do_POST(self) -> None:
            hits.append(("POST", self.path))
            self.send_html(DEMO_RESULT, referrer_policy="unsafe-url")

    with run_fixture(ResultHandler) as url:
        yield url, hits


@contextmanager
def redirect_origin(location: str, code: int):
    sent, leaks = [], []

    class PortalHandler(QuietHandler):
        def do_GET(self) -> None:
            if self.path == "/kaptcha.jpg":
                self.send_png(DEMO_CAPTCHA)
                return
            if "fixture=synthetic-only" in self.headers.get("Referer", ""):
                leaks.append(True)
            self.send_html(DEMO_FORM_CAPTCHA.replace('action="/form"', 'action=""'))

        def do_POST(self) -> None:
            # 仿真服务仅计数，不保留请求正文、字段或标识。
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            sent.append(self.path)
            self.send_response(code)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

    with run_fixture(PortalHandler) as portal:
        yield portal, sent, leaks


class DualSourceTransitionTests(unittest.TestCase):
    def test_auto_302_result_reaches_excel_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp, receive_result() as (result, hits):
            with redirect_origin(result + SYNTHETIC_RESULT, 302) as (portal, sent, leaks):
                source, target = Path(temp) / "模拟输入.xlsx", Path(temp) / "模拟结果.xlsx"
                write_book(source, {"合成": [
                    ["车牌号", "VIN", "发动机号"], ["测试牌照", DEMO_VIN, "012345"],
                ]})
                root = tk.Tk()
                root.withdraw()
                ctl = Controller(lambda _: BrowserSession(
                    portal + FORM_PATH, test_mode=True, test_result_origin=result),
                    Path(temp) / "progress", solver=lambda image: "7")
                window = Dashboard(root, ctl)
                try:
                    window.input.set(str(source))
                    window.output.set(str(target))
                    window.controls["start"].invoke()
                    self.assertTrue(wait_for(root, lambda: window.state == "done", 20),
                                    window.current.get())
                    self.assertEqual(sent, [FORM_PATH])
                    self.assertEqual(hits, [("GET", SYNTHETIC_RESULT)])
                    self.assertEqual(leaks, [], "切回原入口不可泄露结果页查询参数")
                    file_rows = contents(target)
                    record = str(file_rows[1])
                    for expected in ("已匹配", "DEMO-GAS-01", "模拟牌", DEMO_VIN):
                        self.assertIn(expected, record)
                finally:
                    window.close()
                    ctl.worker.join(5)
                    root.destroy()

    def test_307_does_not_send_post_to_approved_result_host(self) -> None:
        with receive_result() as (result, hits):
            self.assert_refused(result, 307, result + SYNTHETIC_RESULT)
            self.assertEqual(hits, [])

    def test_302_to_unapproved_host_never_reaches_it(self) -> None:
        with receive_result() as (approved, approved_hits), receive_result() as (other, other_hits):
            self.assert_refused(approved, 302, other + SYNTHETIC_RESULT)
            self.assertEqual((approved_hits, other_hits), ([], []))

    def test_302_to_unapproved_path_never_reaches_result_host(self) -> None:
        with receive_result() as (result, hits):
            self.assert_refused(result, 302, result + "/unapproved")
            self.assertEqual(hits, [])

    def assert_refused(self, result: str, code: int, destination: str) -> None:
        with redirect_origin(destination, code) as (portal, sent, leaks):
            browser = BrowserSession(portal + FORM_PATH, test_mode=True, test_result_origin=result)
            try:
                browser.open()
                browser.prepare(DEMO_VIN, "012345")
                self.assertEqual(sent, [])
                with patch("browser_session.NAV_TIMEOUT_MS", 4000), self.assertRaises(BrowserSessionError):
                    browser.submit_confirmed()
                self.assertEqual(sent, [FORM_PATH])
            finally:
                browser.close()

    def test_result_cannot_load_before_human_confirmation(self) -> None:
        with receive_result() as (result, hits):
            class UnsolicitedHandler(QuietHandler):
                def do_GET(self) -> None:
                    self.send_response(302)
                    self.send_header("Location", result + SYNTHETIC_RESULT)
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            with run_fixture(UnsolicitedHandler) as portal:
                browser = BrowserSession(portal + FORM_PATH, test_mode=True, test_result_origin=result)
                try:
                    with patch("browser_session.NAV_TIMEOUT_MS", 4000), self.assertRaises(BrowserSessionError):
                        browser.open()
                    self.assertEqual(hits, [])
                finally:
                    browser.close()

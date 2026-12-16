"""配置回归：只检查网址策略，不连接官网或发送车辆资料。"""
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch
import unittest

from browser_fixture import DEMO_VIN, DemoHandler, demo_site
from browser_session import BrowserSession

from browser_policy import BrowserSessionError, OFFICIAL_QUERY_URL, OriginPolicy


class OfficialEntryTests(unittest.TestCase):
    def test_default_and_resource_policy(self) -> None:
        self.assertEqual(OFFICIAL_QUERY_URL, "https://info.vecc.org.cn/ve/vin/index")
        official = OriginPolicy(OFFICIAL_QUERY_URL, test_mode=False)
        self.assertTrue(official.permits("https://info.vecc.org.cn/ve/result"))
        self.assertFalse(official.permits("https://xxgk.vecc.org.cn:8090/ve/result"))
        self.assertFalse(official.permits("https://www.vecc.org.cn/ve/result"))
        self.assertFalse(official.permits("http://info.vecc.org.cn/ve/result"))
        self.assertFalse(official.permits("https://info.vecc.org.cn:8090/ve/result"))
        self.assertFalse(official.permits("https://info.vecc.org.cn.bad.invalid/ve/result"))

    def test_unapproved_start_urls_fail_closed(self) -> None:
        for url in (
            "http://info.vecc.org.cn/ve/vin/index",
            "https://info.vecc.org.cn:8090/ve/vin/index",
            "https://info.vecc.org.cn.bad.invalid/ve/vin/index",
            "https://info.vecc.org.cn@bad.invalid/ve/vin/index",
            "https://info.vecc.org.cn/ve/vin/index?not-approved=1",
            "https://info.vecc.org.cn/ve/vin/index#fragment",
            "https://info.vecc.org.cn/ve/vin/other",
            "https://info.vecc.org.cn/%76e/vin/index",
        ):
            with self.subTest(url=url), self.assertRaises(BrowserSessionError):
                OriginPolicy(url, test_mode=False)


class RedirectIsolationTests(unittest.TestCase):
    def test_cross_origin_307_does_not_replay_post(self) -> None:
        """使用两处回环端口，确认 Chromium 不会把原表单再发送给另一个源。"""
        with demo_site() as (destination, receiver):
            class RedirectDemo(DemoHandler):
                def do_POST(self) -> None:
                    self.rfile.read(int(self.headers.get("Content-Length") or 0))
                    self.server.count += 1
                    self.send_response(307)
                    self.send_header("Location", destination + "/form")
                    self.send_header("Content-Length", "0")
                    self.end_headers()

            with ThreadingHTTPServer(("127.0.0.1", 0), RedirectDemo) as origin:
                origin.count = 0
                worker = Thread(target=origin.serve_forever, daemon=True)
                worker.start()
                browser = BrowserSession(f"http://127.0.0.1:{origin.server_port}/form", test_mode=True)
                try:
                    browser.open()
                    browser.prepare(DEMO_VIN, "123456")
                    self.assertEqual(origin.count, 0)
                    with patch("browser_session.NAV_TIMEOUT_MS", 3500), self.assertRaises(BrowserSessionError):
                        browser.submit_confirmed()
                    self.assertEqual(origin.count, 1)
                    self.assertEqual(receiver.count, 0)
                finally:
                    browser.close()
                    origin.shutdown()
                    worker.join()

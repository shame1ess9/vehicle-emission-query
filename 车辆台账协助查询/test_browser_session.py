"""用本机 Edge 验证人工确认边界和页面脱敏；这些测试不执行任何真实车辆查询。"""
import unittest
from threading import Thread
from unittest.mock import patch

from browser_session import BrowserSession, BrowserSessionError, _transport_error
from browser_fixture import DEMO_VIN, demo_site
from browser_policy import OFFICIAL_QUERY_URL, OriginPolicy
from vehicle_parser import parse_response


class BrowserTests(unittest.TestCase):
    def test_wrong_origin_is_rejected_before_launch(self):
        for url in ("https://xxgk.vecc.org.cn:8090.invalid.tld/",
                    "https://xxgk.vecc.org.cn:8090@invalid.tld/", "http://xxgk.vecc.org.cn:8090/",
                    "https://xxgk.vecc.org.cn:8443/", "http://127.0.0.1:12345/"):
            with self.subTest(url=url), self.assertRaises(BrowserSessionError):
                BrowserSession(url)

    def test_real_browser_lifecycle_same_serial_session(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/form", test_mode=True)
            self.addCleanup(session.close)
            session.open()
            with self.assertRaises(BrowserSessionError):
                session.submit_confirmed()
            session.prepare(DEMO_VIN, "012345")
            self.assertEqual(server.count, 0)
            result = session.submit_confirmed()
            self.assertIn("DEMO-GAS-01", result)
            self.assertIn(DEMO_VIN, result)
            self.assertNotIn("DO-NOT-COPY", result)
            with self.assertRaises(BrowserSessionError):
                session.submit_confirmed()
            self.assertEqual(server.count, 1)
            session.prepare(DEMO_VIN, "000000")
            self.assertIn("验证码错误", session.submit_confirmed())
            session.prepare(DEMO_VIN, "999999")
            with self.assertRaises(BrowserSessionError):
                session.submit_confirmed()
            count = server.count
            with self.assertRaises(BrowserSessionError):
                session.prepare(DEMO_VIN, "123456")
            self.assertEqual(server.count, count)
            session.close()

    def test_approved_entries_lock_each_session_to_selected_origin(self):
        legacy_url = "https://xxgk.vecc.org.cn:8090/ve/vin/index"
        official = OriginPolicy(OFFICIAL_QUERY_URL, test_mode=False)
        old = OriginPolicy(legacy_url, test_mode=False)
        self.assertTrue(official.permits("https://info.vecc.org.cn/ve/test-result"))
        self.assertTrue(OriginPolicy(OFFICIAL_QUERY_URL.replace(".cn/", ".cn:443/"), False)
                        .permits(OFFICIAL_QUERY_URL))
        self.assertFalse(official.permits(legacy_url))
        self.assertFalse(old.permits(OFFICIAL_QUERY_URL))
        self.assertFalse(official.permits("https://info.vecc.org.cn:8090/ve/vin/index"))
        self.assertFalse(official.permits("http://info.vecc.org.cn/ve/vin/index"))
        with self.assertRaises(BrowserSessionError):
            OriginPolicy(OFFICIAL_QUERY_URL, test_mode=True)

    def test_official_entry_rejects_other_paths_queries_and_spoofed_hosts(self):
        for url in (OFFICIAL_QUERY_URL + "?", OFFICIAL_QUERY_URL + "?vin=example",
                    OFFICIAL_QUERY_URL + "#", OFFICIAL_QUERY_URL + "/",
                    OFFICIAL_QUERY_URL.replace("/ve/vin/index", "/ve/"),
                    OFFICIAL_QUERY_URL.replace(".cn/", ".cn.evil.invalid/"),
                    OFFICIAL_QUERY_URL.replace(".cn/", ".cn@invalid.invalid/"),
                    OFFICIAL_QUERY_URL.replace(".cn/", ".cn:8443/"),
                    OFFICIAL_QUERY_URL.replace(".cn/", ".cn\\invalid.invalid/"),
                    OFFICIAL_QUERY_URL.replace("/vin/", "/v\tin/")):
            with self.subTest(url=url), self.assertRaises(BrowserSessionError):
                OriginPolicy(url, test_mode=False)

    def test_public_form_shape_with_empty_action(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/ve/vin/index", test_mode=True)
            try:
                session.open()
                session.prepare(DEMO_VIN, "012345")
                self.assertEqual(server.count, 0)
                self.assertIn("DEMO-GAS-01", session.submit_confirmed())
                self.assertEqual(server.count, 1)
            finally:
                session.close()

    def test_exact_no_info_alerts_and_negative_controls(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/ve/vin/index", test_mode=True)
            try:
                session.open()
                checks = (
                    ("100001", "未查询到"),
                    ("100002", "未查询到"),
                    ("100003", "站点提示需人工检查"),
                    ("100006", "站点提示需人工检查"),
                    ("100007", "验证码错误"),
                    ("100008", "站点提示需人工检查"),
                )
                for index, (suffix, status) in enumerate(checks):
                    with self.subTest(suffix=suffix):
                        session.prepare(DEMO_VIN, suffix)
                        self.assertEqual(server.count, index)
                        self.assertEqual(session.submit_confirmed(), f"<html><body><p>{status}</p></body></html>")
                        self.assertEqual(server.count, index + 1)
            finally:
                session.close()

    def test_official_no_publication_alert_reports_not_found_only_for_exact_text(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/ve/vin/index", test_mode=True)
            try:
                session.open()
                expected = (
                    ("100012", "未查询到", "not_found"),
                    ("100013", "未查询到", "not_found"),
                    ("100014", "站点提示需人工检查", "unknown"),
                    ("100015", "验证码错误", "captcha_error"),
                    ("100016", "站点提示需人工检查", "unknown"),
                    ("100017", "验证码错误", "captcha_error"),
                )
                for index, (suffix, status, parsed) in enumerate(expected):
                    with self.subTest(suffix=suffix):
                        session.prepare(DEMO_VIN, suffix)
                        self.assertEqual(server.count, index)
                        html = session.submit_confirmed()
                        self.assertEqual(html, f"<html><body><p>{status}</p></body></html>")
                        self.assertEqual(parse_response(html, DEMO_VIN)["status"], parsed)
                        with self.assertRaises(BrowserSessionError) as second:
                            session.submit_confirmed()
                        self.assertEqual(second.exception.code, "not_prepared")
                        self.assertEqual(server.count, index + 1)
            finally:
                session.close()

    def test_visible_status_survives_sanitizing_but_hidden_status_does_not(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/form", test_mode=True)
            try:
                session.open()
                session.prepare(DEMO_VIN, "100004")
                result = session.submit_confirmed()
                self.assertIn('<div role="status">没有信息。</div>', result)
                self.assertNotIn("sample-box", result)
                self.assertNotIn("不可复制", result)
                session.prepare(DEMO_VIN, "100009")
                self.assertNotIn("没有信息", session.submit_confirmed())
                self.assertEqual(server.count, 2)
            finally:
                session.close()

    def test_no_data_wording_in_denied_response_does_not_complete_row(self):
        for suffix in ("100005", "999999"):
            with demo_site() as (root, server), self.subTest(suffix=suffix):
                session = BrowserSession(root + "/form", test_mode=True)
                try:
                    session.open()
                    session.prepare(DEMO_VIN, suffix)
                    with self.assertRaisesRegex(BrowserSessionError, "额外授权") as blocked:
                        session.submit_confirmed()
                    self.assertEqual(blocked.exception.phase, "source_post_seen")
                    self.assertEqual(blocked.exception.source_status, 403 if suffix == "100005" else 429)
                    self.assertIsNone(blocked.exception.result_status)
                    with self.assertRaises(BrowserSessionError):
                        session.prepare(DEMO_VIN, suffix)
                    self.assertEqual(server.count, 1)
                    self.assertFalse(session.show_diagnostic_page())
                finally:
                    session.close()

    def test_confirmed_jsp_attachment_reports_download_without_reading(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/form", test_mode=True)
            try:
                session.open()
                session.prepare(DEMO_VIN, "100010")
                with self.assertRaises(BrowserSessionError) as found:
                    session.submit_confirmed()
                self.assertEqual(found.exception.code, "response_download")
                self.assertEqual(server.count, 1)
                self.assertNotIn("synthetic.jsp", str(found.exception))
                self.assertTrue(session.show_diagnostic_page())
            finally:
                session.close()

    def test_timeout_distinct_from_download_and_no_resubmit(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/form", test_mode=True)
            try:
                session.open()
                session.prepare(DEMO_VIN, "100011")
                with patch("browser_session.NAV_TIMEOUT_MS", 1800):
                    with self.assertRaises(BrowserSessionError) as found:
                        session.submit_confirmed()
                self.assertEqual(found.exception.code, "submit_timeout")
                self.assertTrue(server.slow_post_received.is_set())
                self.assertFalse(server.release_slow_response.is_set())
                self.assertEqual(found.exception.phase, "source_post_allowed")
                self.assertIsNone(found.exception.source_status)
                self.assertIsNone(found.exception.result_status)
                self.assertEqual(server.count, 1)
                with self.assertRaises(BrowserSessionError) as second:
                    session.submit_confirmed()
                self.assertEqual(second.exception.code, "not_prepared")
                self.assertEqual(server.count, 1)
                outcomes = []
                other = Thread(target=lambda: outcomes.append(session.show_diagnostic_page()))
                other.start()
                other.join()
                self.assertEqual(outcomes, [False])
            finally:
                server.release_slow_response.set()
                session.close()
            self.assertFalse(session.show_diagnostic_page())

    def test_tls_reason_is_sanitized(self):
        source = RuntimeError("net::ERR_CERT_AUTHORITY_INVALID https://private-path?data=do-not-expose")
        classified = _transport_error(source, "entry_unavailable", "entry_timeout")
        self.assertEqual(classified.code, "tls_error")
        self.assertEqual(classified.net_token, "ERR_CERT_AUTHORITY_INVALID")
        injected = RuntimeError("net::ERR_STRING_FROM_PAGE https://forbidden-sample?key=demo")
        hidden = _transport_error(injected, "submit_network", "submit_timeout")
        self.assertIsNone(hidden.net_token)
        self.assertNotIn("forbidden-sample", str(hidden))
        self.assertNotIn("private-path", str(classified))

    def test_manual_click_on_site_without_desktop_confirmation_is_blocked(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/form", test_mode=True)
            try:
                session.open()
                session.prepare(DEMO_VIN, "012345")
                # 自动化点击返回不代表导航已交给浏览器，等被拦截的 POST 明确结束。
                with session._page.expect_event("requestfailed", predicate=lambda req: req.method == "POST"):
                    try:
                        session._page.locator("a").click()
                    except Exception:
                        pass  # 安全规则按预期中止网页导航。
                with self.assertRaises(BrowserSessionError) as rejected:
                    session.submit_confirmed()
                self.assertEqual(rejected.exception.code, "confirmation_required")
                self.assertEqual(server.count, 0)
                self.assertFalse(session.show_diagnostic_page())
            finally:
                session.close()

    def test_off_origin_form_action_refused(self):
        with demo_site() as (root, server):
            session = BrowserSession(root + "/cross", test_mode=True)
            try:
                session.open()
                with self.assertRaises(BrowserSessionError) as found:
                    session.prepare(DEMO_VIN, "012345")
                self.assertEqual(found.exception.code, "origin_rejected")
                self.assertFalse(session.show_diagnostic_page())
                self.assertEqual(server.count, 0)
            finally:
                session.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

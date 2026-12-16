
"""只用回环节点验收官网形态。禁止使用真实车辆、表单或结果链接。"""
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlsplit
import unittest

from browser_fixture import DEMO_FORM, DEMO_RESULT, DEMO_VIN
from browser_policy import OFFICIAL_QUERY_URL, RESULT_PATH
from browser_session import BrowserSession, BrowserSessionError

FORM_PATH = "/ve/vin/index"
MOCK_QUERY = "?key1=mock-one&key2=mock-two&key3=mock-three"


class Hop(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(min(2048, int(self.headers.get("Content-Length", "0"))))
        self.serve("POST")

    def do_GET(self):
        self.serve("GET")

    def serve(self, method):
        path = urlsplit(self.path).path
        self.server.received.append((method, path))
        if self.server.role == "source" and method == "GET" and path == FORM_PATH:
            status, body, dest = 200, DEMO_FORM.replace('action="/form"', 'action=""'), None
        else:
            status, body, dest = self.server.response
        body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if isinstance(dest, tuple):
            for location in dest:
                self.send_header("Location", location)
        elif dest is not None:
            self.send_header("Location", dest)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


@contextmanager
def local(role):
    with ThreadingHTTPServer(("127.0.0.1", 0), Hop) as server:
        server.role, server.received = role, []
        server.response = 200, DEMO_RESULT, None
        server.base = f"http://127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def flow():
    with ExitStack() as stack:
        source, bridge, result, other = [stack.enter_context(local(name))
                                         for name in ("source", "bridge", "result", "other")]
        source.response = 302, "", bridge.base + RESULT_PATH + MOCK_QUERY
        bridge.response = 302, "", result.base + RESULT_PATH + MOCK_QUERY
        session = BrowserSession(source.base + FORM_PATH, test_mode=True, test_result_origin=result.base,
                                 test_handoff_origin=bridge.base)
        try:
            session.open()
            session.prepare(DEMO_VIN, "012345")
            yield session, source, bridge, result, other
        finally:
            session.close()


class OfficialHandoffTests(unittest.TestCase):
    def test_confirmed_post_two_native_302_gets_and_direct_compatibility(self):
        with flow() as (session, source, bridge, result, other):
            self.assertEqual(bridge.received, [])
            self.assertEqual(result.received, [])
            self.assertIn("DEMO-GAS-01", session.submit_confirmed())
            self.assertEqual(bridge.received, [("GET", RESULT_PATH)])
            self.assertEqual(result.received, [("GET", RESULT_PATH)])
            self.assertEqual(other.received, [])
            source.response = 302, "", result.base + RESULT_PATH + MOCK_QUERY
            session.prepare(DEMO_VIN, "012346")
            self.assertIn("DEMO-GAS-01", session.submit_confirmed())
            self.assertEqual(bridge.received, [("GET", RESULT_PATH)])
            self.assertEqual(result.received, [("GET", RESULT_PATH)] * 2)
            self.assertEqual([method for method, _ in source.received if method == "POST"], ["POST", "POST"])

    def test_handoff_terminal_body_is_neither_rendered_nor_parsed(self):
        with flow() as (session, source, bridge, result, other):
            arrived = []
            session._page.on("framenavigated", lambda frame: arrived.append(
                session.policy.permits_handoff(frame.url)))
            attempted_script = f'<script>location.href="{result.base}{RESULT_PATH}"</script>'
            attempted_image = f'<img src="{other.base}/not-a-result">'
            bridge.response = 200, attempted_script + DEMO_RESULT + "<p>没有信息</p>" + attempted_image, None
            with self.assertRaises(BrowserSessionError) as failure:
                session.submit_confirmed()
            self.assertIn(failure.exception.code, ("response_page_invalid", "origin_rejected"))
            self.assertNotIn("mock-", repr(vars(failure.exception)))
            self.assertNotIn(True, arrived)
            self.assertEqual(bridge.received, [("GET", RESULT_PATH)])
            self.assertEqual(result.received, [])
            self.assertEqual(other.received, [])
            self.assertFalse(session.show_diagnostic_page())

    def test_bridge_302_with_missing_empty_duplicate_location_has_no_document(self):
        for mode in ("missing", "blank", "duplicate"):
            with self.subTest(mode=mode), flow() as (session, source, bridge, result, other):
                arrived = []
                session._page.on("framenavigated", lambda frame: arrived.append(
                    session.policy.permits_handoff(frame.url)))
                result_target = result.base + RESULT_PATH + MOCK_QUERY
                location = {"missing": None, "blank": "", "duplicate": (result_target, result_target)}[mode]
                bridge.response = 302, DEMO_RESULT, location
                with self.assertRaises(BrowserSessionError):
                    session.submit_confirmed()
                self.assertNotIn(True, arrived)
                self.assertEqual(bridge.received, [("GET", RESULT_PATH)])
                self.assertEqual(result.received, [])
                self.assertEqual(other.received, [])

    def test_post_redirect_to_bridge_is_not_sent(self):
        with flow() as (session, source, bridge, result, other):
            source.response = 307, "", bridge.base + RESULT_PATH + MOCK_QUERY
            with self.assertRaises(BrowserSessionError):
                session.submit_confirmed()
            self.assertEqual(bridge.received, [])
            self.assertEqual(result.received, [])
            self.assertEqual(other.received, [])

    def test_bridge_cannot_redirect_to_wrong_path_third_origin_or_extra_bridge(self):
        for variant in ("wrong-path", "other-origin", "another-bridge"):
            with self.subTest(variant=variant), flow() as (session, source, bridge, result, other):
                destinations = {"wrong-path": result.base + "/wrong.jsp",
                                "other-origin": other.base + RESULT_PATH,
                                "another-bridge": bridge.base + RESULT_PATH}
                bridge.response = 302, "", destinations[variant] + MOCK_QUERY
                with self.assertRaises(BrowserSessionError):
                    session.submit_confirmed()
                self.assertEqual(bridge.received, [("GET", RESULT_PATH)])
                self.assertEqual(result.received, [])
                self.assertEqual(other.received, [])

    def test_direct_navigation_to_bridge_has_no_confirmation(self):
        with flow() as (session, source, bridge, result, other):
            with self.assertRaises(Exception):
                session._page.goto(bridge.base + RESULT_PATH + MOCK_QUERY, timeout=2500)
            self.assertEqual(bridge.received, [])
            self.assertEqual(result.received, [])

    def test_nonmain_navigation_does_not_reach_either_result_source(self):
        with flow() as (session, source, bridge, result, other):
            session._page.evaluate("""() => {
                const frame = document.createElement('iframe');
                frame.src = '/synthetic-child';
                document.body.appendChild(frame);
                const form = document.createElement('form');
                form.action = '/synthetic-popup';
                form.method = 'get';
                form.target = '_blank';
                const button = document.createElement('button');
                button.id = 'synthetic-popup-button';
                button.textContent = 'Loopback only';
                form.appendChild(button);
                document.body.appendChild(form);
            }""")
            try:
                session._page.locator("#synthetic-popup-button").click(timeout=1800)
            except Exception:
                pass
            session._page.wait_for_timeout(150)
            self.assertNotIn(("GET", "/synthetic-child"), source.received)
            self.assertNotIn(("GET", "/synthetic-popup"), source.received)
            self.assertEqual(bridge.received, [])
            self.assertEqual(result.received, [])

    def test_bridge_http_denial_stops_without_a_result_or_retry(self):
        with flow() as (session, source, bridge, result, other):
            bridge.response = 429, "", None
            with self.assertRaises(BrowserSessionError) as failure:
                session.submit_confirmed()
            self.assertEqual(failure.exception.code, "site_blocked")
            self.assertIsNone(failure.exception.result_status)
            self.assertEqual(bridge.received, [("GET", RESULT_PATH)])
            self.assertEqual(result.received, [])
            self.assertFalse(session.show_diagnostic_page())

    def test_untrusted_network_origin_cannot_be_injected_into_normal_mode(self):
        with self.assertRaises(BrowserSessionError):
            BrowserSession(OFFICIAL_QUERY_URL, test_handoff_origin="http://127.0.0.1:9876")


if __name__ == "__main__":
    unittest.main(verbosity=2)

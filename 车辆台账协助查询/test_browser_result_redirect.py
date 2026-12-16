
"""两台回环服务器验证浏览器真实收到的 GET/POST，不接触官网或临时令牌。"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from urllib.parse import urlsplit
import json
import socket
from time import sleep
import unittest

from browser_fixture import DEMO_FORM, DEMO_RESULT, DEMO_VIN
from browser_policy import OFFICIAL_QUERY_URL, RESULT_PATH
from browser_session import BrowserSession, BrowserSessionError, _QueryTrace

BRIDGE_KEY_PLACEHOLDER = "synthetic-not-a-real-key"


class MockSite(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.leaked_referer |= BRIDGE_KEY_PLACEHOLDER in self.headers.get("Referer", "")
        self.server.received.append(("GET", urlsplit(self.path).path))
        if self.server.disconnect:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if self.path == "/slow-mock-resource.js":
            sleep(.4)
            self.write(200, "")
            return
        if self.server.is_result:
            self.write(self.server.status, self.server.result)
        elif self.path == "/synthetic-wait":
            self.write(200, "<p>Unrelated synthetic navigation</p>")
        elif self.path == "/same-origin-result":
            self.write(200, DEMO_RESULT)
        else:
            form = DEMO_FORM.replace('action="/form"', 'action=""')
            if self.server.behavior == "stop":
                form = form.replace("<a href", '<a onclick="setTimeout(() => window.stop(), 100)" href')
            elif self.server.behavior == "replace":
                form = form.replace("<a href", """<a onclick="setTimeout(() => location.replace('/synthetic-wait'), 100)" href""")
            self.write(200, form)

    def do_POST(self):
        self.server.received.append(("POST", urlsplit(self.path).path))
        self.rfile.read(min(4096, int(self.headers.get("Content-Length", "0"))))
        if self.server.disconnect:
            self.connection.shutdown(socket.SHUT_RDWR)
            return
        if self.server.behavior in ("stop", "replace"):
            self.server.release.wait(10)
            self.write(200, DEMO_RESULT)
            return
        if self.server.behavior == "no-content":
            self.write(204, "")
            return
        if self.server.behavior == "native-download":
            self.write(200, DEMO_RESULT, "application/octet-stream")
            return
        if self.server.script_navigation:
            destination = json.dumps(self.server.destination)
            self.write(200, '<head><script defer src="/slow-mock-resource.js"></script>'
                            f'<script>location.replace({destination})</script></head>')
        elif self.server.destination is None:
            self.write(200, DEMO_RESULT)
        else:
            self.send_response(self.server.status)
            self.send_header("Location", self.server.destination)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def write(self, code, content, mime="text/html; charset=utf-8"):
        body = content.encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass


@contextmanager
def local_site(is_result=False, behavior="standard"):
    with ThreadingHTTPServer(("127.0.0.1", 0), MockSite) as server:
        server.is_result, server.received, server.destination = is_result, [], None
        server.result, server.leaked_referer = DEMO_RESULT, False
        server.status, server.disconnect, server.script_navigation = 200, False, False
        server.behavior, server.release = behavior, Event()
        server.base = f'http://127.0.0.1:{server.server_port}'
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.base, server
        finally:
            server.release.set()
            server.shutdown()
            thread.join()


@contextmanager
def flow(behavior="standard"):
    with local_site(behavior=behavior) as (entry, source), local_site(is_result=True) as (result, receiver):
        receiver.result = DEMO_RESULT.replace("</body>", f'<img src="{entry}/leak" referrerpolicy="unsafe-url"></body>')
        source.destination = result + RESULT_PATH + "?key1=" + BRIDGE_KEY_PLACEHOLDER
        session = BrowserSession(entry + "/ve/vin/index", test_mode=True, test_result_origin=result)
        try:
            session.open()
            yield session, source, receiver
        finally:
            session.close()


class BrowserRedirectTests(unittest.TestCase):
    def test_native_302_and_303_get_the_same_fixed_result_page(self):
        with flow() as (session, source, receiver):
            for index, http_status in enumerate((302, 303), 1):
                source.status = http_status
                session.prepare(DEMO_VIN, "123456")
                self.assertEqual(len(receiver.received), index - 1)
                self.assertIn("DEMO-GAS-01", session.submit_confirmed())
                self.assertEqual(receiver.received, [("GET", RESULT_PATH)] * index)
                self.assertEqual(len([m for m, _ in source.received if m == "POST"]), index)
                self.assertFalse(any(path == "/leak" for _, path in source.received))
                self.assertFalse(source.leaked_referer)

    def test_307_and_308_never_send_post_to_the_result_receiver(self):
        for status in (307, 308):
            with self.subTest(status=status), flow() as (session, source, receiver):
                source.status = status
                session.prepare(DEMO_VIN, "123456")
                with self.assertRaises(BrowserSessionError) as failure:
                    session.submit_confirmed()
                self.assertEqual(failure.exception.code, "origin_rejected")
                self.assertNotIn(BRIDGE_KEY_PLACEHOLDER, str(failure.exception))
                self.assertEqual(receiver.received, [])
                self.assertFalse(session.show_diagnostic_page())

    def test_unapproved_path_or_direct_get_never_reaches_the_result_receiver(self):
        with flow() as (session, source, receiver):
            source.status = 302
            source.destination = source.destination.replace(RESULT_PATH, "/unapproved.jsp")
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError):
                session.submit_confirmed()
            self.assertEqual(receiver.received, [])
        with flow() as (session, source, receiver):
            with self.assertRaises(Exception):
                session._page.goto(source.destination)
            self.assertEqual(receiver.received, [])

    def test_unapproved_host_and_non_query_result_scripts_receive_nothing(self):
        with flow() as (session, source, receiver), local_site(is_result=True) as (other, outside):
            source.status = 302
            source.destination = other + RESULT_PATH + "?key1=" + BRIDGE_KEY_PLACEHOLDER
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError):
                session.submit_confirmed()
            self.assertEqual(outside.received, [])
            self.assertEqual(receiver.received, [])


    def test_trace_distinguishes_source_transport_and_result_http_error(self):
        with flow() as (session, source, receiver):
            source.status = 302
            receiver.status = 503
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError) as result_error:
                session.submit_confirmed()
            fault = result_error.exception
            self.assertEqual((fault.phase, fault.source_status, fault.result_status, fault.transition),
                             ("result_get_seen", 302, 503, "redirect_get"))
            self.assertNotIn(BRIDGE_KEY_PLACEHOLDER, repr(vars(fault)))
            self.assertEqual(receiver.received, [("GET", RESULT_PATH)])
        with flow() as (session, source, receiver):
            session.prepare(DEMO_VIN, "123456")
            source.disconnect = True
            with self.assertRaises(BrowserSessionError) as entry_error:
                session.submit_confirmed()
            fault = entry_error.exception
            self.assertEqual((fault.code, fault.phase, fault.source_status, fault.result_status),
                             ("submit_network", "source_post_allowed", None, None))
            self.assertIn(fault.net_token, {"ERR_EMPTY_RESPONSE", "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_RESET"})
            self.assertEqual(receiver.received, [])
            # Chromium may transparently resend when the socket closes before HTTP response.
            # Our own app must not hand out another permit without a new human confirmation.
            initial_deliveries = len([m for m, _ in source.received if m == "POST"])
            self.assertGreaterEqual(initial_deliveries, 1)
            with self.assertRaises(BrowserSessionError) as duplicate:
                session.submit_confirmed()
            self.assertEqual(duplicate.exception.code, "not_prepared")
            self.assertEqual(len([m for m, _ in source.received if m == "POST"]), initial_deliveries)

    def test_trace_result_get_transport_failure_is_not_source_failure(self):
        with flow() as (session, source, receiver):
            source.status = 302
            receiver.disconnect = True
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError) as result_error:
                session.submit_confirmed()
            fault = result_error.exception
            self.assertEqual((fault.code, fault.phase, fault.source_status, fault.result_status),
                             ("submit_network", "result_get_allowed", 302, None))
            self.assertIn(fault.net_token, {"ERR_EMPTY_RESPONSE", "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_RESET"})
            self.assertTrue(receiver.received)
            self.assertTrue(all(method == "GET" for method, _ in receiver.received))


    def test_result_navigation_from_script_is_not_an_authorized_redirect(self):
        with flow() as (session, source, receiver):
            source.script_navigation = True
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError) as blocked:
                session.submit_confirmed()
            fault = blocked.exception
            self.assertEqual(fault.code, "origin_rejected")
            self.assertEqual(fault.source_status, 200)
            self.assertEqual(fault.transition, "result_unbound")
            self.assertIsNone(fault.result_status)
            self.assertEqual(receiver.received, [])


    def test_native_download_and_empty_response_are_not_connection_failures(self):
        for behavior, code, status in (("native-download", "response_download", 200),
                                       ("no-content", "response_page_invalid", 204)):
            with self.subTest(behavior=behavior), flow(behavior) as (session, source, receiver):
                session.prepare(DEMO_VIN, "123456")
                with self.assertRaises(BrowserSessionError) as pending:
                    session.submit_confirmed()
                fault = pending.exception
                self.assertEqual((fault.code, fault.net_token, fault.source_status), (code, "ERR_ABORTED", status))
                self.assertEqual(receiver.received, [])

    def test_browser_abort_before_source_http_remains_unresolved(self):
        with flow("stop") as (session, source, receiver):
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError) as pending:
                session.submit_confirmed()
            fault = pending.exception
            self.assertEqual((fault.code, fault.net_token, fault.source_status),
                             ("submit_aborted", "ERR_ABORTED", None))
            self.assertEqual(fault.phase, "source_post_allowed")
            self.assertEqual(receiver.received, [])

    def test_unrelated_navigation_cannot_be_used_as_the_query_result(self):
        with flow("replace") as (session, source, receiver):
            session.prepare(DEMO_VIN, "123456")
            with self.assertRaises(BrowserSessionError) as pending:
                session.submit_confirmed()
            fault = pending.exception
            self.assertEqual((fault.code, fault.transition), ("response_page_invalid", "unrelated_navigation"))
            self.assertEqual(receiver.received, [])

    def test_confirmed_same_origin_redirect_is_still_supported(self):
        with flow() as (session, source, receiver):
            source.status = 303
            source.destination = source.base + "/same-origin-result"
            session.prepare(DEMO_VIN, "123456")
            self.assertIn("DEMO-GAS-01", session.submit_confirmed())
            self.assertEqual(receiver.received, [])

    def test_operational_form_action_block_produces_only_fixed_diagnostic(self):
        with flow() as (session, source, receiver):
            source.status = 302
            session.prepare(DEMO_VIN, "123456")
            # 本机假设原站另带更严格规则，应用自己的许可不能放宽它。
            session._page.evaluate("""() => {
                const meta = document.createElement('meta');
                meta.httpEquiv = 'Content-Security-Policy';
                meta.content = "form-action 'self'";
                document.head.appendChild(meta);
            }""")
            with self.assertRaises(BrowserSessionError) as pending:
                session.submit_confirmed()
            fault = pending.exception
            self.assertEqual(fault.code, "submit_aborted")
            self.assertEqual(fault.net_token, "ERR_ABORTED")
            self.assertEqual(fault.transition, "form_action_blocked")
            self.assertNotIn(BRIDGE_KEY_PLACEHOLDER, repr(vars(fault)))
            self.assertEqual(receiver.received, [])

    def test_policy_diagnostic_ignores_report_only_other_directives_and_unrelated_phases(self):
        session = BrowserSession(OFFICIAL_QUERY_URL)
        session._trace = _QueryTrace()
        session._awaiting_result = True
        info = {"violatedDirective": "form-action 'self'", "isReportOnly": True,
                "blockedURL": "https://synthetic.invalid/example?key=mock-not-a-live-key"}
        event = {"issue": {"code": "ContentSecurityPolicyIssue",
                           "details": {"contentSecurityPolicyIssueDetails": info}}}
        session._on_policy_issue(event)
        self.assertEqual(session._trace.transition, "none")
        info.update(violatedDirective="connect-src", isReportOnly=False)
        session._on_policy_issue(event)
        self.assertEqual(session._trace.transition, "none")
        info["violatedDirective"] = "form-action 'self'"
        session._awaiting_result = False
        session._on_policy_issue(event)
        self.assertEqual(session._trace.transition, "none")

    def test_test_override_is_never_enabled_for_production(self):
        with self.assertRaises(BrowserSessionError):
            BrowserSession(OFFICIAL_QUERY_URL, test_result_origin="http://127.0.0.1:9123")

if __name__ == "__main__":
    unittest.main(verbosity=2)

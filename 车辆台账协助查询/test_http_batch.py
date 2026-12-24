"""命令行 HTTP 批量版的测试：只用 127.0.0.1 的模拟站和假识别器，不访问真实官网。"""
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from batch_http import SiteBlocked, SiteClient, run_batch
from browser_fixture import DEMO_CAPTCHA, DEMO_RESULT, DEMO_VIN
from test_vehicle_data import contents
from vehicle_workbook import write_book

EXPECTED = "7"


class LoopbackHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, body: str):
        payload = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/ve/kaptcha.jpg":
            self.send_response(200)
            self.send_header("Set-Cookie", "JSESSIONID=test-session; Path=/ve; HttpOnly")
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(DEMO_CAPTCHA)))
            self.end_headers()
            self.wfile.write(DEMO_CAPTCHA)
        elif path == "/VinXxgkTmp.jsp":
            self._send(200, DEMO_RESULT)
        else:
            self._send(200, "<p>表单</p>")

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        data = parse_qs(self.rfile.read(length).decode("utf-8"))
        self.server.posts += 1
        self.server.cookies.append(self.headers.get("Cookie") or "")
        if self.server.block_at is not None and self.server.posts >= self.server.block_at:
            self._send(429, "<p>限流</p>")
            return
        if self.server.transient_at is not None and self.server.posts <= self.server.transient_at:
            self._send(503, "<p>Service Unavailable</p>")
            return
        # 会话必须来自取验证码时下发的 JSESSIONID
        if "JSESSIONID=test-session" not in (self.headers.get("Cookie") or ""):
            self._send(200, "<script>alert('验证码错误！')</script>")
            return
        if (data.get("vaild") or [""])[0] != EXPECTED:
            self._send(200, "<script>alert('验证码错误！')</script>")
            return
        if (data.get("vin") or [""])[0] == "DEMGAS00000000002":
            self._send(200, "<script>alert('车辆未信息公开！')</script>")
            return
        if (data.get("vin") or [""])[0] == "DEMGAS00000000003":
            self._send(200, "<script>alert('发动机编号与信息公开不符！')</script>")
            return
        if (data.get("vin") or [""])[0] == "DEMGAS00000000004":
            self._send(200, "<script>alert('查询失败')</script>")
            return
        if (data.get("vin") or [""])[0] == "DEMGAS00000000005":
            self._send(200, "<script>alert('系统晚8点至早7点期间不提供数据查询服务！')</script>")
            return
        self.send_response(302)
        self.send_header("Location", "/VinXxgkTmp.jsp?k=1")
        self.send_header("Content-Length", "0")
        self.end_headers()


class HttpBatchTests(unittest.TestCase):
    def start(self, *, block_at=None, transient_at=None):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        server.posts, server.cookies = 0, []
        server.block_at, server.transient_at = block_at, transient_at
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        base = f"http://127.0.0.1:{server.server_port}"
        client = SiteClient(base + "/ve/vin/index", base + "/ve/kaptcha.jpg",
                            allowed=lambda url: url.startswith(base), min_interval=0)
        return base, server, client

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.source = self.home / "输入.xlsx"
        self.dest = self.home / "结果.xlsx"
        write_book(self.source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"], ["测试", DEMO_VIN, "0000123"],
        ]})

    def test_query_matches_and_exports(self):
        _base, server, client = self.start()
        path = run_batch(self.source, self.dest, self.home / "progress",
                         solver=lambda image: EXPECTED, client=client, printer=lambda *a: None)
        self.assertEqual(server.posts, 1)
        self.assertIn("JSESSIONID=test-session", server.cookies[0])
        self.assertTrue(path.is_file())
        self.assertIn("已匹配", str(contents(path)[1]))
        self.assertFalse((self.home / "结果-进行中.xlsx").exists())

    def test_no_data_alert_maps_to_not_found(self):
        source = self.home / "未公开.xlsx"
        dest = self.home / "未公开结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"], ["测试", "DEMGAS00000000002", "0000123"],
        ]})
        _base, server, client = self.start()
        path = run_batch(source, dest, self.home / "progress",
                         solver=lambda image: EXPECTED, client=client, printer=lambda *a: None)
        self.assertEqual(server.posts, 1)
        self.assertIn("无法查询", str(contents(path)[1]))

    def test_engine_mismatch_alert_is_final(self):
        source = self.home / "发动机不符.xlsx"
        dest = self.home / "发动机不符结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"], ["测试", "DEMGAS00000000003", "0000123"],
        ]})
        _base, server, client = self.start()
        path = run_batch(source, dest, self.home / "progress",
                         solver=lambda image: EXPECTED, client=client, printer=lambda *a: None)
        self.assertIn("无法查询", str(contents(path)[1]))
        self.assertIn("发动机编号", str(contents(path)[1]))

    def test_query_failed_alert_stays_pending_for_retry(self):
        source = self.home / "查询失败.xlsx"
        dest = self.home / "查询失败结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"], ["测试", "DEMGAS00000000004", "0000123"],
        ]})
        _base, server, client = self.start()
        path = run_batch(source, dest, self.home / "progress",
                         solver=lambda image: EXPECTED, client=client, printer=lambda *a: None)
        # 站点回“查询失败”且无法确认：记待核对（导出里显示“无法查询”+说明），下次重跑重试
        self.assertIn("不代表站点无记录", str(contents(path)[1]))
        self.assertNotIn("已匹配", str(contents(path)[1]))

    def test_night_service_alert_stops_batch(self):
        source = self.home / "夜间.xlsx"
        dest = self.home / "夜间结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"], ["测试", "DEMGAS00000000005", "0000123"],
        ]})
        printed = []
        _base, server, client = self.start()
        path = run_batch(source, dest, self.home / "progress",
                         solver=lambda image: EXPECTED, client=client, printer=printed.append)
        self.assertTrue(any("夜间不提供服务" in line for line in printed))
        # 夜间提示不计入待核对，也不记成无法查询
        self.assertIn("未查询", str(contents(path)[1]))

    def test_transient_503_is_retried_automatically(self):
        _base, server, client = self.start(transient_at=1)
        path = run_batch(self.source, self.dest, self.home / "progress",
                         solver=lambda image: EXPECTED, client=client,
                         transient_retries=2, transient_wait=0, printer=lambda *a: None)
        self.assertEqual(server.posts, 2)  # 503 一次，重试后成功
        self.assertIn("已匹配", str(contents(path)[1]))

    def test_resume_continues_untouched_rows_before_pending(self):
        source = self.home / "顺序输入.xlsx"
        dest = self.home / "顺序结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"],
            ["测试1", DEMO_VIN, "000123"],
            ["测试2", DEMO_VIN, "000124"],
            ["测试3", DEMO_VIN, "000125"],
        ]})
        from batch_http import ENTRY_URL
        from checkpoint import Checkpoint
        from vehicle_flow import load_fingerprinted_rows
        digest, rows = load_fingerprinted_rows(source)
        db = Checkpoint(self.home / "progress", digest, ENTRY_URL)
        try:
            db.put_pending(0, {"status": "unknown", "reason": "x", "fields": {},
                               "stage": "checking"})
        finally:
            db.close()
        printed = []
        _base, server, client = self.start()
        run_batch(source, dest, self.home / "progress",
                  solver=lambda image: EXPECTED, client=client, printer=printed.append)
        order = [line.split("]")[0] for line in printed if line.startswith("[")]
        # 先查没查过的第 2、3 行，最后才重试待核对的第 1 行
        self.assertEqual(order, ["[2/3", "[3/3", "[1/3"])

    def test_captcha_error_is_retried(self):
        _base, server, client = self.start()
        answers = iter(["9", EXPECTED])
        run_batch(self.source, self.dest, self.home / "progress",
                  solver=lambda image: next(answers), client=client, printer=lambda *a: None)
        self.assertEqual(server.posts, 2)
        self.assertIn("已匹配", str(contents(self.dest)[1]))

    def test_rate_limit_stops_and_checkpoint_resumes(self):
        source = self.home / "两行输入.xlsx"
        dest = self.home / "两行结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"],
            ["测试1", DEMO_VIN, "0000123"], ["测试2", DEMO_VIN, "0000987"],
        ]})
        _base, server, client = self.start(block_at=2)
        first = run_batch(source, dest, self.home / "progress",
                          solver=lambda image: EXPECTED, client=client, printer=lambda *a: None)
        self.assertEqual(server.posts, 2)  # 第 1 条提交成功，第 2 条被限流
        # 被限流中断时不另外生成结果文件，只更新同一个“进行中”快照
        self.assertEqual(first.name, "两行结果-进行中.xlsx")
        self.assertFalse(dest.exists())
        self.assertIn("已匹配", str(contents(first)[1]))
        self.assertIn("未查询", str(contents(first)[2]))
        # 重新运行同一命令：已完成的行跳过，从第 2 条续上（新模拟站不限流）
        _base2, server2, client2 = self.start()
        second = run_batch(source, dest, self.home / "progress",
                           solver=lambda image: EXPECTED, client=client2, printer=lambda *a: None)
        self.assertEqual(server2.posts, 1)  # 只查了第 2 条
        self.assertIn("已匹配", str(contents(second)[2]))
        # 全部完成后才生成正式结果文件（只此一个），并删除“进行中”快照
        self.assertEqual(second.name, "两行结果.xlsx")
        self.assertFalse((self.home / "两行结果-进行中.xlsx").exists())

    def test_server_block_raises(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), LoopbackHandler)
        server.posts, server.cookies, server.block_at = 0, [], 1
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), thread.join(5)))
        base = f"http://127.0.0.1:{server.server_port}"
        client = SiteClient(base + "/ve/vin/index", base + "/ve/kaptcha.jpg",
                            allowed=lambda url: url.startswith(base), min_interval=0)
        with self.assertRaises(SiteBlocked):
            client.submit(DEMO_VIN, "000123", "7")

    def test_per_second_limit_is_shared_across_workers(self):
        client = SiteClient(min_interval=0, max_per_second=2)
        worker = client.clone()
        start = time.monotonic()
        client._await_query_slot()
        client._await_query_slot()
        worker._await_query_slot()  # 共享同一个全局滑动窗口，第 3 次必须等待
        self.assertGreaterEqual(time.monotonic() - start, 0.9)

    def test_parallel_batch_with_workers(self):
        source = self.home / "并行输入.xlsx"
        dest = self.home / "并行结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"],
            ["测试1", DEMO_VIN, "000123"], ["测试2", DEMO_VIN, "000124"],
            ["测试3", DEMO_VIN, "000125"], ["测试4", DEMO_VIN, "000126"],
        ]})
        _base, server, client = self.start()
        path = run_batch(source, dest, self.home / "progress", solver=lambda image: EXPECTED,
                         client=client, workers=2, batch_size=2, batch_pause=0,
                         printer=lambda *a: None)
        self.assertEqual(server.posts, 4)
        for record in contents(path)[1:]:
            self.assertIn("已匹配", str(record))

    def test_blocked_worker_cancels_queue_without_crash(self):
        """限流时取消还没开始的排队任务，不能让 CancelledError 把整批程序带崩。"""
        source = self.home / "阻断输入.xlsx"
        dest = self.home / "阻断结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"],
            ["测试1", DEMO_VIN, "0000123"], ["测试2", DEMO_VIN, "0000124"],
            ["测试3", DEMO_VIN, "0000125"],
        ]})
        _base, server, client = self.start()
        with patch("batch_http.query_one", side_effect=SiteBlocked("站点拒绝访问或限流（HTTP 429），已停止。")):
            path = run_batch(source, dest, self.home / "progress", client=client,
                             workers=2, batch_size=3, batch_pause=0, printer=lambda *a: None)
        self.assertTrue(path.is_file())

    def test_unexpected_row_error_is_marked_not_crash(self):
        source = self.home / "异常输入.xlsx"
        dest = self.home / "异常结果.xlsx"
        write_book(source, {"Sheet1": [
            ["车牌号", "VIN", "发动机号"], ["测试", DEMO_VIN, "0000123"],
        ]})
        _base, server, client = self.start()
        with patch("batch_http.query_one", side_effect=RuntimeError("boom")):
            path = run_batch(source, dest, self.home / "progress", client=client,
                             workers=2, batch_size=2, batch_pause=0, printer=lambda *a: None)
        # 异常行没有让整批崩溃，导出里保留了该行（unknown + checking 的显示）
        self.assertIn("无法确认为查询结果", str(contents(path)[1]))


if __name__ == "__main__":
    unittest.main()

"""用两个回环端口验证浏览器实际得到的状态可传到窗口，不使用真实数据。"""
from pathlib import Path
import tempfile
import tkinter as tk
import unittest

from app import Dashboard
from browser_fixture import DEMO_VIN
from browser_session import BrowserSession
from controller import Controller
from test_dual_source_transition import FORM_PATH, SYNTHETIC_RESULT, QuietHandler, redirect_origin, run_fixture
from test_local_integration import wait_for
from vehicle_workbook import write_book


class BrowserTraceDisplayTests(unittest.TestCase):
    def test_result_service_failure_displays_stage_and_safe_codes(self) -> None:
        result_methods = []

        class Simulated503(QuietHandler):
            def do_GET(self) -> None:
                result_methods.append("GET")
                body = b"<p>test-only, not a vehicle result</p>"
                self.send_response(503)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        with tempfile.TemporaryDirectory() as temp, run_fixture(Simulated503) as result:
            with redirect_origin(result + SYNTHETIC_RESULT, 302) as (portal, sent, _):
                path = Path(temp)
                source, output = path / "假车.xlsx", path / "结果.xlsx"
                write_book(source, {"合成": [
                    ["车牌号", "VIN", "发动机号"],
                    ["合成车", DEMO_VIN, "012345"],
                ]})
                root = tk.Tk()
                root.withdraw()
                controller = Controller(lambda _: BrowserSession(
                    portal + FORM_PATH, test_mode=True, test_result_origin=result),
                    path / "progress", solver=lambda image: "7")
                ui = Dashboard(root, controller)
                try:
                    ui.input.set(str(source))
                    ui.output.set(str(output))
                    ui.controls["start"].invoke()
                    self.assertTrue(wait_for(root, lambda: ui.state == "hold", 15), ui.current.get())
                    detail = ui.current.get()
                    self.assertIn("入口 HTTP 302", detail)
                    self.assertIn("结果页 HTTP 503", detail)
                    self.assertIn("诊断", detail)
                    self.assertIn("第 1 条", detail)
                    self.assertNotIn(DEMO_VIN, detail)
                    self.assertNotIn("synthetic-only", detail)
                    self.assertNotIn(result, detail)
                    self.assertEqual((sent, result_methods), ([FORM_PATH], ["GET"]))
                    self.assertFalse(output.exists())
                finally:
                    ui.close()
                    controller.worker.join(5)
                    root.destroy()

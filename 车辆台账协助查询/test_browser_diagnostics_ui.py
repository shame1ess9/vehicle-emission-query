"""诊断页面和提交阶段的回归，仅用合成 Excel 与受控浏览器替身。"""
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path

from app import Dashboard
from browser_policy import BrowserSessionError
from controller import Controller, browser_failure
from test_assisted_flow import FakeBrowser
from test_local_integration import wait_for
from test_vehicle_data import VIN1, VIN2, make_doc
from vehicle_workbook import write_book


def issue(code: str) -> BrowserSessionError:
    error = BrowserSessionError("PROTECTED-DIAGNOSTIC " + VIN1)
    error.code = code
    return error


class DiagnosticBrowser(FakeBrowser):
    def __init__(self, responses, *, trusted=True, fail_prepare=False):
        super().__init__(responses)
        self.shown, self.closes = 0, 0
        self.trusted, self.fail_prepare = trusted, fail_prepare

    def prepare(self, vin, suffix):
        super().prepare(vin, suffix)
        if self.fail_prepare and vin == VIN2:
            raise issue("form_missing")

    def submit_confirmed(self):
        result = super().submit_confirmed()
        if isinstance(result, Exception):
            raise result
        return result

    def show_diagnostic_page(self):
        assert self.owner == threading.get_ident()
        self.shown += 1
        return self.trusted

    def close(self):
        super().close()
        self.closes += 1


class DiagnosticsTests(unittest.TestCase):
    def open_window(self, browser: DiagnosticBrowser) -> tuple:
        temporary = tempfile.TemporaryDirectory(prefix="模拟浏览器诊断-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        source, output = base / "输入.xlsx", base / "输出.xlsx"
        write_book(source, {"合成": [
            ["车牌号", "VIN", "发动机号"],
            ["无业务数据", VIN1, "0000123"], ["无业务数据", VIN2, "0000987"],
        ]})
        root = tk.Tk()
        root.withdraw()
        controller = Controller(lambda _: browser, base / "状态", solver=lambda image: "7")
        ui = Dashboard(root, controller)
        self.addCleanup(self.close_window, root, ui, controller)
        ui.input.set(str(source))
        ui.output.set(str(output))
        ui.controls["start"].invoke()
        self.assertTrue(wait_for(root, lambda: ui.state == "hold", 10), ui.notice.get())
        return root, ui, controller

    @staticmethod
    def close_window(root, ui, controller) -> None:
        ui.close()
        controller.worker.join(5)
        root.destroy()

    def test_unknown_result_keeps_trusted_tab_but_never_resubmits(self) -> None:
        browser = DiagnosticBrowser(["<p>不同页面结构</p>", "<p>不同页面结构</p>"])
        root, ui, ctl = self.open_window(browser)
        self.assertIn("无法识别成查询结果", ui.current.get())
        self.assertIn("查看浏览器", ui.current.get())
        self.assertTrue(ui.controls["view"].instate(["!disabled"]))
        self.assertEqual((browser.shown, browser.closes, browser.submissions), (1, 0, 1))
        ui.controls["view"].invoke()
        self.assertTrue(wait_for(root, lambda: not ui.busy, 5))
        self.assertEqual((browser.shown, browser.submissions), (2, 1))
        ui.controls["resume"].invoke()
        self.assertTrue(wait_for(root, lambda: ui.state == "hold" and not ui.busy, 10))
        self.assertEqual((len(browser.prepares), browser.submissions), (2, 2))
        ui.controls["pause"].invoke()
        self.assertTrue(wait_for(root, lambda: ui.state == "paused", 5))
        self.assertEqual(browser.closes, 1)

    def test_unknown_response_with_no_safe_page_hides_view(self) -> None:
        browser = DiagnosticBrowser(["<p>不同页面结构</p>"], trusted=False)
        root, ui, _ = self.open_window(browser)
        self.assertTrue(ui.controls["view"].instate(["disabled"]))
        self.assertEqual((browser.shown, browser.closes, browser.submissions), (1, 1, 1))

    def test_policy_block_closes_tab_and_does_not_echo_raw_error(self) -> None:
        browser = DiagnosticBrowser([issue("site_blocked")])
        root, ui, _ = self.open_window(browser)
        detail = ui.current.get() + ui.notice.get()
        self.assertIn("提交查询后", detail)
        self.assertIn("限流", detail)
        self.assertNotIn("PROTECTED-DIAGNOSTIC", detail)
        self.assertNotIn(VIN1, detail)
        self.assertEqual((browser.shown, browser.closes, browser.submissions), (0, 1, 1))

    def test_next_car_prefill_failure_does_not_claim_it_was_sent(self) -> None:
        browser = DiagnosticBrowser([make_doc(VIN1)], fail_prepare=True)
        root, ui, _ = self.open_window(browser)
        self.assertIn("预填本车号码", ui.current.get())
        self.assertIn("本车还未提交", ui.current.get())
        self.assertEqual(browser.submissions, 1)
        self.assertTrue(ui.controls["view"].instate(["!disabled"]))

    def test_typed_preflight_and_auto_submission_fail_closed(self) -> None:
        for code in ("tls_error", "origin_rejected", "confirmation_required", "site_http_error"):
            with self.subTest(code=code):
                message, reveal = browser_failure("launching", issue(code))
                self.assertFalse(reveal)
                self.assertIn("本车还未提交", message)
                self.assertNotIn("PROTECTED-DIAGNOSTIC", message)
        message, reveal = browser_failure("waiting", issue("confirmation_required"))
        self.assertFalse(reveal)
        self.assertIn("勿在网页点击查询或按回车", message)

    def test_submit_trace_is_short_visible_and_keeps_current_row(self) -> None:
        failure = issue("submit_network")
        failure.phase = "result_get_allowed"
        failure.source_status = 302
        failure.result_status = None
        failure.transition = "redirect_get"
        failure.net_token = "ERR_CONNECTION_RESET"
        browser = DiagnosticBrowser([failure])
        root, ui, _ = self.open_window(browser)
        text = ui.current.get()
        self.assertIn("入口 HTTP 302", text)
        self.assertIn("已放行结果页读取", text)
        self.assertIn("ERR_CONNECTION_RESET", text)
        self.assertIn("第 1 条", text)
        self.assertNotIn("PROTECTED-DIAGNOSTIC", text)
        self.assertNotIn(VIN1, text)
        self.assertEqual(browser.submissions, 1)
        ui.controls["view"].invoke()
        self.assertTrue(wait_for(root, lambda: not ui.busy, 5))
        self.assertEqual(browser.submissions, 1)

    def test_submit_trace_filters_non_enum_and_non_status_metadata(self) -> None:
        failure = issue("submit_timeout")
        failure.phase = "source_post_seen"
        failure.source_status = VIN1
        failure.result_status = 918273
        failure.transition = "https://invalid.example/path?secret=private"
        failure.net_token = "ERR_FAKE_PRIVATE_DATA"
        detail, _ = browser_failure("waiting", failure)
        self.assertIn("已收到入口的 HTTP 响应", detail)
        for value in (VIN1, "918273", "invalid.example", "ERR_FAKE_PRIVATE_DATA"):
            self.assertNotIn(value, detail)
        failure.phase = VIN1
        detail, _ = browser_failure("waiting", failure)
        self.assertNotIn(VIN1, detail)
        self.assertNotIn("诊断：", detail)

    def test_aborted_submit_keeps_only_trusted_browser_without_resending(self) -> None:
        for trusted in (True, False):
            with self.subTest(trusted=trusted):
                failure = issue("submit_aborted")
                failure.phase = "source_post_allowed"
                failure.net_token = "ERR_ABORTED"
                failure.transition = "form_action_blocked"
                browser = DiagnosticBrowser([failure, "<p>不同页面结构</p>"], trusted=trusted)
                root, ui, _ = self.open_window(browser)
                detail = ui.current.get()
                self.assertIn("导航被取消", detail)
                self.assertIn("无法确认官网是否处理", detail)
                self.assertIn("请先核对结果", detail)
                self.assertIn("ERR_ABORTED", detail)
                self.assertIn("浏览器的表单安全策略拦截了跳转", detail)
                self.assertNotIn(VIN1, detail)
                self.assertNotIn("PROTECTED-DIAGNOSTIC", detail)
                self.assertEqual(browser.submissions, 1)
                self.assertEqual(browser.closes, 0 if trusted else 1)
                self.assertEqual(ui.controls["view"].instate(["!disabled"]), trusted)
                if trusted:
                    ui.controls["view"].invoke()
                    self.assertTrue(wait_for(root, lambda: not ui.busy, 5))
                    self.assertEqual(browser.shown, 2)
                    self.assertEqual(browser.submissions, 1)
                    ui.controls["resume"].invoke()
                    self.assertTrue(wait_for(root, lambda: ui.state == "hold" and not ui.busy, 5))
                    self.assertEqual(browser.submissions, 2)

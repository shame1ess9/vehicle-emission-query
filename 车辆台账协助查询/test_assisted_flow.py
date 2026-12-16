"""仿真 GUI、自动流程与恢复测试，不打开真实服务，不需真实车辆和验证码。"""
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path

from app import Dashboard
from captcha_config import CaptchaConfig
from captcha_solver import CaptchaError
from browser_policy import OFFICIAL_QUERY_URL
from controller import Controller
from test_vehicle_data import make_doc, VIN1, VIN2, contents
from vehicle_workbook import write_book
from workflow import Workflow

DEMO_URL = OFFICIAL_QUERY_URL
SOLVER = lambda image: "7"


class FakeBrowser:
    """同一工作线程、可控的仿真响应；禁止并发访问。"""
    def __init__(self, responses):
        self.responses = iter(responses)
        self.submissions, self.prepares, self.answers = 0, [], []
        self.owner = None

    def open(self):
        self.owner = threading.get_ident()

    def prepare(self, vin, suffix):
        assert self.owner == threading.get_ident()
        self.prepares.append((vin, suffix))

    def captcha_image(self):
        assert self.owner == threading.get_ident()
        return b"fake-captcha"

    def fill_captcha(self, answer):
        assert self.owner == threading.get_ident()
        self.answers.append(answer)

    def submit_confirmed(self):
        assert self.owner == threading.get_ident()
        self.submissions += 1
        return next(self.responses)

    def close(self):
        assert self.owner == threading.get_ident()


class AssistedFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.source = self.home / "三列输入表.xlsx"
        self.dest = self.home / "结果.xlsx"
        write_book(self.source, {"Sheet1": [
            ["车牌", "VIN", "发动机号"],["TEST1",VIN1,"0000123"],["TEST2",VIN1,"0000123"],["TEST3",VIN2,"0000987"]
        ]})

    def tearDown(self):
        self.temp.cleanup()

    def open_flow(self, fake, config=None, solver=SOLVER):
        return Workflow(self.source, self.dest, DEMO_URL, self.home / "progress", lambda url: fake,
                        solver=solver, config=config)

    def test_auto_flow_cache_and_restart(self):
        fake = FakeBrowser([make_doc(VIN1)])
        flow = self.open_flow(fake)
        try:
            # 只跑完第 1 条就停（should_stop）：用来模拟中途暂停。
            flow.advance(lambda: len(flow.results) >= 1)
            self.assertEqual(fake.submissions, 1)
            self.assertEqual(fake.prepares, [(VIN1, "000123")])
            self.assertEqual(fake.answers, ["7"])
            self.assertEqual(flow.state, "paused")
            # 「进行中」进度快照已写出，能看到已经跑过的行。
            partial = self.home / "结果-进行中.xlsx"
            self.assertTrue(partial.is_file())
            self.assertIn("已匹配", str(contents(partial)[1]))
            flow.pause()
            first = flow.export()
        finally:
            flow.close()
        # 同一批重开：第 1 条不重复提交，第 2 条（同 VIN+同完整发动机号）用缓存，第 3 条继续查询。
        fake = FakeBrowser(["<p>未查询到相关信息</p>"])
        flow = self.open_flow(fake)
        try:
            flow.advance()
            self.assertEqual(fake.prepares, [(VIN2, "000987")])
            self.assertEqual(fake.submissions, 1)
            self.assertEqual(flow.state, "done")
            final = flow.export()
            self.assertNotEqual(first, final)
        finally:
            flow.close()
        self.assertIn("无法查询", str(contents(final)[3]))

    def test_wrong_captcha_is_retried_then_holds(self):
        config = CaptchaConfig(max_attempts=2)
        fake = FakeBrowser(["<p>验证码错误</p>", "<p>验证码错误</p>"])
        flow = self.open_flow(fake, config=config)
        try:
            flow.advance()
            # 站点回「验证码错误」→ 重新打开表单换验证码重试，最多 max_attempts 次。
            self.assertEqual(fake.submissions, 2)
            self.assertEqual(len(fake.prepares), 2)
            self.assertEqual((flow.pos, flow.state, len(flow.results)), (0, "hold", 0))
        finally:
            flow.close()

    def test_solver_failure_refreshes_and_retries(self):
        calls = []
        def flaky(image):
            calls.append(image)
            if len(calls) < 2:
                raise CaptchaError("识别接口暂时不可用")
            return "7"
        config = CaptchaConfig(max_attempts=3)
        fake = FakeBrowser([make_doc(VIN1)])
        flow = self.open_flow(fake, config=config, solver=flaky)
        try:
            flow.advance(lambda: len(flow.results) >= 1)
            self.assertEqual(len(calls), 2)
            self.assertEqual(fake.prepares, [(VIN1, "000123")] * 2)
            self.assertEqual(fake.submissions, 1)
            self.assertEqual(flow.results[0]["status"], "matched")
        finally:
            flow.close()

    def test_window_buttons_and_auto_run(self):
        fake = FakeBrowser([make_doc(VIN1), "<p>未查询到相关信息</p>"])
        root = tk.Tk()
        root.withdraw()
        ctl = Controller(lambda url: fake, self.home / "progress", solver=SOLVER)
        win = Dashboard(root, ctl)
        def wait(pred):
            deadline = time.monotonic() + 10
            while not pred() and time.monotonic() < deadline:
                root.update()
                time.sleep(.015)
            self.assertTrue(pred(), win.notice.get())
        try:
            win.input.set(str(self.source))
            win.output.set(str(self.dest))
            self.assertEqual(win.url.get(), "https://info.vecc.org.cn/ve/vin/index")
            win.controls["start"].invoke()
            wait(lambda: win.state == "done")
            self.assertEqual(fake.submissions, 2)
            self.assertTrue(self.dest.is_file())
            self.assertIn("无法查询", str(contents(self.dest)[3]))
        finally:
            win.close()
            ctl.worker.join(5)
            root.destroy()


if __name__ == "__main__":
    unittest.main()

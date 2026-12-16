"""整链路验收：Tk 按钮 → 专用工作线程 → 真实本机浏览器 → 回环表单 → Excel。"""
import tempfile
import time
import tkinter as tk
import unittest
from pathlib import Path

from app import Dashboard
from browser_fixture import DEMO_VIN, demo_site
from browser_session import BrowserSession
from controller import Controller
from test_vehicle_data import contents
from vehicle_workbook import write_book


def wait_for(root: tk.Tk, condition, timeout: float = 30) -> bool:
    """排空真实 Tk 消息循环，防止主线程跨线程访问浏览器。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not condition():
        root.update()
        time.sleep(.02)
    return condition()


class LocalIntegrationTests(unittest.TestCase):
    def test_auto_query_reaches_only_loopback_then_exports(self):
        with tempfile.TemporaryDirectory() as folder, demo_site(captcha=True) as (base, server):
            directory = Path(folder)
            source, target = directory / "合成.xlsx", directory / "交付.xlsx"
            write_book(source, {"合成输入": [
                ["车牌号", "VIN", "发动机号"], ["测试", DEMO_VIN, "123456"]
            ]})
            root = tk.Tk()
            root.withdraw()
            # 测试注入只允许 127.0.0.1；生产启动入口没有该注入开关。
            # solver 用固定值代替 Qwen 识别，不让测试联网。
            controller = Controller(lambda _: BrowserSession(base + "/form", test_mode=True),
                                    directory / "progress", solver=lambda image: "7")
            window = Dashboard(root, controller)
            try:
                window.input.set(str(source))
                window.output.set(str(target))
                self.assertEqual(window.url.get(), "https://info.vecc.org.cn/ve/vin/index")
                window.controls["start"].invoke()
                self.assertTrue(wait_for(root, lambda: window.state == "done"), window.notice.get())
                self.assertEqual(server.count, 1, "每辆车只允许提交一次")
                first_record = str(contents(target)[1])
                for expected in ("已匹配", "模拟牌", "DEMO-GAS-01", DEMO_VIN):
                    self.assertIn(expected, first_record)
            finally:
                window.close()
                controller.worker.join(10)
                root.destroy()


if __name__ == "__main__":
    unittest.main()

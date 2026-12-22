"""批量接口查询面板的基础测试：只建 Tk 控件，不启动真实查询。"""
import tkinter as tk
import unittest

from batch_gui import BatchPanel


class BatchGuiTests(unittest.TestCase):
    def setUp(self):
        self.root = tk.Tk()
        self.root.withdraw()
        self.addCleanup(self.root.destroy)
        self.panel = BatchPanel(self.root)

    def test_start_needs_input_file(self):
        self.panel.start()
        self.assertIn("输入", self.panel.notice.get())

    def test_invalid_number_is_reported(self):
        self.panel.source.set(r"C:\tmp\in.xlsx")
        self.panel.dest.set(r"C:\tmp\out.xlsx")
        self.panel.workers.set("abc")
        self.panel.start()
        self.assertIn("并发", self.panel.notice.get())
        self.assertTrue(self.panel.worker is None or not self.panel.worker.is_alive())

    def test_non_xlsx_is_rejected(self):
        self.panel.source.set(r"C:\tmp\in.csv")
        self.panel.dest.set(r"C:\tmp\out.csv")
        self.panel.start()
        self.assertIn("xlsx", self.panel.notice.get())


if __name__ == "__main__":
    unittest.main()

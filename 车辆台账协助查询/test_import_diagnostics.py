"""中文路径与批次错误回归；临时合成工作簿，不接触用户文件或网页。"""
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from app import Dashboard
from browser_policy import OFFICIAL_QUERY_URL
from controller import Controller
from operation_errors import Issue, OperationError
from test_assisted_flow import FakeBrowser
from test_local_integration import wait_for
from test_vehicle_data import VIN1
from vehicle_workbook import write_book
from workflow import Workflow


class ImportDiagnosticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="合成-车辆导入-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.source = self.folder / "原始车辆.xlsx"
        self.target = self.folder / "导出结果.xlsx"
        self.state = self.folder / "本机模拟断点"
        self.fake = FakeBrowser([])
        self.addCleanup(self.assertEqual, self.fake.submissions, 0)

    def make_sheet(self, first_row, second_row=None) -> None:
        rows = [first_row] + ([second_row] if second_row else [])
        write_book(self.source, {"车辆资料": rows})

    def workflow(self, target=None, state=None) -> Workflow:
        return Workflow(self.source, target or self.target, OFFICIAL_QUERY_URL,
                        state or self.state, lambda _: self.fake, solver=lambda image: "7")

    def test_headerless_three_columns_keep_first_vehicle(self) -> None:
        self.make_sheet(["鲁A00001", VIN1, "0000123"])
        fake = FakeBrowser(["<p>未查询到相关信息</p>"])
        flow = Workflow(self.source, self.target, OFFICIAL_QUERY_URL, self.state,
                        lambda _: fake, solver=lambda image: "7")
        self.addCleanup(flow.close)
        flow.advance()
        self.assertEqual(len(flow.rows), 1)
        self.assertEqual(fake.prepares, [(VIN1, "000123")])
        self.assertEqual(fake.submissions, 1)

    def test_bad_header_message_reaches_window_without_values(self) -> None:
        bad = "DO-NOT-ECHO-INPUT"
        self.make_sheet(["车牌", bad, "发动机号"], ["合成车牌", VIN1, "0000123"])
        root = tk.Tk()
        root.withdraw()
        controller = Controller(lambda _: self.fake, self.state)
        window = Dashboard(root, controller)
        try:
            window.input.set(str(self.source))
            window.output.set(str(self.target))
            window.controls["start"].invoke()
            self.assertTrue(wait_for(root, lambda: not window.busy, 6))
            description = window.notice.get()
            self.assertIn("VIN", description)
            self.assertTrue("表头" in description or "第 1 行" in description, description)
            for secret in (bad, VIN1, str(self.source)):
                self.assertNotIn(secret, description)
            self.assertEqual(self.fake.prepares, [])
        finally:
            window.close()
            controller.worker.join(4)
            root.destroy()

    def test_duplicate_batch_differs_from_inaccessible_progress(self) -> None:
        self.make_sheet(["车牌", "VIN", "发动机号"], ["测试板", VIN1, "0000123"])
        first = self.workflow()
        try:
            with self.assertRaises(OperationError) as locked:
                self.workflow()
            self.assertIs(locked.exception.issue, Issue.CHECKPOINT_BUSY)
        finally:
            first.close()
        occupied = self.folder / "目录名被文件占用"
        occupied.write_text("synthetic", encoding="utf-8")
        with self.assertRaises(OperationError) as denied:
            self.workflow(state=occupied)
        self.assertIs(denied.exception.issue, Issue.CHECKPOINT_OPEN)
        second = self.workflow()
        second.close()

    def test_changed_input_and_output_same_are_distinct(self) -> None:
        self.make_sheet(["车牌", "VIN", "发动机号"], ["测试板", VIN1, "0000123"])
        with patch("workflow.file_digest", side_effect=["before", "after"]), self.assertRaises(OperationError) as altered:
            self.workflow()
        self.assertIs(altered.exception.issue, Issue.INPUT_CHANGED)
        with self.assertRaises(OperationError) as same:
            self.workflow(target=self.source)
        self.assertIs(same.exception.issue, Issue.OUTPUT_SAME)

    def test_unknown_error_does_not_echo_original(self) -> None:
        controller = Controller(lambda _: self.fake, self.state)
        try:
            description = controller._fail("start", RuntimeError(VIN1 + str(self.source)))
            self.assertIn("意外", description)
            self.assertNotIn(VIN1, description)
            self.assertNotIn(str(self.source), description)
        finally:
            controller.send("close")
            controller.worker.join(4)

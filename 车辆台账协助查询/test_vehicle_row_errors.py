"""逐行错误回归：只用临时 Excel 和合成浏览器返回，不查询真实车辆。"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from browser_policy import OFFICIAL_QUERY_URL
from test_assisted_flow import FakeBrowser
from test_vehicle_data import VIN1, VIN2, contents, make_doc
from vehicle_workbook import write_book
from workflow import Workflow


class VehicleRowErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="合成-逐条错误-")
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.source = self.home / "原值.xlsx"
        self.output = self.home / "合成结果.xlsx"

    def make_rows(self, *entries) -> None:
        write_book(self.source, {"合成": [["车牌号", "VIN", "发动机号"], *entries]})

    def open_flow(self, fake) -> Workflow:
        flow = Workflow(self.source, self.output, OFFICIAL_QUERY_URL, self.home / "progress",
                        lambda _: fake, solver=lambda image: "7")
        self.addCleanup(flow.close)
        return flow

    def test_numeric_looking_errors_preserve_values_and_do_not_send(self) -> None:
        full_number = "00123456789012340003"
        plate = "合成牌照"
        bad_cells = [("1.2E+17", "012345"), (VIN1, "12345.678901"), (VIN1, "1E123456")]
        self.make_rows(*[(plate, vin, engine) for vin, engine in bad_cells], (plate, VIN2, full_number))
        fake = FakeBrowser(["<p>未查询到相关信息</p>"])
        flow = self.open_flow(fake)
        flow.advance()
        self.assertEqual(fake.prepares, [(VIN2, full_number[-6:])])
        self.assertEqual(fake.submissions, 1)
        self.assertEqual(flow.snapshot()["errors"], 3)
        self.assertEqual(flow.snapshot()["missing"], 1)
        exported = contents(flow.export())
        for record, originals in zip(exported[1:], bad_cells):
            values = [str(cell[2]) for cell in record]
            self.assertIn("查询错误", values)
            for original in originals:
                self.assertIn(original, values)
        self.assertIn(full_number, str(exported[4]))
        self.assertIn("无法查询", str(exported[4]))

    def test_wrong_vin_is_terminal_without_foreign_fields(self) -> None:
        self.make_rows(("合成牌1", VIN1, "0000123"), ("合成牌2", VIN2, "0000987"))
        fake = FakeBrowser([make_doc(VIN2), "<p>未查询到相关信息</p>"])
        flow = self.open_flow(fake)
        flow.advance()
        self.assertEqual((flow.pos, flow.state, fake.submissions), (2, "done", 2))
        self.assertEqual(flow.results[0]["status"], "query_error")
        self.assertEqual(flow.results[0]["reason_code"], "vin_mismatch")
        self.assertEqual(flow.results[0]["fields"], {})
        current = contents(flow.export())
        first_row = [str(cell[2]) for cell in current[1]]
        self.assertIn(VIN1, first_row)
        self.assertNotIn(VIN2, first_row)
        self.assertIn("查询错误", first_row)
        self.assertEqual(fake.submissions, 2)

    def test_same_suffix_different_full_number_requires_confirmation(self) -> None:
        self.make_rows(("合成牌1", VIN1, "AX000123"), ("合成牌1", VIN1, "BX000123"))
        fake = FakeBrowser([make_doc(VIN1, electric=True), "<p>未查询到相关信息</p>"])
        flow = self.open_flow(fake)
        flow.advance()
        self.assertEqual(len(flow.results), 2)
        self.assertEqual(fake.prepares, [(VIN1, "000123"), (VIN1, "000123")])
        self.assertEqual(fake.submissions, 2)


    def test_explicit_vehicle_error_is_terminal_but_network_is_not(self) -> None:
        self.make_rows(("合成牌1", VIN1, "0000123"), ("合成牌2", VIN2, "0000987"))
        fake = FakeBrowser(["<p>发动机号格式错误</p>", "<p>暂时无法连接查询服务。</p>"])
        flow = self.open_flow(fake)
        flow.advance()
        self.assertEqual((flow.pos, flow.state), (1, "hold"))
        self.assertEqual(flow.results[0]["reason_code"], "site_input_error")


    def test_missing_formula_cache_does_not_block_other_records(self) -> None:
        self.make_rows(("合成车1", VIN1, ""), ("合成车2", VIN2, "0000987"))
        rows = [
            {"vehicle_vin": VIN1, "vehicle_engineno": "", "_input_error": "formula_no_cache"},
            {"vehicle_vin": VIN2, "vehicle_engineno": "0000987"},
        ]
        fake = FakeBrowser(["<p>未查询到相关信息</p>"])
        with patch("workflow.load_rows", return_value=rows):
            flow = self.open_flow(fake)
        flow.advance()
        self.assertEqual(flow.results[0]["reason_code"], "formula_no_cache")
        self.assertEqual(fake.prepares, [(VIN2, "000987")])
        self.assertIn("查询错误", str(contents(flow.export())[1]))
        self.assertEqual(fake.submissions, 1)

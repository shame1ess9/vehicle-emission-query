"""数据层的仿真回归；--bench 另跑 50,000 行本地耗时。全部数据在临时目录生成。"""
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from vehicle_data import FIELD_NAMES, WorkbookInputError, load_rows, parse_response, row_result, write_results
from vehicle_workbook import MAIN, OFF, STRICT_MAIN, STRICT_OFF, tag, write_book

VIN1, VIN2 = "TESTFAKE0A0000001", "TESTFAKE0A0000002"

def make_doc(vin, electric=False):
    title = "电动车" if electric else "重型燃气车"
    def pair(key, val):
        return f"<tr><td><p>{key}：</p></td><td><p>{val}</p></td></tr>"
    section = (
        "<p>第三部分 污染控制技术信息</p><table>"
        + pair("电动机型号/生产厂","MOTOR-DEMO/模拟电机厂") if electric else
        "<p>第二部分 发动机信息</p><table>"+pair("8 发动机型号","DEMO-ENGINE")
        +pair("发动机编号","0000123")+pair("制造商名称","模拟发动机厂")
    )
    return ("<html><body><p>"+title+"环保信息随车清单</p><table>"+pair("商　标", "模拟品牌")
            +pair("车辆型号", "DEMO-MODEL")+pair("排放阶段", "国五" if not electric else "无")
            +pair("车辆制造商名称","模拟整车厂")+"</table>"
            +f"<table><tr><td></td><td>{vin}</td></tr><tr><td></td><td>（VIN码）</td></tr></table>"
            +section+"</table></body></html>")

def contents(path):
    with zipfile.ZipFile(path) as book:
        xml = ET.fromstring(book.read("xl/worksheets/sheet1.xml"))
        return [[(c.get("r"),c.get("t"),"".join(c.itertext())) for c in row.findall(tag("c"))]
                for row in xml.findall(".//"+tag("row"))]

class DataTests(unittest.TestCase):
    def test_fuel_and_ev(self):
        for electric, engine, maker, energy, emission in [
            (False, "DEMO-ENGINE", "模拟发动机厂", "燃气", "5"),
            (True, "MOTOR-DEMO", "模拟电机厂", "电动", "D")
        ]:
            res = parse_response(make_doc(VIN1, electric), VIN1)
            self.assertEqual(res["status"],"matched")
            fields = res["fields"]
            self.assertEqual((fields["vehicle_engineType"],fields["vehicle_engineManufacturer"],
                              fields["vehicle_powertype"],fields["vehicle_emissionStandard"]),
                             (engine,maker,energy,emission))
    def test_extract_all_explicit_fields_preserve_originals_and_fill_only_blanks(self):
        plate, engine = "鲁A00001", "0000123"
        html = f"""<h1>机动车环保信息随车清单</h1>
          <table>
          <tr><th>机动车号牌号码</th><td>{plate}</td><th>号牌颜色</th><td>黄色</td></tr>
          <tr><th>机动车类型</th><td>重型载货汽车</td><th>车辆类型代码</th><td>003</td></tr>
          <tr><th><span>商</span><span>标</span></th><td>模拟品牌</td></tr>
          <tr><td>车辆型号：模拟A1</td><td>机动车所有人：某模拟单位</td></tr>
          <tr><th>车辆识别代号（VIN）</th><td>{VIN1}</td></tr>
          <tr><th>初次登记日期</th><td>2024年2月29日</td><td>生产日期：2023年3月02日</td></tr>
          <tr><th>车辆使用性质</th><td>货运</td></tr>
          <tr><th>车辆动力类型</th><td>柴油</td><th>动力类型代码</th><td>007</td></tr>
          <tr><td>排放标准：国六</td></tr>
          <tr><th>发动机号码</th><td>{engine}</td><th>发动机型号</th><td>模拟E1</td></tr>
          <tr><th>发动机制造商</th><td>模拟发动机厂</td></tr>
          </table>"""
        response = parse_response(html, VIN1)
        self.assertEqual(response["status"], "matched")
        expected = {
            "vehicle_plateno": plate, "vehicle_platecolor": "黄色",
            "vehicle_type": "重型载货汽车", "vehicle_typecode": "003",
            "vehicle_brand": "模拟品牌", "vehicle_model": "模拟A1", "vehicle_owner": "某模拟单位",
            "vehicle_engineno": engine, "vehicle_registerdate": "2024-02-29",
            "vehicle_vin": VIN1, "vehicle_usecharacter": "货运",
            "vehicle_powertype": "燃油", "vehicle_powertypecode": "007",
            "vehicle_emissionStandard": "6", "vehicle_engineType": "模拟E1",
            "vehicle_engineManufacturer": "模拟发动机厂",
        }
        self.assertEqual(response["fields"], expected)
        original = {"vehicle_plateno": plate, "vehicle_vin": VIN1, "vehicle_engineno": engine,
                    "vehicle_platecolor": "黄色"}
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "全字段合成结果.xlsx"
            write_results(target, [original], {0: response})
            self.assertEqual(load_rows(target), [expected])
            self.assertEqual(contents(target)[1][:3],
                             [("A2", "inlineStr", plate), ("B2", "inlineStr", VIN1), ("C2", "inlineStr", engine)])
        conflict = dict(original, vehicle_plateno="鲁A00002")
        values = row_result(conflict, response)
        self.assertEqual((values[0], values[-2]), ("鲁A00002", "待核验"))
        self.assertEqual(values[list(FIELD_NAMES).index("vehicle_owner")], "")

    def test_sparse_result_does_not_guess_owner_dates_codes_or_technology(self):
        html = f"""<h1>环保信息随车清单</h1><p>VIN：{VIN1}</p><table>
          <tr><td>车辆型号</td><td>DEMO-N3</td><td>汽车分类</td><td>N3</td></tr>
          <tr><td>车辆颜色</td><td>白色</td><td>车辆制造商名称</td><td>模拟整车厂</td></tr>
          <tr><td>生产日期</td><td>2026-02-04</td><td>公开日期</td><td>2026-05-05</td></tr>
          <tr><td>注册日期</td><td>2025-2-29</td><td>动力类型</td><td>插电式混合动力</td></tr>
          <tr><td>发动机编号</td><td>0000123</td><td>使用性质</td><td>暂无信息</td></tr>
          <tr><td>动力类型代码</td><td>=INVALID_CODE</td></tr>
          </table>"""
        result = parse_response(html, VIN1)
        self.assertEqual(result["status"], "matched")
        self.assertEqual(result["fields"], {"vehicle_vin": VIN1, "vehicle_model": "DEMO-N3",
                                             "vehicle_engineno": "0000123"})
        power_only = f"<h1>环保信息随车清单</h1><p>VIN：{VIN1}</p><table><tr><td>动力形式：LNG</td></tr></table>"
        self.assertEqual(parse_response(power_only, VIN1)["fields"].get("vehicle_powertype"), "燃气")
        electric = f"""<h1>环保信息随车清单</h1><p>车架号（VIN）：{VIN1}</p>
          <table><tr><td>动力种类</td><td>纯电动</td></tr>
          <tr><td>驱动电机型号：模拟电机</td><td>驱动电机制造商：模拟电机厂</td></tr></table>"""
        result = parse_response(electric, VIN1)
        self.assertEqual((result["status"], result["fields"].get("vehicle_engineType"),
                          result["fields"].get("vehicle_engineManufacturer"), result["fields"].get("vehicle_emissionStandard")),
                         ("matched", "模拟电机", "模拟电机厂", "D"))
        self.assertNotIn("vehicle_powertypecode", result["fields"])
        conflict = electric.replace("环保信息随车清单", "柴油汽车环保信息随车清单", 1)
        self.assertEqual(parse_response(conflict, VIN1)["status"], "mismatch")

    def test_vin_must_be_on_current_visible_vehicle_not_historical_or_hidden(self):
        template = "<h1>环保信息随车清单</h1>{}<table><tr><td>车辆型号</td><td>模拟型号</td></tr></table>"
        for identity in (f"<p>历史VIN：{VIN1}</p>", f"<p>历史 <span>VIN</span>：{VIN1}</p>",
                         f"<p hidden>VIN：{VIN1}</p>", f"<p>查询对象：{VIN1}</p>"):
            self.assertEqual(parse_response(template.format(identity), VIN1)["fields"], {})
        explicit_multiple = f"<p>VIN：{VIN1}</p><p>VIN码：{VIN2}</p>"
        res = parse_response(template.format(explicit_multiple), VIN1)
        self.assertEqual((res["status"], res["fields"]), ("mismatch", {}))
        genuine = f"<p>历史VIN：{VIN2}</p><p>车辆识别代号（VIN）：{VIN1}</p>"
        self.assertEqual(parse_response(template.format(genuine), VIN1)["status"], "matched")

    def test_guard(self):
        wrong_vin = parse_response(make_doc(VIN1), VIN2)
        self.assertEqual((wrong_vin["status"], wrong_vin["reason_code"], wrong_vin["fields"]),
                         ("query_error", "vin_mismatch", {}))
        no_vin = make_doc(VIN1).replace(VIN1, "")
        self.assertEqual(parse_response(no_vin, VIN1)["status"], "unknown")
        bad_input = parse_response("<p>提示：发动机编号格式错误。</p>", VIN1)
        self.assertEqual((bad_input["status"], bad_input["reason_code"]), ("query_error", "site_input_error"))
        instruction = "<p>如果 VIN 格式错误，请返回修改。</p>"
        self.assertEqual(parse_response(instruction, VIN1)["status"], "unknown")
        self.assertEqual(parse_response("<h1>未查询到相关信息</h1>",VIN1)["status"],"not_found")
        self.assertEqual(parse_response("<p>验证码错误</p>",VIN1)["status"], "captcha_error")
        self.assertEqual(parse_response("<input placeholder='请输入验证码'>",VIN1)["status"], "unknown")
        self.assertEqual(parse_response(make_doc(VIN1), "bad")["status"], "invalid")
        duplicate = make_doc(VIN1).replace("模拟整车厂</p></td></tr>", "模拟整车厂</p></td></tr><tr><td>商标</td><td>另一模拟品牌</td></tr>")
        self.assertEqual(parse_response(duplicate,VIN1)["status"],"mismatch")
        wrong = make_doc(VIN2).replace("<body>","<body><p>查询对象："+VIN1+"</p>")
        self.assertEqual(parse_response(wrong,VIN1)["status"],"query_error")
    def test_no_data_only_for_explicit_visible_status(self):
        positives = (
            "车辆信息未公开",
            "<p>车辆信息未公开！</p>",
            "<div role='status'>提示：车辆<strong>信息未公开</strong>！</div>",
            "车辆未信息公开！",
            "车辆未信息公开",
            "<p>车辆未信息公开!</p>",
            "<div role='alert'>提示：车辆未信息公开&#65281;</div>",
            "没有信息",
            "<p>没有该车辆信息！</p>",
            "<h1>没有<span>信息</span>。</h1>",
            "<div>查询结果：未查询到车辆信息</div>",
            "<html><body><p>未查询到</p></body></html>",
            "<main>车辆查询<div role='status'>没有<span>该车辆</span>信息。</div></main>",
        )
        for html in positives:
            result = parse_response(html, VIN1)
            self.assertEqual((result["status"], result["fields"]), ("not_found", {}), html)
        not_confirmed = (
            "", "<html><body></body></html>", "<title>没有信息</title>",
            "<p>若没有信息，请联系车辆登记部门。</p>",
            "<p>这不是查询结果：没有该车辆信息，仅为示例。</p>",
            "<h1>常见问题</h1><div role='status'>没有信息</div>",
            "<button>没有信息</button>",
            "<form><input name=vin><p>没有信息</p></form>",
            "<form><label>VIN</label><input name='vin'><p>没有信息</p></form>",
            "<p>请求超时</p><div role='alert'>没有信息</div>",
            "<p>访问受限</p><div role='status'>没有信息</div>",
            "<div role='status'>没有信息</div><p>结果加载中，请稍等</p>",
            "<div hidden><div><img src='unused'></div><span role='alert'>没有信息</span></div>",
            "<p style='display: none !important'>没有该车辆信息</p>",
            "<p>如果显示车辆信息未公开！请核对查询条件。</p>",
            "<div role='status'>车辆信息未公开！</div><p>请求超时</p>",
            "<div role='alert' hidden>车辆信息未公开！</div>",
            "<p>如果显示车辆未信息公开！请核对查询条件。</p>",
            "<script>alert('车辆未信息公开！')</script>",
            "<p>net::ERR_ABORTED</p><div role='alert'>车辆未信息公开！</div>",
            "<script>alert('没有信息')</script>",
        )
        for html in not_confirmed:
            self.assertEqual(parse_response(html, VIN1)["status"], "unknown", html)
        self.assertEqual(parse_response(
            "<p>验证码错误！</p><div role='alert'>车辆信息未公开！</div>", VIN1)["status"], "captcha_error")

    def test_absence_status_exports_without_overlapping_other_states(self):
        no_data = parse_response("<p>车辆信息未公开！</p>", VIN1)
        unknown = parse_response("<p>net::ERR_ABORTED</p>", VIN1)
        captcha = parse_response("<h1>验证码错误！</h1>", VIN1)
        part_result = parse_response(make_doc(VIN1).replace("模拟发动机厂", "没有信息"), VIN1)
        self.assertEqual(part_result["status"], "matched")
        self.assertNotIn("vehicle_engineManufacturer", part_result["fields"])
        record = {"vehicle_plateno": "鲁A00001", "vehicle_vin": VIN1, "vehicle_engineno": "0000123"}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "导出车辆结果.xlsx"
            write_results(path, [record] * 4, dict(enumerate([no_data, unknown, captcha, part_result])))
            export = contents(path)[1:]
            self.assertEqual([next(v for r, _, v in line if r.startswith("D")) for line in export],
                             ["无法查询", "无法查询", "验证码错误", "已匹配"])
            self.assertEqual([row["vehicle_vin"] for row in load_rows(path)], [VIN1] * 4)

    def test_export_outcome_presentation_without_updating_old_checkpoint_or_sheet(self):
        record = {"vehicle_plateno": "鲁A00001", "vehicle_vin": VIN1, "vehicle_engineno": "0000123"}
        cases = [
            (None, "未查询", "尚未查询"),
            ({"status": "unknown", "stage": "launching"}, "未查询", "打开浏览器或站点时中断"),
            ({"status": "unknown", "stage": "preparing"}, "未查询", "预填本车资料时中断"),
            ({"status": "unknown", "stage": "waiting", "reason": "不应写入的网页内容"}, "无法查询", "尝试查询后未能确认响应"),
            ({"status": "unknown", "stage": "checking"}, "无法查询", "无法确认为查询结果"),
            ({"status": "unknown"}, "无法查询", "历史记录未确认"),
            ({"status": "not_found"}, "无法查询", "站点明确返回无匹配记录"),
            ({"status": "captcha_error", "stage": "checking"}, "验证码错误", "仍待重试"),
            ({"status": "query_error", "reason_code": "vin_mismatch"}, "查询错误", "未采纳查询结果"),
            ({"status": "skipped"}, "人工跳过", "主动跳过"),
            ({"status": "mismatch"}, "待核验", "需人工核对"),
            ({"status": "matched", "fields": {"vehicle_vin": VIN1}}, "已匹配", "已核对返回的 VIN"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            original = Path(folder) / "已有导出.xlsx"
            new = Path(folder) / "新导出.xlsx"
            write_book(original, {"查询结果": [["既有结果保留"]]})
            before = original.read_bytes()
            outcomes = {i: case[0] for i, case in enumerate(cases) if case[0] is not None}
            saved = repr(outcomes)
            write_results(new, [record] * len(cases), outcomes)
            self.assertEqual(original.read_bytes(), before)
            self.assertEqual(repr(outcomes), saved)
            for line, (_, wanted_status, wanted_diagnostic) in zip(contents(new)[1:], cases, strict=True):
                cells = {ref.rstrip("0123456789"): value for ref, _, value in line}
                self.assertEqual((cells["A"], cells["B"], cells["C"]), ("鲁A00001", VIN1, "0000123"))
                self.assertEqual(cells["D"], wanted_status)
                self.assertIn(wanted_diagnostic, cells["R"])
                self.assertNotIn("不应写入", cells["R"])

    def test_workbook(self):
        with tempfile.TemporaryDirectory() as work:
            pin = Path(work)/"输入.xlsx"; pout=Path(work)/"输出.xlsx"
            write_book(pin,{"台账":[["车牌","VIN码","发动机号"],
                        ["=1+1",VIN1,"0000123"],["甲",VIN2,"0000000"],
                        ["乙",VIN1,"DIFFERENT"],["丙",VIN2,"0000000"],["丁",VIN2,"0000000"]]})
            records=load_rows(pin)
            self.assertEqual([r["vehicle_engineno"] for r in records][:2],["0000123","0000000"])
            matched=parse_response(make_doc(VIN1),VIN1)
            write_results(pout,records,{0:matched,1:{"status":"not_found"},2:matched,4:{"status":"skipped"}})
            lines=contents(pout)
            other = [key for key in FIELD_NAMES if key not in {"vehicle_plateno", "vehicle_vin", "vehicle_engineno"}]
            self.assertEqual([entry[2] for entry in lines[0]],
                             ["车牌号", "VIN", "发动机号", "查询状态", *other, "诊断"])
            self.assertEqual(lines[1][0][1:],("inlineStr","=1+1"))
            self.assertEqual([dict((ref.rstrip("0123456789"), val) for ref,_,val in row)["D"]
                              for row in lines[1:]],["已匹配","无法查询","待核验","未查询","人工跳过"])
            with self.assertRaises(ValueError):
                write_results(pin,records,{})
            with self.assertRaises(ValueError):
                write_results(pout,records,{})

    def test_export_raw_original_columns_and_all_results_are_visible(self):
        with tempfile.TemporaryDirectory() as folder:
            source, target = [Path(folder) / name for name in ("导入原表.xlsx", "导出结果.xlsx")]
            plate, vin, engine = "鲁A00001", "  " + VIN1.lower() + " ", "0000007"
            write_book(source, {"首表": [["发动机号", "车牌号", "VIN"],
                                      [engine, plate, vin], [engine, plate, vin]]})
            before = source.read_bytes()
            rows = load_rows(source)
            result = {"status": "matched", "fields": {"vehicle_vin": VIN1, "vehicle_brand": "合成品牌"}}
            write_results(target, rows, {0: result, 1: {"status": "not_found"}})
            data = contents(target)
            headers = {r.rstrip("0123456789"): value for r, _, value in data[0]}
            self.assertEqual([headers[key] for key in "ABCD"], ["车牌号", "VIN", "发动机号", "查询状态"])
            self.assertEqual((len(headers), len(set(headers.values()))), (18, 18))
            self.assertFalse({"vehicle_plateno", "vehicle_vin", "vehicle_engineno"}.intersection(headers.values()))
            self.assertEqual(data[1][:4], [("A2", "inlineStr", plate), ("B2", "inlineStr", vin),
                                          ("C2", "inlineStr", engine), ("D2", "inlineStr", "已匹配")])
            self.assertEqual(data[2][3], ("D3", "inlineStr", "无法查询"))
            self.assertEqual(load_rows(target)[0]["vehicle_brand"], "合成品牌")
            self.assertEqual([row["vehicle_engineno"] for row in load_rows(target)], [engine, engine])
            self.assertEqual(source.read_bytes(), before)
            with zipfile.ZipFile(target) as result_book:
                sheet = ET.fromstring(result_book.read("xl/worksheets/sheet1.xml"))
                workbook = ET.fromstring(result_book.read("xl/workbook.xml"))
            self.assertEqual([int(c.get("min")) for c in sheet.findall(f".//{tag('col')}")], list(range(1, 19)))
            self.assertFalse(any(node.get("hidden") or node.get("collapsed") or node.get("outlineLevel")
                                 for node in sheet.iter()))
            self.assertIsNone(sheet.find(tag("autoFilter")))
            self.assertFalse(any(node.get("state") in {"hidden", "veryHidden"} for node in workbook.iter()))
            self.assertIsNone(sheet.find(f".//{tag('f')}"))

    def test_headerless_works_with_chinese_path(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "无表头 样例.xlsx"
            write_book(path, {"清单": [[], ["鲁A00001", VIN1, "0000123"],
                                     ["鲁A00002", VIN2, "0000002"],
                                     ["鲁A00001", VIN1, "0000123"],
                                     ["鲁A00003", "格式有误", ""]]})
            source = path.read_bytes()
            rows = load_rows(path)
            self.assertEqual([row["vehicle_vin"] for row in rows], [VIN1, VIN2, VIN1, "格式有误"])
            self.assertEqual(rows[0]["vehicle_engineno"], "0000123")
            self.assertEqual(path.read_bytes(), source)

    def test_header_after_title_and_common_aliases(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "有表头 台账.xlsx"
            write_book(path, {"台账": [[], ["车辆清单"], ["说明"], [],
                ["备注", "车辆识别代号（VIN）", "动力类型", "机动车号牌号码", "发动机序列号"],
                ["说明列与请求无关", VIN2, "燃气", "牌照按原文", "0000002"]]})
            row, = load_rows(path)
            self.assertEqual((row["vehicle_plateno"], row["vehicle_vin"], row["vehicle_engineno"],
                              row["vehicle_powertype"]), ("牌照按原文", VIN2, "0000002", "燃气"))

    def test_wps_excel_shared_strings_numeric_codes_and_strict_namespace(self):
        for strict in (False, True):
            with self.subTest(strict=strict), tempfile.TemporaryDirectory() as folder:
                source = Path(folder) / "基础.xlsx"
                path = Path(folder) / "表格 样例.xlsx"
                write_book(source, {"导入": []})
                ns = STRICT_MAIN if strict else MAIN
                strings = f'<sst xmlns="{ns}"><si><t>鲁A00001</t></si><si><r><t>{VIN1[:10]}</t></r><r><t>{VIN1[10:]}</t></r><rPh><t>忽略的注音</t></rPh></si></sst>'
                styles = (f'<styleSheet xmlns="{ns}"><numFmts count="1">'
                          '<numFmt numFmtId="165" formatCode="0000000"/></numFmts>'
                          '<cellXfs count="2"><xf numFmtId="0"/><xf numFmtId="165"/></cellXfs></styleSheet>')
                sheet = (f'<worksheet xmlns="{ns}"><dimension ref="A1:L1048576"/><sheetData>'
                         '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c>'
                         '<c r="C1" s="1"><v>1.23E2</v></c><c r="L1" s="1"/></row>'
                         '</sheetData></worksheet>')
                with zipfile.ZipFile(source) as prior, zipfile.ZipFile(path, "w") as book:
                    for name in prior.namelist():
                        if name == "xl/worksheets/sheet1.xml":
                            book.writestr(name, sheet)
                            continue
                        xml = prior.read(name).decode("utf-8")
                        if strict:
                            xml = xml.replace(MAIN, STRICT_MAIN).replace(OFF, STRICT_OFF)
                        book.writestr(name, xml)
                    book.writestr("xl/sharedStrings.xml", strings)
                    book.writestr("xl/styles.xml", styles)
                row, = load_rows(path)
                self.assertEqual((row["vehicle_plateno"], row["vehicle_vin"], row["vehicle_engineno"]),
                                 ("鲁A00001", VIN1, "0000123"))

    def test_diagnostic_categories_and_no_guessing(self):
        cases = [
            ("空白", [[]], "工作表是空的"),
            ("空表头", [["车牌号", "VIN", "发动机号"]], "没有车辆数据"),
            ("缺列", [["车牌号", "VIN"], ["鲁A00001", VIN1]], "无法识别三列"),
            ("乱序", [[VIN1, "鲁A00001", "0000123"]], "无法识别三列"),
            ("多列", [["鲁A00001", VIN1, "0000123", "不明列"]], "D 列以后还有数据"),
            ("后部多列", [["鲁A00001", VIN1, "0000123"]] * 35 +
                        [["鲁A00002", VIN2, "0000123", "不明列"]], "D 列以后还有数据"),
            ("重复列", [["车牌号", "VIN", "车架号", "发动机号"]], "重复业务列"),
            ("表头在数据后", [["鲁A00001", VIN1, "0000123"],
                             ["车牌号", "VIN", "发动机号"]], "表头前已有车辆数据"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            for name, lines, reason in cases:
                with self.subTest(name=name):
                    path = Path(folder) / (name + ".xlsx")
                    write_book(path, {"台账": lines})
                    with self.assertRaisesRegex(WorkbookInputError, reason) as cm:
                        load_rows(path)
                    self.assertNotIn(VIN1, str(cm.exception))
                    self.assertNotIn(str(path), str(cm.exception))
            damaged = Path(folder) / "并非压缩包.xlsx"
            damaged.write_text("不是工作簿", encoding="utf-8")
            with self.assertRaisesRegex(WorkbookInputError, "不是有效"):
                load_rows(damaged)
            with self.assertRaisesRegex(WorkbookInputError, "另存为"):
                load_rows(Path(folder) / "旧格式.xls")
            with self.assertRaisesRegex(WorkbookInputError, "临时文件"):
                load_rows(Path(folder) / "~$临时文件.xlsx")
            with self.assertRaisesRegex(WorkbookInputError, "找不到"):
                load_rows(Path(folder) / "不存在.xlsx")

    def test_formula_saved_cache_only_and_row_level_errors(self):
        engine_cells = [
            ('<c r="C2"><f>999999+privateFormula()</f><v>123456</v></c>', "123456", ""),
            ('<c r="C3" t="str"><f>SECRET_EXPRESSION</f><v>000007</v></c>', "000007", ""),
            ('<c r="C4"><f>NOT_CACHED</f><v/></c>', "", "formula_no_cache"),
            ('<c r="C5" t="e"><f>ERROR_EXPRESSION</f><v>#REF!</v></c>', "#REF!", "formula_cache_error"),
            ('<c r="C6" t="e"><v>#N/A</v></c>', "#N/A", "excel_cell_error"),
            ('<c r="C7" t="s"><f>BAD_INDEX_EXPRESSION</f><v>999</v></c>', "", "formula_cache_error"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "公式缓存模板.xlsx"
            source = Path(folder) / "包含公式缓存.xlsx"
            output = Path(folder) / "安全结果.xlsx"
            rows = [["车牌号", "VIN", "发动机号"]]
            rows.extend([["鲁A00001", VIN1, "原值"]] * len(engine_cells))
            write_book(base, {"首表": rows})
            with zipfile.ZipFile(base) as prior, zipfile.ZipFile(source, "w") as book:
                for name in prior.namelist():
                    payload = prior.read(name).decode("utf-8")
                    if name == "xl/worksheets/sheet1.xml":
                        old = f'<c r="B2" t="inlineStr"><is><t xml:space="preserve">{VIN1}</t></is></c>'
                        payload = payload.replace(old, f'<c r="B2" t="str"><f>PRIVATE_VIN_FORMULA</f><v>{VIN1}</v></c>')
                        for index, (replacement, _, _) in enumerate(engine_cells, 2):
                            old = f'<c r="C{index}" t="inlineStr"><is><t xml:space="preserve">原值</t></is></c>'
                            self.assertIn(old, payload)
                            payload = payload.replace(old, replacement, 1)
                    book.writestr(name, payload)
            original = source.read_bytes()
            records = load_rows(source)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(len(records), len(engine_cells))
            self.assertEqual(records[0]["vehicle_vin"], VIN1)
            for record, (_, value, code) in zip(records, engine_cells):
                self.assertEqual((record["vehicle_engineno"], record.get("_input_error", "")), (value, code))
            unsafe_pages = {i: {"status": "matched", "fields": {"vehicle_vin": VIN1, "vehicle_brand": "来自清单"}}
                            for i in range(len(records))}
            write_results(output, records, unsafe_pages)
            lines = contents(output)
            export_statuses = [next(v for ref, _, v in line if ref.startswith("D")) for line in lines[1:]]
            self.assertEqual(export_statuses, ["已匹配", "已匹配"] + ["查询错误"] * 4)
            with zipfile.ZipFile(output) as book:
                xml = book.read("xl/worksheets/sheet1.xml")
                self.assertNotIn(b"<f>", xml)
                self.assertNotIn(b"EXPRESSION", xml)
                self.assertNotIn(b"PRIVATE_VIN_FORMULA", xml)
                self.assertIn(b'#REF!', xml)

    def test_numeric_cells_preserve_raw_when_exact_expansion_is_unsafe(self):
        examples = [
            ("123456789012345678", "123456789012345678"),
            ("1.2345678901234568E+17", "1.2345678901234568E+17"),
            ("1E18", "1E18"),
            ("201.12345678", "201.12345678"),
            ("123.000", "123.000"),
            ("-1234567", "-1234567"),
            ("1.23456789E-1", "1.23456789E-1"),
            ("1e999", "1e999"),
            ("NaN", "NaN"),
            ("1.234567890123456E+2", "1.234567890123456E+2"),
            ("1.23456E+9", "1234560000"),
            ("123456789012345", "123456789012345"),
        ]
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder) / "无表头基础.xlsx"
            source = Path(folder) / "原来样子.xlsx"
            exported = Path(folder) / "结果.xlsx"
            write_book(base, {"工作表": [["鲁A00001", VIN1, "待替换"]] * len(examples)})
            with zipfile.ZipFile(base) as prior, zipfile.ZipFile(source, "w") as book:
                for name in prior.namelist():
                    payload = prior.read(name).decode("utf-8")
                    if name == "xl/worksheets/sheet1.xml":
                        for index, (raw, _) in enumerate(examples, 1):
                            old = f'<c r="C{index}" t="inlineStr"><is><t xml:space="preserve">待替换</t></is></c>'
                            self.assertIn(old, payload)
                            payload = payload.replace(old, f'<c r="C{index}"><v>{raw}</v></c>', 1)
                    book.writestr(name, payload)
            original = source.read_bytes()
            rows = load_rows(source)
            self.assertEqual([row["vehicle_engineno"] for row in rows], [expected for _, expected in examples])
            self.assertEqual(source.read_bytes(), original)
            write_results(exported, rows, {})
            self.assertEqual([row["vehicle_engineno"] for row in load_rows(exported)],
                             [expected for _, expected in examples])

    def test_wrong_vehicle_export_never_fills_returned_fields(self):
        record = {"vehicle_plateno": "鲁A00001", "vehicle_vin": VIN1, "vehicle_engineno": "0000123"}
        cases = [
            {"status": "matched", "fields": {"vehicle_vin": VIN2, "vehicle_brand": "不能写入"}},
            {"status": "query_error", "reason_code": "vin_mismatch", "fields": {"vehicle_brand": "不能写入"}},
            {"status": "invalid", "reason_code": "engine_format"},
            {"status": "query_error", "reason_code": "不应泄露的站点原文"},
        ]
        for outcome in cases:
            values = row_result(record, outcome)
            self.assertEqual((values[0], values[7], values[9]), ("鲁A00001", "0000123", VIN1))
            self.assertEqual(values[4], "")
            self.assertEqual(values[-2], "查询错误")
            self.assertNotIn("不应泄露的站点原文", values[-1])
        self.assertEqual(row_result(record, {"status": "not_found"})[-2], "无法查询")


def benchmark():
    count=50_000
    def rows():
        yield ["车牌号","VIN","发动机号码"]
        for index in range(count):
            yield [f"TEST-{index}",f"TESTFAKE0A{index:07d}", f"{index:08d}"]
    with tempfile.TemporaryDirectory() as work:
        source,target=Path(work)/"input.xlsx",Path(work)/"output.xlsx"
        write_book(source,{"模拟台账":rows()})
        a=time.perf_counter(); data=load_rows(source); b=time.perf_counter()
        result={i:{"status":"matched","fields":{"vehicle_vin":r["vehicle_vin"],"vehicle_powertype":"电动","vehicle_brand":"模拟品牌"}} for i,r in enumerate(data)}
        c=time.perf_counter(); write_results(target,data,result); d=time.perf_counter()
        recovered=load_rows(target)
        assert len(recovered)==count and recovered[-1]["vehicle_brand"]=="模拟品牌"
        print(f"synthetic rows={count} read={b-a:.2f}s export={d-c:.2f}s size={target.stat().st_size} bytes; readback OK")

if __name__=="__main__":
    if "--bench" in sys.argv:
        benchmark()
    else:
        unittest.main()

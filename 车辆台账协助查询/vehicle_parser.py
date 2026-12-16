"""解析浏览器已取得的清单正文；只读 DOM、无联网，不执行脚本或加载图片。"""
import re
import unicodedata
from collections import defaultdict
from datetime import date
from html.parser import HTMLParser

from vehicle_schema import is_valid_vin, normalize_vin

MAX_HTML_CHARS = 4_000_000
MAX_CELLS = 18_000
RETRY_MSG = ("验证码错误", "验证码不正确", "验证码有误", "验证码已过期", "验证码失效")
NO_DATA_TEXTS = frozenset({
    "车辆未信息公开", "车辆信息未公开",  # 官网的两种明确文案。
    "没有信息", "没有该车辆信息", "没有此车辆信息", "没有车辆信息",
    "未查询到", "未查询到该车辆", "未查询到该车辆信息", "未查询到相关信息",
    "没有查询到", "没有查询到相关信息", "没有查询到车辆信息", "未查到相关车辆",
    "未查询到车辆信息", "无此车辆信息", "无匹配车辆", "未查到相关信息", "没有查到",
})
NON_RESULT_MARKERS = (
    "网络错误", "网络异常", "网络连接失败", "请求超时", "连接超时",
    "加载失败", "加载中", "请稍候", "请稍等", "服务不可用", "服务繁忙",
    "服务异常", "服务器错误", "服务器内部错误", "系统繁忙", "系统异常",
    "访问受限", "没有权限", "无权访问", "拒绝访问", "请先登录", "未登录",
    "请求过于频繁", "访问过于频繁", "验证失败", "accessdenied", "gatewaytimeout",
    "serviceunavailable", "internalservererror", "err_aborted", "net::err_", "常见问题", "使用说明",
)
HIDDEN = {"script", "style", "noscript", "template", "iframe", "head", "title"}
PAGE_CONTROLS = {"form", "button", "input", "select", "textarea", "nav"}
VOID_ELEMENTS = frozenset("area base br col embed hr img input link meta param source track wbr".split())
HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\s*(?:!important\s*)?(?:;|$)",
    re.I,
)
BASIC_LABELS = {
    "车牌号": "vehicle_plateno", "车牌号码": "vehicle_plateno",
    "号牌号码": "vehicle_plateno", "机动车号牌号码": "vehicle_plateno",
    "车牌颜色": "vehicle_platecolor", "号牌颜色": "vehicle_platecolor",
    "机动车号牌颜色": "vehicle_platecolor",
    "车辆类型": "vehicle_type", "机动车类型": "vehicle_type",
    "车辆类型代码": "vehicle_typecode", "机动车类型代码": "vehicle_typecode",
    "车辆类型代号": "vehicle_typecode",
    "商标": "vehicle_brand", "车辆品牌": "vehicle_brand", "品牌": "vehicle_brand",
    "车辆型号": "vehicle_model", "整车型号": "vehicle_model",
    "所有人": "vehicle_owner", "车辆所有人": "vehicle_owner", "机动车所有人": "vehicle_owner",
    "使用性质": "vehicle_usecharacter", "车辆使用性质": "vehicle_usecharacter",
    "机动车使用性质": "vehicle_usecharacter",
    "动力类型代码": "vehicle_powertypecode", "车辆动力类型代码": "vehicle_powertypecode",
    "动力种类代码": "vehicle_powertypecode", "动力类型代号": "vehicle_powertypecode",
    "发动机型号": "vehicle_engineType", "发动机编号": "vehicle_engineno",
    "发动机号码": "vehicle_engineno", "发动机号": "vehicle_engineno",
    "发动机生产企业": "vehicle_engineManufacturer", "发动机制造商": "vehicle_engineManufacturer",
    "发动机生产厂": "vehicle_engineManufacturer", "发动机制造企业": "vehicle_engineManufacturer",
}
VIN_LABELS = {
    "vin", "vin码", "vin编号", "车架号", "车辆识别代号", "车辆识别代码", "车辆识别号",
    "车辆识别代号(vin)", "车辆识别代码(vin)", "车辆识别号(vin)", "车架号(vin)",
}
REGISTER_DATE_LABELS = {
    "注册日期", "车辆注册日期", "机动车注册日期", "初次注册日期", "首次注册日期",
    "初次登记日期", "首次登记日期", "注册登记日期",
}
DATE_PATTERNS = (
    re.compile(r"(?P<year>[0-9]{4})(?P<sep>[-./])(?P<month>[0-9]{1,2})(?P=sep)(?P<day>[0-9]{1,2})"),
    re.compile(r"(?P<year>[0-9]{4})年(?P<month>[0-9]{1,2})月(?P<day>[0-9]{1,2})日"),
)
POWER_LABELS = {"动力类型", "车辆动力类型", "动力种类", "动力形式"}
POWER_NAMES = {
    "燃油": "燃油", "油": "燃油", "燃油车": "燃油", "燃油汽车": "燃油",
    "柴油": "燃油", "柴油车": "燃油", "柴油汽车": "燃油",
    "汽油": "燃油", "汽油车": "燃油", "汽油汽车": "燃油",
    "燃气": "燃气", "气": "燃气", "燃气车": "燃气", "燃气汽车": "燃气",
    "天然气": "燃气", "压缩天然气": "燃气", "液化天然气": "燃气",
    "CNG": "燃气", "LNG": "燃气", "LPG": "燃气",
    "电": "电动", "电动": "电动", "电动车": "电动", "电动汽车": "电动",
    "纯电动": "电动", "纯电动车": "电动", "纯电动汽车": "电动",
}
EMISSION_LABELS = {"排放阶段", "排放标准", "排放标准代码"}
MISSING_VALUES = {"-", "--", "—", "无", "不适用", "无信息", "暂无信息", "未提供", "N/A"}
STAGES = {"一":"1", "二":"2", "三":"3", "四":"4", "五":"5", "六":"6",
          "I":"1", "II":"2", "III":"3", "IV":"4", "V":"5", "VI":"6"}

def tidy(text) -> str:
    return " ".join(unicodedata.normalize("NFKC", text or "").split())

def label(text) -> str:
    """去掉编号、标点和空白，兼容从 Office 导出的跨 span 字段。"""
    text = re.sub(r"^[（(]?\s*\d+\s*[.)、)）]?\s*", "", tidy(text))
    return re.sub(r"[\s：:]", "", text).casefold()

def is_no_data_text(text: str) -> bool:
    """仅接受完整、明确的无记录状态，不匹配说明段里的局部短语。"""
    compact = re.sub(r"\s+", "", tidy(text)).rstrip("。.!！")
    for prefix in ("查询结果:", "提示:"):
        if compact.startswith(prefix):
            compact = compact[len(prefix):]
            break
    return compact in NO_DATA_TEXTS


def is_hidden(tag: str, attrs: dict) -> bool:
    return (tag in HIDDEN or "hidden" in attrs
            or (attrs.get("aria-hidden") or "").lower() == "true"
            or HIDDEN_STYLE.search(attrs.get("style") or "") is not None)


def close_path(path: list[str], tag: str) -> None:
    """对同名嵌套使用最近的开放标签，避免隐藏内容泄漏。"""
    for index in range(len(path) - 1, -1, -1):
        if path[index] == tag:
            del path[index:]
            return


class VisibleTable(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows = []
        self.lines = []
        self.paragraphs = []
        self.stack = []
        self.count = 0
        self.hidden_tags = []
        self.notice_path = []
        self.notice_text = []
        self.notices = []
        self.has_page_controls = False
        self.para = None
        self.section = ""
        self.page_title = False

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if self.hidden_tags or is_hidden(tag, attributes):
            if tag not in VOID_ELEMENTS:
                self.hidden_tags.append(tag)
            return
        self.has_page_controls |= tag in PAGE_CONTROLS
        role = (attributes.get("role") or "").strip().lower()
        if tag not in VOID_ELEMENTS and (self.notice_path or role in {"status", "alert"}):
            self.notice_path.append(tag)
        if tag == "tr":
            self.stack.append({"cells": [], "value": None, "section": self.section})
        if tag in ("td", "th") and self.stack:
            self.flush_cell()
            self.stack[-1]["value"] = []
        if tag in ("p", "h1", "h2", "h3"):
            self.para = []
        if tag == "br" and self.stack and self.stack[-1]["value"] is not None:
            self.stack[-1]["value"].append(" ")

    def handle_endtag(self, tag):
        if self.hidden_tags:
            close_path(self.hidden_tags, tag)
            return
        if self.notice_path:
            close_path(self.notice_path, tag)
            if not self.notice_path:
                self.notices.append(" ".join(self.notice_text))
                self.notice_text.clear()
        if tag in ("p", "h1", "h2", "h3") and self.para is not None:
            paragraph = tidy("".join(self.para))
            self.note_heading(paragraph)
            self.paragraphs.append(paragraph)
            self.para = None
        if tag in ("td", "th") and self.stack:
            self.flush_cell()
        if tag == "tr" and self.stack:
            self.flush_cell()
            r = self.stack.pop()
            if r["cells"]:
                self.rows.append((r["section"], r["cells"]))

    def note_heading(self, text):
        compact = re.sub(r"\s+", "", tidy(text))
        if len(compact) <= 80 and "环保信息随车清单" in compact:
            self.page_title = True
        if re.match(r"^第[一二三四五六七八九十0-9]+部分", compact):
            self.section = "engine" if "发动机信息" in compact else ""

    def flush_cell(self):
        r = self.stack[-1]
        if r["value"] is None:
            return
        value = tidy("".join(r["value"]))
        r["value"] = None
        r["cells"].append(value)
        self.note_heading(value)
        self.count += 1
        if self.count > MAX_CELLS:
            raise ValueError("清单表格过大。")

    def handle_data(self, text):
        if self.hidden_tags:
            return
        self.lines.append(text)
        if self.notice_path:
            self.notice_text.append(text)
        if self.para is not None:
            self.para.append(text)
        if self.stack and self.stack[-1]["value"] is not None:
            self.stack[-1]["value"].append(text)
        if len(text) <= 80:
            self.note_heading(text)

INPUT_ERROR_TEXTS = frozenset({
    "VIN格式错误", "VIN码格式错误", "VIN编号格式错误",
    "VIN格式不正确", "VIN码格式不正确", "VIN编号格式不正确",
    "车辆识别代号格式错误", "车辆识别代号格式不正确",
    "发动机号格式错误", "发动机编号格式错误", "发动机号码格式错误",
    "发动机号格式不正确", "发动机编号格式不正确",
    "发动机号后6位格式错误", "发动机编号后6位格式错误",
    "VIN或发动机编号错误", "VIN码或发动机编号错误",
})


def has_input_error(lines) -> bool:
    """仅识别明确的错误提示，避免把操作指引当作查询失败。"""
    for line in lines:
        text = re.sub(r"\s+", "", tidy(line)).upper().strip("。！!：:")
        if text.removeprefix("提示:") in INPUT_ERROR_TEXTS:
            return True
    return False


def result(status, reason, fields=None, *, reason_code=""):
    """reason 使用固定文本，不输出验证码、VIN 或发动机序号。"""
    response = {"status": status, "fields": fields or {}, "reason": reason}
    if reason_code:
        response["reason_code"] = reason_code
    return response

def structured_pairs(doc: VisibleTable):
    """按相邻单元格或一个单元格的「标题：值」读取，不搜正文关键词。"""
    for section, cols in doc.rows:
        for name, value in zip(cols, cols[1:]):
            yield section, name, value
        for cell in cols:
            name, delimiter, value = cell.partition(":")
            if delimiter:
                yield section, name, value


def is_vin_label(text: str) -> bool:
    key = label(text)
    if key in VIN_LABELS:
        return True
    return key.startswith("(") and key.endswith(")") and key[1:-1] in VIN_LABELS


def labeled_vin_in_text(text: str) -> str | None:
    """接受完整的 VIN 标题和值；「历史 VIN」「查询对象」不代表清单 VIN。"""
    text = tidy(text)
    if len(text) > 90:
        return None
    match = re.fullmatch(r"(.+?)\s*([A-HJ-NPR-Z0-9]{17})", text, re.I)
    if match and is_vin_label(match[1]):
        return normalize_vin(match[2])
    match = re.fullmatch(r"([A-HJ-NPR-Z0-9]{17})\s*(\(.+\))", text, re.I)
    if match and is_vin_label(match[2]):
        return normalize_vin(match[1])
    return None


def reverse_vin(value: str, marker: str) -> str | None:
    """旧模板单独显示 VIN，后一单元格/单元行显示括号标签（VIN码）。"""
    if label(marker).startswith("(") and is_vin_label(marker) and is_valid_vin(value):
        return normalize_vin(value)
    return None


def sheet_vin_values(doc: VisibleTable, pairs) -> set[str]:
    values = {normalize_vin(value) for _, name, value in pairs
              if is_vin_label(name) and is_valid_vin(value)}
    single_cells = [nonblank[0] if len(nonblank) == 1 else "" for _, cols in doc.rows
                    if (nonblank := [cell for cell in cols if cell])]
    for cells in (single_cells, doc.paragraphs, *(cols for _, cols in doc.rows)):
        values.update(found for first, second in zip(cells, cells[1:]) if (found := reverse_vin(first, second)))
        values.update(found for cell in cells if (found := labeled_vin_in_text(cell)))
    return values


def check_vin(expected: str, doc: VisibleTable, pairs) -> dict | None:
    # 只检查身份字段，绝不把正文中的任意号码用作匹配证据。
    labels = sheet_vin_values(doc, pairs)
    if not labels:
        return result("unknown", "结果页没有可核对的 VIN，未采纳。")
    if len(labels) != 1:
        return result("mismatch", "结果页包含多个 VIN，未采纳。")
    if labels != {expected}:
        return result("query_error", "返回清单不是这辆车，未采纳。", reason_code="vin_mismatch")
    return None


def power_type(text):
    if re.search(r"混合动力|两用燃料|双燃料", text):
        return ""
    if re.search(r"(?:纯)?电动(?:车|汽车).{0,15}环保信息随车清单|环保信息随车清单.{0,10}纯电动汽车", text):
        return "电动"
    if re.search(r"燃气(?:车|汽车).{0,15}环保信息随车清单|环保信息随车清单.{0,12}燃气(?:车|汽车)", text):
        return "燃气"
    if re.search(r"(?:汽油|柴油|燃油)(?:车|汽车).{0,15}环保信息随车清单|环保信息随车清单.{0,12}(?:柴油|汽油|燃油)(?:车|汽车)", text):
        return "燃油"
    return ""

def business_text(raw: str) -> str:
    """跳过占位语和疑似公式。文本与真实取值由导出端写为文本。"""
    value = tidy(raw).strip(": ")
    if not value or len(value) > 160 or value in MISSING_VALUES or value.startswith("="):
        return ""
    return "" if is_no_data_text(value) else value


def register_date(value: str) -> str:
    """只认完整合法年月日，不用生产/公开日期补注册日期。"""
    text = re.sub(r"\s+", "", value)
    for pattern in DATE_PATTERNS:
        hit = pattern.fullmatch(text)
        if hit:
            try:
                return date(*(int(hit[key]) for key in ("year", "month", "day"))).isoformat()
            except ValueError:
                return ""
    return ""


def explicit_power(pairs, title_power: str) -> tuple[str, bool]:
    """用明确动力字段；仅没有资料时才用已支持的清单标题。"""
    terms = {re.sub(r"\s+", "", cleaned).upper() for _, name, raw in pairs
             if label(name) in POWER_LABELS and (cleaned := business_text(raw))}
    if not terms:
        return title_power, False
    normalized = {POWER_NAMES.get(term, "") for term in terms}
    if len(normalized) != 1:
        return "", True
    selected = next(iter(normalized))
    return selected, bool(selected and title_power and selected != title_power)


def emission_code(value: str) -> str:
    if value.upper() in {"1", "2", "3", "4", "5", "6", "D"}:
        return value.upper()
    hit = re.fullmatch(r"(?:国|中国)([一二三四五六]|VI|IV|V|III|II|I|[1-6])(?:阶段|[aAbB])?", value)
    return STAGES.get(hit[1], hit[1]) if hit else ""


def electric_motor(key: str, value: str) -> dict[str, str]:
    if key in ("电动机型号", "驱动电机型号", "电机型号"):
        return {"vehicle_engineType": value}
    if key in ("电动机生产厂", "驱动电机生产厂", "电动机生产企业", "驱动电机生产企业",
               "电动机制造商", "驱动电机制造商"):
        return {"vehicle_engineManufacturer": value}
    if key in ("电动机型号/生产厂", "驱动电机型号/生产厂", "电动机型号/生产企业"):
        parts = [business_text(part) for part in value.split("/")]
        if len(parts) == 2 and all(parts):
            return {"vehicle_engineType": parts[0], "vehicle_engineManufacturer": parts[1]}
    return {}


def paired_fields(section, raw_name, raw_value, power):
    key, value = label(raw_name), business_text(raw_value)
    if not value:
        return {}
    if key in BASIC_LABELS:
        return {BASIC_LABELS[key]: value}
    if key in REGISTER_DATE_LABELS:
        canonical = register_date(value)
        return {"vehicle_registerdate": canonical} if canonical else {}
    if section == "engine" and key in ("制造商名称", "生产厂", "生产企业名称"):
        return {"vehicle_engineManufacturer": value}
    if key in EMISSION_LABELS:
        code = emission_code(value)
        return {"vehicle_emissionStandard": code} if code else {}
    return electric_motor(key, value) if power == "电动" else {}


def has_explicit_no_data(doc: VisibleTable, visible: str, compact: str) -> bool:
    """只认单独状态页或语义明确的状态框；故障信息优先。"""
    if any(mark in compact.casefold() for mark in NON_RESULT_MARKERS):
        return False
    if any(is_no_data_text(notice) for notice in doc.notices):
        return True
    return not doc.has_page_controls and is_no_data_text(visible)


def parse_response(html: str, expected_vin: str) -> dict:
    """强证据才完成一行：已知清单标题、可见的目标 VIN、可识别的业务字段。"""
    vin = normalize_vin(expected_vin)
    if not is_valid_vin(vin):
        return result("invalid", "输入 VIN 格式无效。", reason_code="vin_format")
    if not isinstance(html, str) or len(html) > MAX_HTML_CHARS:
        return result("unknown", "响应太大或不是 HTML。")
    doc = VisibleTable()
    try:
        doc.feed(html)
        doc.close()
    except (ValueError, AssertionError, RecursionError):
        return result("unknown", "网页结构无法安全识别。")
    visible = tidy(" ".join(doc.lines))
    compact = re.sub(r"\s+", "", visible)
    for msg in RETRY_MSG:
        if msg in compact:
            return result("captcha_error", "验证码未通过，当前行等待重试。")
    if not doc.page_title:
        if has_input_error(doc.lines):
            return result("query_error", "站点明确拒绝了输入格式。", reason_code="site_input_error")
        if has_explicit_no_data(doc, visible, compact):
            return result("not_found", "站点明确返回没有匹配记录。")
        return result("unknown", "未确认是结果页，需人工检查；未标记为无法查询。")
    pairs = list(structured_pairs(doc))
    failure = check_vin(vin, doc, pairs)
    if failure:
        return failure
    marker = compact.find("环保信息随车清单")
    title_window = compact[max(0, marker - 32):marker + 30]
    power, conflict = explicit_power(pairs, power_type(title_window))
    if conflict:
        return result("mismatch", "清单的动力类型相互矛盾；不自动填表。")
    attributes = defaultdict(set)
    for section, name, value in pairs:
        for key, val in paired_fields(section, name, value, power).items():
            attributes[key].add(val)
    if power and any(label(name) in POWER_LABELS and business_text(value) for _, name, value in pairs):
        attributes["vehicle_powertype"].add(power)
    if not attributes:
        return result("unknown", "页面看似清单但未识别业务字段；请核验模板。")
    if any(len(values) > 1 for values in attributes.values()):
        return result("mismatch", "同一字段存在多个不同值；不自动填表。")
    fields = {key:next(iter(values)) for key, values in attributes.items()}
    if power:
        fields["vehicle_powertype"] = power
    if power == "电动":
        if fields.get("vehicle_emissionStandard", "D") != "D":
            return result("mismatch", "清单的动力类型与排放标准不一致；不自动填表。")
        fields.setdefault("vehicle_emissionStandard", "D")
    fields["vehicle_vin"] = vin
    return result("matched", "结果页及 VIN 已核对。", fields)

"""协助查询的数据层入口。调用端只需使用 load_rows、parse_response、write_results。"""
from vehicle_parser import parse_response
from vehicle_schema import FIELD_NAMES, REQUIRED, is_valid_vin, normalize_vin
from vehicle_workbook import WorkbookInputError, load_rows, write_book

STATUS_LABELS = {
    "matched":"已匹配", "not_found":"无法查询", "invalid":"查询错误", "query_error":"查询错误",
    "captcha_error":"验证码错误", "unknown":"无法查询", "mismatch":"待核验",
    "skipped":"人工跳过", "pending":"未查询",
}
SAFE_REASONS = {
    "pending":"尚未查询。", "skipped":"操作员主动跳过。",
    "captcha_error":"验证码未通过，当前行仍待重试。", "not_found":"站点明确返回无匹配记录。",
    "invalid":"输入数据无效，未提交查询。", "mismatch":"数据不一致，需人工核对。",
    "query_error":"查询未通过；保留原表中的值，未填入查询结果。",
    "unknown":"历史记录未确认查询阶段或结果，不代表站点无记录。", "matched":"已核对返回的 VIN。",
}

# 只影响导出的显示。断点里的 unknown 仍需人工核对，不记录成已完成或自动重发。
UNKNOWN_STAGE_DISPLAY = {
    "launching": ("未查询", "打开浏览器或站点时中断，尚未提交本车。"),
    "preparing": ("未查询", "预填本车资料时中断，尚未提交本车。"),
    "waiting": ("无法查询", "尝试查询后未能确认响应，不代表站点无记录。"),
    "checking": ("无法查询", "已收到响应，但无法确认为查询结果，不代表站点无记录。"),
}

INPUT_ERROR_REASONS = {
    "formula_no_cache": "输入单元格没有已保存的公式结果；未提交查询。",
    "formula_cache_error": "输入单元格的已保存公式结果不可用；未提交查询。",
    "excel_cell_error": "输入单元格包含 Excel 错误值或不适用的值类型；未提交查询。",
}

QUERY_ERROR_REASONS = {
    **INPUT_ERROR_REASONS,
    "vin_format": "VIN 格式无效；未提交查询。",
    "engine_format": "发动机号格式不能安全用于查询；未提交查询。",
    "vin_mismatch": "返回的 VIN 与输入不同；未采纳查询结果。",
    "site_input_error": "站点明确报告输入错误；未采纳查询结果。",
    "field_conflict": "返回值与原表字段不一致；未采纳查询结果。",
    "site_mismatch": "结果页字段互相矛盾；未采纳查询结果。",
}
# “无法查询”里站点给了明确说法的细分原因（仍保留 not_found 状态）。
NOT_FOUND_REASONS = {
    "engine_mismatch": "站点提示：发动机编号与信息公开不符。",
    "query_failed": "站点提示：查询失败。",
    "unconfirmed": "站点返回无法确认的结果，按无法查询处理。",
}

# 内部记录顺序保留给工作流；展示按原车标识、查询状态、补全字段、诊断分列。
_RESULT_KEYS = (*FIELD_NAMES, "_status", "_diagnosis")
_EXPORT_KEYS = (*REQUIRED, "_status", *(key for key in FIELD_NAMES if key not in REQUIRED), "_diagnosis")
_EXPORT_LABELS = {
    "vehicle_plateno": "车牌号", "vehicle_vin": "VIN", "vehicle_engineno": "发动机号",
    "_status": "查询状态", "_diagnosis": "诊断",
}
_EXPORT_WIDTHS = {
    "vehicle_plateno": 16, "vehicle_vin": 25, "vehicle_engineno": 26,
    "_status": 14, "_diagnosis": 78, "vehicle_owner": 32, "vehicle_engineManufacturer": 38,
}
_EXPORT_POSITIONS = tuple(_RESULT_KEYS.index(key) for key in _EXPORT_KEYS)


def export_status(status: str, reason: str, outcome: dict) -> tuple[str, str]:
    """把同一查询状态投影到 Excel，并保留可确认的阶段差别。"""
    display = STATUS_LABELS[status], reason
    stage = outcome.get("stage")
    if status == "unknown" and isinstance(stage, str):
        return UNKNOWN_STAGE_DISPLAY.get(stage, display)
    return display


def row_result(record: dict, outcome: dict) -> list:
    """来源值和台账冲突时不覆盖。无结果、未查询、验证码失败是不同状态。"""
    status = outcome.get("status", "pending")
    if status not in STATUS_LABELS:
        status = "unknown"
    values = {key: str(record[key]) if record.get(key) is not None else "" for key in FIELD_NAMES}
    code = outcome.get("reason_code")
    input_error = record.get("_input_error")
    if status != "skipped" and isinstance(input_error, str) and input_error in INPUT_ERROR_REASONS:
        status, code = "query_error", input_error
    reason = SAFE_REASONS[status]
    if status in {"query_error", "invalid"} and isinstance(code, str):
        reason = QUERY_ERROR_REASONS.get(code, reason)
    if status == "not_found" and isinstance(code, str):
        reason = NOT_FOUND_REASONS.get(code, reason)
    if status == "matched":
        source = outcome.get("fields", {})
        if not is_valid_vin(values["vehicle_vin"]) or normalize_vin(source.get("vehicle_vin")) != normalize_vin(values["vehicle_vin"]):
            status, reason = "query_error", QUERY_ERROR_REASONS["vin_mismatch"]
        else:
            conflicts = [key for key, val in source.items() if key in values and key != "vehicle_vin"
                         and values[key].strip() and str(val).strip() and values[key].strip() != str(val).strip()]
            if conflicts:
                label = "、".join(FIELD_NAMES[key] for key in conflicts)
                status, reason = "mismatch", f"来源与原表冲突：{label}。保留原表，本次未自动填充。"
            else:
                for key, val in source.items():
                    if key in values and key not in REQUIRED and not values[key].strip():
                        values[key] = str(val or "")
    display, diagnostic = export_status(status, reason, outcome)
    return list(values.values()) + [display, diagnostic]

def write_results(path, rows, outcomes, *, replace: bool = False) -> None:
    """将查询进度导出为新的 Excel；行位置以原表非空记录的零基索引计。

    replace=True 仅用于「进行中」进度快照文件（原子替换）。
    """
    def generate():
        yield [_EXPORT_LABELS.get(key, key) for key in _EXPORT_KEYS]
        for index, row in enumerate(rows):
            result = row_result(row, outcomes.get(index) or {})
            yield [result[position] for position in _EXPORT_POSITIONS]

    widths = tuple(_EXPORT_WIDTHS.get(key, max(18, len(key) + 3)) for key in _EXPORT_KEYS)
    write_book(path, {"查询结果": generate()}, column_widths=widths, replace=replace)

__all__ = ["load_rows", "parse_response", "write_results", "normalize_vin",
           "is_valid_vin", "FIELD_NAMES", "REQUIRED", "STATUS_LABELS", "WorkbookInputError"]

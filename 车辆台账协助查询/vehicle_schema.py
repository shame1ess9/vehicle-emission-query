"""车辆台账字段与稳定规则。只使用标准库，不做任何联网操作。"""
import re
import unicodedata
from typing import Final

# 保持用户数据库的大小写，包括 emissionStandard、engineType 和 engineManufacturer。
FIELD_NAMES: Final = {
    "vehicle_plateno": "车牌号", "vehicle_platecolor": "车牌颜色",
    "vehicle_type": "车辆类型", "vehicle_typecode": "车辆类型代码",
    "vehicle_brand": "品牌", "vehicle_model": "型号", "vehicle_owner": "所有人",
    "vehicle_engineno": "发动机号码", "vehicle_registerdate": "注册日期",
    "vehicle_vin": "车辆识别号", "vehicle_usecharacter": "使用性质",
    "vehicle_powertype": "动力类型", "vehicle_powertypecode": "动力类型代码",
    "vehicle_emissionStandard": "排放标准", "vehicle_engineType": "发动机型号",
    "vehicle_engineManufacturer": "发动机制造商",
}
REQUIRED: Final = ("vehicle_plateno", "vehicle_vin", "vehicle_engineno")
VIN_RE: Final = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
ALIASES: Final = {
    "车牌": "vehicle_plateno", "车牌号码": "vehicle_plateno", "号牌号码": "vehicle_plateno",
    "车号": "vehicle_plateno",
    "VIN": "vehicle_vin", "VIN码": "vehicle_vin", "车架号": "vehicle_vin",
    "车辆识别代号": "vehicle_vin", "车辆识别代码": "vehicle_vin",
    "发动机号": "vehicle_engineno", "发动机编号": "vehicle_engineno",
    "整车识别代号": "vehicle_vin", "车架号码": "vehicle_vin",
    "车辆识别代号(VIN)": "vehicle_vin", "车架号(VIN)": "vehicle_vin",
    "车牌编号": "vehicle_plateno", "机动车号牌号码": "vehicle_plateno",
    "发动机序列号": "vehicle_engineno", "发动机号码/电机号码": "vehicle_engineno",
}

def normalize_vin(value: object) -> str:
    """VIN 只供关联和请求使用；不替换 I/O 等疑似错字，原表保持原值。"""
    return unicodedata.normalize("NFKC", str(value or "")).strip().upper()

def is_valid_vin(value: object) -> bool:
    return bool(VIN_RE.fullmatch(normalize_vin(value)))

def header_key(value: object) -> str:
    """中英文表头大小写、全角及空白差异不影响识别。"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value))).lower()

def header_map() -> dict[str, str]:
    pairs = list(ALIASES.items()) + list((v, k) for k, v in FIELD_NAMES.items())
    pairs.extend((k, k) for k in FIELD_NAMES)
    return {header_key(label): key for label, key in pairs}

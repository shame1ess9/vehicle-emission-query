"""最小 XLSX 数据交换层。只读普通 .xlsx，不加载宏、公式或外部链接。"""
import os
import posixpath
import re
import tempfile
import unicodedata
import zipfile
from contextlib import closing
from decimal import Decimal, InvalidOperation
from itertools import chain
from pathlib import Path
from typing import Iterable, Iterator
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape, quoteattr

from vehicle_schema import FIELD_NAMES, REQUIRED, header_key, header_map, is_valid_vin

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
OFF = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
STRICT_MAIN = "http://purl.oclc.org/ooxml/spreadsheetml/main"
STRICT_OFF = "http://purl.oclc.org/ooxml/officeDocument/relationships"
MAX_TOTAL = 512 * 1024 * 1024
MAX_PART = 256 * 1024 * 1024
MAX_ROWS = 250_000
MAX_COL = 512
HEADER_SCAN_ROWS = 30
XML_START = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
CELL_REF = re.compile(r"^([A-Z]{1,3})([1-9][0-9]*)$")
ID_NUMBER = re.compile(r"^[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?$")
PLATE = re.compile(r"^[京津沪渝冀豫云辽黑湘皖鲁新苏浙赣鄂桂甘晋蒙陕吉闽贵粤青藏川宁琼][A-Z][A-Z0-9]{4,6}[A-Z0-9挂学警港澳领]$")
BAD_TEXT = re.compile(r"[\x00-\x08\x0B-\x0C\x0E-\x1F\uD800-\uDFFF\uFFFE\uFFFF]")
HEADERLESS_COLUMNS = dict(enumerate(REQUIRED))

class WorkbookInputError(ValueError):
    """Excel 导入提示；仅使用安全的固定文案，不携带路径或台账内容。"""

def tag(name: str, ns: str = MAIN) -> str:
    return f"{{{ns}}}{name}"

def excel_col(index: int) -> str:
    result = ""
    while index:
        index, digit = divmod(index - 1, 26)
        result = chr(65 + digit) + result
    return result

def col_number(ref: str) -> int:
    match = CELL_REF.fullmatch(ref)
    if not match:
        raise WorkbookInputError("工作表中存在不合法的单元格地址，请用 Excel 或 WPS 另存为。")
    total = 0
    for char in match[1]:
        total = total * 26 + ord(char) - 64
    return total - 1

def check_archive(book: zipfile.ZipFile) -> None:
    """限制解包大小，避免压缩文件耗尽内存。"""
    parts = book.infolist()
    if len(parts) > 3000 or sum(p.file_size for p in parts) > MAX_TOTAL:
        raise WorkbookInputError("工作簿解包大小超过限制，请分批拆分。")
    if any(p.file_size > MAX_PART for p in parts):
        raise WorkbookInputError("工作簿内部数据过大，请分批拆分。")
    if len({p.filename for p in parts}) != len(parts):
        raise WorkbookInputError("工作簿内部有重复文件名，请用 Excel 或 WPS 另存为。")

class SafeXml:
    """仅解析普通 OOXML；拒绝 DTD、实体定义和非 UTF-8 XML。"""
    def __init__(self, stream):
        self.stream = stream
        self.tail = b""

    def read(self, size=-1):
        part = self.stream.read(size)
        scan = (self.tail + part).upper()
        if b"<!DOCTYPE" in scan or b"<!ENTITY" in scan or b"\0" in scan:
            raise WorkbookInputError("工作簿使用不受支持的 XML，请用 Excel 或 WPS 另存为普通 .xlsx。")
        self.tail = scan[-15:]
        return part

def small_xml(book, name):
    with book.open(name) as stream:
        return ET.parse(SafeXml(stream)).getroot()

def first_sheet(book) -> tuple[str, str]:
    """只读取工作簿的第一张表，不自动猜测其他表。"""
    workbook = small_xml(book, "xl/workbook.xml")
    namespace = next((ns for ns in (MAIN, STRICT_MAIN) if workbook.tag == tag("workbook", ns)), None)
    if namespace is None:
        raise WorkbookInputError("无法识别工作簿格式，请用 Excel 或 WPS 另存为普通 .xlsx。")
    sheets = workbook.find(tag("sheets", namespace))
    if sheets is None or not len(sheets):
        raise WorkbookInputError("工作簿没有工作表。")
    relationship_ns = OFF if namespace == MAIN else STRICT_OFF
    rid = sheets[0].get(f"{{{relationship_ns}}}id")
    for rel in small_xml(book, "xl/_rels/workbook.xml.rels"):
        if not rid or rel.get("Id") != rid or rel.get("TargetMode", "").lower() == "external":
            continue
        target = rel.get("Target", "").replace("\\", "/")
        path = posixpath.normpath(target.lstrip("/") if target.startswith("/") else posixpath.join("xl", target))
        if not path.startswith("xl/worksheets/") or not path.endswith(".xml"):
            break
        return path, namespace
    raise WorkbookInputError("第一张不是普通工作表。请把含车辆数据的工作表移到第一个标签。")

def rich_text(element, ns: str) -> str:
    """只取可见文字，忽略 Excel 为东亚文字另存的注音。"""
    direct = element.find(tag("t", ns))
    if direct is not None:
        return direct.text or ""
    return "".join(run.findtext(tag("t", ns), "") for run in element.findall(tag("r", ns)))

def shared_strings(book, ns: str) -> list[str]:
    if "xl/sharedStrings.xml" not in book.namelist():
        return []
    output = []
    with book.open("xl/sharedStrings.xml") as stream:
        parser = ET.iterparse(SafeXml(stream), events=("start", "end"))
        _, root = next(parser)
        for event, item in parser:
            if event == "end" and item.tag == tag("si", ns):
                output.append(rich_text(item, ns))
                root.remove(item)
    return output

def zero_formats(book, ns: str) -> dict[int, int]:
    if "xl/styles.xml" not in book.namelist():
        return {}
    root = small_xml(book, "xl/styles.xml")
    formats = {f.get("numFmtId"): f.get("formatCode", "") for f in root.findall(f".//{tag('numFmt', ns)}")}
    styles = root.find(tag("cellXfs", ns))
    result = {}
    if styles is not None:
        for idx, style in enumerate(styles):
            mask = formats.get(style.get("numFmtId"), "")
            if re.fullmatch(r"0{2,30}", mask):
                result[idx] = len(mask)
    return result

def numeric_id(text: str, width: int) -> str:
    """保留原存储值；只展开可精确还原的短整数科学计数法。"""
    if not text:
        return text
    if text.isascii() and text.isdigit():
        # 超过 Excel 15 位精度界线时，既不改写数字，也不补猜缺失位。
        return text.zfill(width) if len(text) <= 15 else text
    if len(text) > 64 or "e" not in text.lower() or ID_NUMBER.fullmatch(text) is None:
        return text
    try:
        value = Decimal(text)
    except InvalidOperation:
        return text
    if value.adjusted() >= 15 or value != value.to_integral_value():
        return text
    return str(int(value)).zfill(width)

def shared_index(text: str, strings: list[str]) -> int | None:
    if len(text) > 9 or not text.isascii() or not text.isdigit():
        return None
    index = int(text)
    return index if index < len(strings) else None

def cell_issue(cell, strings, ns: str, *, identifier: bool = False) -> str:
    """看公式缓存是否可用，不读取表达式、重算或访问外链。"""
    kind = cell.get("t", "n")
    is_formula = cell.find(tag("f", ns)) is not None
    if kind == "e" or (identifier and kind in {"b", "d"}):
        return "formula_cache_error" if is_formula else "excel_cell_error"
    if not is_formula:
        return ""
    inline = cell.find(tag("is", ns)) if kind == "inlineStr" else None
    text = rich_text(inline, ns) if inline is not None else cell.findtext(tag("v", ns), "")
    if not text.strip():
        return "formula_no_cache"
    if kind not in {"n", "s", "str", "inlineStr", "b", "d"}:
        return "formula_cache_error"
    if kind == "s" and shared_index(text, strings) is None:
        return "formula_cache_error"
    return ""

def read_cell(cell, strings, zeros, ns: str, *, identifier: bool = False) -> str:
    """只取存储值（包括已有公式缓存），不使用公式表达式。"""
    kind = cell.get("t", "n")
    if kind == "inlineStr":
        inline = cell.find(tag("is", ns))
        return rich_text(inline, ns) if inline is not None else ""
    text = cell.findtext(tag("v", ns), "")
    if kind == "s":
        index = shared_index(text, strings)
        if index is None:
            raise WorkbookInputError("工作簿的共享文本索引损坏，请用 Excel 或 WPS 另存为。")
        return strings[index]
    if kind == "n" and (identifier or text.isdigit()):
        style = cell.get("s", "0")
        width = zeros.get(int(style), 0) if style.isascii() and style.isdigit() else 0
        return numeric_id(text, width) if identifier else text.zfill(width)
    return text

def read_record(cells, mapping, strings, zeros, ns: str) -> dict[str, str]:
    record = dict.fromkeys(FIELD_NAMES, "")
    for col, key in mapping.items():
        cell = cells.get(col)
        if cell is None:
            continue
        identifier = key in REQUIRED
        issue = cell_issue(cell, strings, ns, identifier=identifier)
        if issue:
            record.setdefault("_input_error", issue)
            if cell.get("t") == "e":
                # #REF! 等保留为文本；从不导出公式表达式。
                record[key] = cell.findtext(tag("v", ns), "")
            continue
        record[key] = read_cell(cell, strings, zeros, ns, identifier=identifier)
    return record

def is_populated(cell, ns: str) -> bool:
    if cell.find(tag("f", ns)) is not None:
        return True
    if cell.get("t") == "inlineStr":
        inline = cell.find(tag("is", ns))
        return inline is not None and bool(rich_text(inline, ns).strip())
    return bool(cell.findtext(tag("v", ns), "").strip())

def row_cells(row, ns: str) -> dict[int, ET.Element]:
    cells, col = {}, -1
    for cell in row.findall(tag("c", ns)):
        col = col_number(cell.get("r")) if cell.get("r") else col + 1
        if not is_populated(cell, ns):
            continue
        if col in cells:
            raise WorkbookInputError("工作表有重复的单元格地址，请用 Excel 或 WPS 另存为。")
        cells[col] = cell
    return cells

def iter_sheet(book, path: str, ns: str) -> Iterator[dict[int, ET.Element]]:
    """跳过空白和只设置了格式的行，流式读取车辆数据。"""
    row_tag, sheet_data = tag("row", ns), None
    with book.open(path) as stream:
        for event, item in ET.iterparse(SafeXml(stream), events=("start", "end")):
            if event == "start" and item.tag == tag("sheetData", ns):
                sheet_data = item
            if event != "end" or item.tag != row_tag or sheet_data is None:
                continue
            cells = row_cells(item, ns)
            if cells:
                yield cells
            sheet_data.remove(item)

def probe_text(cell, strings, zeros, ns: str) -> str:
    """识别列时只看存储的文本，包括可用的文本缓存。"""
    if cell is None or cell.get("t") not in {"s", "inlineStr", "str"}:
        return ""
    if cell_issue(cell, strings, ns):
        return ""
    return read_cell(cell, strings, zeros, ns)

def header_columns(texts: dict[int, str], aliases: dict[str, str]) -> tuple[dict[int, str], bool]:
    mapping, duplicates, used = {}, False, set()
    for column, value in texts.items():
        name = aliases.get(header_key(value))
        if name is not None:
            duplicates |= name in used
            used.add(name)
            mapping[column] = name
    return mapping, duplicates

def headerless_evidence(cells, texts) -> bool:
    """用车牌和 VIN 判断列顺序；发动机号合法性由逐行查询前检查。"""
    plate = re.sub(r"[·•.\s-]", "", unicodedata.normalize("NFKC", texts.get(0, "")).upper())
    return bool(PLATE.fullmatch(plate) and is_valid_vin(texts.get(1)) and 2 in cells)

def choose_layout(rows, strings, zeros, ns: str):
    """优先识别表头；只在三列无歧义时读取无表头文件。"""
    buffered, usable, partial_header = [], False, False
    aliases = header_map()
    for cells in rows:
        texts = {col: probe_text(cell, strings, zeros, ns) for col, cell in cells.items()}
        columns, duplicates = header_columns(texts, aliases)
        if set(REQUIRED).issubset(columns.values()):
            if duplicates:
                raise WorkbookInputError("表头有重复业务列，请只保留一列车牌号、一列 VIN、一列发动机号。")
            if usable:
                raise WorkbookInputError("表头前已有车辆数据，无法判断起始行。请将表头放在车辆数据之前。")
            return columns, rows, False
        partial_header |= bool(set(REQUIRED).intersection(columns.values()))
        usable |= headerless_evidence(cells, texts)
        buffered.append(cells)
        if len(buffered) == HEADER_SCAN_ROWS:
            break
    if not buffered:
        raise WorkbookInputError("第一张工作表是空的，请移入车辆数据后重试。")
    if usable and not partial_header:
        return HEADERLESS_COLUMNS, chain(buffered, rows), True
    raise WorkbookInputError(
        "无法识别三列。请在第一张表加「车牌号、VIN、发动机号」表头，"
        "或仅用 A/B/C 三列按此顺序放数据，并确认前 30 个有内容行至少有一辆的车牌、VIN 和发动机号不空，车牌及 VIN 格式正确。"
    )

def workbook_rows(book) -> list[dict[str, str]]:
    check_archive(book)
    path, ns = first_sheet(book)
    strings, zeros = shared_strings(book, ns), zero_formats(book, ns)
    result = []
    with closing(iter_sheet(book, path, ns)) as source:
        mapping, rows, headerless = choose_layout(source, strings, zeros, ns)
        for cells in rows:
            if headerless and any(col >= 3 for col in cells):
                raise WorkbookInputError("无表头模式仅支持 A/B/C 三列；D 列以后还有数据。请加上三列的表头后重试。")
            record = read_record(cells, mapping, strings, zeros, ns)
            if any(record.values()):
                result.append(record)
                if len(result) > MAX_ROWS:
                    raise WorkbookInputError("输入超过 25 万行，请分批导入。")
    if not result:
        raise WorkbookInputError("识别到表头，但下面没有车辆数据。")
    return result

def load_rows(input_path) -> list[dict[str, str]]:
    """从首张表按原顺序导入非空业务行，不去重、不修改原文件。"""
    path = Path(input_path)
    if path.suffix.lower() != ".xlsx":
        raise WorkbookInputError("请选择 .xlsx 文件。旧 .xls、.et 或 .csv 请在 Excel/WPS 里另存为 .xlsx。")
    if path.name.startswith("~$"):
        raise WorkbookInputError("选中了 Excel 的临时文件。请改选原始 .xlsx 文件。")
    try:
        with zipfile.ZipFile(path) as book:
            return workbook_rows(book)
    except WorkbookInputError:
        raise
    except FileNotFoundError:
        raise WorkbookInputError("找不到输入文件，请重新选择原表。") from None
    except PermissionError:
        raise WorkbookInputError("无法读取输入文件。请关闭占用它的 Excel/WPS，并检查文件读取权限。") from None
    except zipfile.BadZipFile:
        raise WorkbookInputError("文件不是有效 .xlsx，或已加密。请用 Excel/WPS 另存为不加密的 .xlsx。") from None
    except RuntimeError:
        raise WorkbookInputError("无法读取压缩内容。请用 Excel/WPS 另存为不加密的 .xlsx。") from None
    except (ET.ParseError, ValueError, KeyError, IndexError, StopIteration):
        raise WorkbookInputError("工作簿结构有误。请用 Excel/WPS 打开原表，再另存为普通 .xlsx。") from None
    except OSError:
        raise WorkbookInputError("读取工作簿失败，请检查文件是否可读取；网盘文件可先保存到本机。") from None

def columns_xml(widths: tuple[int, ...]) -> str:
    """只设列宽，不复制原表的隐藏、折叠、分组和筛选设置。"""
    if not widths:
        return ""
    if len(widths) > MAX_COL or any(type(width) is not int or not 1 <= width <= 255 for width in widths):
        raise ValueError("Excel 列宽超出有效范围。")
    definitions = (
        f'<col min="{index}" max="{index}" width="{width}" customWidth="1"/>'
        for index, width in enumerate(widths, 1)
    )
    return "<cols>" + "".join(definitions) + "</cols>"


def sheet_xml(book, path, rows, column_definitions: str = ""):
    cols = [excel_col(i) for i in range(1, MAX_COL + 1)]
    with book.open(path, "w", force_zip64=False) as out:
        head = XML_START + f'<worksheet xmlns="{MAIN}">' + column_definitions + "<sheetData>"
        out.write(head.encode("utf-8"))
        for idx, values in enumerate(rows, 1):
            parts = [f'<row r="{idx}">']
            for col, value in enumerate(values):
                if value is None or value == "":
                    continue
                text = BAD_TEXT.sub("", str(value))
                if len(text) > 32767:
                    raise ValueError("单元格文字超过 Excel 长度限制。")
                # 强制 inlineStr，包括 '=' 开头的值；Excel 不会把外部数据当公式。
                parts.append(f'<c r="{cols[col]}{idx}" t="inlineStr"><is><t xml:space="preserve">{escape(text)}</t></is></c>')
            out.write(("".join(parts) + "</row>").encode("utf-8"))
        out.write(b"</sheetData></worksheet>")

def book_parts(book, names):
    content = "application/vnd.openxmlformats-officedocument.spreadsheetml."
    types = ['<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>',
             '<Default Extension="xml" ContentType="application/xml"/>',
             f'<Override PartName="/xl/workbook.xml" ContentType="{content}sheet.main+xml"/>']
    relations, sheets = [], []
    for i, name in enumerate(names, 1):
        types.append(f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="{content}worksheet+xml"/>')
        relations.append(f'<Relationship Id="rId{i}" Type="{OFF}/worksheet" Target="worksheets/sheet{i}.xml"/>')
        sheets.append(f'<sheet name={quoteattr(name)} sheetId="{i}" r:id="rId{i}"/>')
    book.writestr("[Content_Types].xml", XML_START+'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'+"".join(types)+"</Types>")
    book.writestr("_rels/.rels", XML_START+f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" Type="{OFF}/officeDocument" Target="xl/workbook.xml"/></Relationships>')
    book.writestr("xl/workbook.xml", XML_START+f'<workbook xmlns="{MAIN}" xmlns:r="{OFF}"><sheets>'+"".join(sheets)+"</sheets></workbook>")
    book.writestr("xl/_rels/workbook.xml.rels", XML_START+f'<Relationships xmlns="{PKG}">'+"".join(relations)+"</Relationships>")

def write_book(path, sheets: dict[str, Iterable], *, column_widths: tuple[int, ...] = (),
               replace: bool = False) -> None:
    """同目录写临时文件，完成后发布；默认绝不覆盖原表或既有结果。

    replace=True 只用于本程序自己的「进行中」进度快照文件，采用原子替换。
    """
    path = Path(path)
    if path.suffix.lower() != ".xlsx" or (path.exists() and not replace):
        raise ValueError("请选择新的 .xlsx 文件名，不能覆盖已有文件。")
    definitions = columns_xml(column_widths)
    handle, temp = tempfile.mkstemp(prefix=".vehicle-", suffix=".tmp", dir=path.parent)
    os.close(handle)
    try:
        with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as book:
            book_parts(book, list(sheets))
            for index, rows in enumerate(sheets.values(), 1):
                sheet_xml(book, f"xl/worksheets/sheet{index}.xml", rows, definitions)
        if replace:
            os.replace(temp, path)  # 原子替换进度快照
        elif os.name == "nt":
            os.rename(temp, path)  # Windows 的 rename 在目标已存在时失败。
        else:
            os.link(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)

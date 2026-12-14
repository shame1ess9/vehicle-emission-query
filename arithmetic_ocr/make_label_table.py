"""Create the labeling table (xlsx) for the 200 captcha images."""
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

wb = Workbook()
ws = wb.active
ws.title = "标注"

# Header
ws.append(["编号", "算式（请填写，例如 3+5）"])
for cell in ws[1]:
    cell.font = Font(bold=True, color="FFFFFF")
    cell.fill = PatternFill("solid", fgColor="4472C4")
    cell.alignment = Alignment(horizontal="center")

# 200 rows
for i in range(1, 201):
    ws.append([i, ""])
    ws.cell(row=i + 1, column=1).alignment = Alignment(horizontal="center")
    # 文本格式，防止 "3-5"、"1/2" 被 Excel 转成日期
    ws.cell(row=i + 1, column=2).number_format = "@"

ws.column_dimensions["A"].width = 10
ws.column_dimensions["B"].width = 24
ws.freeze_panes = "A2"

# A second sheet mapping 编号 -> filename (for my own processing)
ws2 = wb.create_sheet("映射")
ws2.append(["编号", "文件名"])
order = open("label_order.txt", encoding="utf-8").read().splitlines()
for i, fname in enumerate(order, start=1):
    ws2.append([i, fname])

wb.save("标注表_文本格式.xlsx")
print("saved 标注表_文本格式.xlsx with", len(order), "rows")

"""批量查询：从 Excel/CSV 读车牌号，逐条自动查询，结果写回 Excel。

用法:
    python batch_query.py 车牌表.xlsx
    python batch_query.py 车牌表.xlsx 输出结果.xlsx
"""
import csv
import sys
import time
from pathlib import Path

from openpyxl import Workbook, load_workbook
from playwright.sync_api import sync_playwright

import train

URL = "http://hdvquery.vecc.org.cn/#/"
HEADER_WORDS = {"车牌号", "车牌", "车号", "plate", "Plate", "PLATE"}


def read_plates(path):
    """读车牌号：xlsx/csv 取第一列，txt 一行一个；自动跳过表头/空行。"""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix == ".txt":
        raw = [[line] for line in path.read_text(encoding="utf-8-sig").splitlines()]
    elif suffix == ".csv":
        raw = list(csv.reader(path.open(encoding="utf-8-sig")))
    else:
        wb = load_workbook(path)
        ws = wb.active
        raw = [[c.value for c in row] for row in ws.iter_rows()]
    plates = []
    for row in raw:
        if not row:
            continue
        v = str(row[0]).strip() if row[0] is not None else ""
        if not v or v in HEADER_WORDS:
            continue
        plates.append(v)
    return plates


def _wait_outcome(page, timeout=8):
    """等查询结果 / VIN 确认框出现，返回 'result' / 'vin' / 'timeout'。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page.get_by_text("查询结果", exact=True).count() > 0:
            return "result"
        # 查不到该车时，网站弹"未查到该车信息, 是否使用VIN继续查询?"
        if page.get_by_text("是否使用VIN").count() > 0:
            return "vin"
        page.wait_for_timeout(300)
    return "timeout"


def query_one(page, plate):
    """对单个车牌查询，返回排放阶段 / '无法查询' / '查询失败'。"""
    page.goto(URL)
    page.wait_for_selector('input[placeholder="请输入车牌号"]', timeout=20000)
    page.get_by_placeholder("请输入车牌号", exact=True).fill(plate)

    for attempt in range(1, 6):
        try:
            answer = train.get_captcha(page)
        except RuntimeError as error:
            print(f"  [{attempt}] {error}")
            train.refresh_captcha(page)
            continue
        page.get_by_placeholder("验证码", exact=True).fill(answer)
        page.get_by_role("button", name="查询").click()

        outcome = _wait_outcome(page, timeout=8)
        if outcome == "vin":
            # 查不到该车 → 弹出"是否用VIN继续查询" → 点"取消" → 标无法查询
            cancel = page.get_by_role("button", name="取消")
            if cancel.count() > 0:
                cancel.first.click()
            print("  -> 查不到该车，点取消，标记无法查询")
            return "无法查询"
        if outcome == "result":
            page.screenshot(path="result-preview.png")
            return train.extract_stage("result-preview.png")
        print(f"  [{attempt}] 未出结果，刷新重试")
        train.refresh_captcha(page)
    return "查询失败"


def save_xlsx(path, results):
    wb = Workbook()
    ws = wb.active
    ws.title = "查询结果"
    ws.append(["车牌号", "排放阶段"])
    for plate, stage in results:
        ws.append([plate, stage])
    wb.save(path)


def main():
    if len(sys.argv) < 2:
        print("用法: python batch_query.py 车牌表.xlsx [输出.xlsx]")
        return
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "查询结果.xlsx"
    plates = read_plates(src)
    print(f"共 {len(plates)} 个车牌，结果将写入 {out}")
    print(f"提醒：每条约 30~90 秒，{len(plates)} 条预计约 {len(plates) * 60 / 3600:.1f} 小时")

    results = []
    csv_path = Path(out).with_suffix(".csv")
    # 写表头（增量 CSV，防止中途崩了丢数据）
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerow(["车牌号", "排放阶段"])

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        page.on("dialog", lambda dialog: dialog.accept())
        try:
            for i, plate in enumerate(plates, 1):
                print(f"[{i}/{len(plates)}] {plate}", flush=True)
                try:
                    stage = query_one(page, plate)
                except Exception as error:
                    stage = f"异常: {error}"
                print(f"  -> {stage}", flush=True)
                results.append((plate, stage))
                with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
                    csv.writer(f).writerow([plate, stage])
                save_xlsx(out, results)
        finally:
            browser.close()

    print(f"完成：{len(results)} 条，结果已写入 {out}（CSV 备份 {csv_path}）")


if __name__ == "__main__":
    main()

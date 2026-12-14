"""批量查询 v4：车牌查不到时，用 Excel 第二列的 VIN 再查一次。

流程：
  车牌查询成功        -> 直接取排放阶段
  车牌查不到 + 有VIN  -> 点"确定"打开 VIN 对话框 -> 输VIN+验证码 -> 查 -> Qwen读结果图
  车牌查不到 + 无VIN  -> 点"取消" -> 标记"无法查询"
"""
import base64
import csv
import re
import sys
from pathlib import Path

import batch_query_v2 as base
import train
from openpyxl import load_workbook
from playwright.sync_api import sync_playwright

URL = "http://hdvquery.vecc.org.cn/#/"
FETCH_JS = """async (src) => {
    const resp = await fetch(src);
    const blob = await resp.blob();
    const buf = await blob.arrayBuffer();
    let bin = '';
    const bytes = new Uint8Array(buf);
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
}"""
VIN_PROMPT = """这是车辆信息查询结果截图。请找到"排放阶段"这一项，读出它的值。
值可能是"国III/国IV/国V/国VI"这类排放标准，也可能是"其他"等纯文字。
只输出"排放阶段"的值本身，不要输出其他内容。"""


def read_rows(path):
    """读 Excel/CSV：返回 [(车牌, VIN), ...]。第一列车牌，第二列VIN。"""
    path = Path(path)
    rows = []
    if path.suffix.lower() == ".csv":
        raw = list(csv.reader(path.open(encoding="utf-8-sig")))
        for row in raw:
            if not row:
                continue
            plate = str(row[0]).strip() if row[0] else ""
            vin = str(row[1]).strip() if len(row) > 1 and row[1] else ""
            if plate and plate not in base.HEADER_WORDS:
                rows.append((plate, vin))
    else:
        wb = load_workbook(path)
        ws = wb.active
        for row in ws.iter_rows(values_only=True):
            if not row:
                continue
            plate = str(row[0]).strip() if row[0] is not None else ""
            vin = str(row[1]).strip() if len(row) > 1 and row[1] is not None else ""
            if plate and plate not in base.HEADER_WORDS:
                rows.append((plate, vin))
    return rows


def read_stage_from_vin_image(img_bytes):
    """Qwen 读 VIN 结果图里的排放阶段（国X 或 其他文字）。"""
    raw = train._qwen_chat(img_bytes, VIN_PROMPT, 0.2)
    raw = re.sub(r"<think\b[^>]*>.*?(?:</think\s*>|$)", "", raw, flags=re.S | re.I).strip()
    m = re.search(r"国\s*([IVX]+)", raw)
    if m:
        return "国" + m.group(1)
    # 纯文字（如"其他"）
    first = raw.splitlines()[0].strip() if raw.strip() else ""
    return first or "未知"


def _refresh_dialog_captcha(dialog):
    try:
        dialog.locator("div.code").first.click()
    except Exception:
        pass


def query_by_vin(page, vin):
    """在 VIN 对话框里输 VIN + 验证码，查完读结果图。"""
    dialog = page.get_by_role("dialog")
    dialog.wait_for(state="visible", timeout=10000)
    dialog.get_by_placeholder("请输入17位VIN", exact=True).fill(vin)

    for attempt in range(1, 7):
        img = dialog.locator("img").first
        img.wait_for(state="visible", timeout=10000)
        src = img.get_attribute("src") or ""
        if not src.startswith("blob:"):
            print("  VIN验证码 src 异常")
            return None
        try:
            img_bytes = base64.b64decode(page.evaluate(FETCH_JS, src))
            answer = train.solve_captcha_qwen(img_bytes)
        except Exception as error:
            print("  VIN验证码识别失败:", error)
            _refresh_dialog_captcha(dialog)
            page.wait_for_timeout(1200)
            continue
        print("  VIN验证码答案:", answer)
        dialog.get_by_placeholder("验证码", exact=True).fill(answer)
        dialog.get_by_role("button", name="查询").click()
        page.wait_for_timeout(4500)
        result_img = page.locator("img.top-img")
        if result_img.count() > 0:
            src2 = result_img.first.get_attribute("src") or ""
            try:
                if src2.startswith("/"):
                    src2 = "https://hdvquery.vecc.org.cn" + src2
                img2 = base64.b64decode(page.evaluate(FETCH_JS, src2))
            except Exception as error:
                print("  取结果图失败:", error)
                return None
            with open("vin-result.png", "wb") as f:
                f.write(img2)
            return read_stage_from_vin_image(img2)
        print("  没出结果，刷新验证码重试")
        _refresh_dialog_captcha(dialog)
        page.wait_for_timeout(1200)
    return None


def _vin_flow(page, vin):
    """处理"是否使用VIN继续查询"确认框。"""
    if not vin:
        cancel = page.get_by_role("button", name="取消")
        if cancel.count() > 0:
            cancel.first.click()
        print("  -> 无VIN，点取消，标记无法查询")
        return "无法查询"
    confirm = page.get_by_role("button", name="确定")
    if confirm.count() > 0:
        confirm.last.click()
    page.wait_for_timeout(2000)
    print("  -> 有VIN，改用 VIN 查询")
    stage = query_by_vin(page, vin)
    return stage or "VIN查询失败"


def query_one(page, plate, vin):
    """车牌查询；查不到时按 vin 走 VIN 查询。"""
    base._open_page(page)
    page.get_by_placeholder("请输入车牌号", exact=True).fill(plate)

    src = base.get_src(page)
    if not src.startswith(("blob:", "data:image")):
        src = base.wait_src_change(page, "", timeout=6) or ""

    for attempt in range(1, 6):
        if not src.startswith(("blob:", "data:image")):
            src = base.wait_src_change(page, "", timeout=6) or base.get_src(page)
        try:
            img_bytes = base.fetch_blob(page, src)
        except Exception as error:
            print(f"  [{attempt}] 取验证码失败: {error}")
            src = base.force_refresh(page, src) or ""
            continue
        try:
            answer = train.solve_captcha_qwen(img_bytes)
        except Exception as error:
            print(f"  [{attempt}] 识别失败: {error}")
            src = base.force_refresh(page, src) or ""
            continue
        if base.get_src(page) != src:
            src = base.wait_src_change(page, src, timeout=6) or ""
            continue
        print(f"  [{attempt}] 填答案: {answer}")
        page.get_by_placeholder("验证码", exact=True).fill(answer)
        page.get_by_role("button", name="查询").click()
        outcome = base.wait_outcome(page, timeout=8)
        if outcome == "vin":
            return _vin_flow(page, vin)
        if outcome == "result":
            page.screenshot(path="result-preview.png")
            return train.extract_stage("result-preview.png")
        print(f"  [{attempt}] 未出结果，等验证码刷新...")
        new_src = base.wait_src_change(page, src, timeout=6)
        src = new_src if new_src else (base.force_refresh(page, src) or "")
    return "查询失败"


def save_xlsx(path, results):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "查询结果"
    ws.append(["车牌号", "排放阶段"])
    for plate, stage in results:
        ws.append([plate, stage])
    wb.save(path)


def main():
    if len(sys.argv) < 2:
        print("用法: python batch_query_v4.py 车.xlsx [输出.xlsx]")
        return
    src_path = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "查询结果.xlsx"
    rows = read_rows(src_path)
    print(f"共 {len(rows)} 个车牌，结果写入 {out}")
    print(f"有 VIN 的: {sum(1 for _, v in rows if v)} 个")

    results = []
    csv_path = Path(out).with_suffix(".csv")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerow(["车牌号", "排放阶段"])

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page(viewport={"width": 1280, "height": 720})
        page.on("dialog", lambda dialog: dialog.accept())
        try:
            for i, (plate, vin) in enumerate(rows, 1):
                print(f"[{i}/{len(rows)}] {plate}   VIN={vin or '无'}", flush=True)
                try:
                    stage = query_one(page, plate, vin)
                except Exception as error:
                    stage = f"异常: {error}"
                print(f"  -> {stage}", flush=True)
                results.append((plate, stage))
                with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
                    csv.writer(f).writerow([plate, stage])
        finally:
            browser.close()

    try:
        save_xlsx(out, results)
    except Exception as error:
        print(f"写 xlsx 失败（CSV 已保存）: {error}")
    print(f"完成：{len(results)} 条，结果 {out}（CSV {csv_path}）")


if __name__ == "__main__":
    main()

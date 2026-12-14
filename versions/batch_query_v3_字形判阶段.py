"""批量查询 v2：修掉"验证码刷新竞态"。

关键改动：每次取图、每次重试之前，先等验证码真正刷新完成（img 的 src 变化），
绝不在前端异步刷新的"半路"取图——之前就是取到旧图，识别完 src 变了，永远失败。
"""
import base64
import csv
import sys
import time
from pathlib import Path

from openpyxl import Workbook, load_workbook
from playwright.sync_api import sync_playwright

import train

URL = "http://hdvquery.vecc.org.cn/#/"
HEADER_WORDS = {"车牌号", "车牌", "车号", "plate", "Plate", "PLATE"}
FETCH_JS = """async (src) => {
    const resp = await fetch(src);
    const blob = await resp.blob();
    const buf = await blob.arrayBuffer();
    let bin = '';
    const bytes = new Uint8Array(buf);
    for (let i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
    return btoa(bin);
}"""


def read_plates(path):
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


def captcha_img(page):
    """找到验证码 img 的 locator。"""
    for selector in ["img[src*='blob']", "img[src*='captcha']", "img[src*='code']",
                     "img[src*='verify']", "input[placeholder='验证码'] ~ img",
                     "input[placeholder='验证码'] + img"]:
        loc = page.locator(selector).first
        if loc.count() > 0 and loc.is_visible():
            return loc
    imgs = page.locator("img")
    vis = [imgs.nth(i) for i in range(imgs.count()) if imgs.nth(i).is_visible()]
    if len(vis) == 1:
        return vis[0]
    for i in range(imgs.count()):
        loc = imgs.nth(i)
        box = loc.bounding_box()
        if box and 40 <= box["width"] <= 200 and 20 <= box["height"] <= 80:
            return loc
    raise RuntimeError("找不到验证码图片")


def get_src(page):
    try:
        return captcha_img(page).get_attribute("src") or ""
    except Exception:
        return ""


def wait_src_change(page, old_src, timeout=6):
    """等验证码 src 变成和 old_src 不同的值（刷新完成）。返回新 src 或 None。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = get_src(page)
        if now and now != old_src:
            return now
        page.wait_for_timeout(200)
    return None


def fetch_blob(page, src):
    if src.startswith("blob:"):
        return base64.b64decode(page.evaluate(FETCH_JS, src))
    if src.startswith("data:image"):
        return base64.b64decode(src.split(",", 1)[1])
    raise RuntimeError("验证码 src 不是 blob/data")


def force_refresh(page, old_src):
    """点验证码触发刷新，然后等刷新完成。"""
    try:
        captcha_img(page).click()
    except Exception:
        pass
    return wait_src_change(page, old_src, timeout=6)


def wait_outcome(page, timeout=8):
    """等查询结果 / VIN 确认框，返回 'result' / 'vin' / 'timeout'。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page.get_by_text("查询结果", exact=True).count() > 0:
            return "result"
        if page.get_by_text("是否使用VIN").count() > 0:
            return "vin"
        page.wait_for_timeout(300)
    return "timeout"


def _open_page(page):
    """打开查询页并等到车牌输入框出现，失败重试。"""
    last = None
    for attempt in range(1, 4):
        try:
            page.goto(URL, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_selector('input[placeholder="请输入车牌号"]', timeout=30000)
            return
        except Exception as error:
            last = error
            print(f"  页面加载失败(第{attempt}次): {error}")
            page.wait_for_timeout(2000)
    raise RuntimeError(f"页面加载失败: {last}")


def query_one(page, plate):
    """对单个车牌查询，返回 排放阶段 / '无法查询' / '查询失败'。"""
    _open_page(page)
    page.get_by_placeholder("请输入车牌号", exact=True).fill(plate)

    # 页面刚加载，验证码可能还在异步加载，先等它出现
    src = get_src(page)
    if not src.startswith(("blob:", "data:image")):
        src = wait_src_change(page, "", timeout=6) or ""

    for attempt in range(1, 6):
        if not src.startswith(("blob:", "data:image")):
            src = wait_src_change(page, "", timeout=6) or get_src(page)

        try:
            img_bytes = fetch_blob(page, src)
        except Exception as error:
            print(f"  [{attempt}] 取验证码失败: {error}")
            src = force_refresh(page, src) or ""
            continue

        with open("captcha-debug.png", "wb") as f:
            f.write(img_bytes)

        try:
            answer = train.solve_captcha_qwen(img_bytes)
        except Exception as error:
            print(f"  [{attempt}] 识别失败: {error}")
            src = force_refresh(page, src) or ""
            continue

        # 提交前确认验证码没被换
        if get_src(page) != src:
            print(f"  [{attempt}] 识别期间验证码刷新了，等新图加载后重试")
            src = wait_src_change(page, src, timeout=6) or ""
            continue

        print(f"  [{attempt}] 填答案: {answer}")
        page.get_by_placeholder("验证码", exact=True).fill(answer)
        page.get_by_role("button", name="查询").click()

        outcome = wait_outcome(page, timeout=8)
        if outcome == "vin":
            cancel = page.get_by_role("button", name="取消")
            if cancel.count() > 0:
                cancel.first.click()
            print("  -> 查不到该车，点取消，标记无法查询")
            return "无法查询"
        if outcome == "result":
            page.screenshot(path="result-preview.png")
            return train.extract_stage("result-preview.png")

        # 失败：前端会自动刷新验证码，先等它刷新完成，再进下一轮（关键修复）
        print(f"  [{attempt}] 未出结果，等验证码刷新完成再重试...")
        new_src = wait_src_change(page, src, timeout=6)
        src = new_src if new_src else (force_refresh(page, src) or "")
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
        print("用法: python batch_query_v2.py 车牌表.txt [输出.xlsx]")
        return
    src_path = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "查询结果.xlsx"
    plates = read_plates(src_path)
    print(f"共 {len(plates)} 个车牌，结果写入 {out}")

    results = []
    csv_path = Path(out).with_suffix(".csv")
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
        finally:
            browser.close()

    # 最后统一写 xlsx（失败不影响，CSV 已有完整数据）
    try:
        save_xlsx(out, results)
    except Exception as error:
        print(f"写 xlsx 失败（可能文件被 Excel 占用，CSV 已保存）: {error}")
    print(f"完成：{len(results)} 条，结果 {out}（CSV 备份 {csv_path}）")


if __name__ == "__main__":
    main()

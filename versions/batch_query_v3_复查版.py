"""批量查询 v3：先全部查一遍，最后再对所有"无法查询"的车牌复查一次。

和 v2 的区别：v2 只跑一遍；v3 跑完主流程后，把结果为"无法查询"的车牌
再各查一次，成功的就用新结果替换，仍然查不到的保持"无法查询"。
"""
import csv
import sys
from pathlib import Path

import batch_query_v2 as base
from playwright.sync_api import sync_playwright


def write_all(out, csv_path, results):
    """用最终结果覆盖写 CSV 和 xlsx。"""
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["车牌号", "排放阶段"])
        for plate, stage in results:
            writer.writerow([plate, stage])
    try:
        base.save_xlsx(out, results)
    except Exception as error:
        print(f"写 xlsx 失败（CSV 已保存完整）: {error}")


def main():
    if len(sys.argv) < 2:
        print("用法: python batch_query_v3.py 车牌表.txt [输出.xlsx]")
        return
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else "查询结果.xlsx"
    plates = base.read_plates(src)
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
            # ===== 第一阶段：全部查一遍 =====
            for i, plate in enumerate(plates, 1):
                print(f"[{i}/{len(plates)}] {plate}", flush=True)
                try:
                    stage = base.query_one(page, plate)
                except Exception as error:
                    stage = f"异常: {error}"
                print(f"  -> {stage}", flush=True)
                results.append((plate, stage))
                with csv_path.open("a", encoding="utf-8-sig", newline="") as f:
                    csv.writer(f).writerow([plate, stage])

            # ===== 第二阶段：对没拿到有效结果的车牌再查一次 =====
            def needs_retry(stage):
                return stage == "无法查询" or stage == "查询失败" or stage.startswith("异常")

            retry_idx = [i for i, (_, stage) in enumerate(results) if needs_retry(stage)]
            if retry_idx:
                print(f"\n=== 复查阶段：{len(retry_idx)} 个没拿到有效结果的车牌，各再查一次 ===", flush=True)
                for n, idx in enumerate(retry_idx, 1):
                    plate = results[idx][0]
                    print(f"[复查 {n}/{len(retry_idx)}] {plate}", flush=True)
                    try:
                        stage = base.query_one(page, plate)
                    except Exception as error:
                        stage = f"异常: {error}"
                    print(f"  -> {stage}", flush=True)
                    results[idx] = (plate, stage)
            else:
                print("\n所有车牌都拿到了有效结果，跳过复查。")
        finally:
            browser.close()

    write_all(out, csv_path, results)
    print(f"完成：{len(results)} 条，结果已写入 {out}（CSV 备份 {csv_path}）")


if __name__ == "__main__":
    main()

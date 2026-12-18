"""自动看护批量查询：运行 batch_http，停下来或崩溃后自动等待并重启，直到全部完成。

用法：
    python batch_watch.py 输入.xlsx 输出.xlsx [batch_http 的其它参数...]

行为：
  - 每一轮的子进程退出后读断点：只要还有没完成的行（未处理或待核对），等待后自动重启续跑；
  - 本轮有进展 → 等 --base-wait 秒（默认 20）再续；
  - 本轮没进展（例如官网异常、连续无法确认被拦停）→ 等待翻倍，最长 --max-wait 秒（默认 1800）；
  - 连续 --max-stalled 轮（默认 12）没进展 → 停止看护并提示人工检查；
  - 全部完成（没有未处理、也没有待核对）→ 自动退出；
  - 配置/数据错误（batch_http 退出码 2）→ 不自动重启，直接报出。

batch_http 自身的保护仍然生效：5xx/超时自动重试 2 次、连续 25 行“站点响应无法确认”自动停。
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

from batch_http import ENTRY_URL
from checkpoint import Checkpoint
from controller import application_state
from workflow import load_fingerprinted_rows


def read_progress(source: Path) -> tuple[int, int, int, int]:
    """读断点，返回 (总行数, 已完成, 待核对, 未处理)。"""
    digest, rows = load_fingerprinted_rows(source)
    db = Checkpoint(application_state(), digest, ENTRY_URL)
    try:
        finished = db.load()
        pending = db.pending()
    finally:
        db.close()
    total = len(rows)
    return total, len(finished), len(pending), total - len(finished) - len(pending)


def night_wait(now=None) -> float:
    """官网夜间停止服务时段（晚 8 点至早 7 点）返回距离早上 7 点还要等多少秒；否则返回 0。"""
    now = now or time.localtime()
    minutes_now = now.tm_hour * 60 + now.tm_min
    if 20 * 60 <= minutes_now or minutes_now < 7 * 60:
        target = 7 * 60
        if minutes_now >= 20 * 60:
            target += 24 * 60
        return max(0.0, (target - minutes_now) * 60 - now.tm_sec + 60)
    return 0.0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="自动看护 batch_http：停止/崩溃后自动重启，直到跑完")
    parser.add_argument("source", help="输入 Excel")
    parser.add_argument("dest", help="输出 Excel 路径")
    parser.add_argument("--base-wait", type=float, default=20.0,
                        help="有进展后等待多少秒再重启（默认 20）")
    parser.add_argument("--max-wait", type=float, default=1800.0,
                        help="无进展时等待的上限秒数（默认 1800）")
    parser.add_argument("--max-stalled", type=int, default=12,
                        help="连续多少轮无进展后停止看护（默认 12；0 表示不停止）")
    args, extra = parser.parse_known_args(argv)
    script = Path(__file__).resolve().with_name("batch_http.py")
    source, dest = Path(args.source), Path(args.dest)
    if not script.is_file():
        print("找不到同目录下的 batch_http.py", flush=True)
        return 2

    stalled = 0
    base_wait = max(1.0, float(args.base_wait))
    wait = base_wait
    try:
        while True:
            try:
                total, finished, pending, untouched = read_progress(source)
            except Exception as error:
                print(f"读取断点失败：{type(error).__name__}: {error}", flush=True)
                return 2
            if pending == 0 and untouched == 0:
                print(f"全部完成：共 {total} 行，已完成 {finished}。", flush=True)
                return 0
            night = night_wait()
            if night > 0:
                print(f"[{time.strftime('%H:%M:%S')}] 官网夜间不提供服务（晚8点至早7点），"
                      f"等待到 07:00 再继续（约 {night / 3600:.1f} 小时）。", flush=True)
                time.sleep(night)
                continue
            print(f"\n[{time.strftime('%H:%M:%S')}] 启动批量查询"
                  f"（已完成 {finished}/{total}，待核对 {pending}，未处理 {untouched}）", flush=True)
            command = [sys.executable, "-u", str(script), str(source), str(dest), *extra]
            code = subprocess.call(command)
            try:
                total, finished2, pending2, untouched2 = read_progress(source)
            except Exception as error:
                print(f"读取断点失败：{type(error).__name__}: {error}", flush=True)
                return 2
            if pending2 == 0 and untouched2 == 0:
                print(f"全部完成：共 {total} 行，已完成 {finished2}。", flush=True)
                return 0
            if code == 2:
                print("批量程序报告配置/数据错误（退出码 2），不自动重启。", flush=True)
                return 2
            if finished2 > finished:
                stalled = 0
                wait = base_wait
                print(f"本轮有进展（{finished} → {finished2}），{wait:g} 秒后自动续跑。", flush=True)
            else:
                stalled += 1
                wait = min(max(float(args.max_wait), base_wait), max(wait * 2, base_wait))
                print(f"本轮无进展（已完成仍为 {finished2}，待核对 {pending2}），"
                      f"{wait:g} 秒后重试（连续无进展 {stalled}/{args.max_stalled}）。", flush=True)
                if args.max_stalled > 0 and stalled >= args.max_stalled:
                    print("连续多轮无进展，停止看护；请检查官网/网络后手动重跑。", flush=True)
                    return 1
            time.sleep(wait)
    except KeyboardInterrupt:
        print("\n已中断。", flush=True)
        return 130


if __name__ == "__main__":
    sys.exit(main())

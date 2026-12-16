"""命令行批量查询（HTTP 版，不使用浏览器）。

流程与桌面版的自动流程一致，只是把浏览器换成直接的 HTTP 请求：
  1. GET  /ve/kaptcha.jpg   —— 取验证码图，并拿到 JSESSIONID 会话
  2. Qwen 识别验证码（沿用 captcha_solver：3 次采样投票 + 程序自算答案）
  3. POST /ve/vin/index     —— 提交 vin / fdjh / vaild（带同一个会话）
  4. 302 跳转到随车清单结果页 —— 用 vehicle_parser 解析字段
  5. 写本机断点（SQLite）与 <输出名>-进行中.xlsx，自动下一行

用法：
    python batch_http.py 输入.xlsx [输出.xlsx] [--interval 1.5] [--config captcha_config.json]

要点：
  - 必须带浏览器 User-Agent（用 Python 默认 UA 会被站点直接 403）；
  - 验证码答案绑定在 JSESSIONID 会话里：取验证码和提交必须用同一个会话；
  - 每次查询尝试之间至少间隔 --interval 秒（默认 1.5），避免触发限流；
  - 站点回 401/403/407/429 时立即停止，不重试；
  - 验证码错误或识别失败时重新取一张验证码再试，最多 max_attempts 次；
  - 断点与桌面版共用（同一原表 + 同一查询入口可互相续跑）。
"""
from __future__ import annotations

import argparse
import http.cookiejar
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path

from browser_policy import BrowserSessionError, origin
from captcha_config import CaptchaConfig, CaptchaConfigError, load_config
from captcha_solver import CaptchaError, make_solver
from checkpoint import Checkpoint
from controller import application_state
from operation_errors import Issue, OperationError
from vehicle_data import parse_response, row_result, write_results
from workflow import (FINAL, PENDING, check_records, issue_for_record, key_for,
                      load_fingerprinted_rows, outcome, row_error, safe_target, validate_paths)

ENTRY_URL = "https://info.vecc.org.cn/ve/vin/index"
KAPTCHA_URL = "https://info.vecc.org.cn/ve/kaptcha.jpg"
TRUSTED_HOSTS = frozenset({"info.vecc.org.cn", "xxgk.vecc.org.cn"})
USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
REQUEST_TIMEOUT = 30
REDIRECT_LIMIT = 4
BLOCK_STATUS = frozenset({401, 403, 407, 429})
REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
DEFAULT_INTERVAL = 1.5
MAX_PER_SECOND = 10.0
STATUS_LABELS = {
    "matched": "已匹配", "not_found": "无法查询", "query_error": "查询错误",
    "invalid": "查询错误", "skipped": "人工跳过",
    "captcha_error": "验证码未通过（待重试）", "mismatch": "待核验", "unknown": "待核对",
}


class SiteBlocked(RuntimeError):
    """站点拒绝访问或限流（HTTP 401/403/407/429）；必须停止，不要重试。"""


class SiteUnavailable(RuntimeError):
    """网络异常、超时或跳到了未批准的地址；停止当前批次并保留进度。"""


def _trusted(url: str) -> bool:
    """只允许访问两个官方 HTTPS 站点。"""
    try:
        scheme, host, _ = origin(url)
    except BrowserSessionError:
        return False
    return scheme == "https" and host in TRUSTED_HOSTS


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """不自动跟随跳转：由 SiteClient 逐跳检查地址后再走，防止被带到未批准站点。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SiteClient:
    """官方查询表单的最小 HTTP 客户端：会话、验证码、提交与受控跳转。"""

    def __init__(self, entry_url: str = ENTRY_URL, kaptcha_url: str = KAPTCHA_URL, *,
                 allowed=_trusted, timeout: float = REQUEST_TIMEOUT,
                 min_interval: float = DEFAULT_INTERVAL,
                 max_per_second: float = 10.0):
        self.entry_url, self.kaptcha_url = entry_url, kaptcha_url
        self._allowed, self._timeout = allowed, timeout
        self._min_interval = max(0.0, float(min_interval))
        self._max_per_second = max(0.0, float(max_per_second))
        self._last_pace = 0.0
        self._submit_times = deque()
        # 同一个 CookieJar 保证取验证码与提交使用同一个 JSESSIONID 会话。
        self._jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self._jar),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            _NoRedirect())

    def pace(self) -> None:
        """节流：两次查询尝试之间至少间隔 min_interval 秒（第一次不等待）。"""
        if self._min_interval <= 0:
            return
        wait = self._min_interval - (time.monotonic() - self._last_pace)
        if wait > 0:
            time.sleep(wait)
        self._last_pace = time.monotonic()

    def set_interval(self, value: float) -> None:
        """调整查询尝试之间的最小间隔（秒）。"""
        self._min_interval = max(0.0, float(value))

    def set_max_per_second(self, value: float) -> None:
        """调整每秒最多提交多少次查询（滑动窗口上限，0 表示不限）。"""
        self._max_per_second = max(0.0, float(value))

    def _await_query_slot(self) -> None:
        """每秒最多 max_per_second 次查询提交；超过就等到滑动窗口有空位。"""
        limit = self._max_per_second
        if limit <= 0:
            return
        now = time.monotonic()
        while self._submit_times and now - self._submit_times[0] >= 1.0:
            self._submit_times.popleft()
        if len(self._submit_times) >= max(1, int(limit)):
            wait = 1.0 - (now - self._submit_times[0]) + 0.01
            if wait > 0:
                time.sleep(wait)
            now = time.monotonic()
            while self._submit_times and now - self._submit_times[0] >= 1.0:
                self._submit_times.popleft()
        self._submit_times.append(time.monotonic())

    def _request(self, url: str, form: bytes | None = None):
        """发一次请求；3xx 交给调用方处理；401/403/407/429 直接判定为被拒绝。"""
        if not self._allowed(url):
            raise SiteUnavailable("跳转到了未批准的地址，已停止。")
        headers = {"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9"}
        if form is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Referer"] = self.entry_url
        request = urllib.request.Request(url, data=form, headers=headers)
        try:
            response = self._opener.open(request, timeout=self._timeout)
            return response.status, response.headers, response.read()
        except urllib.error.HTTPError as error:
            code, headers = error.code, error.headers
            try:
                if code in BLOCK_STATUS:
                    raise SiteBlocked(f"站点拒绝访问或限流（HTTP {code}），已停止。") from None
                if code in REDIRECT_STATUS:
                    return code, headers, b""
                raise SiteUnavailable(f"官网返回 HTTP {code}，已停止。") from None
            finally:
                error.close()
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise SiteUnavailable(f"官网连接失败：{type(error).__name__}") from None

    def fetch_captcha(self) -> bytes:
        """取一张新验证码（同时下发/沿用 JSESSIONID 会话）。"""
        status, _, body = self._request(self.kaptcha_url)
        if status != 200 or not body or len(body) > 200_000:
            raise SiteUnavailable("没有取到验证码图片。")
        if body[:3] != b"\xff\xd8\xff" and body[:4] != b"\x89PNG":
            raise SiteUnavailable("返回的不是验证码图片。")
        return body

    def submit(self, vin: str, suffix: str, answer: str) -> str:
        """提交一次查询并跟随受控跳转，返回结果页 HTML。"""
        self._await_query_slot()
        form = urllib.parse.urlencode({"vin": vin, "fdjh": suffix, "vaild": answer}).encode("utf-8")
        status, headers, body = self._request(self.entry_url, form)
        hops = 0
        while status in REDIRECT_STATUS:
            location = headers.get("Location")
            if not location or hops >= REDIRECT_LIMIT:
                raise SiteUnavailable("结果跳转异常，已停止。")
            status, headers, body = self._request(urllib.parse.urljoin(self.entry_url, location))
            hops += 1
        if status != 200:
            raise SiteUnavailable(f"官网返回 HTTP {status}，已停止。")
        return body.decode("utf-8", "replace")


def query_one(client: SiteClient, row: dict, config: CaptchaConfig, solve) -> dict:
    """查询一行：验证码错误或识别失败时重新取码重试，最多 max_attempts 次。

    返回结果字典（FINAL 或 PENDING 状态）；站点拒绝/网络异常由 SiteBlocked/SiteUnavailable 抛出。
    """
    vin, engine = key_for(row)
    suffix = engine[-6:]
    for _attempt in range(1, max(1, int(config.max_attempts)) + 1):
        client.pace()
        try:
            image = client.fetch_captcha()
            answer = solve(image)
        except CaptchaError:
            continue
        html = client.submit(vin, suffix, answer)
        response = parse_response(html, vin)
        status = response["status"]
        if status == "captcha_error":
            continue
        if status == "not_found":
            return outcome("not_found", "站点明确返回没有匹配记录")
        if status == "matched":
            if response.get("fields", {}).get("vehicle_vin") != vin:
                return row_error("vin_mismatch")
            if row_result(row, response)[-2] != "已匹配":
                return row_error("field_conflict")
            return response
        if status in {"query_error", "invalid"}:
            return row_error(response.get("reason_code") or "site_input_error")
        # mismatch / unknown：不自动重复提交，登记为待核对
        return {**outcome(status, response.get("reason") or "官网返回无法确认，请人工核对"), "stage": "checking"}
    return {**outcome("captcha_error", "验证码多次未通过，本行未完成"), "stage": "ready"}


def run_batch(source: Path, dest: Path, home: Path, *, config: CaptchaConfig | None = None,
              solver=None, client: SiteClient | None = None, interval: float | None = None,
              max_per_second: float | None = None,
              should_stop=lambda: False, printer=print) -> Path:
    """执行批量查询，返回导出的结果路径。

    每完成一行立即写断点与进度快照；遇到站点拒绝/网络异常会停止并保留进度；
    已完成的行下次（同一原表）会自动跳过。

    interval 控制两次查询尝试的最小间隔（秒）；max_per_second 控制每秒最多提交多少次查询。
    """
    validate_paths(source, dest)
    config = config or load_config()
    solve = solver or make_solver(config)
    if client is None:
        client = SiteClient(min_interval=DEFAULT_INTERVAL if interval is None else interval,
                            max_per_second=MAX_PER_SECOND if max_per_second is None else max_per_second)
    else:
        if interval is not None:
            client.set_interval(interval)
        if max_per_second is not None:
            client.set_max_per_second(max_per_second)
    digest, rows = load_fingerprinted_rows(source)
    db = Checkpoint(home, digest, ENTRY_URL)
    partial_path = dest.with_name(f"{dest.stem}-进行中{dest.suffix}")
    last_partial = 0.0
    exported = False

    def write_partial(force: bool = False) -> None:
        nonlocal last_partial
        if not force and time.monotonic() - last_partial < max(0.0, config.partial_export_interval_seconds):
            return
        try:
            write_results(partial_path, rows, results | pending, replace=True)
            last_partial = time.monotonic()
        except (OSError, ValueError):
            pass

    try:
        results = db.load()
        pending = db.pending()
        check_records(results, len(rows), FINAL)
        check_records(pending, len(rows), PENDING)
        if set(results) & set(pending):
            raise OperationError(Issue.CHECKPOINT_CONTENT)
        cache = {key_for(rows[i]): value for i, value in results.items() if value["status"] == "matched"}
        printer(f"共 {len(rows)} 条，已完成 {len(results)} 条（断点续跑）")
        stop_reason = ""
        for index, row in enumerate(rows):
            if index in results:
                continue
            if should_stop():
                stop_reason = "已按要求停止"
                break
            issue = issue_for_record(row)
            if issue:
                db.put(index, row_error(issue))
                results[index] = row_error(issue)
                write_partial(force=True)
                continue
            vin, engine = key_for(row)
            cached = cache.get((vin, engine))
            if cached is not None:
                result = cached if row_result(row, cached)[-2] == "已匹配" else row_error("field_conflict")
            else:
                try:
                    result = query_one(client, row, config, solve)
                except (SiteBlocked, SiteUnavailable) as error:
                    stop_reason = str(error)
                    break
            if result["status"] in FINAL:
                db.put(index, result)
                results[index] = result
                if result["status"] == "matched":
                    cache[(vin, engine)] = result
            else:
                db.put_pending(index, result)
                pending[index] = result
            label = STATUS_LABELS.get(result["status"], result["status"])
            printer(f"[{index + 1}/{len(rows)}] VIN 尾号 {vin[-4:]} -> {label}")
            write_partial()
            if should_stop():
                stop_reason = "已按要求停止"
                break
        write_partial(force=True)
        if stop_reason:
            printer(f"已停止：{stop_reason}")
            printer(f"断点已保存，重新运行同一命令即可续跑；当前进度已写入 {partial_path.name}")
        path = safe_target(dest)
        write_results(path, rows, results | pending)
        if not stop_reason and not pending:
            try:
                partial_path.unlink(missing_ok=True)
            except OSError:
                pass
        exported = True
        return path
    finally:
        if not exported:
            try:
                write_partial(force=True)
            except Exception:
                pass
        db.close()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="按 Excel 批量查询车辆排放信息（直接 HTTP 调用，不需要浏览器）")
    parser.add_argument("source", help="输入 Excel（与原桌面工具相同格式：车牌号、VIN、发动机号）")
    parser.add_argument("dest", nargs="?", help="输出 Excel 路径（默认：<输入名>-查询结果.xlsx）")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL,
                        help=f"两次查询尝试的最小间隔秒数（默认 {DEFAULT_INTERVAL}）")
    parser.add_argument("--max-per-second", type=float, default=MAX_PER_SECOND,
                        help=f"每秒最多提交多少次查询（默认 {MAX_PER_SECOND:g}，0 表示不限）")
    parser.add_argument("--config", help="captcha_config.json 路径（默认读取程序目录下的配置）")
    parser.add_argument("--home", help=r"断点目录（默认 %%LOCALAPPDATA%%\VehicleQueryDesk\progress）")
    args = parser.parse_args(argv)
    source = Path(args.source)
    dest = Path(args.dest) if args.dest else source.with_name(source.stem + "-查询结果.xlsx")
    home = Path(args.home) if args.home else application_state()
    try:
        config = load_config(Path(args.config)) if args.config else load_config()
    except CaptchaConfigError as error:
        print("配置错误：", error)
        return 2
    try:
        path = run_batch(source, dest, home, config=config, interval=args.interval,
                         max_per_second=args.max_per_second)
    except OperationError as error:
        print("错误：", error.issue.value)
        return 2
    print("结果已写入：", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

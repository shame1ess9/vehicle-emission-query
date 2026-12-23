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
from concurrent.futures import CancelledError, ThreadPoolExecutor, as_completed
import http.cookiejar
import re
import ssl
import sys
import threading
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
from vehicle_parser import is_no_data_text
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
DEFAULT_WORKERS = 3
DEFAULT_BATCH_SIZE = 10
DEFAULT_BATCH_PAUSE = 3.0
DEFAULT_TRANSIENT_RETRIES = 2
DEFAULT_TRANSIENT_WAIT = 30.0
UNKNOWN_STREAK_LIMIT = 25  # 连续这么多行“站点响应无法确认”就视为官网异常并停止
STATUS_LABELS = {
    "matched": "已匹配", "not_found": "无法查询", "query_error": "查询错误",
    "invalid": "查询错误", "skipped": "人工跳过",
    "captcha_error": "验证码未通过（待重试）", "mismatch": "待核验", "unknown": "待核对",
}


class SiteBlocked(RuntimeError):
    """站点拒绝访问或限流（HTTP 401/403/407/429）；必须停止，不要重试。"""


class SiteUnavailable(RuntimeError):
    """网络异常、超时或跳到了未批准的地址；停止当前批次并保留进度。"""


class SiteClosed(SiteUnavailable):
    """官网在夜间（晚 8 点至早 7 点）不提供数据查询服务；遇到就停下，等白天再跑。"""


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


class _RateGate:
    """线程安全的滑动窗口限速：一秒内最多 permit 次查询提交。

    所有并行 worker 共享同一个实例，保证“每秒最多 N 次”是对整个进程生效的全局上限，
    而不是每个 worker 各算各的。
    """

    def __init__(self, per_second: float):
        self._per_second = max(0.0, float(per_second))
        self._times = deque()
        self._lock = threading.Lock()

    def set_per_second(self, value: float) -> None:
        self._per_second = max(0.0, float(value))

    def acquire(self) -> None:
        if self._per_second <= 0:
            return
        while True:
            with self._lock:
                now = time.monotonic()
                while self._times and now - self._times[0] >= 1.0:
                    self._times.popleft()
                if len(self._times) < max(1, int(self._per_second)):
                    self._times.append(now)
                    return
                wait = 1.0 - (now - self._times[0]) + 0.01
            time.sleep(max(0.0, wait))


class SiteClient:
    """官方查询表单的最小 HTTP 客户端：会话、验证码、提交与受控跳转。"""

    def __init__(self, entry_url: str = ENTRY_URL, kaptcha_url: str = KAPTCHA_URL, *,
                 allowed=_trusted, timeout: float = REQUEST_TIMEOUT,
                 min_interval: float = DEFAULT_INTERVAL,
                 max_per_second: float = 10.0, rate_gate: "_RateGate | None" = None):
        self.entry_url, self.kaptcha_url = entry_url, kaptcha_url
        self._allowed, self._timeout = allowed, timeout
        self._min_interval = max(0.0, float(min_interval))
        self._max_per_second = max(0.0, float(max_per_second))
        # 全局提交限速器：同一个 run_batch 的并行 worker 共享它。
        self._gate = rate_gate if rate_gate is not None else _RateGate(max_per_second)
        self._last_pace = 0.0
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
        self._gate.set_per_second(value)

    def clone(self) -> "SiteClient":
        """新建一个独立会话（独立 CookieJar）的同类客户端，供并行批次里的每辆车使用。

        新客户端共享同一个全局限速器（_gate），所以并行时每秒提交总数仍受 max_per_second 约束。
        """
        return SiteClient(self.entry_url, self.kaptcha_url, allowed=self._allowed,
                          timeout=self._timeout, min_interval=self._min_interval,
                          max_per_second=self._max_per_second, rate_gate=self._gate)

    def _await_query_slot(self) -> None:
        """等待全局每秒提交上限出现空位（所有并行 worker 共享）。"""
        self._gate.acquire()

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
        url = self.entry_url
        key_url = None
        status, headers, body = self._request(url, form)
        hops = 0
        while status in REDIRECT_STATUS:
            location = headers.get("Location")
            if not location or hops >= REDIRECT_LIMIT:
                raise SiteUnavailable("结果跳转异常，已停止。")
            url = urllib.parse.urljoin(url, location)
            if key_url is None and "VinXxgkTmp.jsp" in url:
                key_url = url
            status, headers, body = self._request(url)
            hops += 1
        if status != 200:
            raise SiteUnavailable(f"官网返回 HTTP {status}，已停止。")
        text = body.decode("utf-8", "replace")
        # 官网的 443 端口有时把带 key 的地址再跳到 /HJ1350/… 的单页空壳（数据由 JS 加载）。
        # 这时改请求“带 key 的地址”在 :8090 端口上的同一路径，就能拿到真正的清单页。
        if self._is_spa_shell(text):
            alt = self._xxgk_8090(key_url or url)
            if alt is not None:
                status2, headers2, body2 = self._request(alt)
                if status2 == 200:
                    text = body2.decode("utf-8", "replace")
        return text

    @staticmethod
    def _is_spa_shell(text: str) -> bool:
        """是否是新版“随车清单网页”单页空壳（而不是含数据的旧版清单页）。"""
        return "随车清单网页" in text or "/HJ1350/" in text

    @staticmethod
    def _xxgk_8090(url: str) -> str | None:
        """把 xxgk.vecc.org.cn 的地址换到同路径的 :8090 端口（新版清单页所在）。"""
        parts = urllib.parse.urlsplit(url)
        if parts.hostname != "xxgk.vecc.org.cn" or (parts.port or 443) == 8090:
            return None
        return urllib.parse.urlunsplit(
            (parts.scheme, "xxgk.vecc.org.cn:8090", parts.path, parts.query, ""))


_ALERT_RE = re.compile(r"alert\s*\(\s*(['\"])(.*?)\1\s*\)", re.S)


def _decode_alert(raw: str) -> str:
    """把站点脚本里的 \\uXXXX 转义还原成可读文字。"""
    if "\\u" not in raw and "\\x" not in raw:
        return raw
    try:
        return raw.encode("latin-1", "backslashreplace").decode("unicode_escape")
    except (UnicodeError, ValueError):
        return raw


def alert_text(html: str) -> str:
    """从返回页的 <script>alert('...')</script> 取站点提示；没有提示返回空串。"""
    match = _ALERT_RE.search(html or "")
    if not match:
        return ""
    return _decode_alert(match.group(2)).strip()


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
        alert = alert_text(html)
        if alert:
            # 站点的提示（“验证码错误！”“车辆未信息公开！”）写在页面脚本里，
            # 可见文本解析会跳过 <script>，所以这里单独判定。
            if "不提供数据查询服务" in alert or ("晚8点" in alert and "早7点" in alert):
                # 官网有服务时间：晚 8 点到早 7 点不提供查询。遇到就停，不要再白跑。
                raise SiteClosed("官网夜间不提供服务（晚8点至早7点），已停止；每天 7 点后再继续。")
            if "验证码" in alert:
                if any(word in alert for word in ("错误", "不正确", "有误", "不一致", "失效", "过期")):
                    continue  # 验证码错误：重新取一张验证码再试
                return {**outcome("unknown", "站点提示无法确认，请人工核对"), "stage": "checking"}
            if is_no_data_text(alert):
                return outcome("not_found", "站点明确返回没有匹配记录")
            if "发动机编号" in alert and ("不符" in alert or "不一致" in alert):
                # 站点的确定答复：发动机编号与公开信息不符。不是临时故障，记为“无法查询”，
                # 避免每次重跑都重复消耗识别。
                return {**outcome("not_found", "站点提示：发动机编号与信息公开不符"),
                        "reason_code": "engine_mismatch"}
            # 站点返回了认不出的提示：这种可能是官网临时异常，不能当成“查无此车”。
            # 先留在待核对，下次重跑时再试。
            return {**outcome("unknown", "站点提示无法确认，请人工核对"), "stage": "checking"}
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
        if status == "mismatch":
            return row_error("site_mismatch")
        # unknown：站点返回的不是可识别结果页。这可能是官网临时异常，不能当成“查无此车”，
        # 先留在待核对，下次重跑时再试。
        return {**outcome("unknown", "官网返回无法确认，请人工核对"), "stage": "checking"}
    return {**outcome("captcha_error", "验证码多次未通过，本行未完成"), "stage": "ready"}


def run_batch(source: Path, dest: Path, home: Path, *, config: CaptchaConfig | None = None,
              solver=None, client: SiteClient | None = None, interval: float | None = None,
              max_per_second: float | None = None, workers: int = 1, batch_size: int = 0,
              batch_pause: float = 0.0, transient_retries: int = DEFAULT_TRANSIENT_RETRIES,
              transient_wait: float = DEFAULT_TRANSIENT_WAIT,
              should_stop=lambda: False, printer=print) -> Path:
    """执行批量查询，返回导出的结果路径。

    每完成一行立即写断点与进度快照；遇到站点拒绝/网络异常会停止并保留进度；
    已完成的行下次（同一原表）会自动跳过。

    interval 控制两次查询尝试的最小间隔（秒）；max_per_second 控制每秒最多提交多少次查询；
    workers 是一批里并行查询的车辆数（每辆车使用独立会话与验证码）；batch_size 是每批行数
    （0 表示一批就是 workers 行）；batch_pause 是两批之间的停顿秒数；
    transient_retries/transient_wait 是官网暂时不可用（5xx/超时/断网）时自动等待重试的次数与秒数。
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
        processed = 0
        unknown_streak = 0
        batches = 0
        worker_count = max(1, int(workers))
        batch_limit = int(batch_size) if batch_size and int(batch_size) > 0 else worker_count
        # 断点续跑顺序：先查从没查过的行（从断点处接着往下），把之前没有结论的“待核对”行
        # 放到最后再重试，避免每次重跑都先从头重试很早的待核对行、看起来像从头再来。
        untouched = [index for index in range(len(rows)) if index not in results and index not in pending]
        remaining = untouched + sorted(pending)

        def record(index: int, result: dict) -> None:
            """在主线程记录一行结果：写断点、更新内存、写进度快照。"""
            nonlocal processed, unknown_streak
            vin, engine = key_for(rows[index])
            if result["status"] in FINAL:
                db.put(index, result)
                results[index] = result
                if result["status"] == "matched":
                    cache[(vin, engine)] = result
            else:
                db.put_pending(index, result)
                pending[index] = result
            # 连续“无法确认”计数：用于识别官网异常时段，避免整夜把异常当结果。
            unknown_streak = unknown_streak + 1 if result["status"] == "unknown" else 0
            label = STATUS_LABELS.get(result["status"], result["status"])
            printer(f"[{index + 1}/{len(rows)}] VIN 尾号 {vin[-4:]} -> {label}")
            write_partial()
            processed += 1

        try:
            for start in range(0, len(remaining), batch_limit):
                if should_stop():
                    stop_reason = "已按要求停止"
                    break
                batch = remaining[start:start + batch_limit]
                to_query = []
                for index in batch:
                    issue = issue_for_record(rows[index])
                    if issue:
                        record(index, row_error(issue))
                        continue
                    vin, engine = key_for(rows[index])
                    cached = cache.get((vin, engine))
                    if cached is not None:
                        record(index, cached if row_result(rows[index], cached)[-2] == "已匹配"
                               else row_error("field_conflict"))
                        continue
                    to_query.append(index)
                if should_stop():
                    stop_reason = "已按要求停止"
                    break
                query_queue = list(to_query)
                retries_left = max(0, int(transient_retries))
                while query_queue and not stop_reason:
                    failed = []
                    transient_reason = ""
                    if worker_count <= 1:
                        for position, index in enumerate(query_queue):
                            if should_stop():
                                stop_reason = "已按要求停止"
                                break
                            try:
                                record(index, query_one(client, rows[index], config, solve))
                            except SiteClosed as error:
                                stop_reason = str(error)
                                break
                            except SiteBlocked as error:
                                stop_reason = str(error)
                                break
                            except SiteUnavailable as error:
                                # 官网暂时不可用（超时/5xx/断网）：这一行和后面还没试的行一起等会儿重试。
                                transient_reason = str(error)
                                failed = query_queue[position:]
                                break
                            except Exception as error:
                                # 单行出现意外错误不能拖垮整批：记为待核对后继续。
                                printer(f"[{index + 1}/{len(rows)}] 查询异常（{type(error).__name__}），标记待核对")
                                record(index, {**outcome("unknown", "查询过程中出现异常，请人工核对"), "stage": "checking"})
                    else:
                        # 并行：这一批每辆车用独立客户端（独立 CookieJar 会话 + 独立验证码）。
                        with ThreadPoolExecutor(max_workers=worker_count) as executor:
                            future_map = {
                                executor.submit(query_one, client.clone(), rows[index], config, solve): index
                                for index in query_queue
                            }
                            for future in as_completed(future_map):
                                index = future_map[future]
                                try:
                                    result = future.result()
                                except CancelledError:
                                    continue  # 因限流已经停止，被取消的排队任务直接跳过
                                except SiteClosed as error:
                                    if not stop_reason:
                                        stop_reason = str(error)
                                        for pending_future in future_map:
                                            pending_future.cancel()
                                    continue
                                except SiteBlocked as error:
                                    if not stop_reason:
                                        stop_reason = str(error)
                                        for pending_future in future_map:
                                            pending_future.cancel()
                                    continue
                                except SiteUnavailable as error:
                                    transient_reason = str(error)
                                    failed.append(index)
                                    continue
                                except Exception as error:
                                    # 单行出现意外错误不能拖垮整批：记为待核对后继续。
                                    printer(f"[{index + 1}/{len(rows)}] 查询异常（{type(error).__name__}），标记待核对")
                                    record(index, {**outcome("unknown", "查询过程中出现异常，请人工核对"), "stage": "checking"})
                                    continue
                                record(index, result)
                    if stop_reason or not failed:
                        break
                    if retries_left <= 0:
                        stop_reason = transient_reason or "官网暂时不可用，已停止。"
                        break
                    retries_left -= 1
                    printer(f"暂时性错误（{transient_reason}），等待 {transient_wait:g} 秒后重试 {len(failed)} 行…")
                    time.sleep(max(0.0, float(transient_wait)))
                    query_queue = failed
                batches += 1
                write_partial(force=True)
                printer(f"—— 第 {batches} 批完成（本次已处理 {processed} 条）——")
                if not stop_reason and unknown_streak >= UNKNOWN_STREAK_LIMIT:
                    # 连续一大片都是“站点响应无法确认”，多半是官网临时异常（提示页/异常页面）。
                    # 停住提醒人工核对，避免整夜把异常当成正常结果跑下去。
                    stop_reason = (f"连续 {unknown_streak} 行站点响应无法确认，疑似官网异常，"
                                   "已停止（请先核对再重跑）。")
                if stop_reason:
                    break
                if batch_pause > 0:
                    printer(f"等待 {batch_pause:g} 秒后继续下一批…")
                    time.sleep(batch_pause)
        except KeyboardInterrupt:
            stop_reason = "已中断（Ctrl+C）"
        write_partial(force=True)
        complete = (not stop_reason) and (not pending)
        if complete:
            path = safe_target(dest)
            write_results(path, rows, results | pending)
            try:
                partial_path.unlink(missing_ok=True)
            except OSError:
                pass
            printer(f"全部完成，结果已写入：{path}")
        else:
            # 被中断（网络/限流/夜间/手动）或还有待核对时，不另外生成“查询结果-N.xlsx”，
            # 只保留同一个“进行中”快照文件；断点在 SQLite 里，照常可续跑/重试。
            path = partial_path
            if stop_reason:
                printer(f"已停止：{stop_reason}")
            else:
                printer(f"本轮结束：仍有 {len(pending)} 行待核对（下次重跑会自动重试）")
            printer(f"断点已保存，重新运行同一命令即可续跑；当前进度在 {partial_path.name}（不会每次生成新文件）")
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
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help=f"一批里并行查询的车辆数（默认 {DEFAULT_WORKERS}；1 为逐行串行）")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE,
                        help=f"每批行数（默认 {DEFAULT_BATCH_SIZE}；0 表示一批就是 workers 行）")
    parser.add_argument("--batch-pause", type=float, default=DEFAULT_BATCH_PAUSE,
                        help=f"两批之间的停顿秒数（默认 {DEFAULT_BATCH_PAUSE:g}）")
    parser.add_argument("--retry-transient", type=int, default=DEFAULT_TRANSIENT_RETRIES,
                        help=f"官网暂时不可用（5xx/超时/断网）时自动等待重试的次数（默认 {DEFAULT_TRANSIENT_RETRIES}）")
    parser.add_argument("--retry-wait", type=float, default=DEFAULT_TRANSIENT_WAIT,
                        help=f"每次自动重试前等待的秒数（默认 {DEFAULT_TRANSIENT_WAIT:g}）")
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
                         max_per_second=args.max_per_second, workers=args.workers,
                         batch_size=args.batch_size, batch_pause=args.batch_pause,
                         transient_retries=args.retry_transient, transient_wait=args.retry_wait)
    except OperationError as error:
        print("错误：", error.issue.value)
        return 2
    print("结果已写入：", path)
    return 0


if __name__ == "__main__":
    sys.exit(main())

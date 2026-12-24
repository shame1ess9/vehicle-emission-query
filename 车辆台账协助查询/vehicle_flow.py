"""单车状态机：自动逐行查询（预填 → 识别验证码 → 提交 → 解析），断点与进度快照。

- 每完成一行立即写入本机断点（SQLite）；下次打开同一张原表会从断点继续。
- 每完成一行（按配置的间隔）写一份「<输出名>-进行中.xlsx」进度快照；
  程序崩溃或被终止时，也能直接看到已经跑过的行。
- 验证码识别失败或官网回「验证码错误」时，刷新查询表单换一张验证码再试，
  最多 max_attempts 次；其它错误（限流、网络、页面异常）一律停住，不自动重复提交。
"""
from __future__ import annotations

from collections import deque
from errno import ENOSPC
import re
from stat import S_ISREG
import time
from pathlib import Path
from typing import Callable

from captcha_config import CaptchaConfig, load_config
from captcha_solver import CaptchaError, make_solver
from checkpoint import Checkpoint, file_digest
from operation_errors import Issue, OperationError
from vehicle_data import row_result, load_rows, parse_response, write_results
from vehicle_schema import VIN_RE

FINAL = {"matched", "not_found", "query_error", "invalid", "skipped"}
PENDING = {"captcha_error", "mismatch", "unknown"}
ASCII_ENGINE = re.compile(r"[A-Za-z0-9]{6,}", re.ASCII)
EXPONENT_SHAPE = re.compile(r"[0-9]+[Ee][0-9]+", re.ASCII)
STORED_INPUT_ERRORS = {"formula_no_cache", "formula_cache_error", "excel_cell_error"}
ERROR_CODES = STORED_INPUT_ERRORS | {"vin_format", "engine_format", "vin_mismatch", "site_input_error", "field_conflict", "site_mismatch"}
ROW_LABELS = {
    "matched": "已匹配", "not_found": "无法查询", "query_error": "查询错误",
    "invalid": "查询错误", "skipped": "人工跳过",
}


def validate_paths(source: Path, destination: Path) -> None:
    """确认文件位置并拒绝覆盖；不改动输入或触及网络。"""
    if source.suffix.lower() != ".xlsx":
        raise OperationError(Issue.INPUT_FORMAT)
    if destination.suffix.lower() != ".xlsx":
        raise OperationError(Issue.OUTPUT_FORMAT)
    try:
        regular = S_ISREG(source.stat().st_mode)
    except FileNotFoundError:
        raise OperationError(Issue.INPUT_MISSING) from None
    except OSError:
        raise OperationError(Issue.INPUT_READ) from None
    if not regular:
        raise OperationError(Issue.INPUT_FORMAT)
    try:
        if source.resolve() == destination.resolve():
            raise OperationError(Issue.OUTPUT_SAME)
        if not destination.parent.is_dir() or destination.is_dir():
            raise OperationError(Issue.OUTPUT_FOLDER)
    except (OSError, RuntimeError) as exc:
        if isinstance(exc, OperationError):
            raise
        raise OperationError(Issue.OUTPUT_FOLDER) from None


def load_fingerprinted_rows(source: Path) -> tuple[str, list[dict]]:
    """与断点绑定的是内容，不是文件名；读取期间修改无旧结果复用。"""
    try:
        digest = file_digest(source)
        rows = load_rows(source)
        if digest != file_digest(source):
            raise OperationError(Issue.INPUT_CHANGED)
    except FileNotFoundError:
        raise OperationError(Issue.INPUT_MISSING) from None
    except OSError:
        raise OperationError(Issue.INPUT_READ) from None
    return digest, rows


def check_records(records: dict, count: int, statuses: set[str]) -> None:
    """断点损坏时停住，不把不完整结果当成已查或尝试重新提交。"""
    for index, record in records.items():
        status = record.get("status") if isinstance(record, dict) else None
        valid = (isinstance(index, int) and 0 <= index < count and isinstance(record, dict)
                 and isinstance(status, str) and status in statuses and isinstance(record.get("fields"), dict)
                 and isinstance(record.get("reason"), str))
        if not valid:
            raise OperationError(Issue.CHECKPOINT_CONTENT)


def outcome(status: str, reason: str) -> dict:
    return {"status": status, "reason": reason, "fields": {}}


def row_error(reason_code: str) -> dict:
    """只保存内部原因代码，不记录网页正文、异常文本或其他车辆字段。"""
    safe_code = reason_code if isinstance(reason_code, str) and reason_code in ERROR_CODES else "site_input_error"
    return {**outcome("query_error", "车辆查询错误；未采纳返回数据"), "reason_code": safe_code}


def key_for(row: dict) -> tuple[str, str]:
    # 复用需原始 VIN 和完整发动机号都一致，不能只碰巧后六位一样。
    return str(row.get("vehicle_vin", "") or ""), str(row.get("vehicle_engineno", "") or "")


def input_issue(vin: str, engine: str) -> str | None:
    """只接受可原样核对的编码；不转换、补数字、删除空格或猜测。"""
    if not VIN_RE.fullmatch(vin):
        return "vin_format"
    if not ASCII_ENGINE.fullmatch(engine) or EXPONENT_SHAPE.fullmatch(engine):
        return "engine_format"
    return None


def issue_for_record(row: dict) -> str | None:
    """无法读出关键列真实存储值时直接标记本行，不尝试任何替代号码。"""
    storage_issue = row.get("_input_error")
    if storage_issue:
        return storage_issue if isinstance(storage_issue, str) and storage_issue in STORED_INPUT_ERRORS else "excel_cell_error"
    return input_issue(*key_for(row))


def safe_target(base: Path) -> Path:
    """保留既有结果，重导出时使用新序号。write_results 另行拒绝覆盖。"""
    if not base.exists():
        return base
    for count in range(2, 100_002):
        candidate = base.with_name(f"{base.stem}-{count}{base.suffix}")
        if not candidate.exists():
            return candidate
    raise OperationError(Issue.OUTPUT_LIMIT)


class Workflow:
    """所有权：仅后台线程操作本类，UI 只收快照，不直接持有浏览器对象。"""

    def __init__(self, source: Path, dest: Path, url: str, home: Path, factory: Callable,
                 *, solver: Callable | None = None, config: CaptchaConfig | None = None,
                 notify: Callable[[], None] | None = None):
        validate_paths(source, dest)
        self.dest, self.url, self.factory = dest, url, factory
        # 验证码识别与重试参数；solver 可注入（测试用），默认走 Qwen 视觉接口。
        self.config = config or load_config()
        self.solver = solver or make_solver(self.config)
        self.notify = notify or (lambda: None)
        digest, self.rows = load_fingerprinted_rows(source)
        self.db = Checkpoint(home, digest, url)
        try:
            self.results = self.db.load()
            self.unresolved = self.db.pending()
            check_records(self.results, len(self.rows), FINAL)
            check_records(self.unresolved, len(self.rows), PENDING)
            if self.results.keys() & self.unresolved.keys():
                raise OperationError(Issue.CHECKPOINT_CONTENT)
        except Exception:
            self.db.close()
            raise
        self.cache, self.missing, self.errors = {}, 0, 0
        for i, value in self.results.items():
            self._index(i, value)
        self.pos, self.ticket, self.browser = 0, 0, None
        self.diagnostic_visible = False
        self.state, self.note = "paused", "进度已载入"
        self.recent = deque(maxlen=3)
        # 「进行中」进度快照：与最终输出同目录，名字与输出不同，不影响最终导出。
        self.partial_path = dest.with_name(f"{dest.stem}-进行中{dest.suffix}")
        self._partial_written = 0.0

    def _index(self, index: int, value: dict) -> None:
        if value["status"] == "matched":
            self.cache[key_for(self.rows[index])] = value
        if value["status"] == "not_found":
            self.missing += 1
        if value["status"] in {"query_error", "invalid"}:
            self.errors += 1

    def _notify(self) -> None:
        """把当前快照推给窗口（进度条、当前行提示）；由调用方注入，可为空操作。"""
        try:
            self.notify()
        except Exception:
            pass

    def _write_partial(self, force: bool = False) -> None:
        """写「进行中」进度快照，供程序崩溃/被终止后查看已跑过的行。

        按 partial_export_interval_seconds 节流；写失败不打断查询（断点仍在 SQLite）。
        """
        interval = max(0.0, float(self.config.partial_export_interval_seconds))
        now = time.monotonic()
        if not force and now - self._partial_written < interval:
            return
        try:
            write_results(self.partial_path, self.rows, self.results | self.unresolved, replace=True)
            self._partial_written = now
        except (OSError, ValueError):
            pass

    def _save(self, value: dict) -> None:
        self.db.put(self.pos, value)
        self.unresolved.pop(self.pos, None)
        self.results[self.pos] = value
        self._index(self.pos, value)
        self.recent.append(f"第 {self.pos + 1} 条：{ROW_LABELS[value['status']]}")
        self.pos += 1
        self._write_partial()
        self._notify()

    def advance(self, should_stop: Callable[[], bool] = lambda: False) -> None:
        """自动逐行查询：预填 → 识别验证码 → 提交 → 解析；完成一行自动进入下一行。"""
        while self.pos < len(self.rows) and not should_stop():
            if self.pos in self.results:
                self.pos += 1
                continue
            vin, engine = key_for(self.rows[self.pos])
            issue = issue_for_record(self.rows[self.pos])
            if issue:
                self._save(row_error(issue))
                continue
            cached = self.cache.get((vin, engine))
            if cached is None:
                self._query_row(vin, engine[-6:], should_stop)
                if self.state in {"hold", "paused", "halted"}:
                    return
                continue
            if row_result(self.rows[self.pos], cached)[-2] == "已匹配":
                self._save(cached)
            else:
                self._save(row_error("field_conflict"))
        if self.pos >= len(self.rows):
            self.state, self.note = "done", "本批处理结束"
            self._write_partial(force=True)
            # 不在这里推送进度：等控制器写完最终 Excel 后再由收尾回复通知界面。
            self.release()
        else:
            self.pause()

    def _prepare(self, vin: str, suffix: str) -> None:
        """打开浏览器（如需要）并打开/预填查询表单。"""
        self.diagnostic_visible = False
        if self.browser is None:
            self.state = "launching"
            self.note = "正在打开 Edge／Chrome 和官方查询页…"
            self._notify()
            self.browser = self.factory(self.url)
            self.browser.open()
        self.state = "preparing"
        self.note = "正在预填本车号码…"
        self._notify()
        self.browser.prepare(vin, suffix)
        self.ticket += 1
        self.state = "ready"
        self.note = "正在识别验证码…"
        self._notify()

    def _query_row(self, vin: str, suffix: str, should_stop: Callable[[], bool]) -> None:
        """自动完成一行：预填 → 识别验证码 → 填答案 → 提交 → 解析结果。

        验证码识别失败或站点回「验证码错误」时重新打开表单（换一张验证码）再试；
        其它异常由上层转为 hold，不自动重复提交。
        """
        attempts = max(1, int(self.config.max_attempts))
        for attempt in range(1, attempts + 1):
            if should_stop():
                self.pause()
                return
            self._prepare(vin, suffix)
            if should_stop():
                self.pause()
                return
            try:
                image = self.browser.captcha_image()
                answer = self.solver(image)
            except CaptchaError:
                self.note = f"第 {attempt} 次验证码识别失败，刷新验证码后重试…"
                self._notify()
                continue
            self.browser.fill_captcha(answer)
            self.state = "waiting"
            self.note = "已填写验证码，正在提交查询…"
            self._notify()
            html = self.browser.submit_confirmed()
            self.state = "checking"
            self.note = "正在解析官网返回…"
            self._notify()
            response = parse_response(html, vin)
            status = response["status"]
            if status == "captcha_error":
                self.note = f"第 {attempt} 次验证码未通过，刷新验证码后重试…"
                self._notify()
                continue
            if status in {"matched", "not_found", "query_error", "invalid"}:
                self._save(self._verified_outcome(response))
                return
            if status == "mismatch":
                self.hold("官网返回的内容有冲突，本行需先核对。不会自动重发。", "mismatch", show_page=True)
                return
            self.hold("已收到官网响应，但无法识别成查询结果。本行保留待核对，不会自动重发。", show_page=True)
            return
        self.hold("验证码多次未通过，本行已暂停。点「继续／重新准备本行」后可重试。",
                  "captcha_error", show_page=True)

    def _verified_outcome(self, response: dict) -> dict:
        """唯一核实 VIN 且字段不冲突才保留匹配结果，错误结果不采信任何字段。"""
        row = self.rows[self.pos]
        status = response["status"]
        if status == "not_found":
            return outcome("not_found", "站点明确返回没有匹配记录")
        if status == "matched":
            if response.get("fields", {}).get("vehicle_vin") != key_for(row)[0]:
                return row_error("vin_mismatch")
            if row_result(row, response)[-2] != "已匹配":
                return row_error("field_conflict")
            return response
        return row_error(response.get("reason_code") or "site_input_error")

    def skip(self) -> None:
        if self.state not in {"hold", "ready"}:
            return
        self._save(outcome("skipped", "操作员明确跳过；未判定为无记录"))
        self.state, self.note = "paused", "已记录人工跳过，可继续"
        self.release()

    def hold(self, message: str, status: str = "unknown", *, show_page: bool = False) -> None:
        """只有适配器确认仍是受信页面，才保留它供人工检查。"""
        if self.pos < len(self.rows):
            marker = outcome(status, message)
            if self.state in {"launching", "preparing", "waiting", "checking"}:
                marker["stage"] = self.state
            self.db.put_pending(self.pos, marker)
            self.unresolved[self.pos] = marker
        self.ticket += 1
        self.state, self.note = "hold", message
        self.diagnostic_visible = show_page and self._surface_diagnostic_page()
        if self.diagnostic_visible:
            self.note += " 已保留浏览器页，可点「查看浏览器」。"
        else:
            self.release()
        self._write_partial(force=True)
        self._notify()

    def _surface_diagnostic_page(self) -> bool:
        """工作线程只请求前置批准过的页，不创建、不导航、不提交。"""
        bring_forward = getattr(self.browser, "show_diagnostic_page", None)
        if bring_forward is None:
            return False
        try:
            return bring_forward() is True
        except Exception:
            return False

    def show_diagnostic(self) -> bool:
        if self.state != "hold" or not self.diagnostic_visible:
            return False
        if self._surface_diagnostic_page():
            return True
        self.release()
        self.note = "检查页已关闭或不再受信。本行未完成；可以手动重新准备。"
        return False

    def pause(self) -> None:
        self.ticket += 1
        self.state, self.note = "paused", "已暂停；已完成行保存在本机"
        self.release()
        self._write_partial(force=True)
        self._notify()

    def export(self) -> Path:
        try:
            path = safe_target(self.dest)
            write_results(path, self.rows, self.results | self.unresolved)
        except FileExistsError:
            raise OperationError(Issue.OUTPUT_EXISTS) from None
        except FileNotFoundError:
            raise OperationError(Issue.OUTPUT_FOLDER) from None
        except OSError as exc:
            issue = Issue.OUTPUT_SPACE if exc.errno == ENOSPC else Issue.OUTPUT_BUSY
            raise OperationError(issue) from None
        if self.state == "done":
            # 完成并导出最终结果后，「进行中」进度快照不再需要。
            try:
                self.partial_path.unlink(missing_ok=True)
            except OSError:
                pass
        return path

    def stop_after_checkpoint_error(self) -> None:
        """本机无法落盘时不发起下一行，也不自动重试网页请求。"""
        self.ticket += 1
        self.state, self.note = "halted", Issue.CHECKPOINT_SAVE.value
        self.release()
        self._notify()

    def release(self) -> None:
        browser, self.browser = self.browser, None
        self.diagnostic_visible = False
        if browser is not None:
            browser.close()

    def close(self) -> None:
        try:
            if self.state != "done":
                # 关闭窗口/终止前把已跑过的行写入「进行中」进度快照。
                self._write_partial(force=True)
            self.release()
        finally:
            self.db.close()

    def snapshot(self) -> dict:
        vin = key_for(self.rows[self.pos])[0] if self.pos < len(self.rows) else ""
        return {"state": self.state, "note": self.note, "ticket": self.ticket,
                "done": len(self.results), "total": len(self.rows), "missing": self.missing, "errors": self.errors,
                "index": self.pos + 1 if vin else None, "tail": vin[-4:], "recent": list(self.recent),
                "diagnostic_visible": self.diagnostic_visible}

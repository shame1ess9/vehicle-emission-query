"""线程桥：Tk 主线程只发送明确动作，所有浏览器/数据库操作限定到单工作线程。"""
from __future__ import annotations
import os
from pathlib import Path
from queue import Queue
from threading import Event, Thread

from browser_policy import BrowserSessionError
from captcha_config import CaptchaConfigError
from operation_errors import Issue, OperationError
from vehicle_data import WorkbookInputError
from workflow import Workflow

BROWSER_ISSUES = {
    "dependency_missing": "浏览器组件不完整，请从桌面原工具目录重开",
    "browser_launch": "未能启动 Edge 或 Chrome，请检查浏览器安装或公司策略",
    "entry_invalid": "查询入口未通过安全校验",
    "entry_timeout": "打开官网超时，请检查公司网络",
    "entry_unavailable": "官网入口暂时无法打开，请检查网络和网站状态",
    "tls_error": "官网证书校验失败，已关闭该页，不会跳过安全检查",
    "origin_rejected": "页面离开批准的网站，已关闭该页",
    "page_closed": "浏览器窗口已经关闭",
    "form_missing": "官网页面没有出现可用的车辆查询表单",
    "form_changed": "官网的查询表单或填写内容变了，工具未继续提交",
    "not_prepared": "本行未准备好，请先重新准备本行",
    "input_invalid": "号码未通过提交前检查",
    "captcha_missing": "没有读到官网验证码图片，本车未提交",
    "captcha_timeout": "等待验证码图片超时，本车未提交",
    "confirmation_required": "已拦截未授权的网页提交。查询由程序自动提交，请勿在网页点击查询或按回车",
    "submit_timeout": "等待官网响应超时，无法确认结果",
    "submit_network": "提交阶段连接异常，无法确认结果",
    "submit_aborted": "结果导航被取消，无法确认官网是否处理查询",
    "response_page_invalid": "官网返回了无法识别的页面",
    "response_download": "官网返回了附件而不是可识别的结果页，工具没有打开附件",
    "site_blocked": "官网拒绝访问、要求额外授权或触发限流，已关闭页面，请不要反复尝试",
    "site_http_error": "官网返回了服务错误，已关闭该页",
}
CAN_KEEP_PAGE = frozenset({
    "form_missing", "form_changed", "submit_timeout", "submit_network", "submit_aborted",
    "response_page_invalid", "response_download", "captcha_missing", "captcha_timeout",
})
STAGE_NAMES = {
    "launching": "打开浏览器或官网",
    "preparing": "预填本车号码",
    "ready": "识别验证码时",
    "waiting": "提交查询后",
    "checking": "识别官网结果",
}


SUBMISSION_PHASES = {
    "source_post_not_seen": "未观察到入口提交",
    "source_post_allowed": "已放行入口提交，尚未确认入口响应",
    "source_post_seen": "已收到入口的 HTTP 响应",
    "result_get_attempted": "浏览器开始转向结果页",
    "result_get_allowed": "已放行结果页读取，尚未确认结果响应",
    "result_get_seen": "已收到结果页的 HTTP 响应",
    "result_dom_seen": "已看到结果页面",
}
TRANSITION_REASONS = {
    "form_action_blocked": "浏览器的表单安全策略拦截了跳转",
    "redirect_blocked": "结果跳转被安全规则拦截",
    "result_unbound": "结果页未关联到本次提交",
    "result_return_blocked": "结果页继续跳转被拦截",
    "popup_blocked": "已拦截不受信的新窗口",
    "interceptor_failed": "安全校验未能完成",
}
SAFE_NETWORK_CODES = frozenset({
    "ERR_ABORTED", "ERR_ADDRESS_UNREACHABLE", "ERR_BLOCKED_BY_CLIENT", "ERR_BLOCKED_BY_RESPONSE",
    "ERR_CERT_AUTHORITY_INVALID", "ERR_CERT_COMMON_NAME_INVALID", "ERR_CERT_DATE_INVALID",
    "ERR_CONNECTION_ABORTED", "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_REFUSED", "ERR_CONNECTION_RESET",
    "ERR_EMPTY_RESPONSE", "ERR_FAILED", "ERR_HTTP2_PROTOCOL_ERROR", "ERR_INTERNET_DISCONNECTED",
    "ERR_NAME_NOT_RESOLVED", "ERR_NETWORK_CHANGED", "ERR_PROXY_CONNECTION_FAILED",
    "ERR_SSL_PROTOCOL_ERROR", "ERR_TIMED_OUT", "ERR_TUNNEL_CONNECTION_FAILED",
})


def permitted_text(error: BrowserSessionError, field: str, accepted) -> str:
    value = getattr(error, field, None)
    return value if isinstance(value, str) and value in accepted else ""


def submission_detail(error: BrowserSessionError) -> str:
    """只读枚举和有效 HTTP 状态。不会转述浏览器报错文本、网址或车辆信息。"""
    phase = SUBMISSION_PHASES.get(permitted_text(error, "phase", SUBMISSION_PHASES), "")
    if not phase:
        return ""
    items = [phase]
    for attribute, label in (("source_status", "入口"), ("result_status", "结果页")):
        status = getattr(error, attribute, None)
        if type(status) is int and 100 <= status <= 599:
            items.append(f"{label} HTTP {status}")
    reason = TRANSITION_REASONS.get(permitted_text(error, "transition", TRANSITION_REASONS), "")
    code = permitted_text(error, "net_token", SAFE_NETWORK_CODES)
    items.extend(filter(None, (reason, code)))
    return "诊断：" + "；".join(items)


def browser_failure(stage: str, error: Exception) -> tuple[str, bool]:
    """只查内部代码表，错误文字、网址和网页内容不用于 UI 或断点。"""
    code = getattr(error, "code", "") if isinstance(error, BrowserSessionError) else ""
    code = code if isinstance(code, str) else ""
    detail = BROWSER_ISSUES.get(code, "没有取得可用结果")
    phase = STAGE_NAMES.get(stage, "查询暂停")
    instruction = "本车还未提交。" if stage in {"launching", "preparing", "ready"} else "本行未完成，不会自动重发。"
    if stage == "waiting" and code in {"submit_network", "submit_timeout", "submit_aborted"}:
        instruction = "请先核对结果，工具不会再次点击提交。"
    message = f"{phase}：{detail}。{instruction}"
    if stage == "waiting" and isinstance(error, BrowserSessionError):
        trace = submission_detail(error)
        if trace:
            message += "\n" + trace
    return message, code in CAN_KEEP_PAGE


def application_state() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VehicleQueryDesk" / "progress"


class Controller:
    def __init__(self, factory, home: Path | None = None, *, solver=None, config=None):
        self.factory = factory
        self.home = home or application_state()
        self.solver = solver       # 验证码识别器；不传则用内置 Qwen 识别
        self.config = config       # 验证码/重试/进度快照配置；不传则读取 captcha_config.json
        self.inbox, self.outbox = Queue(), Queue()
        self.stop = Event()
        self.flow = None
        self.worker = Thread(target=self._loop, name="vehicle-query", daemon=True)
        self.worker.start()

    def send(self, action: str, value=None) -> None:
        if action in {"pause", "close"}:
            self.stop.set()
        self.inbox.put((action, value))

    def _notify(self) -> None:
        """工作线程在进度变化时推送快照：长批次期间窗口也能刷新进度。"""
        flow = self.flow
        if flow is None:
            return
        try:
            self.outbox.put({**flow.snapshot(), "notice": "", "progress": True})
        except Exception:
            pass

    def _loop(self) -> None:
        while True:
            action, value = self.inbox.get()
            if action == "close":
                try:
                    if self.flow:
                        self.flow.close()
                finally:
                    self.outbox.put({"closed": True})
                return
            notice = ""
            try:
                notice = self._act(action, value)
            except Exception as exc:
                notice = self._fail(action, exc)
            state = self.flow.snapshot() if self.flow else {"state": "idle"}
            self.outbox.put({**state, "notice": notice})

    def _fail(self, action: str, error: Exception) -> str:
        """错误信息不包含输入 VIN、网页正文、Cookie 或验证码。"""
        if type(error) is WorkbookInputError:
            # 数据层的专用异常只由工作簿校验常量构造，不带输入数据。
            return str(error)
        if isinstance(error, CaptchaConfigError):
            # 验证码配置文件格式/取值错误：提示只含配置项名，不含车辆数据。
            return str(error)
        if type(error) is OperationError:
            if error.issue is Issue.CHECKPOINT_SAVE and self.flow:
                self.flow.stop_after_checkpoint_error()
            return error.issue.value
        if action == "start" and not self.flow:
            return "打开批次时遇到意外问题。请先用 Excel 打开原表并另存为新的 .xlsx，再重试。"
        if action == "export" or (self.flow and self.flow.state in {"done", "paused"}):
            return "写入结果时遇到意外问题。原表未覆盖；请尝试换到本机可写的输出目录。"
        if not self.flow:
            return "处理失败，没完成这一行。请核对当前状态后重试。"
        note, show_page = browser_failure(self.flow.state, error)
        try:
            self.flow.hold(note, show_page=show_page)
        except OperationError:
            self.flow.stop_after_checkpoint_error()
            return Issue.CHECKPOINT_SAVE.value
        return ""

    def _act(self, action: str, value) -> str:
        if action == "start":
            if self.flow:
                raise OperationError(Issue.BATCH_ACTIVE)
            source, dest, url = value
            self.flow = Workflow(Path(source), Path(dest), url, self.home, self.factory,
                                 solver=self.solver, config=self.config, notify=self._notify)
            if self.flow.unresolved:
                self.flow.pos = min(self.flow.unresolved)
                self.flow.state = "hold"
                previous = self.flow.unresolved[self.flow.pos].get("stage")
                if previous in ("launching", "preparing", "ready"):
                    self.flow.note = "上次停在打开网页、预填或识别验证码阶段，本行未提交。可点「继续／重新准备本行」重试。"
                else:
                    self.flow.note = "上次本行未完成，已暂停。请先核对，再点「继续／重新准备本行」重试。"
            else:
                self.flow.advance(self.stop.is_set)
        elif action == "resume":
            if self.flow.state not in {"paused", "hold"}:
                return ""
            self.stop.clear()
            self.flow.advance(self.stop.is_set)
        elif action == "view":
            if self.flow.show_diagnostic():
                return "已切换到检查页。若浏览器仍在后台，可用 Alt+Tab 切到 Edge 或 Chrome。"
            return "当前没有可查看的受信浏览器页。"
        elif action == "skip":
            self.flow.skip()
        elif action == "pause":
            if self.flow.state != "done":
                self.flow.pause()
                return "暂停结果已导出：" + self.flow.export().name
        elif action == "export":
            return "已导出：" + self.flow.export().name
        else:
            raise ValueError("Unsupported action")
        if self.flow.state == "done":
            return "本批已结束，结果已导出：" + self.flow.export().name
        return ""

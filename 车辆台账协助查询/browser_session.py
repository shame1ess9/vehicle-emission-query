"""单线程、单页、单次确认的浏览器适配器。所有方法必须在同一工作线程调用。"""
from __future__ import annotations

import base64
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from threading import get_ident
from urllib.parse import urldefrag, urljoin, urlsplit

from browser_policy import BrowserSessionError, OriginPolicy
from browser_snapshot import LOCK_FORM_ORIGIN, SAFE_RESULT_DOM
from vehicle_parser import is_no_data_text

LIB_DIRECTORY = Path(__file__).resolve().parent / "browser_vendor"
NAV_TIMEOUT_MS = 18000
ACTION_TIMEOUT_MS = 7000
DOWNLOAD_EVENT_GRACE_MS = 400
VALID_VIN = re.compile(r"[A-HJ-NPR-Z0-9]{17}", re.ASCII)
VALID_SUFFIX = re.compile(r"[0-9A-Za-z]{6}", re.ASCII)
FORM = 'form[name="frmVin"]'
QUERY_LINK = "a[href='javascript:document.frmVin.submit();']"
QUERY_BUTTON = 'button[type="submit"]:text-is("查询"),input[type="submit"][value="查询"]'
CAPTCHA_INPUT = 'input[name="vaild"]'
CAPTCHA_IMAGE = 'img#vaild, img[src*="kaptcha"]'
CAPTCHA_ANSWER = re.compile(r"-?[0-9]{1,6}", re.ASCII)
CAPTCHA_LIMIT = 300_000
DENY_STATUS = {401, 403, 407, 429}
UNKNOWN_DIALOG = "站点提示需人工检查"
TLS_ERRORS = ("ERR_CERT_", "ERR_SSL_", "ERR_BAD_SSL_", "ERR_TLS_")
SECURITY_FAILURES = {"origin_rejected", "confirmation_required", "tls_error", "site_blocked"}

# 读取验证码原图：把页面上已经加载好的 <img> 画到画布再导出，不额外发起网络请求、
# 也不会让站点重新生成验证码（未加载完成时返回空串，由 Python 侧等待）。
_CAPTCHA_LOADED_JS = """() => {
    const img = document.querySelector('img#vaild, img[src*="kaptcha"]');
    return !!(img && img.complete && img.naturalWidth > 0 && img.naturalHeight > 0);
}"""
_CAPTCHA_DATA_JS = """() => {
    const img = document.querySelector('img#vaild, img[src*="kaptcha"]');
    if (!img || !img.complete || !img.naturalWidth) return '';
    const canvas = document.createElement('canvas');
    canvas.width = img.naturalWidth;
    canvas.height = img.naturalHeight;
    canvas.getContext('2d').drawImage(img, 0, 0);
    return canvas.toDataURL('image/png');
}"""


NET_TOKEN = re.compile(r"\bnet::(ERR_[A-Z0-9_]+)\b")
ALLOWED_NET_TOKENS = frozenset({
    "ERR_ABORTED", "ERR_BLOCKED_BY_CLIENT", "ERR_BLOCKED_BY_CSP",
    "ERR_CERT_AUTHORITY_INVALID", "ERR_CERT_COMMON_NAME_INVALID", "ERR_CERT_DATE_INVALID",
    "ERR_CONNECTION_ABORTED", "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_REFUSED",
    "ERR_CONNECTION_RESET", "ERR_CONNECTION_TIMED_OUT", "ERR_EMPTY_RESPONSE",
    "ERR_FAILED", "ERR_HTTP2_PROTOCOL_ERROR", "ERR_INTERNET_DISCONNECTED",
    "ERR_NAME_NOT_RESOLVED", "ERR_NETWORK_CHANGED", "ERR_PROXY_CONNECTION_FAILED",
    "ERR_SSL_PROTOCOL_ERROR", "ERR_TIMED_OUT", "ERR_TOO_MANY_REDIRECTS", "ERR_TUNNEL_CONNECTION_FAILED",
})


def _fixed_net_token(message: str) -> str | None:
    """只认浏览器错误首行的预设代号，绝不回显异常正文。"""
    found = NET_TOKEN.search(message.partition("\n")[0])
    return found[1] if found and found[1] in ALLOWED_NET_TOKENS else None


@dataclass(slots=True)
class _QueryTrace:
    """一次已放行提交的固定内存状态，不写文件，不记录地址或表单。"""

    source_allowed: bool = False
    source_status: int | None = None
    result_attempted: bool = False
    result_allowed: bool = False
    result_status: int | None = None
    result_dom: bool = False
    net_token: str | None = None
    transition: str = "none"

    def attach(self, error: BrowserSessionError) -> BrowserSessionError:
        if self.result_dom:
            phase = "result_dom_seen"
        elif self.result_status is not None:
            phase = "result_get_seen"
        elif self.result_allowed:
            phase = "result_get_allowed"
        elif self.result_attempted:
            phase = "result_get_attempted"
        elif self.source_status is not None:
            phase = "source_post_seen"
        elif self.source_allowed:
            phase = "source_post_allowed"
        else:
            phase = "source_post_not_seen"
        error.phase = phase
        error.source_status, error.result_status = self.source_status, self.result_status
        error.net_token = error.net_token or self.net_token
        error.transition = self.transition
        return error


def _sync_playwright():
    """固定依赖随包部署；无需管理员权限，不在操作员机器上自动安装。"""
    if LIB_DIRECTORY.is_dir() and str(LIB_DIRECTORY) not in sys.path:
        sys.path.insert(0, str(LIB_DIRECTORY))
    try:
        from playwright.sync_api import sync_playwright
        return sync_playwright()
    except ImportError:
        raise BrowserSessionError("缺少浏览器组件，请完整解压或安装依赖。", "dependency_missing") from None


def _transport_error(error: Exception, fallback: str, timeout_code: str) -> BrowserSessionError:
    """只判断受控异常类型/前缀，不把异常正文写到日志或台账。"""
    if isinstance(error, BrowserSessionError):
        return error
    if type(error).__name__ == "TargetClosedError":
        return BrowserSessionError("查询窗口已关闭。", "page_closed")
    first_line = str(error).partition("\n")[0]
    if any(marker in first_line for marker in TLS_ERRORS):
        failure = BrowserSessionError("官网连接未通过证书或 TLS 检查。", "tls_error")
    elif isinstance(error, TimeoutError) or type(error).__name__ == "TimeoutError":
        failure = BrowserSessionError("查询页面等待超时，未自动重试。", timeout_code)
    else:
        failure = BrowserSessionError("浏览器未能安全完成当前操作，未自动重试。", fallback)
    failure.net_token = _fixed_net_token(first_line)
    return failure


class BrowserSession:
    """只通过当前浏览器中可见的查询表单工作；不重放 HTTP、不保存会话或验证码。"""

    def __init__(self, start_url: str, test_mode: bool = False, *, test_result_origin: str | None = None,
                 test_handoff_origin: str | None = None):
        self.policy = OriginPolicy(start_url, test_mode)
        self.policy.configure_result_origin(test_result_origin, test_handoff_origin)
        self.start_url, self.test_mode = start_url, test_mode
        self._driver = self._browser = self._context = self._page = None
        self._form_url = self._query_action = self._permit_post = None
        self._prepared = self._last_dialog = self._blocked = None
        self._download = self._owner_thread = None
        self._cdp = self._top_frame = self._post_chain = self._handoff_chain = None
        self._handoff_redirect_ready = False
        self._result_admitted = self._returning_to_form = False
        self._awaiting_result = False
        self._trace: _QueryTrace | None = None

    def open(self) -> None:
        """每个任务使用临时无痕上下文；正式模式绝不隐藏窗口或关闭证书检查。"""
        if self._driver is not None:
            raise BrowserSessionError("已有浏览器会话。", "browser_launch")
        self._owner_thread = get_ident()
        try:
            self._driver = _sync_playwright().start()
            self._browser = self._launch_browser()
            self._context = self._browser.new_context(
                accept_downloads=False, service_workers="block", ignore_https_errors=False)
            self._context.route("**/*", self._guard_request)
            self._context.route_web_socket("**/*", lambda sock: sock.close())
            self._page = self._context.new_page()
            if self.policy.result_origin is not None:
                self._enable_result_guard()
            self._context.on("page", self._on_extra_page)
            self._page.on("dialog", self._on_dialog)
            self._page.on("response", self._on_response)
            self._page.on("requestfailed", self._on_request_failed)
            self._page.on("download", self._on_download)
            self._page.set_default_timeout(ACTION_TIMEOUT_MS)
            self._go(self.start_url)
        except Exception as err:
            failure = self._blocked or _transport_error(err, "browser_launch", "browser_launch")
            self.close()
            raise failure from None

    def _enable_result_guard(self) -> None:
        """条件不满足时关闭查询；普通 Playwright route 不保证检查重定向的后续跳。"""
        try:
            cdp = self._context.new_cdp_session(self._page)
            self._top_frame = cdp.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
            self._cdp = cdp
            cdp.on("Fetch.requestPaused", self._guard_redirect)
            cdp.send("Fetch.enable", {"patterns": [{"urlPattern": "*", "resourceType": "Document"}]})
        except Exception:
            raise BrowserSessionError("无法启用结果页安全检查，未启动查询。", "browser_launch") from None
        self._enable_policy_diagnostics(cdp)

    def _enable_policy_diagnostics(self, cdp) -> None:
        """听取浏览器固定策略事件。不启用抓包，失败也不改变拦截。"""
        try:
            cdp.on("Audits.issueAdded", self._on_policy_issue)
            cdp.send("Audits.enable")
        except Exception:
            pass

    def _on_policy_issue(self, event: dict) -> None:
        """不读取 URL、请求、Cookie 或网页文本；只保留本次固定策略分类。"""
        trace = self._trace
        if trace is None or not self._awaiting_result or trace.transition not in ("none", "redirect_get"):
            return
        issue = event.get("issue", {})
        if issue.get("code") != "ContentSecurityPolicyIssue":
            return
        info = issue.get("details", {}).get("contentSecurityPolicyIssueDetails", {})
        directive = info.get("violatedDirective")
        if (info.get("isReportOnly") is False and isinstance(directive, str)
                and directive.split(maxsplit=1)[:1] == ["form-action"]):
            trace.transition = "form_action_blocked"

    def _guard_redirect(self, event: dict) -> None:
        """逐跳只检查地址、方法、框架以及链标识；不读取请求正文。"""
        request_id = event["requestId"]
        request = event["request"]
        url, verb = request["url"], request["method"]
        main = event.get("frameId") == self._top_frame
        previous = event.get("redirectedRequestId")
        if "responseStatusCode" in event or "responseErrorReason" in event:
            self._guard_handoff_response(event, request_id, url, verb, main)
            return
        handoff = False
        if self._blocked is not None or self._result_admitted or (not main and self.policy.handoff_origin is not None):
            allowed = False
        elif self._handoff_chain is not None:
            allowed = self._allow_result_document(url, verb, main, previous)
        elif self.policy.permits(url):
            allowed = self._allow_source_document(url, verb, main, request_id, previous)
        elif self.policy.permits_handoff(url):
            handoff = self._allow_handoff_document(verb, main, request_id, previous)
            allowed = handoff
        else:
            allowed = self._allow_result_document(url, verb, main, previous)
        self._trace_redirect(url, verb, main, previous, allowed)
        if not allowed and main and self._blocked is None:
            self._blocked = BrowserSessionError("非预期的结果页跳转已阻止，未重提车辆资料。", "origin_rejected")
        command = "Fetch.continueRequest" if allowed else "Fetch.failRequest"
        args = {"requestId": request_id}
        if handoff:
            args["interceptResponse"] = True
        if not allowed:
            args["errorReason"] = "BlockedByClient"
        try:
            self._cdp.send(command, args)
        except Exception:
            if self._trace is not None:
                self._trace.transition = "interceptor_failed"
            self._blocked = BrowserSessionError("无法安全验证结果页跳转，未自动重试。", "origin_rejected")

    def _trace_redirect(self, url: str, verb: str, main: bool, previous: str | None, allowed: bool) -> None:
        trace = self._trace
        if trace is None or not main:
            return
        exact_result = self.policy.permits_result(url)
        if exact_result and verb == "GET":
            trace.result_attempted = True
        if allowed and exact_result:
            trace.result_allowed = True
            trace.transition = "redirect_get"
        elif not allowed and trace.result_allowed:
            trace.transition = "result_return_blocked"
        elif not allowed and exact_result and verb == "GET" and previous != (self._handoff_chain or self._post_chain):
            trace.transition = "result_unbound"
        elif not allowed and not self.policy.permits(url):
            trace.transition = "redirect_blocked"

    def _allow_source_document(self, url: str, verb: str, main: bool, request_id: str,
                               previous: str | None) -> bool:
        if verb == "POST":
            if (not self._awaiting_result or not main or previous is not None or self._post_chain is not None
                    or urldefrag(url)[0] != self._query_action):
                if main and self._blocked is None:
                    self._blocked = BrowserSessionError("未经放行的提交已阻止。", "confirmation_required")
                return False
            self._post_chain = request_id
            return True
        if verb not in ("GET", "HEAD"):
            return False
        if main and self._post_chain is not None and previous == self._post_chain:
            self._post_chain = request_id
        return True

    def _allow_handoff_document(self, verb: str, main: bool, request_id: str, previous: str | None) -> bool:
        if (verb != "GET" or not main or not self._awaiting_result or self._handoff_chain is not None
                or self._post_chain is None or previous != self._post_chain):
            return False
        self._handoff_chain = request_id
        return True

    def _guard_handoff_response(self, event: dict, request_id: str, url: str, verb: str, main: bool) -> None:
        """443 只承接实际收到的 302；绝不继续渲染中转页、执行其脚本或打开其附件。"""
        status = event.get("responseStatusCode")
        allowed = bool(self._blocked is None and self._awaiting_result and main and verb == "GET"
                       and request_id == self._handoff_chain and self.policy.permits_handoff(url)
                       and status == 302 and not self._handoff_redirect_ready
                       and self._handoff_points_to_result(url, event.get("responseHeaders")))
        args = {"requestId": request_id}
        if allowed:
            self._handoff_redirect_ready = True
            command = "Fetch.continueResponse"
        else:
            code = ("site_blocked" if status in DENY_STATUS else "site_http_error"
                    if type(status) is int and status >= 400 else "response_page_invalid")
            self._blocked = self._blocked or BrowserSessionError("官网中转未返回预期跳转；未读取页面。", code)
            command = "Fetch.failRequest"
            args["errorReason"] = "BlockedByClient"
        try:
            self._cdp.send(command, args)
        except Exception:
            self._handoff_redirect_ready = False
            self._blocked = BrowserSessionError("无法安全验证官网中转，未自动重试。", "origin_rejected")

    def _handoff_points_to_result(self, current: str, headers) -> bool:
        """允许浏览器沿唯一 Location 继续；仅比较协议/源/公开路径，不修改地址或查询值。"""
        if not isinstance(headers, list):
            return False
        destinations = [entry.get("value") for entry in headers if isinstance(entry, dict)
                        and isinstance(entry.get("name"), str) and entry["name"].lower() == "location"]
        if len(destinations) != 1 or not isinstance(destinations[0], str):
            return False
        destination = destinations[0].strip(" \t")
        if not destination or "\\" in destination or any(ord(c) <= 32 or ord(c) == 127 for c in destination):
            return False
        try:
            return self.policy.permits_result(urljoin(current, destination))
        except (ValueError, TypeError):
            return False

    def _allow_result_document(self, url: str, verb: str, main: bool, previous: str | None) -> bool:
        parent = self._handoff_chain or self._post_chain
        if (not main or verb != "GET" or not self._awaiting_result or self._result_admitted
                or parent is None or previous != parent or not self.policy.permits_result(url)
                or (self._handoff_chain is not None and not self._handoff_redirect_ready)):
            return False
        self._result_admitted = True
        return True

    def _launch_browser(self):
        # 浏览器已由用户/公司安装和更新。禁止下载浏览器、忽略 TLS 错误或禁用沙箱。
        for channel in ("msedge", "chrome"):
            try:
                return self._driver.chromium.launch(
                    channel=channel, headless=self.test_mode, chromium_sandbox=True,
                    timeout=NAV_TIMEOUT_MS)
            except Exception:
                continue
        raise BrowserSessionError("未能启动本机 Edge 或 Chrome，请检查安装及企业策略。", "browser_launch")

    def _on_dialog(self, dialog) -> None:
        """仅在已确认 POST 放行后解释站点弹窗；不要透传原始文字。"""
        try:
            if not self._awaiting_result or self._permit_post is not None or self._blocked:
                return
            status = self._dialog_status(dialog)
            if self._last_dialog is not None and self._last_dialog != status:
                status = UNKNOWN_DIALOG
            self._last_dialog = status
        finally:
            dialog.dismiss()

    @staticmethod
    def _dialog_status(dialog) -> str:
        """只有确定的短句才能完成记录；含有同样词句的错误消息不算。"""
        if dialog.type != "alert":
            return UNKNOWN_DIALOG
        message = dialog.message
        if "验证码" in message:
            if any(word in message for word in ("错误", "不正确", "有误", "不一致", "失效", "过期")):
                return "验证码错误"
            return UNKNOWN_DIALOG
        if is_no_data_text(message):
            return "未查询到"
        return UNKNOWN_DIALOG


    def _on_extra_page(self, page) -> None:
        if page != self._page:
            if self._trace is not None:
                self._trace.transition = "popup_blocked"
            page.close()

    def _trace_request_role(self, request) -> str | None:
        if self._trace is None or not self._is_confirmed_navigation(request):
            return None
        if request.method == "POST" and urldefrag(request.url)[0] == self._query_action:
            return "source"
        if request.method == "GET" and self._result_admitted and self.policy.permits_result(request.url):
            return "result"
        return None

    def _on_request_failed(self, request) -> None:
        if self._trace_request_role(request) is not None:
            token = _fixed_net_token(request.failure or "")
            if token and self._trace is not None:
                self._trace.net_token = token

    def _on_response(self, response) -> None:
        role = self._trace_request_role(response.request)
        if role == "source":
            self._trace.source_status = response.status
        elif role == "result":
            self._trace.result_status = response.status
        if response.status in DENY_STATUS:
            self._blocked = BrowserSessionError(f"站点限制访问或要求额外授权（HTTP {response.status}），已停止。",
                                                "site_blocked")
        elif response.request.is_navigation_request() and response.status >= 400:
            self._blocked = BrowserSessionError("官网返回网页错误，未自动重试。", "site_http_error")
        elif self._is_confirmed_navigation(response.request):
            # Chromium 的下载事件可能晚于导航取消；仅用已确认主文档的响应头判别。
            disposition = response.headers.get("content-disposition", "")
            if disposition.partition(";")[0].strip().lower() == "attachment":
                self._note_download(response.url)

    def _is_confirmed_navigation(self, request) -> bool:
        if not self._awaiting_result or self._permit_post is not None:
            return False
        try:
            return request.is_navigation_request() and request.frame == self._page.main_frame
        except Exception:
            return False

    def _note_download(self, url: str) -> None:
        if not self._permitted_document(url):
            self._blocked = BrowserSessionError("站点试图从未经批准的来源下载内容。", "origin_rejected")
            return
        self._download = BrowserSessionError("官网将本次响应交给下载，程序未打开附件。", "response_download")

    def _on_download(self, download) -> None:
        """保留诊断原因而非下载文件，不读取附件或发起额外请求。"""
        if self._blocked is not None:
            return
        if self._download is not None or (self._awaiting_result and self._permit_post is None):
            self._note_download(download.url)
        else:
            self._blocked = BrowserSessionError("遇到未确认的下载请求，未打开附件。", "entry_invalid")

    def _guard_request(self, route) -> None:
        """默认仅允许同源浏览；每次已放行的提交只允许一笔主页面的表单提交。"""
        req = route.request
        if self.policy.handoff_origin is not None and req.is_navigation_request() and not self._main_request(req):
            # Playwright 的上下文只检查弹窗的第一跳；不给非主框架起跳机会。
            route.abort()
            return
        if self._allow_context_result_route(req):
            # Chromium 逐跳守卫才有权发放最终结果 GET；这里只作配套拦截。
            route.continue_()
            return
        if self._result_admitted or self._handoff_chain is not None or self._from_result_document(req):
            # 回到原入口时，只有应用主动打开的主页面可通过；不让旧结果页的资源透出 Referer。
            if self._returning_to_form and self._is_reload_request(req):
                route.continue_()
            else:
                route.abort()
            return
        if not self.policy.permits(req.url):
            if req.is_navigation_request():
                self._blocked = BrowserSessionError("页面试图跳往未批准的网站。", "origin_rejected")
            route.abort()
            return
        if self._blocked:
            route.abort()
            return
        if req.method in {"GET", "HEAD"}:
            route.continue_()
            return
        permitted = (req.method == "POST" and self._permit_post is not None
                     and urldefrag(req.url)[0] == self._permit_post
                     and req.is_navigation_request() and req.frame == self._page.main_frame)
        if permitted:
            self._permit_post = None
            if self._trace is not None:
                self._trace.source_allowed = True
            route.continue_()
            return
        self._blocked = BrowserSessionError("未经放行的提交已阻止。", "confirmation_required")
        route.abort()

    def _from_result_document(self, request) -> bool:
        try:
            return self.policy.permits_result(request.frame.url)
        except Exception:
            return False

    def _is_reload_request(self, request) -> bool:
        try:
            return (request.is_navigation_request() and request.frame == self._page.main_frame
                    and request.method == "GET" and request.url == self._form_url)
        except Exception:
            return False

    def _main_request(self, request) -> bool:
        try:
            return request.is_navigation_request() and request.frame == self._page.main_frame
        except Exception:
            return False

    def _allow_context_result_route(self, request) -> bool:
        return (self._cdp is not None and self._awaiting_result and self._blocked is None
                and request.method == "GET" and self._main_request(request)
                and (self.policy.permits_result(request.url) or self.policy.permits_handoff(request.url)))

    def _permitted_document(self, url: str) -> bool:
        return self.policy.permits(url) or (self._result_admitted and self.policy.permits_result(url))

    def _check_page(self) -> None:
        if self._blocked:
            raise self._blocked
        if self._page is None or self._page.is_closed():
            raise BrowserSessionError("查询窗口已关闭。", "page_closed")
        if not self._permitted_document(self._page.url):
            raise BrowserSessionError("已离开受信查询站点，不能读取或发送车辆资料。", "origin_rejected")

    def _go(self, url: str) -> None:
        if not self.policy.permits(url):
            raise BrowserSessionError("已阻止打开未经批准的网址。", "origin_rejected")
        try:
            self._page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS, referer="")
        except Exception as error:
            raise (self._blocked or _transport_error(error, "entry_unavailable", "entry_timeout")) from None
        self._check_page()

    def _verified_form(self):
        """只使用一个明确、有查询控件、同源/本页 POST 的可见表单。"""
        self._check_page()
        if not self.policy.permits(self._page.url):
            raise BrowserSessionError("只允许在原查询入口填写资料。", "origin_rejected")
        form = self._page.locator(FORM)
        if form.count() != 1 or not form.is_visible():
            raise BrowserSessionError("未找到车辆查询表单。请在当前浏览器手动进入“车辆信息公众查询”后重试。", "form_missing")
        method, action, target = form.evaluate(
            "(el) => [el.method.toUpperCase(), el.action, (el.target || '').toLowerCase()]")
        if method != "POST" or target not in {"", "_self"} or not self.policy.permits(action):
            raise BrowserSessionError("查询表单的目标不受信，未填写或发送信息。", "origin_rejected")
        fields = (form.locator('input[name="vin"]'), form.locator('input[name="fdjh"]'))
        control = form.locator(QUERY_LINK)
        if control.count() == 0:
            control = form.locator(QUERY_BUTTON)
        if any(el.count() != 1 or not el.is_visible() for el in (*fields, control)):
            raise BrowserSessionError("页面结构发生变化，无法唯一确认查询控件。", "form_changed")
        if control.get_attribute("formaction") or control.get_attribute("formtarget"):
            raise BrowserSessionError("查询按钮改变了提交目标，已停止。", "origin_rejected")
        return fields, control, urldefrag(action)[0]

    def prepare(self, vin: str, engine_suffix: str) -> None:
        """仅填写 VIN 和发动机号后六位；任何验证码交互都留在原网站上。"""
        self._check_page()
        self._prepared = self._permit_post = self._download = None
        if not VALID_VIN.fullmatch(vin) or not VALID_SUFFIX.fullmatch(engine_suffix):
            raise BrowserSessionError("VIN 或发动机号后六位格式错误，未提交。", "input_invalid")
        try:
            self._returning_to_form, self._result_admitted = self._result_admitted, False
            try:
                if self._form_url is not None:
                    self._go(self._form_url)
            finally:
                self._returning_to_form = False
            fields, _, action = self._verified_form()
            # 刷新/续查使用原表单的 GET 入口，不重放上一条 POST。
            self._form_url, self._query_action = self._page.url, action
            if urlsplit(self._form_url).query:
                raise BrowserSessionError("入口带查询参数，请使用不含车辆资料的普通查询首页。", "entry_invalid")
            if not self._page.evaluate(LOCK_FORM_ORIGIN, self.policy.result_csp_source if self._cdp else ""):
                raise BrowserSessionError("无法启用浏览器同源提交保护，未填写或发送信息。", "origin_rejected")
            fields[0].fill(vin)
            fields[1].fill(engine_suffix)
            self._prepared = (vin, engine_suffix)
            self._page.bring_to_front()
        except Exception as error:
            raise self._remember_error(_transport_error(error, "form_changed", "form_changed")) from None

    def _captcha_controls(self):
        """确认当前页仍是受信查询表单，且验证码图片、输入框各只有一个可见控件。"""
        self._check_page()
        if not self.policy.permits(self._page.url):
            raise BrowserSessionError("只允许在原查询入口读取验证码。", "origin_rejected")
        form = self._page.locator(FORM)
        if form.count() != 1 or not form.is_visible():
            raise BrowserSessionError("未找到车辆查询表单，无法读取验证码。", "form_missing")
        field = form.locator(CAPTCHA_INPUT)
        image = self._page.locator(CAPTCHA_IMAGE)
        if any(el.count() != 1 or not el.is_visible() for el in (field, image)):
            raise BrowserSessionError("页面上的验证码控件无法唯一确认。", "form_changed")
        return field, image

    def captcha_image(self) -> bytes:
        """读取当前页面上已加载好的验证码原图字节；页内画布导出，不额外请求站点。"""
        self._captcha_controls()
        try:
            self._page.wait_for_function(_CAPTCHA_LOADED_JS, timeout=ACTION_TIMEOUT_MS)
            data_url = self._page.evaluate(_CAPTCHA_DATA_JS)
        except Exception as error:
            raise self._remember_error(
                _transport_error(error, "captcha_missing", "captcha_timeout")) from None
        if not isinstance(data_url, str) or not data_url.startswith("data:image/"):
            raise BrowserSessionError("未能读取验证码图片。", "captcha_missing")
        try:
            raw = base64.b64decode(data_url.split(",", 1)[1], validate=True)
        except (ValueError, TypeError):
            raise BrowserSessionError("验证码图片数据无法解析。", "captcha_missing") from None
        if not raw or len(raw) > CAPTCHA_LIMIT:
            raise BrowserSessionError("验证码图片大小异常。", "captcha_missing")
        return raw

    def fill_captcha(self, answer: str) -> None:
        """把识别出的验证码答案填进输入框；只接受数字或带负号的数字。"""
        self._check_page()
        if not isinstance(answer, str) or not CAPTCHA_ANSWER.fullmatch(answer):
            raise BrowserSessionError("验证码识别结果格式无效。", "input_invalid")
        field, _ = self._captcha_controls()
        try:
            field.fill(answer)
        except Exception as error:
            raise self._remember_error(
                _transport_error(error, "form_changed", "form_changed")) from None

    def _own_navigation_response(self, response) -> bool:
        """只接受属于本次已确认 POST 的主文档，不能误收同一页中新开的普通导航。"""
        if response is None or not self._is_confirmed_navigation(response.request):
            return False
        request = response.request
        if self._trace_request_role(request) is not None:
            return True
        # 同源的原生 POST→GET 重定向保留，且逐节点检查来源。
        for _ in range(12):
            if request is None or not self.policy.permits(request.url):
                return False
            if self._trace_request_role(request) == "source":
                return True
            request = request.redirected_from
        return False

    def _settle_navigation_abort(self) -> BrowserSessionError:
        """Chromium 有时先报导航取消再上报下载。只等事件，不重发、不读取附件。"""
        if self._blocked is not None or self._download is not None:
            return self._blocked or self._download
        if self._trace.source_status in (204, 205) or self._trace.result_status in (204, 205):
            return BrowserSessionError("站点没有返回可读取的结果页面。", "response_page_invalid")
        if self._permit_post is None and self._page is not None and not self._page.is_closed():
            try:
                self._page.wait_for_event(
                    "download", predicate=lambda item: self._permitted_document(item.url),
                    timeout=DOWNLOAD_EVENT_GRACE_MS)
            except Exception:
                pass
        if self._blocked is not None or self._download is not None:
            return self._blocked or self._download
        return BrowserSessionError("浏览器取消了本次导航，仍不能确认站点是否处理。", "submit_aborted")

    def submit_confirmed(self) -> str:
        """放行一次已准备好的提交并读取返回页；本层不循环重试，验证码重试由工作流重新准备后再调用。"""
        if self._prepared is None:
            raise BrowserSessionError("请先填写当前车辆并由操作员确认。", "not_prepared")
        expected, self._prepared = self._prepared, None
        self._trace = _QueryTrace()
        try:
            self._check_page()
            fields, control, action = self._verified_form()
            if self._query_action != action or tuple(el.input_value() for el in fields) != expected:
                raise BrowserSessionError("网页中的车辆或提交位置已变化。请重新核对，未发送。", "form_changed")
            self._last_dialog, self._download, self._permit_post = None, None, action
            self._post_chain = self._handoff_chain = None
            self._handoff_redirect_ready = False
            self._awaiting_result = True
            try:
                with self._page.expect_navigation(wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS) as navigation:
                    control.click(timeout=ACTION_TIMEOUT_MS)
            except Exception as error:
                token = _fixed_net_token(str(error))
                if token is not None:
                    self._trace.net_token = token
                if token == "ERR_ABORTED":
                    raise self._settle_navigation_abort() from None
                failure = self._blocked or self._download
                if failure is not None:
                    raise failure from None
                if self._permit_post is not None:
                    raise _transport_error(error, "form_changed", "form_changed") from None
                raise _transport_error(error, "submit_network", "submit_timeout") from None
            self._check_page()
            if self._download is not None:
                raise self._download
            if self._permit_post is not None:
                raise BrowserSessionError("站点未通过预期表单提交；请人工核对。", "form_changed")
            if not self._own_navigation_response(navigation.value):
                self._trace.transition = "unrelated_navigation"
                raise BrowserSessionError("页面切到了与本次查询无关的地址，未读取或重试。", "response_page_invalid")
            if self._last_dialog is not None:
                return f"<html><body><p>{self._last_dialog}</p></body></html>"
            self._trace.result_dom = True
            return self._page.evaluate(SAFE_RESULT_DOM)
        except Exception as error:
            failure = self._blocked or _transport_error(error, "response_page_invalid", "response_page_invalid")
            raise self._remember_error(self._trace.attach(failure)) from None
        finally:
            self._trace = None
            self._awaiting_result = False
            self._permit_post = self._post_chain = self._handoff_chain = None
            self._handoff_redirect_ready = False

    def _remember_error(self, failure: BrowserSessionError) -> BrowserSessionError:
        if failure.code in SECURITY_FAILURES:
            self._blocked = failure
        return failure

    def show_diagnostic_page(self) -> bool:
        """仅在同一线程将尚存、受信且未被拒绝的浏览器页面移到前台。"""
        if self._owner_thread != get_ident() or self._awaiting_result:
            return False
        try:
            self._check_page()
            self._page.bring_to_front()
            return True
        except Exception:
            return False

    def close(self) -> None:
        """即使页面已关闭也收回浏览器与驱动，不保留会话到磁盘。"""
        self._prepared = self._permit_post = None
        self._awaiting_result = False
        for resource, method in ((self._context, "close"), (self._browser, "close"),
                                 (self._driver, "stop")):
            if resource is not None:
                try:
                    getattr(resource, method)()
                except Exception:
                    continue
        self._page = self._context = self._browser = self._driver = None
        self._form_url = self._query_action = self._blocked = self._last_dialog = None
        self._download = self._owner_thread = None
        self._cdp = self._top_frame = self._post_chain = self._handoff_chain = None
        self._handoff_redirect_ready = False
        self._result_admitted = self._returning_to_form = False

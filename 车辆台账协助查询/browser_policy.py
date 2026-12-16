"""受信入口与一次一车的浏览器策略。只允许普通网页交互，不向公网接口重放请求。"""
from __future__ import annotations

from urllib.parse import urlsplit

OFFICIAL_QUERY_URL = "https://info.vecc.org.cn/ve/vin/index"
OFFICIAL_ORIGIN = ("https", "info.vecc.org.cn", 443)
OFFICIAL_PATH = "/ve/vin/index"
OFFICIAL_HANDOFF_ORIGIN = ("https", "xxgk.vecc.org.cn", 443)
LEGACY_ORIGIN = ("https", "xxgk.vecc.org.cn", 8090)
RESULT_PATH = "/VinXxgkTmp.jsp"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})


class BrowserSessionError(RuntimeError):
    """固定错误码和操作提示。不接收网页原文、号码或 Cookie。"""

    def __init__(self, message: str, code: str = "browser_error") -> None:
        super().__init__(message)
        self.code = code
        self.phase: str | None = None
        self.source_status: int | None = None
        self.result_status: int | None = None
        self.net_token: str | None = None
        self.transition: str | None = None


def origin(url: str) -> tuple[str, str, int]:
    """按浏览器源校验，不以字符串前缀或可伪造的 URL 用户名判断站点。"""
    try:
        if not isinstance(url, str) or "\\" in url or any(ord(c) <= 32 or ord(c) == 127 for c in url):
            raise ValueError
        part = urlsplit(url)
        if (part.username is not None or part.password is not None or not part.hostname
                or part.scheme not in {"http", "https"}):
            raise ValueError
        port = part.port if part.port is not None else (443 if part.scheme == "https" else 80)
        return part.scheme, part.hostname.lower(), port
    except (ValueError, TypeError):
        raise BrowserSessionError("无效网页地址，请检查完整的 HTTPS 查询网址。", "entry_invalid") from None


class OriginPolicy:
    """只从指定入口启动。一次会话锁定所选的源，另一个官方入口也不例外。"""

    def __init__(self, start: str, test_mode: bool):
        self.allowed = origin(start)
        self.result_origin = self.handoff_origin = None
        self._test_mode = test_mode
        scheme, host, _ = self.allowed
        if test_mode:
            if host in LOOPBACK_HOSTS and scheme == "http":
                return
            raise BrowserSessionError("本机演示不能访问互联网。", "entry_invalid")
        if self.allowed == LEGACY_ORIGIN:
            return
        if self.allowed == OFFICIAL_ORIGIN:
            if urlsplit(start).path == OFFICIAL_PATH and "?" not in start and "#" not in start:
                return
            raise BrowserSessionError("请使用机动车环保网的公众查询入口，不附加查询参数或片段。", "entry_invalid")
        raise BrowserSessionError("此地址不属于已批准的查询站点。", "entry_invalid")

    def configure_result_origin(self, test_origin: str | None = None, test_handoff_origin: str | None = None) -> None:
        """只给正式新入口固定中转/结果源；测试注入只能使用不同的回环端口。"""
        if test_origin is not None:
            self.result_origin = self._loopback_origin(test_origin, {self.allowed})
        elif not self._test_mode and self.allowed == OFFICIAL_ORIGIN:
            self.result_origin = LEGACY_ORIGIN
            self.handoff_origin = OFFICIAL_HANDOFF_ORIGIN
        if test_handoff_origin is not None:
            if self.result_origin is None:
                raise BrowserSessionError("模拟中转需要独立的模拟结果源。", "entry_invalid")
            self.handoff_origin = self._loopback_origin(test_handoff_origin, {self.allowed, self.result_origin})

    def _loopback_origin(self, url: str, excluded: set) -> tuple[str, str, int]:
        candidate = origin(url)
        scheme, host, _ = candidate
        if (not self._test_mode or scheme != "http" or host not in LOOPBACK_HOSTS
                or candidate in excluded or urlsplit(url).path not in ("", "/") or "?" in url or "#" in url):
            raise BrowserSessionError("测试地址不是独立回环源。", "entry_invalid")
        return candidate

    @staticmethod
    def _matches_document(url: str, approved: tuple[str, str, int] | None) -> bool:
        """只核对源和固定路径，不提取、生成或记录临时查询参数。"""
        if approved is None:
            return False
        try:
            return origin(url) == approved and urlsplit(url).path == RESULT_PATH
        except BrowserSessionError:
            return False

    def permits_result(self, url: str) -> bool:
        return self._matches_document(url, self.result_origin)

    def permits_handoff(self, url: str) -> bool:
        return self._matches_document(url, self.handoff_origin)

    @property
    def result_csp_source(self) -> str:
        sources = []
        for approved in (self.handoff_origin, self.result_origin):
            if approved is not None:
                scheme, host, port = approved
                host = f"[{host}]" if ":" in host else host
                sources.append(f"{scheme}://{host}:{port}{RESULT_PATH}")
        return " ".join(sources)

    def permits(self, url: str) -> bool:
        """入口必须精确匹配；进入之后允许本站各业务页面，仍不得跨源。"""
        try:
            return origin(url) == self.allowed
        except BrowserSessionError:
            return False

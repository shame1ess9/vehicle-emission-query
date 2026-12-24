"""验证码识别与自动提交的可调参数。

默认值写在下面的 CaptchaConfig 里；工具目录下的 captcha_config.json
可以覆盖其中任意一项（键名与字段名一一对应，未知键会被忽略）。
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass, fields, replace
from pathlib import Path

CONFIG_FILE = "captcha_config.json"


class CaptchaConfigError(ValueError):
    """验证码配置文件格式或取值错误；提示语不含车辆数据，可直接显示给使用者。"""


@dataclass(frozen=True)
class CaptchaConfig:
    """Qwen 识别接口、重试节奏与进度快照的配置。"""

    # --- Qwen 视觉接口（单位内部服务；密钥可用 captcha_config.json 提供，通常不需要）---
    endpoint: str = "https://nk.yubosoft.com:8446/v1/chat/completions"
    model: str = "Qwen4-35B-A3B-FP8"
    api_key: str = ""
    timeout_seconds: float = 120.0
    max_tokens: int = 2048

    # --- 识别策略：同图采样 + 多数投票（与 train_v15 的做法一致）---
    temperature: float = 0.7
    samples: int = 3                 # 采样次数，建议 1~5
    parallel_samples: bool = True    # 并行采样提速（结果为多数投票，互不影响）
    prompt: str = "short"            # short：直接要结果行，快；long：train_v15 的逐步描述版

    # --- 传输安全：内网接口为自签证书，默认关闭校验；有正式证书时把 verify_tls 设为 true ---
    verify_tls: bool = False
    ca_file: str = ""                # 可选：自建 CA 的证书文件路径

    # --- 验证码重试：识别失败或站点回「验证码错误」时，重新打开表单换一张验证码再试 ---
    max_attempts: int = 5

    # --- 进度快照：每完成一行写一次「进行中」结果表，最少间隔多少秒（0 表示每行都写）---
    partial_export_interval_seconds: float = 2.0


def _convert(name: str, value, default):
    """按默认值的类型转换配置项；类型不对时明确报错，避免悄悄用错配置。"""
    try:
        if isinstance(default, bool):
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            if isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in {"1", "true", "yes", "on"}:
                    return True
                if lowered in {"0", "false", "no", "off"}:
                    return False
            raise ValueError
        if isinstance(default, int):
            return int(value)
        if isinstance(default, float):
            return float(value)
        return str(value)
    except (TypeError, ValueError):
        raise CaptchaConfigError(f"验证码配置项 {name} 的取值无效") from None


def default_config_path() -> Path:
    """默认配置文件位置：源码运行在本文件旁；打包成 exe 后放在 exe 同目录。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().with_name(CONFIG_FILE)
    return Path(__file__).resolve().with_name(CONFIG_FILE)


def load_config(path: Path | None = None) -> CaptchaConfig:
    """读取配置：没有配置文件时使用默认值；配置文件格式错误时抛出 CaptchaConfigError。"""
    config_path = path if path is not None else default_config_path()
    if not config_path.is_file():
        return CaptchaConfig()
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CaptchaConfigError(f"无法读取 {config_path.name}：{error}") from None
    if not isinstance(raw, dict):
        raise CaptchaConfigError(f"{config_path.name} 必须是 JSON 对象")
    known = {field.name for field in fields(CaptchaConfig)}
    defaults = CaptchaConfig()
    values = {}
    for name, value in raw.items():
        if name not in known:
            continue  # 未知键忽略，方便日后升级配置时不报错
        values[name] = _convert(name, value, getattr(defaults, name))
    config = replace(defaults, **values)
    if config.samples < 1 or config.samples > 8:
        raise CaptchaConfigError("验证码配置项 samples 应在 1~8 之间")
    if config.max_attempts < 1 or config.max_attempts > 20:
        raise CaptchaConfigError("验证码配置项 max_attempts 应在 1~20 之间")
    if config.prompt not in {"short", "long"}:
        raise CaptchaConfigError("验证码配置项 prompt 只能是 short 或 long")
    if not config.endpoint.startswith("https://"):
        raise CaptchaConfigError("验证码配置项 endpoint 必须是 https:// 地址")
    return config


__all__ = ["CaptchaConfig", "CaptchaConfigError", "CONFIG_FILE", "default_config_path", "load_config"]

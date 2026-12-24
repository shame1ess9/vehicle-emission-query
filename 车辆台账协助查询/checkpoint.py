"""本机断点：只存业务结果，不存网页、浏览器状态或验证码。"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from operation_errors import Issue, OperationError


def application_state() -> Path:
    """本机断点/进度目录（Windows 下放在 %LOCALAPPDATA%\\VehicleQueryDesk\\progress）。"""
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VehicleQueryDesk" / "progress"


def file_digest(path: Path) -> str:
    """用文件内容而非文件名区分批次；原表修改后不误用旧进度。"""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def is_locked(exc: sqlite3.Error) -> bool:
    """SQLite 扩展返回码低字节是主码，不依赖本机错误文案。"""
    code = getattr(exc, "sqlite_errorcode", 0)
    return code & 0xFF in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}


class Checkpoint:
    """每完成一项立即事务提交，恢复时按原表行号继续。"""

    def __init__(self, home: Path, fingerprint: str, source: str):
        identity = f"vehicle-v1|{fingerprint}|{source}"
        tag = hashlib.sha256(identity.encode()).hexdigest()
        self.path = home / (tag + ".sqlite3")
        self.lease: sqlite3.Connection | None = None
        self.db: sqlite3.Connection | None = None
        try:
            home.mkdir(parents=True, exist_ok=True)
            self.lease = sqlite3.connect(home / (tag + ".lock.sqlite3"), timeout=.15)
            # 锁由操作系统持有；异常退出会释放，避免两个窗口重复提交同一辆。
            self.lease.execute("BEGIN EXCLUSIVE")
            self.db = sqlite3.connect(self.path, timeout=2)
            self._init_tables()
        except (OSError, sqlite3.Error) as exc:
            self.close()
            issue = Issue.CHECKPOINT_BUSY if isinstance(exc, sqlite3.Error) and is_locked(exc) else Issue.CHECKPOINT_OPEN
            raise OperationError(issue) from None

    def _init_tables(self) -> None:
        with self.db:
            self.db.execute("PRAGMA synchronous=FULL")
            for name in ("finished", "pending"):
                self.db.execute(f"CREATE TABLE IF NOT EXISTS {name} (i INTEGER PRIMARY KEY, result TEXT NOT NULL)")

    def _read(self, *, pending: bool) -> dict[int, dict]:
        sql = "SELECT i,result FROM pending" if pending else "SELECT i,result FROM finished"
        try:
            return {i: json.loads(raw) for i, raw in self.db.execute(sql)}
        except (ValueError, TypeError):
            raise OperationError(Issue.CHECKPOINT_CONTENT) from None
        except sqlite3.Error as exc:
            issue = Issue.CHECKPOINT_BUSY if is_locked(exc) else Issue.CHECKPOINT_OPEN
            raise OperationError(issue) from None

    def load(self) -> dict[int, dict]:
        return self._read(pending=False)

    def pending(self) -> dict[int, dict]:
        """无法确认的请求不计完成；断点和中途导出也保留待核验状态。"""
        return self._read(pending=True)

    def put_pending(self, index: int, marker: dict) -> None:
        try:
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO pending VALUES (?, ?)", (index, json.dumps(marker, ensure_ascii=False)))
        except sqlite3.Error:
            raise OperationError(Issue.CHECKPOINT_SAVE) from None

    def put(self, index: int, result: dict[str, Any]) -> None:
        """只持久化受控字段，不记录原始响应或异常正文。"""
        compact = {key: result[key] for key in ("status", "fields", "reason")}
        reason_code = result.get("reason_code")
        if isinstance(reason_code, str):
            compact["reason_code"] = reason_code
        try:
            with self.db:
                self.db.execute("DELETE FROM pending WHERE i=?", (index,))
                self.db.execute("INSERT INTO finished VALUES (?, ?)", (index, json.dumps(compact, ensure_ascii=False)))
        except sqlite3.Error:
            raise OperationError(Issue.CHECKPOINT_SAVE) from None

    def close(self) -> None:
        """释放失败的初始化或正常关闭；双重关闭也安全。"""
        for connection in (self.db, self.lease):
            if connection is not None:
                try:
                    connection.close()
                except sqlite3.Error:
                    continue
        self.db = self.lease = None

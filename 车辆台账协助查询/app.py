"""车辆台账批量查询的桌面入口（仅 HTTP 批量查询，不需要浏览器）。"""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from batch_gui import BatchPanel


class App:
    """主窗口：只有一个 BatchPanel，关闭窗口时尽量把后台线程收尾。"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.closing = False
        root.title("车辆台账 · 批量查询")
        root.minsize(860, 620)
        self.panel = BatchPanel(root)
        self.panel.pack(fill="both", expand=True)
        root.protocol("WM_DELETE_WINDOW", self.close)

    def _running(self) -> bool:
        worker = self.panel.worker
        return worker is not None and worker.is_alive()

    def close(self) -> None:
        if self.closing:
            return
        if self._running():
            if not messagebox.askokcancel(
                    "退出", "批量查询还在运行，确定要退出吗？\n已经完成的进度会保存在断点里，下次可以接着跑。"):
                return
            self.panel.stop()
            self.closing = True
            self.root.after(200, self._wait_worker)
            return
        self.root.destroy()

    def _wait_worker(self, budget: int = 150) -> None:
        """最多等约 30 秒让后台线程收尾，避免退出时丢掉最后一点进度。"""
        if self._running() and budget > 0:
            self.root.after(200, lambda: self._wait_worker(budget - 1))
            return
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

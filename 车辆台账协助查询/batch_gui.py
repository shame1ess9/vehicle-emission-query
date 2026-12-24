"""批量接口查询的桌面面板（Tk）：把 batch_http 的批量 HTTP 查询做成可视化界面。

- 选择输入/输出 Excel → 点“开始批量查询”；
- 在后台线程里调用 batch_http.run_batch，逐行日志显示在窗口中；
- 停止或出错后会读断点，按看护逻辑自动等待并重试（5xx/超时/断网/夜间停服等），
  直到全部完成或手动停止。
"""
from __future__ import annotations

import threading
from pathlib import Path
from queue import Empty, Queue
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from batch_http import ENTRY_URL, run_batch
from batch_watch import night_wait
from captcha_config import CaptchaConfigError, load_config
from checkpoint import Checkpoint, application_state
from operation_errors import OperationError
from vehicle_flow import load_fingerprinted_rows

BASE_WAIT = 20.0
MAX_WAIT = 1800.0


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


class BatchPanel(ttk.Frame):
    """批量接口查询面板：后台线程运行 batch_http，界面显示进度与日志。"""

    def __init__(self, master):
        super().__init__(master, padding=18)
        self.columnconfigure(1, weight=1)
        self.source = tk.StringVar()
        self.dest = tk.StringVar()
        self.workers = tk.StringVar(value="3")
        self.interval = tk.StringVar(value="1")
        self.batch_size = tk.StringVar(value="10")
        self.batch_pause = tk.StringVar(value="3")
        self.retry_transient = tk.StringVar(value="2")
        self.retry_wait = tk.StringVar(value="30")
        self.status = tk.StringVar(value="等待选择文件")
        self.notice = tk.StringVar(value="输入表与原桌面工具相同（车牌号 / VIN / 发动机号）。")
        self.events: Queue = Queue()
        self.worker: threading.Thread | None = None
        self.stop_event = threading.Event()
        self.log = None
        self._build()
        self.after(120, self._poll)

    # ---------- 界面 ----------
    def _build(self) -> None:
        ttk.Label(self, text="批量接口查询（HTTP，自动识别并填写验证码）",
                  font=("Microsoft YaHei UI", 16, "bold")).grid(row=0, column=0, columnspan=4, sticky="w")

        ttk.Label(self, text="输入 Excel").grid(row=1, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Entry(self, textvariable=self.source).grid(row=1, column=1, columnspan=2, sticky="ew")
        ttk.Button(self, text="选择…", command=self._pick_source).grid(row=1, column=3, padx=(6, 0))

        ttk.Label(self, text="输出 Excel").grid(row=2, column=0, sticky="e", padx=(0, 8), pady=4)
        ttk.Entry(self, textvariable=self.dest).grid(row=2, column=1, columnspan=2, sticky="ew")
        ttk.Button(self, text="选择…", command=self._pick_dest).grid(row=2, column=3, padx=(6, 0))

        options = ttk.Frame(self)
        options.grid(row=3, column=0, columnspan=4, sticky="w", pady=(8, 2))
        self._field(options, "并发", self.workers, 0)
        self._field(options, "间隔(秒)", self.interval, 1)
        self._field(options, "批大小", self.batch_size, 2)
        self._field(options, "批间停顿(秒)", self.batch_pause, 3)
        self._field(options, "5xx/超时重试", self.retry_transient, 4)
        self._field(options, "重试等待(秒)", self.retry_wait, 5)

        actions = ttk.Frame(self)
        actions.grid(row=4, column=0, columnspan=4, sticky="w", pady=10)
        self.start_btn = ttk.Button(actions, text="开始批量查询", command=self.start)
        self.start_btn.grid(row=0, column=0, padx=(0, 6))
        self.stop_btn = ttk.Button(actions, text="停止", command=self.stop, state=["disabled"])
        self.stop_btn.grid(row=0, column=1)

        ttk.Separator(self).grid(row=5, column=0, columnspan=4, sticky="ew", pady=6)
        ttk.Label(self, textvariable=self.status, font=("Microsoft YaHei UI", 12, "bold")).grid(
            row=6, column=0, columnspan=4, sticky="w")
        self.bar = ttk.Progressbar(self, maximum=100)
        self.bar.grid(row=7, column=0, columnspan=4, sticky="ew", pady=6)
        ttk.Label(self, textvariable=self.notice, wraplength=680, foreground="#15435f").grid(
            row=8, column=0, columnspan=4, sticky="w")

        box = ttk.Frame(self)
        box.grid(row=9, column=0, columnspan=4, sticky="nsew", pady=(8, 0))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.log = tk.Text(box, height=14, wrap="none", state="disabled")
        self.log.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.log.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.log.configure(yscrollcommand=scroll.set)
        self.rowconfigure(9, weight=1)

    def _field(self, parent, label, var, column) -> None:
        padx = (0, 0) if column == 0 else (14, 0)
        ttk.Label(parent, text=label).grid(row=0, column=column * 2, sticky="e", padx=padx)
        ttk.Entry(parent, textvariable=var, width=7).grid(row=0, column=column * 2 + 1, sticky="w")

    def _pick_source(self) -> None:
        name = filedialog.askopenfilename(filetypes=[("Excel 工作簿", "*.xlsx")])
        if name:
            path = Path(name)
            previous = self.source.get().strip()
            self.source.set(name)
            dest = self.dest.get().strip()
            auto_dest = (
                str(Path(previous).with_name(Path(previous).stem + "-查询结果.xlsx"))
                if previous else ""
            )
            # 只在“还没填输出”或“输出还是按上一张表自动推导的”时才更新，避免覆盖用户手选的输出
            if not dest or (previous and dest == auto_dest):
                self.dest.set(str(path.with_name(path.stem + "-查询结果.xlsx")))

    def _pick_dest(self) -> None:
        name = filedialog.asksaveasfilename(defaultextension=".xlsx",
                                             filetypes=[("Excel 工作簿", "*.xlsx")])
        if name:
            self.dest.set(name)

    # ---------- 控制 ----------
    def _read_options(self) -> dict:
        def number(var, name, cast, low):
            try:
                value = cast(var.get())
            except (TypeError, ValueError):
                raise ValueError(f"{name} 必须是数字") from None
            if value < low:
                raise ValueError(f"{name} 不能小于 {low:g}")
            return value

        return {
            "workers": number(self.workers, "并发", int, 1),
            "interval": number(self.interval, "间隔", float, 0),
            "batch_size": number(self.batch_size, "批大小", int, 1),
            "batch_pause": number(self.batch_pause, "批间停顿", float, 0),
            "retry_transient": number(self.retry_transient, "重试次数", int, 0),
            "retry_wait": number(self.retry_wait, "重试等待", float, 0),
        }

    def start(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            return
        source, dest = self.source.get().strip(), self.dest.get().strip()
        if not source:
            self.notice.set("请先选择输入 Excel。")
            return
        if not dest:
            self.notice.set("请先选择输出 Excel。")
            return
        if Path(source).suffix.lower() != ".xlsx" or Path(dest).suffix.lower() != ".xlsx":
            self.notice.set("输入、输出都必须是 .xlsx 文件。")
            return
        try:
            options = self._read_options()
        except ValueError as error:
            self.notice.set(str(error))
            return
        self.stop_event = threading.Event()
        self._clear_log()
        self.start_btn.state(["disabled"])
        self.stop_btn.state(["!disabled"])
        self.notice.set("批量查询运行中；停止后可自动续跑（会在需要时等待官网恢复）。")
        self.worker = threading.Thread(
            target=self._run, args=(Path(source), Path(dest), options), daemon=True)
        self.worker.start()

    def stop(self) -> None:
        if self.worker is not None and self.worker.is_alive():
            self.stop_event.set()
            self.stop_btn.state(["disabled"])
            self.notice.set("正在停止…… 已完成的行会保存在断点里。")

    # ---------- 后台线程 ----------
    def _run(self, source: Path, dest: Path, options: dict) -> None:
        final_notice = None
        complete = False
        try:
            config = load_config()
        except CaptchaConfigError as error:
            final_notice = f"验证码配置错误：{error}"
            self.events.put(("done", final_notice))
            return
        wait, stalled = BASE_WAIT, 0
        while not self.stop_event.is_set():
            night = night_wait()
            if night > 0:
                self.events.put(("log", f"官网夜间不提供服务（晚8点至早7点），等待到 07:00（约 {night/3600:.1f} 小时）"))
                self.stop_event.wait(night)
                continue
            try:
                total, finished, pending, untouched = read_progress(source)
            except OperationError as error:
                final_notice = str(error)
                break
            except Exception as error:
                final_notice = f"读取断点失败：{error}"
                break
            self.events.put(("progress", (total, finished, pending, untouched)))
            if pending == 0 and untouched == 0:
                complete = True
                break

            def printer(line: str) -> None:
                self.events.put(("log", line))

            self.events.put(("log", f"—— 开始一轮查询（已完成 {finished}/{total}）——"))
            try:
                run_batch(source, dest, application_state(), config=config,
                          interval=options["interval"], workers=options["workers"],
                          batch_size=options["batch_size"], batch_pause=options["batch_pause"],
                          transient_retries=options["retry_transient"],
                          transient_wait=options["retry_wait"],
                          should_stop=self.stop_event.is_set, printer=printer)
            except OperationError as error:
                final_notice = str(error)
                break
            except Exception as error:
                final_notice = f"运行出错：{type(error).__name__}: {error}"
                break
            if self.stop_event.is_set():
                break
            try:
                total, finished2, pending2, untouched2 = read_progress(source)
            except OperationError as error:
                final_notice = str(error)
                break
            except Exception as error:
                final_notice = f"读取断点失败：{error}"
                break
            self.events.put(("progress", (total, finished2, pending2, untouched2)))
            if pending2 == 0 and untouched2 == 0:
                complete = True
                break
            if finished2 > finished:
                stalled, wait = 0, BASE_WAIT
                self.events.put(("log", f"本轮有进展（{finished} → {finished2}），{wait:g} 秒后继续。"))
            else:
                stalled += 1
                wait = min(MAX_WAIT, max(wait * 2, BASE_WAIT))
                self.events.put(("log", f"本轮无进展，{wait:g} 秒后重试（连续 {stalled} 轮）。"))
                if stalled >= 5:
                    final_notice = f"连续 {stalled} 轮没有新进展（仍有 {pending2} 行待核对），已停止自动重试。"
                    break
            self.stop_event.wait(wait)
        if final_notice is None:
            if self.stop_event.is_set():
                final_notice = "已停止。已完成的行保存在断点里，可再点“开始批量查询”续跑。"
            elif complete:
                final_notice = "全部完成。"
            else:
                final_notice = "已结束。可再点“开始批量查询”从断点续跑。"
        self.events.put(("done", final_notice))

    # ---------- 界面刷新 ----------
    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self._append_log(payload)
                elif kind == "progress":
                    total, finished, pending, untouched = payload
                    self.status.set(f"进度：已完成 {finished} / {total}　待核对 {pending}　未处理 {untouched}")
                    self.bar.configure(value=100 * finished / max(total, 1))
                elif kind == "notice":
                    self.notice.set(payload)
                elif kind == "done":
                    self._finished(payload)
        except Empty:
            pass
        self.after(120, self._poll)

    def _finished(self, notice: str | None = None) -> None:
        self.start_btn.state(["!disabled"])
        self.stop_btn.state(["disabled"])
        if notice:
            self.notice.set(notice)

    def _append_log(self, line: str) -> None:
        if self.log is None:
            return
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear_log(self) -> None:
        if self.log is None:
            return
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

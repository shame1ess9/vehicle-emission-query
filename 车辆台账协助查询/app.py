"""车辆台账协助查询的桌面入口。当前对象只处理窗口，不读写网页和台账。"""
from __future__ import annotations
from pathlib import Path
from queue import Empty
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from browser_policy import BrowserSessionError, OFFICIAL_QUERY_URL, OriginPolicy
from controller import Controller
from operation_errors import Issue, OperationError
from batch_gui import BatchPanel


def create_browser(url: str):
    from browser_session import BrowserSession
    return BrowserSession(url)


class Dashboard:
    def __init__(self, root: tk.Tk, controller=None):
        self.root = root
        self.ctl = controller or Controller(create_browser)
        self.state, self.ticket = "idle", 0
        self.busy = self.closing = self.diagnostic_visible = False
        root.title("车辆台账 · 协助查询")
        root.minsize(720, 520)
        tabs = ttk.Notebook(root)
        tabs.pack(fill="both", expand=True)
        self.main = ttk.Frame(tabs, padding=18)
        self.main.columnconfigure(1, weight=1)
        self._build()
        self.batch = BatchPanel(tabs)
        tabs.add(self.main, text="逐车协助查询（浏览器）")
        tabs.add(self.batch, text="批量查询（HTTP 接口）")
        self._buttons()
        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(90, self._poll)

    def _build(self) -> None:
        ttk.Label(self.main, text="车辆台账 · 逐车协助查询", font=("Microsoft YaHei UI", 16, "bold")).grid(row=0,column=0,columnspan=4,sticky="w")
        self.input, self.output = tk.StringVar(), tk.StringVar()
        self.url = tk.StringVar(value=OFFICIAL_QUERY_URL)
        self.inputs = []
        self._path(1, "输入 Excel", self.input, self._pick_input)
        self._path(2, "输出 Excel", self.output, self._pick_output)
        self._path(3, "官方查询页", self.url, None)
        ttk.Label(self.main, text="已设置官方 VIN 查询入口。验证码由程序自动识别、填写并提交。").grid(row=4,column=1,columnspan=3,sticky="w")
        self.stats = tk.StringVar(value="进度：0 / 0    无法查询：0    查询错误：0")
        self.current = tk.StringVar(value="等待选择文件")
        self.notice = tk.StringVar(value="本工具仅供有权查询的车辆使用。验证码由程序自动识别、填写并提交，运行期间请勿操作浏览器窗口。")
        self.recent = tk.StringVar()
        ttk.Separator(self.main).grid(row=5,column=0,columnspan=4,sticky="ew",pady=9)
        ttk.Label(self.main,textvariable=self.stats,font=("Microsoft YaHei UI",12,"bold")).grid(row=6,column=0,columnspan=4,sticky="w")
        self.bar = ttk.Progressbar(self.main, maximum=100)
        self.bar.grid(row=7,column=0,columnspan=4,sticky="ew",pady=6)
        ttk.Label(self.main,textvariable=self.current,wraplength=660).grid(row=8,column=0,columnspan=4,sticky="w")
        actions = ttk.Frame(self.main)
        actions.grid(row=9,column=0,columnspan=4,sticky="w",pady=12)
        self.controls = {}
        action_labels = [
            ("start", "开始查询"), ("resume", "继续／重新准备本行"), ("pause", "暂停并保存"),
            ("export", "导出 Excel"), ("skip", "跳过本行"), ("view", "查看浏览器"),
        ]
        for index, (cmd, title) in enumerate(action_labels):
            btn = ttk.Button(actions, text=title, command=lambda cmd=cmd: self._request(cmd))
            self.controls[cmd] = btn
            btn.grid(row=index // 3, column=index % 3, padx=(0,6), pady=3)
        ttk.Label(self.main,textvariable=self.notice,wraplength=660,foreground="#15435f").grid(row=10,column=0,columnspan=4,sticky="w")
        ttk.Label(self.main,textvariable=self.recent,wraplength=660).grid(row=11,column=0,columnspan=4,sticky="w",pady=(9,0))

    def _path(self, row, label, var, command) -> None:
        ttk.Label(self.main,text=label).grid(row=row,column=0,sticky="e",padx=(0,8),pady=4)
        entry = ttk.Entry(self.main,textvariable=var)
        entry.grid(row=row,column=1,columnspan=2,sticky="ew")
        if command:
            self.inputs.append(entry)
            btn = ttk.Button(self.main,text="选择…",command=command)
            btn.grid(row=row,column=3,padx=(6,0))
            self.inputs.append(btn)
        else:
            entry.state(["readonly"])

    def _pick_input(self):
        name=filedialog.askopenfilename(filetypes=[("Excel 工作簿","*.xlsx")])
        if name:
            path=Path(name)
            self.input.set(name)
            self.output.set(str(path.with_name(path.stem+"-查询结果.xlsx")))

    def _pick_output(self):
        name=filedialog.asksaveasfilename(defaultextension=".xlsx",filetypes=[("Excel 工作簿","*.xlsx")])
        if name:
            self.output.set(name)

    def _validated_paths(self):
        url = self.url.get().strip()
        if url != OFFICIAL_QUERY_URL:
            raise ValueError("只允许使用默认的官方 VIN 查询入口。")
        try:
            OriginPolicy(url, test_mode=False)
        except BrowserSessionError as error:
            raise ValueError("只允许使用默认的官方 VIN 查询入口。") from error
        input_path, output_path = self.input.get(), self.output.get()
        if not input_path.strip():
            raise OperationError(Issue.INPUT_MISSING)
        if not output_path.strip():
            raise OperationError(Issue.OUTPUT_FORMAT)
        return input_path, output_path, url

    def _request(self, command):
        # 运行中只允许“暂停”，其余动作等当前批次停下后再点。
        if self.busy and command != "pause":
            return
        if command=="skip" and not messagebox.askyesno("跳过","本车将标为人工跳过，而非无法查询。确定吗？"):
            return
        if command=="start":
            try: value=self._validated_paths()
            except (OperationError, ValueError) as e:
                self.notice.set(str(e))
                return
        else:
            value=None
        self.busy=True
        self.notice.set("处理中，请勿重复点击……")
        self._buttons()
        self.ctl.send(command,value)

    def _buttons(self):
        active = {
            "idle": {"start"},
            "hold": {"resume", "skip", "export", "pause", "view"},
            "paused": {"resume", "export"},
            "done": {"export"},
            "halted": {"export"},
        }
        running = {"launching", "preparing", "ready", "waiting", "checking"}
        for name, btn in self.controls.items():
            allow = (not self.closing and name in active.get(self.state, set())
                     and (not self.busy or name == "pause"))
            if self.state in running:
                allow = not self.closing and name == "pause"
            if name == "view":
                allow = allow and self.diagnostic_visible
            btn.state(["!disabled"] if allow else ["disabled"])
        for widget in self.inputs:
            widget.state(["!disabled"] if self.state=="idle" and not self.busy else ["disabled"])

    def _poll(self):
        try:
            while True:
                reply=self.ctl.outbox.get_nowait()
                if reply.get("closed"):
                    self.root.destroy()
                    return
                # 进度推送（progress）不代表本轮动作结束，不解除忙碌状态。
                if not reply.get("progress"):
                    self.busy=False
                self._apply(reply)
        except Empty:
            pass
        self.root.after(90,self._poll)

    def _apply(self, reply):
        """把工作线程的快照投影到窗口控件上。"""
        self.state=reply["state"]
        self.ticket=reply.get("ticket",0)
        self.diagnostic_visible=reply.get("diagnostic_visible", False)
        if "total" in reply:
            done, total=reply["done"],reply["total"]
            self.stats.set(f"进度：{done} / {total}    无法查询：{reply['missing']}    查询错误：{reply['errors']}")
            self.bar.configure(value=100*done/max(total,1))
            prefix=(f"第 {reply['index']} 条  ·  VIN 尾号 {reply['tail']}  |  " if reply["index"] else "")
            self.current.set(prefix + reply["note"])
            self.recent.set("最近结果："+"   ".join(reply["recent"]) if reply["recent"] else "")
        if not reply.get("progress"):
            self.notice.set(reply.get("notice",""))
        self._buttons()

    def close(self):
        if self.closing:
            return
        self.closing=True
        self.batch.stop()
        self._buttons()
        self.notice.set("正在结束浏览器会话。已完成的行可在下次打开时恢复。")
        self.ctl.send("close")


if __name__ == "__main__":
    root=tk.Tk()
    Dashboard(root)
    root.mainloop()

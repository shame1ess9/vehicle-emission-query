# 车辆台账 · 批量查询

读入一份 Excel（车牌号 / VIN / 发动机号），通过官网 + 单位内网 Qwen 验证码识别批量查询车辆环保信息（随车清单），把结果写到新的 Excel。

**最终用户（安装、使用、常见问题）请看 → [安装与使用说明.md](安装与使用说明.md)**
（安装包里放的是纯文本版 [安装与使用说明.txt](安装与使用说明.txt)，记事本可直接打开；两份内容一致）

> 本版本已去掉原来的“浏览器逐车查询”（Playwright/Edge）方式，只保留直接 HTTP 批量查询；运行不再需要浏览器和浏览器驱动。

---

## 快速开始（源码方式）

需要 Windows x64、Python 3.14（含 Tcl/Tk）。**运行期没有第三方依赖**（纯标准库）。

```powershell
python app.py                 # 打开窗口（也可以双击 启动工具.cmd）
python -m unittest discover   # 跑测试
```

源码目录里的 `captcha_config.json` 是验证码识别接口配置；打包成 exe 后，配置放在 exe 同目录。

## 打包成安装包

```powershell
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --onefile --windowed --name "车辆台账批量查询" app.py
```

生成 `dist\车辆台账批量查询.exe`。安装包（exe + 配置 + 模板 + 说明 + 安装/卸载脚本）在桌面
`车辆台账批量查询-安装包\`，压缩包为 `车辆台账批量查询-安装包.zip`。

> 模块 `vehicle_flow.py` 以前叫 `workflow.py`。PyInstaller 的 plugins 里有一个 `workflow` 第三方包的 hook，同名会打包失败，所以改了名。

## 命令行（可选）

```powershell
python batch_http.py "输入.xlsx" "输出.xlsx" --workers 6 --interval 0.3 --batch-size 50 --batch-pause 0
python batch_watch.py "输入.xlsx" "输出.xlsx" --workers 6 --interval 0.3 --batch-size 50 --batch-pause 0 --max-stalled 0
```

- `batch_http.py`：跑一批（内置 5xx/超时重试、夜间停服等待）。
- `batch_watch.py`：反复运行 `batch_http.py` 直到全部完成（自动看护、等待重试；`--max-stalled 0` 表示不因长期无进展退出）。
- 两者与窗口版共用同一份断点（`%LOCALAPPDATA%\VehicleQueryDesk\progress`，按原表内容 + 查询入口区分）。

## 目录

| 文件 | 作用 |
|---|---|
| `app.py` | 桌面入口（Tk 窗口） |
| `batch_gui.py` | 窗口界面、后台线程、看护逻辑 |
| `batch_http.py` | HTTP 批量查询核心 |
| `batch_watch.py` | 命令行看护（自动重启） |
| `captcha_config.py` / `captcha_config.json` | 验证码识别配置 |
| `captcha_solver.py` | Qwen 验证码识别（采样投票 + 自算答案） |
| `vehicle_flow.py` | 行校验、结果拼装、跳转与安全路径等公共逻辑 |
| `vehicle_data.py` / `vehicle_parser.py` / `vehicle_workbook.py` / `vehicle_schema.py` | 结果结构、清单解析、Excel 读写、字段定义 |
| `checkpoint.py` | SQLite 断点（每行提交） |
| `operation_errors.py` | 面向用户的错误文案 |
| `browser_policy.py` | 官方入口/受信域名等常量与 URL 来源校验 |
| `test_*.py` | 单元测试（合成数据，不访问真实官网/车辆） |

## 行为要点

- 每完成一行立即写 SQLite 断点 + 更新 `<输出名>-进行中.xlsx` 快照（按配置节流）。
- 官网 401/403/407/429 → 立即停止并保留进度；5xx/超时/断网 → 自动等待重试；夜间（20:00–07:00）→ 等到 07:00。
- 只有全部完成（待核对为空）才写出最终结果文件；中途停止不会另存 `-N` 文件，只更新“进行中”快照。
- 官网结果页跳转变了（443 跳 `/HJ1350/` 单页空壳）时，自动改取 `:8090` 上带 key 的清单页。
- 断点按输入文件内容哈希区分：原表被修改 → 视为新表。

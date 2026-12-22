# ZenCloak 0.9.0

基于 CloakBrowser stealth 内核 + 官方 Google Chrome 双主力架构的个人指纹浏览器。本版本重点带来 **多应用工作台（应用多开 / 代理池 / 2·4 分屏）**、**Windows Named Mutex 单实例锁**，并**彻底修复退出后僵尸进程与托盘图标残留**。完整变更见 [CHANGELOG.md](CHANGELOG.md)。

## 新增功能

- **工作台二级视图（`档案管理 | 工作台`）**：
  - 内置 Muse / ChatGPT / Claude / Gemini / X·Grok 官方矢量 SVG Logo，支持自由增删自定义应用
  - **应用多开**：单屏账号快切 + 一体化圆角舞台卡片（换节点、刷新、弹出独立窗、停止）与绿色「运行中」徽标高亮
  - **代理池**：集中管理 Mihomo 订阅与单链节点池，批量测速并一键绑定账号
  - **多屏工作台**：2 分屏 / 4 分屏独立槽位，支持单格放大、刷新、弹出独立窗与下拉/弹窗自动避让
- **DWM 硬件裁剪宿主（`ZenCloakClipHost`）**：离屏无闪烁启动 `--app` 真实指纹窗口，裁掉 30px 标题栏与 7px 边框并隐藏多余任务栏图标，100% 复用既有指纹、扩展、Cookie 与独立 Mihomo 代理

## 修复

- **彻底修复退出后 `pythonw.exe` 僵尸进程与托盘 `Z` 图标残留**：托盘退出改为立即返回并异步 `window.destroy()` 走完 `main()` 清理，`POST /api/shutdown` 复用同一链路，并加 `10s` `TerminateProcess` 看门狗兜底，消除在 `pystray` Win32 回调中同步调用 `os._exit(0)` 导致的 `ExitProcess` 死锁
- **彻底修复 `zencloak.lock` 残留弹「已在运行」**：Windows 单实例锁升级为内核级 Named Mutex（`CreateMutexW` + `WAIT_ABANDONED`）
- **修复视口裁切、跨线程 `GetParent` 空句柄与 TSF 输入法隔离**：`viewport=None` + CDP 清除指标覆盖、`SWP_ASYNCWINDOWPOS`、每窗口独立 COM STA 线程并屏蔽 `ISC_SHOWUICOMPOSITIONWINDOW`
- **工作台安全与稳定性加固（473 passed）**：补齐 64 位 `GetWindowTextW` 签名与独立 `WinDLL`、`ZenCloakClipHost` 模块级注册与并发锁、先 `SetParent(hwnd, 0)` 脱离再销毁宿主、`GetMessageW` 零空闲唤醒、严格 ID/坐标/代理绑定/`app_url` 校验，并修复 `<select>` `ws.overlayLocks` 泄漏与 ReDoS

## 已知边界

- Windows 11 跨进程 `SetParent` 嵌入模式下，豆包输入法等 TSF 输入法仍可能偶发候选框位置偏移，需要原生体验时可使用工具条「弹出独立窗」。

## 安装

本版本提供**两个安装包**，装出来的程序完全一样，都无需管理员权限，区别只在打包方式：

| 文件 | 启动速度 | 打包形式 | 适合场景 |
|---|---|---|---|
| `ZenCloak-Setup-0.9.0-dir.exe` | **约 1-2 秒** | 文件夹 | 日常使用（推荐） |
| `ZenCloak-Setup-0.9.0.exe` | 约 20 秒 | 单个文件 | 拷到 U 盘携带 |

单文件版每次启动都要先把内部依赖解压到临时目录，多出的约 18 秒就花在这里；文件夹版依赖已在磁盘上就位，启动即开。

安装时可选勾选「安装后立即下载 CloakBrowser 内核」；不勾选则首次启动 CloakBrowser 档案时自动下载约 200MB 内核到 `~/.cloakbrowser/`；若使用「Google Chrome（官方正式版）」内核，直接使用本机已安装的 Chrome，无需额外下载内核。

## 环境要求

Windows 10 / 11（x64）

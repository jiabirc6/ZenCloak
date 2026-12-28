# ZenCloak

[![主页](https://img.shields.io/badge/主页-GitHub%20Pages-black)](https://zc.190003.xyz/)

English documentation: [README.md](README.md)

基于 stealth Chromium 内核构建的个人指纹浏览器桌面客户端。

> 新手请先看：[ZenCloak 新手使用教程](docs/zencloak-tutorial.md)

主页：<https://zc.190003.xyz/>（源码在 [`site/`](site/)）

ZenCloak 以「指纹档案」为单位管理多个浏览器身份：每个档案拥有独立的指纹种子、代理、持久化会话和类人行为设置，一键启动真实浏览器窗口。

## 📦 版本亮点

**v0.12.0**
- **全局扩展库 & 书签模板**（`core/global_library.py`）：一次导入扩展目录或 `.crx`，按全部档案或标签自动挂载；启动档案自动补齐常用书签且不覆盖已有书签
- **内置 2FA（TOTP 动态验证码）+ 账号状态卡**（`core/totp.py`）：DPAPI 加密存盘、档案页实时显示 6 位验证码与倒计时、侧边栏账号状态徽标，并支持按 AI 令牌单独授权 `get_totp_code`
- **Cookie Robot 一键自动养号**（`core/cookie_robot.py`）：预设/自定义站点包 + 后台无头拟人滚动停留 + 完成后自动关闭
- **多机端到端加密同步**（`core/sync.py`）：基于本地/NAS 共享目录或 WebDAV 的 AES-256 加密 + SHA-256 防篡改一键推送/拉取合并
- **动作录制器、Network 抓包 & 报错现场截图**：浏览器操作一键录制成定时任务步骤；远程 MCP 新增 `get_network_responses` 直读接口 JSON，报错自动留存现场截图可在审计日志一键回看
- **代理节点自动故障转移（Failover）& 分屏多窗口同步器**：启动前检测节点并优先切换同地区最快备用节点（全挂则 Fail-Closed 阻止启动）；多屏工作台支持主控→从控随机延迟同步与一键广播网址（504 项测试全绿）

**v0.11.0**
- **单 AI 细粒度权限与档案白名单**：支持为每个 AI 令牌独立限定可访问的浏览器档案，并按令牌覆写 `act_page` 交互权限（跟随全局 / 强制允许 / 强制禁止）
- **新增远程 MCP 工具与人工接管协作**：新增 `wait_for_selector`、`batch_health_check` 与 `request_human_takeover`（AI 遇验证码/2FA 时桌面端弹出接管横幅，支持一键定位或无头转有头窗口接管）
- **轻量定时任务（Mini-RPA）**：设置页新增「定时任务」页签，按间隔自动唤醒指定指纹档案、打开网址并执行 `act_page` 动作步骤，支持无头执行与完成后自动关闭
- **应用内更新检测**：启动时静默检查 GitHub Releases 最新版本，设置页提供一键下载安装包与变更日志预览
- **UI 版面精修与发布前代码审查加固（497 passed）**：设置页三页签重构、3 列指纹网格、本机指纹一键克隆按钮及全量安全/并发加固

**v0.10.0**
- **远程 Streamable HTTP MCP 入口（`/mcp`）**：支持云端 AI 与自主 Agent（Muse、Claude、ChatGPT、OpenClaw 等）通过自建隧道（Cloudflare Tunnel / Tailscale / ZeroTier）远程操控指纹档案；独立固定端口（默认 `127.0.0.1:18923`）仅暴露 `/mcp`，物理隔离 `/api/*` 与桌面 UI，本地 stdio MCP 零改动
- **每个 AI 独立令牌 & 来源审计**：按 AI 名称独立生成 32 字节随机令牌（Windows DPAPI 加密存盘、不进备份与日志，支持独立复制/刷新/改名/吊销）；审计日志自动标注来源 AI 名称并支持按 AI 筛选排查报错
- **远程启动后台无头运行（`headless_launch`）**：设置页一键开启，远程 AI 启动的浏览器在后台无窗口静默运行，不打扰日常工作（桌面端手动启动不受影响）
- **全维度安全与稳定加固（486 passed）**：Host 头白名单防 DNS Rebinding、令牌+IP 双维度限流、120s 超时、`act_page` 默认禁用、远程截图直出 base64 PNG、远程/导出代理密码脱敏、Zip Slip 与 SSRF 全面加固、R6 本机硬件指纹克隆（`/api/profiles/clone-local`）、指纹体检升级（Canvas/WebRTC/WebGL/UA-CH）及 GitHub Actions CI

**v0.9.0**
- 新增 **工作台（应用多开 / 代理池 / 2·4 分屏多屏工作台）**：内置 Muse / ChatGPT / Claude / Gemini / X 官方矢量 Logo 预设并支持自定义应用；100% 复用既有独立指纹档案、扩展、Cookie 与 Mihomo 代理出口
- **无闪烁 `--app` 嵌入与 DWM 硬件裁剪宿主（`ZenCloakClipHost`）**：屏外启动消除闪烁，每窗口独立 COM STA 线程裁掉 30px 标题栏与 7px 边框，并修复 `viewport=None` 右侧视口裁切
- **Windows Named Mutex 单实例锁**：升级为内核级 `CreateMutexW`（支持 `WAIT_ABANDONED` 接管），根治异常退出后 `zencloak.lock` 残留弹「已在运行」
- **彻底修复退出后托盘图标与僵尸进程残留**：托盘退出改为异步关闭 `window.destroy()` 走完 `main()` 清理，并增加 `TerminateProcess` 看门狗兜底，避免在 `pystray` Win32 回调里同步调 `os._exit(0)` 死锁

**v0.8.0**
- 接入 **官方 Google Chrome 正式版内核** 替换标准 Chromium：自动探测本机 Chrome，隐藏自动化横幅与 `webdriver` 标记，保留完整 DRM/音视频解码与官方更新链路，兼容旧档案自动迁移
- **Fail-Closed 代理防泄漏加固**：代理模式强制禁用 QUIC / 非代理 WebRTC UDP / 本地 DNS 解析，并写入 `Preferences`、`profile.name` 与省内存参数；支持一键清理缓存（保留登录态）
- **代理生态补齐**：支持单行/批量多协议分享链接导入节点池（`vless/vmess/trojan/ss/hy2/tuic/socks5/http`）、动态代理一键换 IP（带 SSRF 防护）、实时外联域名日志及启动前跨区时区防呆
- **多开效率升级**：常用档案星标置顶（★）、每档案实时内存占用（MB）显示、一键定位窗口与网格 / 左控右窗多窗口平铺

**v0.7.0**
- AI 浏览器控制增强：MCP 新增 `snapshot_page`（ARIA 结构化快照）、`act_page`（批量步骤执行）及不抢焦点的后台 `open_url`
- 单实例再次启动自动唤醒隐藏窗口，托盘默认左键直接显示
- 每档案扩展管理（支持未打包目录 / `.crx` 及商店 ID 固定）
- 内置 mihomo 国内直连分流（`cn_direct`）、浅色/深色主题、档案搜索与标签、Cookie 导入导出、启动自动对齐出口 IP 时区、自定义下载/导出目录、原地翻译及退出死锁修复

**v0.4.0**
- 浏览器内核可插拔：CloakBrowser（默认）之外，可选实验性 Firefox stealth 内核 Camoufox（`pip install "zencloak[camoufox]"`），以及无隐身的标准 Chromium 保底
- 加密全量备份 / 恢复：档案 + 登录态打包为 AES-256 口令加密压缩包，运行中档案自动跳过
- TTS 语音包伪装：按档案语言重写语音列表，消除「语音包国家 ↔ IP 国家」检测异常
- CDP attach：外部 Playwright / Selenium 脚本可直接接入运行中的档案浏览器
- 时区扩充至 56 个、语言 39 种（含 zh-TW / zh-HK 繁体），UI 全新设计

**v0.3.0**
- 内置 Mihomo 代理：订阅导入 / 刷新 / 删除、机场节点自动展开、并发真实延迟测速、出口 IP 检测
- 指纹体检报告：一键深检 webdriver、WebRTC 泄漏、Canvas 噪声、UA 与配置生效
- 出口 IP 一致性预检：时区 / 语言与 IP 归属地不符时警告并一键修正
- MCP Server：AI 助手（ZCode / Claude Desktop / Cursor）直接操控指纹浏览器
- 回收站、批量启停、档案导入导出复制

完整变更记录见 [CHANGELOG.md](CHANGELOG.md)。

## 下载安装

最新版本：[ZenCloak Setup](https://github.com/jiabirc6/ZenCloak/releases/latest)

每个版本都提供**两个安装包**，装出来的程序完全一样，都无需管理员权限，区别只在打包方式：

| 文件 | 启动速度 | 打包形式 | 适合场景 |
|---|---|---|---|
| `ZenCloak-Setup-<版本>-dir.exe` | **约 1–2 秒** | 文件夹 | 日常使用 |
| `ZenCloak-Setup-<版本>.exe` | 约 20 秒 | 单个文件 | 拷到 U 盘携带 |

单文件版每次启动都要先把内部依赖解压到临时目录，多出的约 18 秒就花在这里；文件夹版依赖已在磁盘上就位，启动即开。**拿不准就随便选一个** —— 以后想换，装另一个即可。

首次启动浏览器档案时，若本机没有 CloakBrowser 内核，ZenCloak 会自动下载约 200MB 的 stealth Chromium 二进制并缓存在 `~/.cloakbrowser/`。

## 特性

- 多指纹档案：指纹种子、56 种时区、39 种语言、屏幕、CPU 核数、设备内存、User-Agent，并支持 R6 本机硬件指纹克隆（`/api/profiles/clone-local`）
- 多主力浏览器内核：CloakBrowser（默认）、官方 Google Chrome 正式版（`chrome`）、实验性 Camoufox（Firefox stealth）
- 多应用工作台（`档案管理 | 工作台`）：内置 Muse / ChatGPT / Claude / Gemini / X 等应用预设与自定义站点，支持单屏快切、集中代理池与 DWM 硬件裁剪 2/4 分屏多开
- 内置 Mihomo 代理：订阅与多协议单链节点池导入（`vless/vmess/trojan/ss/hy2/tuic/socks5/http`）、并发真实延迟测速、`cn_direct` 国内直连分流、Fail-Closed 防泄漏硬化与换 IP 回调
- HTTP / SOCKS5 手动代理，密码使用 Windows DPAPI 加密落盘并在档案导出/远程 MCP 中自动脱敏
- 一致性预检与自动时区：全量 HTTPS 出口 IP 归属地比对，支持一键修正或启动自动对齐
- TTS 语音包伪装与升级版指纹体检：覆盖 webdriver、WebRTC IPv4/IPv6/真实公网 IP 泄漏、Canvas 同页稳定性、WebGL 软渲染检测、UA Client Hints 与配置核验
- 类人行为（`humanize`）、每档案扩展管理（目录 / `.crx`）、Cookie 导入导出、原地翻译与加密全量备份（AES-256）
- 本地 & 远程双模 MCP Server：同时支持本机 stdio（`zencloak-mcp`）与远程 Streamable HTTP（`/mcp`，多 AI 独立令牌 + 后台无头运行 + 来源审计，见 [docs/mcp.md](docs/mcp.md)）
- CDP attach 模式：外部 Playwright / Selenium 脚本可直接接入运行中的档案（见 [docs/attach.md](docs/attach.md)）
- 本地 API 只监听 `127.0.0.1` 随机端口，Bearer 令牌与 Host 防 DNS Rebinding 双重保护

## 环境要求

- Windows 10 / 11（x64）
- Python 3.12（仅开发模式需要）
- Node.js 不需要，但本机需要可用的 CloakBrowser binary

## 安装

```powershell
python -m pip install -e .
python -m cloakbrowser install   # 下载 stealth Chromium 二进制
```

## 启动

安装包用户：从开始菜单快捷方式启动即可（无控制台窗口）。

开发模式可以在 PowerShell 中启动：

```powershell
python -m zencloak
```

> 注意：`python -m zencloak` 运行期间不要关闭 PowerShell 窗口，否则应用会退出。

两个安装包的启动速度差别见[下载安装](#下载安装)。若想自行构建安装包（含快速启动的 onedir 版本），见 [docs/packaging.md](docs/packaging.md)。

## 使用

1. 首次启动后，左侧默认出现「本地档案」。
2. 点击「新建档案」创建新身份，按需配置指纹、代理和行为参数。
3. 点击「保存」写入 `~/.zencloak/profiles/`。
4. 点击「启动」打开该档案对应的 CloakBrowser 窗口，浏览器数据写入 `~/.zencloak/data/<档案ID>/`。
5. 档案运行中可点击检测站点按钮，直接在指纹浏览器里打开对应检测页面。

## 数据目录

```
~/.zencloak/
├── profiles/          # 指纹档案 JSON
└── data/              # 每个档案的持久化浏览器数据
```

## 项目结构

```
src/zencloak/
├── app.py                  # 桌面入口：uvicorn + pywebview + 托盘
├── api.py                  # 本地 FastAPI 接口 + /mcp 路由
├── mcp.py                  # 本地 stdio MCP Server（zencloak-mcp）
├── core/
│   ├── remote_mcp.py       # 远程 Streamable HTTP MCP、多 AI 令牌与审计
│   ├── workspace.py        # DWM 硬件裁剪宿主与 2/4 分屏工作台管理
│   ├── workspace_store.py  # 工作台应用与布局持久化
│   ├── sessions.py         # 浏览器会话管理、无头启动与页面操作
│   ├── launchers.py        # CloakBrowser / 官方 Chrome / Camoufox 适配器
│   ├── mihomo.py           # 内置 Mihomo 代理与真实延迟测速
│   ├── subscriptions.py    # 订阅导入 / 机场节点展开 / 刷新
│   ├── proxy_uri.py        # 多协议单链解析与 SSRF 链接校验
│   ├── chromium_hardening.py # Fail-Closed 代理硬化与原生 Preferences
│   ├── extensions.py       # 每档案扩展与安全 .crx 导入
│   ├── cookies.py          # Cookie SQLite/Netscape/JSON 导入导出
│   ├── fingerprint.py      # 指纹参数与 R6 本机克隆
│   ├── consistency.py      # HTTPS 出口 IP 与指纹一致性预检
│   ├── health.py           # 指纹体检探测脚本与报告
│   ├── backup.py           # AES-256 加密备份 / 恢复
│   ├── lock.py             # Windows Named Mutex 单实例锁
│   ├── shutdown.py         # 统一退出清理与 TerminateProcess 看门狗
│   └── secrets.py          # Windows DPAPI 加密存储
└── ui/                     # 桌面 UI（HTML / CSS / JS）
```

## AI 助手集成（MCP）

ZenCloak 同时内置 **本机 stdio MCP**（ZCode / Claude Desktop / Cursor / Codex）与 **远程 Streamable HTTP MCP**（支持云端 Agent 通过自建隧道接入，含多 AI 独立令牌、后台无头运行与来源审计日志）。配置方法与工具列表见 [docs/mcp.md](docs/mcp.md)。

## 测试

```powershell
python -m pytest
```

包含真实 CloakBrowser 冒烟测试，会验证 `navigator.webdriver=false`、UA 无 Headless 痕迹、插件列表正常。

## 常见问题

**为什么直接打开 `src/zencloak/ui/index.html` 是坏的？**

UI 需要本地 API 才能读取档案。请始终通过安装后的 ZenCloak 程序或 `python -m zencloak` 启动；直接打开 HTML 会显示未连接提示。

**启动时出现 `Update available: cloakbrowser ...` 是什么？**

这是 CloakBrowser 的升级提示，不影响运行。当前 v146 内核免费且无需登录；升级最新内核可能需要 CloakBrowser 账号或授权，按需决定即可。

**代理密码存在哪里？**

已使用 Windows DPAPI 加密后保存在档案 JSON 中，仅本机当前用户可解密。请勿把 `~/.zencloak/` 或项目内档案文件提交到公开仓库。

## 许可

本项目包装与客户端代码采用 MIT 许可，见 [LICENSE](LICENSE)。CloakBrowser 二进制使用其自身许可，详情见 [CloakBrowser BINARY-LICENSE](https://github.com/CloakHQ/CloakBrowser/blob/main/BINARY-LICENSE.md)。请仅将本工具用于合法、已获授权的场景。

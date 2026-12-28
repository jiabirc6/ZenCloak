# ZenCloak 更新日志

## v0.12.0（2026-12-28）

### 新增功能（8 大核心生产力与 AI 闭环升级）

- **全局扩展库 & 书签模板（`core/global_library.py`）**：设置页新增「扩展与同步」页签，支持一次性导入未打包扩展目录或 `.crx` 文件，按「全部档案 / 指定标签」自动挂载；支持配置全局书签模板，启动档案时自动补齐到书签栏且不覆盖已有书签
- **内置 2FA（TOTP 动态验证码）+ 账号状态卡（`core/totp.py`）**：档案基本信息页新增账号状态标注（正常 / 待验证 / 受限 / 已封禁，左侧列表自动带状态徽标）与 2FA 密钥（DPAPI 加密存盘、支持 Base32 与 `otpauth://`），实时显示 6 位验证码与倒计时并支持一键复制；远程 MCP 新增 `get_totp_code(profile_id)`（默认关闭，需按 AI 令牌单独勾选开启）
- **Cookie Robot 一键自动养号（`core/cookie_robot.py`）**：顶部「`…` 更多操作」新增「一键自动养号」，内置综合国际 / 跨境电商 / 社媒内容三组预设站，支持自定义网址、每站停留秒数、拟人随机滚动、后台无头执行与完成后自动关闭
- **多机端到端加密同步（`core/sync.py`）**：支持本地/NAS 共享目录与 WebDAV 两种模式，复用 AES-256 加密归档并带 SHA-256 防篡改校验，支持一键检测远端、推送与拉取合并
- **动作录制器 → 一键生成定时任务（`core/page_ops.py`）**：设置页「定时任务」支持对运行中档案点击「录制动作」，自动记录点击/输入/回车步骤（自动跳过密码框），停止后一键填入 `steps` JSON
- **远程 MCP Network 抓包读取 + 报错现场截图回看**：新增 `get_network_responses(profile_id, url_filter, limit)` 读取 XHR/Fetch/JSON 接口响应；远程工具调用报错时自动截取当前画面存盘（保留最近 30 张），在审计日志中可一键点击「查看现场」预览
- **代理节点自动故障转移（Failover，`core/mihomo.py`）**：档案代理页新增「启动前自动故障转移」开关，节点不可达时自动优先切换同地区延迟最低的可用备用节点；全部失败则 Fail-Closed 阻止启动，绝不泄漏真实 IP
- **分屏多窗口同步器（Synchronizer，`core/synchronizer.py`）**：工作台「多屏工作台」顶部新增同步器控制条，支持选定主控窗并带随机拟人延迟（默认 50~220ms）同步操作至其余运行中窗口，以及一键「同步打开网址」广播栏

### 修复与安全加固

- **修复「`…` 更多操作」下拉菜单被下方表单遮挡**：液态玻璃模式下为 `.toolbar` 补齐 `position: relative; z-index: 30`、`.panel` 设为 `z-index: 1`，并给 `.menu` 增加 `max-height` 滚动防小屏截断
- **v0.12.0 发布前代码审查全量修复（504 项测试通过）**：
  - 补齐 `duplicate` / `recycle-bin` / `restore` / `apply-ip-timezone` / `proxy-bind` 5 处接口的 `totp_key` 脱敏，以及跨机 DPAPI 无法解密 `totp_key` 时的优雅降级
  - 限制 Playwright `response` 捕获跳过 SSE 流式响应与超大正文，防止阻塞会话线程；同步器跨页导航自动重注入录制器并加生命周期锁；统一 `GlobalLibraryStore` 单实例共享锁；补齐同步并发互斥锁、Cookie Robot 标签页防护与前端多处边界修复

---

## v0.11.0（2026-12-28）

### 新增功能

- **AI 令牌细粒度权限与档案白名单**：每个远程 AI 令牌支持在设置页单独配置「可访问的档案白名单」（空列表为全部档案）与独立 `act_page` 覆写（跟随全局 / 强制允许 / 强制禁止），`list_profiles`、`list_sessions` 与所有按档案操作的工具均自动生效并记入审计日志
- **新增远程 MCP 工具与人工接管协作**：
  - `wait_for_selector`：支持语义选择器等待并返回最新快照
  - `batch_health_check`：一键对白名单内所有运行中档案执行批量指纹体检并汇总问题项
  - `request_human_takeover`：远程 AI 遇到滑块/验证码/2FA 时通知桌面端顶部弹出接管横幅，支持「定位窗口 / 有头重启接管 / 已处理」
- **轻量定时任务（Mini-RPA，`core/scheduler.py` + `/api/tasks`）**：设置页新增「定时任务」页签，支持按间隔（5–10080 分钟）自动唤醒指定指纹档案、打开网址并顺序执行 `act_page` 动作步骤，支持无头模式、完成后自动关闭与立即运行，持久化至 `data/tasks.json`
- **应用内更新检测（`core/updater.py` + `/api/update/*`）**：启动时静默检查 GitHub Releases 最新版本，有新版本时侧边栏底部与设置按钮自动显示角标；设置页「软件更新」卡片支持手动检查、完整变更日志预览与一键打开官方安装包下载
- **设置页与配置版面精修**：设置弹窗拆分为「外观与风格 / 远程 MCP / 定时任务」三页签，代理与行为页采用分组卡片，指纹页重构为 3 列网格，并新增「本机硬件指纹克隆（R6）」一键按钮

### 修复与安全加固

- **发布前代码审查全量修复（497 项测试通过）**：
  - 修复远程 `act_page` `goto` 大小写/空格绕过 SSRF 校验的 Critical 漏洞，并将目标 URL 校验移入 `_call_tool` 工作线程内统一记录审计日志
  - 收紧 `/api/update/open` URL 校验（`urlsplit` 严格校验 `https://github.com/jiabirc6/ZenCloak/releases*`，拦截路径穿越与非官方域名），离线/失败结果不再缓存 30 分钟
  - 强化 `TaskScheduler` 同档案并发互斥（`_running_profiles`）、启动超时与退出事件响应，补齐 `PATCH /api/tasks` 与 `PATCH /api/remote-mcp/tokens` 入参校验及 `SessionError` 状态码映射
  - 修复桌面端人工接管轮询竞态与按钮防重入，补齐错误提示与任务表单双列排版

---

## v0.10.0（2026-12-26）

### 新增功能

- **远程 MCP 入口（Streamable HTTP，`/mcp`）**：
  - 支持云端/远程 AI 助手与自主 Agent 通过标准 MCP Streamable HTTP 协议调用 ZenCloak 现有工具集；本地 stdio MCP（`zencloak-mcp`）保持原样零改动
  - **默认关闭 & 独立端口隔离**：开启后在独立固定端口（默认 `127.0.0.1:18923`，可在设置页修改）按需监听，**仅挂载 `/mcp`**，不暴露 `/api/*` 与桌面 UI；关闭时端口停止监听、主应用 `/mcp` 返回 404
  - **多 AI 独立令牌与来源审计**：
    - 支持为每个 AI/Agent 创建独立 32 字节随机访问令牌（与本地 `api.json` 令牌完全隔离），Windows 下经 DPAPI 加密存盘于 `remote_mcp.json`（不进备份/导出/日志），`hmac.compare_digest` 校验；支持独立复制、刷新、重命名、吊销，并自动无损迁移旧单令牌配置
    - 审计日志（`logs/remote_mcp_audit.jsonl`）自动标注来源 AI 名称（`client_name`）与工具名、档案名、结果、耗时，绝不记录令牌与页面正文，设置页支持按来源 AI 筛选排查报错
  - **多层安全防护**：
    - **Host 头白名单**防 DNS Rebinding：默认仅放行本机（`127.0.0.1` / `localhost` / `::1`），需在设置页显式添加隧道域名，其余 Host 一律返回 421
    - **双维度限流 & 超时保护**：按「令牌 + 来源 IP」及「令牌全局」每分钟 60 次滑动窗口限流（429），单次工具调用 120 秒超时保护
    - **工具权限分级**：默认开放只读与会话基础类工具（含 `snapshot_page`），交互动作类 `act_page` 默认禁用，需在设置页手动开启
    - **远程截图直出图片**：`screenshot_page` 在远程模式直接返回 base64 PNG 图片内容（MCP `ImageContent`），本地 stdio 仍返回 PNG 路径
  - **远程启动后台无头运行（`headless_launch`）**：设置页可选开关，开启后远程 MCP 启动档案时以 `headless=True` 静默后台运行（不弹窗口不打扰日常工作，兼容 CloakBrowser / Chrome / Camoufox），不影响桌面端手动启动
  - **AI 令牌细粒度权限与白名单**：每个独立令牌支持配置专属「允许访问的档案白名单」（空列表为全部档案）与独立 `act_page` 覆写开关（跟随全局 / 强制允许 / 强制禁止），`list_profiles`、`list_sessions` 与所有按档案操作的工具均自动生效并写入审计日志
  - **新增远程 MCP 工具与人工接管协作**：新增 `wait_for_selector`（语义选择器等待）、`batch_health_check`（白名单内运行中档案一键批量体检）与 `request_human_takeover`（验证码/2FA 场景通知桌面端弹出接管横幅，支持「定位窗口 / 有头重启接管 / 已处理」）
  - **轻量定时任务（Mini-RPA，`core/scheduler.py` + `/api/tasks`）**：设置页新增「定时任务」页签，支持按间隔自动唤醒指定指纹档案、打开网址并顺序执行 `act_page` 动作步骤，支持无头执行、完成后自动关闭、启停切换与立即运行，持久化至 `data/tasks.json`
  - **设置页「远程 MCP」区块**：中文风险提示、总开关、端口与 `0.0.0.0` 二次确认开关、Host 白名单、多 AI 令牌管理卡片、动作权限与无头运行开关、带来源筛选的最近调用日志面板

### 修复

- **修复 `fingerprint_health_check` 探测页导航竞态（409 `Execution context was destroyed`）**：`_execute_probe` 创建临时空白页期间抑制 `_on_new_page` 自动跳转至 `start_url`，并增加瞬态上下文销毁自动重试（最多 3 次），彻底解决无头/有头模式下指纹体检被起始页重定向打断的问题
- **v0.10.0 全维度代码审查加固（安全 / 并发 / 防风控 / 工程化）**：
  - 安全：远程 MCP `list_profiles` 与档案导出彻底脱敏 `proxy.password`（远程同步脱敏 `proxy_rotation_url`）；远程 `open_url`/`act_page` 拦截本机与内网地址；`.crx` 导入与 `backup.py` 恢复补齐 Zip Slip/Zip Bomb 与孤立 `data/` 防护；订阅与换 IP 链接统一做 DNS 解析内网 SSRF 与 `file://` 拦截；主 API 补齐 `hmac.compare_digest`、Host 防 DNS Rebinding 与安全响应头
  - 并发与稳定性：`workspace.py` 补齐 `_saved` 锁保护并降频进程扫描、拆出 `workspace_store.py`；`mihomo.py` 移出全局锁外下载、原子写盘、尾部日志读、并发测速独立 ID 与 64 位 `OpenProcess` 签名；`sessions.py` 清理 3 份重复 `_maximize_via_cdp` 并拆出 `cdp_ops.py`、异常退出立刻唤醒队列等待者、安全 `detach` CDP、并行 deadline join；`launchers.py` 修复 `pw.stop()` 泄漏；`ProfileStore` 加锁与原子写盘
  - 防风控与前端：升级 `health.py` 判定标准（Canvas 同页一致性、WebRTC IPv6/CGNAT 与真实公网 IP 泄漏 `fail`、WebGL 软渲染告警、`userAgentData` Client Hints）；`consistency.py` 全量 HTTPS 与通用 UA；新增 R6 本机克隆接口 `/api/profiles/clone-local`；修复前端 2 秒轮询打断分屏 `<select>`、`formDirty` 漏标、快切档串档与 `|` 节点或搜索；`pyproject.toml` 补齐 `psutil`/`python-multipart`，新增 GitHub Actions CI（`.github/workflows/ci.yml`）

---

## v0.9.0（2026-12-22）

本轮主线：多应用「工作台」（应用多开 / 代理池 / 2·4 分屏多屏工作台）上线 + Windows 单实例命名互斥体升级 + **彻底根治退出后 `pythonw.exe` 僵尸进程与托盘图标残留** + 双维度代码审查修复（473 项测试通过）。

### 新增功能

- **工作台二级视图（`core/workspace.py`、`/api/workspace/*`、`ui/workspace.js`）**：
  - 左侧导航顶部新增等宽模式切换：**`档案管理` | `工作台`**
  - 内置 5 个常用 AI 应用官方矢量 SVG Logo（Muse / ChatGPT / Claude / Gemini / X·Grok），支持自由添加与删除自定义站点（持久化至 `workspace.json`）
  - 三个子页签：
    - **应用多开**：单屏账号快速切换 + 右侧一体化圆角舞台卡片（换节点、刷新、弹出独立窗、停止）与绿色「运行中」徽标高亮
    - **代理池**：集中管理 Mihomo 订阅与单链节点池，支持批量测速与一键为账号绑定/切换代理节点
    - **多屏工作台**：2 分屏 / 4 分屏网格布局，每槽位可独立选账号、刷新、放大单屏、弹出独立窗与清空；打开下拉/弹窗时自动避让原生浮层
- **DWM 硬件裁剪宿主容器（`ZenCloakClipHost`）**：
  - 基于真实 CloakBrowser / Chrome `--app=<url>` 模式离屏无闪烁启动（`--window-position=-32000,-32000` 并清理 `Preferences` 最大化标记），100% 复用既有独立指纹、扩展、Cookie 与 Mihomo 代理出口
  - 每窗口独立 COM STA 线程（`OleInitialize`）承载 `WS_POPUP | WS_CLIPCHILDREN | WS_EX_TOOLWINDOW` 裁剪宿主，裁掉 Chromium 顶部 30px `--app` 标题栏和 7px 边框并消除多余任务栏图标

### 修复

- **彻底修复点击「退出 ZenCloak」后进程卡死与托盘图标残留**：
  - 根因：原托盘回调在 `pystray` 的 Win32 `ctypes` 回调线程（`TrackPopupMenuEx` / `DispatchMessageW`）里同步调用 `os._exit(0)`（`ExitProcess`），导致 `ic.stop()` 无法返回收尾，并触发 WebView2 / WinForms / CLR 的 `DLL_PROCESS_DETACH` 死锁（历史 8/8 次托盘退出均残留为 `HasExited=True`、`exit code 0`、1000+ 句柄占用的僵尸进程）
  - 修复（`app.py`、`api.py`、`core/shutdown.py`）：托盘退出立即隐藏/停止托盘图标并返回，改为异步调度 `request_quit` → `window.destroy()` 正常退出 `webview.start()` 并走完 `main()` 的 `finally` 清理（释放锁、删除 `runtime/api.json`）；`POST /api/shutdown` 在桌面模式下复用同一退出链路；新增 `TerminateProcess(GetCurrentProcess(), code)` 64 位安全 `force_exit` 与 `10s` 退出看门狗兜底
- **彻底修复 `zencloak.lock` 残留弹「已在运行」**：Windows 单实例锁从文件锁（`msvcrt.locking`）升级为内核级 **Windows Named Mutex**（`CreateMutexW` + `WAIT_ABANDONED` 自动接管）
- **修复右侧视口裁切**：CloakBrowser 启动显式传 `viewport=None` 并下发 CDP `Emulation.clearDeviceMetricsOverride`
- **修复跨线程 `SetParent` / `GetParent` 空句柄导致的空白窗或死锁**：防护空句柄并改用 `SWP_ASYNCWINDOWPOS` / `ShowWindowAsync`
- **v0.9.0 代码审查加固**：
  - `workspace.py`：补齐 64 位 `GetWindowTextW` 签名、改用独立 `WinDLL(..., use_last_error=True)` 避免污染全局 `ctypes.windll`；`ZenCloakClipHost` 窗口类改为模块级注册 + `_state_lock` 并发保护 + `_wndproc` 异常防护；消息泵由 `PeekMessageW` 100Hz 轮询改为 `GetMessageW` + `PostThreadMessageW(WM_QUIT)` 零空闲唤醒；`forget_profile()`/`close()` 改为先 `SetParent(hwnd, 0)` 脱离再销毁裁剪宿主，防止拆毁活跃 Chromium 子窗口；严格用 `identifiers.is_valid_id()` / `ID_PATTERN_BARE` 校验并过滤 `NaN`/`Inf` 坐标与 `update_state` 非法字段；聚焦改用异步消息通知
  - `app.py` / `shutdown.py` / `lock.py` / `sessions.py` / `launchers.py`：消除 `exit_watchdog` 与 `delay=0.3` 竞态，托盘销毁改为一次性幂等，`TerminateProcess` 与 `ReleaseMutex` 失败均告警/记录错误码；`SessionManager._build_launch_kwargs` 独立校验 `app_url` scheme 并补齐 `clear_viewport` 文档；明确标注 Camoufox 不支持 `--app` 贴合
  - `api.py`：版本号复用 `__version__`；删除档案联动清理工作台槽位；`/api/workspace/open` 启动失败回滚槽位并补齐 path 匹配；`DELETE /apps/{id}` 不存在返回 404，非法 `grid_mode`/`slots`/`color`/`proxy-bind`（含缺 `proxy_subscription_id` 或跨池节点）返回 400
  - `workspace.js`：修复 `<select>` 引发的 `ws.overlayLocks` 永久泄漏（per-select 锁 + `Escape`/DOM 重建统一释放）；节点搜索改用安全子串匹配消除 ReDoS；补齐 `escapeHtml` / `encodeURIComponent` / 唯一 SVG 渐变 ID；`detach` 改为接口成功后再清槽位；代理绑定重启改为轮询等待 `stopped`；清理并发 `dockPollTimers`
- **改善 Win11 TSF 输入法兼容性**：隔离每窗口独立 COM STA 线程、聚焦 `Chrome_WidgetWin_1` 并屏蔽 `ISC_SHOWUICOMPOSITIONWINDOW` 复古弹窗

### 已知边界

- Windows 11 下跨进程 `SetParent` 裁剪标题栏时，豆包输入法等现代 TSF 输入法仍可能偶发候选框位置或复古弹窗兼容问题；需要 100% 原生输入法体验时可点击工具条「弹出独立窗」。

---

## v0.8.0（2026-12-11）

本轮主线：官方 Google Chrome 正式版内核接入 + Fail-Closed 防泄漏加固 + 多协议单链节点池与多开窗口管理全面升级（458 项测试通过）。

### 新增功能

- **官方 Google Chrome 内核替换标准 Chromium（`chrome`）**：
  - 自动探测本机官方 Chrome 安装路径，缺省时置灰并给出官方安装指引；兼容历史 `chromium` 档案字段自动迁移
  - 隐藏 Playwright 自动化提示横幅与 `navigator.webdriver` 标记，放行每档案扩展与 `no_viewport` 原生全屏视口
- **Fail-Closed 代理防泄漏与原生偏好硬化（`chromium_hardening.py`）**：
  - 启用代理时强制注入 `--disable-quic`、`--force-webrtc-ip-handling-policy=disable_non_proxied_udp`、`--host-resolver-rules`（禁用本地 DNS 偷跑），并双写 `Default/Preferences` WebRTC 策略
  - 同步写入 `--accept-lang`、`Default/Preferences`（`intl.accept_languages`、`profile.name` 头像标识）与首次 `Local State`（`os_password_blank: false`）
  - 默认附加零指纹副作用省内存参数（`MemorySaver` / `--renderer-process-limit=4` / 磁盘缓存上限），并在「更多」菜单新增 **「清理缓存（保留登录态）」**
- **代理生态增强（`proxy_uri.py`）**：
  - 支持粘贴单行或多行分享链接导入为内置 Mihomo 节点池（`vless://` 含 Reality、`vmess://`、`trojan://`、`ss://`、`hy2://`、`tuic://`、`socks5://`、`http://`）
  - 新增档案 **「换 IP」回调链接**（`proxy_rotation_url`，含内网/回环 SSRF 拦截与跳转校验）
  - 新增 **「外联日志」** 弹窗实时查看 Mihomo 转发域名与 `DIRECT`/`GLOBAL` 规则命中；启动前检测跨区节点与默认时区冲突并提示一键对齐
- **多开效率与桌面管理**：
  - 侧栏支持 **常用档案星标置顶（★）** 与 **每档案实时内存占用（MB）** 展示
  - 工具栏新增 **「定位」** 唤醒前置窗口；「更多」菜单新增 **「网格平铺窗口」**、**「左控右窗平铺」**（含 Windows 7px DWM 边框补偿）与 **「全部窗口最大化」**

---

## v0.7.0（2026-12-02）

自 v0.4.0 以来的 48 个提交。本轮主线：AI 浏览器交互能力跃升（ARIA 快照 + 批量交互 + 后台无感打开）+ 扩展管理与国内直连分流 + 桌面体验与稳定性全面打磨。

### 新增功能

- **AI 浏览器控制增强（MCP / API）**：
  - 新增 `snapshot_page`：返回页面结构化 ARIA 可访问性树，精准定位按钮/输入框，大幅减少 Token 消耗
  - 新增 `act_page`：支持一次提交多步操作（`goto` / `click` / `fill` / `press` / `wait` / `snapshot`），减少工具往返
  - `open_url` 默认后台打开（`background=True`）不抢前台焦点，并直接返回新标签页 `page_index`
- **单实例唤醒与托盘优化**：再次启动 ZenCloak 自动通过本地接口（`POST /api/window/show`）唤醒并置顶已运行的隐藏窗口；托盘「显示 ZenCloak」设为默认左键动作
- **每档案扩展管理**：支持导入未打包扩展目录或 `.crx` 文件（可填商店链接固定官方扩展 ID），启动自动加载
- **国内直连分流（`cn_direct`）**：内置 mihomo 默认 rule 模式，国内常见域名后缀、`.cn` 顶级域与私网 IP 直连，其余流量走所选代理节点
- **档案管理与体验增强**：
  - 支持档案搜索、自由标签筛选、Cookie 导入/导出（Netscape / JSON）、启动自动对齐出口 IP 时区（`auto_timezone`）
  - 浅色 / 深色主题切换；自定义每个档案的下载目录与导出目录；选中文本原地翻译不跳转新标签页

### 修复

- **彻底修复退出卡死死锁**：修复 `stop()` 持非重入锁调用 `status()` 导致的永久卡死，并增加全链路 `shutdown.log` 追踪
- **窗口自动最大化**：每次启动后按工作区重新最大化，解决过期窗口记忆压进任务栏的问题
- **导出与下载修复**：导出文件由后端直接落盘（不走浏览器下载触发重复弹窗）；下载保留站点原始文件名
- **安全加固**：修复 DPAPI 错误上报与路径穿越缺口；移除 `--disable-extensions-except` 拦截参数

---

## v0.4.0（2026-09-05）

自 v0.3.0 以来的 34 个提交。本轮主线：外部评审驱动的整改（REMEDIATION.md）+ 指纹可信度打磨 + 内核可插拔。

### 新增功能

- **内核可插拔（R2）**：档案可选浏览器内核——CloakBrowser（默认）、Camoufox（实验性·Firefox stealth，`pip install "zencloak[camoufox]"` + `python -m camoufox fetch`）、标准 Chromium（无隐身·保底）。指纹页内核下拉自动置灰不可用项并给安装指引
- **加密全量备份/恢复（R4）**：档案 + 登录态打包为 AES-256 口令加密 zip（排除缓存目录），运行中档案自动跳过，恢复带路径穿越防护与覆盖开关，侧栏「备份 / 恢复」入口
- **TTS 语音包伪装**：按档案语言重写 speechSynthesis 语音列表（40 个 locale 的真实 Windows SAPI 语音表），修复「语音包国家 ↔ IP 国家」检测异常；行为页可关
- **CDP attach 模式（R7）**：档案开关暴露 127.0.0.1 随机调试端口，外部 Playwright/Selenium 一行 `connect_over_cdp` 接入已配好指纹代理的浏览器，断开不影响会话
- **时区/语言全量扩充**：时区 8→56（6 大区分组）、语言 7→39（含 zh-TW/zh-HK 繁体、zh-SG 简体），选项带中文地区标注
- **UI 全新设计**：设计 token 体系重写样式；工具栏收敛为「停止/启动/保存 + 更多菜单」；检测站点改图标组与 URL 栏同一行
- **英文 README**（README.en.md）+ 中英互链

### 修复

- **消除翻译按钮自我指纹泄露**（安全）：原所有档案向每个网页注入固定 `#zencloakTranslateBtn`，一行 JS 即可关联全部档案；现默认不注入（右键菜单/快捷键保留），开启时宿主元素 id 按 seed 派生 + closed Shadow DOM，页面零产品名字面量
- **rAF 帧间隔异常**：禁用 Chromium 原生窗口遮挡检测（CalculateNativeWinOcclusion），窗口被盖住不再降帧到非标准刷新率（67ms 类检测项消失）
- **mihomo 孤儿进程残留**：PID 文件 + 托盘退出同步清理 + 启动时按进程镜像名校验清扫（防 PID 复用误杀）
- **list_pages MCP 校验错误**：返回 JSON 字符串与 `list[dict]` 注解不符导致 Pydantic 报错
- **出口国家比较**：一致性预检按 ISO 码比较（此前全名比较误报）
- **新标签页转圈**：CDP 层清扫全部三方 NTP 变体、修复双标签与崩溃恢复下的失控建页
- **手动代理校验**：启用无 host/port 时的友好提示
- **打包/依赖 pin**：cloakbrowser<0.4、playwright 1.60.x 上界

### 工程与文档

- 系统要求放宽为 Windows 10/11（DPAPI 两者可用）
- 外部评审整改计划（docs/REMEDIATION.md，12 项中已完成 9 项）
- 打包指南按 0.3.0 线重写（post-install 下载内核 + 内置内核内部构建）

### 已知边界

- Camoufox 为实验性内核：上游维护断档过一年；Firefox 登录态数据与 Chromium 不互通；无 CDP attach
- 现有 Chromium 指纹档案不建议迁移到 Camoufox（指纹突变对账号风控风险高）
- 机场 IDC 节点仍会被 IP 风控站标记（节点属性，非软件可解）

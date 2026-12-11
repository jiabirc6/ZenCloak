# ZenCloak 更新日志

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

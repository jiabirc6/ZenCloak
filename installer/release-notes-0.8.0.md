# ZenCloak 0.8.0

基于 CloakBrowser stealth 内核 + 官方 Google Chrome 双主力架构的个人指纹浏览器。本版本重点强化 **官方 Chrome 原生内核**、**Fail-Closed 防泄漏加固**、**多协议单链节点池** 与 **多开窗口效率管理**。完整变更见 [CHANGELOG.md](CHANGELOG.md)。

## 新增功能

- **官方 Google Chrome 正式版内核（`chrome`）**：
  - 替换原标准 Chromium，自动扫描本机安装路径（缺省时置灰并给官网安装引导），自动迁移历史 `chromium` 档案
  - 去掉 Playwright 自动化提示横幅与 `navigator.webdriver` 标记，支持扩展加载与原生全屏视口（`no_viewport`）
- **Fail-Closed 防泄漏与原生硬化**：
  - 启用代理时自动注入 `--disable-quic`、`--force-webrtc-ip-handling-policy=disable_non_proxied_udp` 与 `--host-resolver-rules`（禁本地 DNS 偷跑），并双写 `Preferences` WebRTC 策略
  - 同步写入 `--accept-lang`、`profile.name`（任务栏/头像直接识别档案名）与 `Local State`（规避 Windows 空密码安全事件探测）
  - 附加零指纹副作用省内存参数（`MemorySaver` / `--renderer-process-limit=4`），「更多」菜单新增 **「清理缓存（保留登录态）」**
- **代理生态与排障升级**：
  - 新增 **「导入单链」**：粘贴单行或多行 `vless://`（含 Reality）、`vmess://`、`trojan://`、`ss://`、`hy2://`、`tuic://`、`socks5://`、`http://` 即可导入内置 Mihomo 节点池
  - 新增 **「换 IP」回调链接**（`proxy_rotation_url`，含内网/回环 SSRF 拦截）
  - 新增 **「外联日志」** 弹窗实时查看 `DIRECT` / `GLOBAL` 域名命中；启动前跨区节点与默认时区冲突弹窗一键对齐
- **多开效率工具**：
  - 侧栏支持 **常用档案星标置顶（★）** 与 **每档案实时内存占用（MB）** 展示
  - 工具栏新增 **「定位」** 唤醒窗口；「更多」菜单支持 **网格平铺**、**左控右窗平铺** 与 **全部窗口最大化**

## 安装

本版本提供**两个安装包**，装出来的程序完全一样，都无需管理员权限，区别只在打包方式：

| 文件 | 启动速度 | 打包形式 | 适合场景 |
|---|---|---|---|
| `ZenCloak-Setup-0.8.0-dir.exe` | **约 1-2 秒** | 文件夹 | 日常使用（推荐） |
| `ZenCloak-Setup-0.8.0.exe` | 约 20 秒 | 单个文件 | 拷到 U 盘携带 |

单文件版每次启动都要先把内部依赖解压到临时目录，多出的约 18 秒就花在这里；文件夹版依赖已在磁盘上就位，启动即开。

安装时可选勾选「安装后立即下载 CloakBrowser 内核」；不勾选则首次启动 CloakBrowser 档案时自动下载约 200MB 内核到 `~/.cloakbrowser/`；若使用「Google Chrome（官方正式版）」内核，直接使用本机已安装的 Chrome，无需额外下载内核。

## 环境要求

Windows 10 / 11（x64）

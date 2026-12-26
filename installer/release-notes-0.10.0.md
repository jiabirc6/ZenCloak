# ZenCloak 0.10.0（测试版 / Pre-release）

基于 CloakBrowser stealth 内核 + 官方 Google Chrome 双主力架构的个人指纹浏览器。本版本带来 **远程 Streamable HTTP MCP 入口（多 AI 独立令牌 + 后台无头静默运行）**，并完成全维度代码审查后的 **第一、二阶段安全、并发与防风控深度加固**（486 项测试通过）。完整变更见 [CHANGELOG.md](CHANGELOG.md)。

## 新增功能

- **远程 MCP 入口（Streamable HTTP，`/mcp`）**：
  - 让云端 AI / 自主 Agent（Muse、Claude、ChatGPT、OpenClaw 等）通过标准 MCP Streamable HTTP 协议远程操控你的指纹档案；原有本机 stdio MCP（`zencloak-mcp`）保持零改动
  - **默认关闭 & 独立固定端口隔离**：开启后在独立端口（默认 `127.0.0.1:18923`，可在设置页修改）按需监听，**仅暴露 `/mcp`**，物理隔离 `/api/*` 管理接口与桌面 UI
  - **每个 AI 独立令牌 & 来源审计**：支持为不同 AI 分别创建 32 字节随机访问令牌（Windows DPAPI 加密存盘、不进备份与日志，独立复制/刷新/改名/吊销），审计日志自动标注来源 AI 名称并支持按 AI 筛选排查报错
  - **多层纵深防护**：Host 头白名单（防 DNS Rebinding，默认仅放行本机 + 设置页填写的隧道域名）、令牌 + IP 双维度每分钟 60 次限流、120 秒单次超时、`act_page` 动作权限默认禁用、远程截图直接返回 base64 PNG 图片
- **远程启动后台无头运行（`headless_launch`）**：设置页勾选后，远程 MCP 启动的浏览器在后台无窗口静默运行，不打扰日常工作（不影响桌面端手动启动）
- **本机硬件指纹克隆（R6）**：新增 `POST /api/profiles/clone-local`，自动采集本机 CPU 核数、内存档位、屏幕分辨率与系统语言生成高仿真档案草稿

## 修复与加固

- **修复无头/有头模式 `fingerprint_health_check` 偶发/必现 `409 Execution context was destroyed`**：探测空白页期间抑制 `_on_new_page` 跳转至 `start_url`，并增加瞬态导航竞态自动重试（最多 3 次）
- **安全加固**：远程 MCP `list_profiles` 与档案导出彻底脱敏 `proxy.password`（远程同步脱敏 `proxy_rotation_url`）；远程 `open_url`/`act_page` 拦截本机与内网地址；`.crx` 导入与加密备份恢复补齐 Zip Slip / Zip Bomb 与孤立 `data/` 防护；订阅与换 IP 链接统一做 DNS 解析内网 SSRF 与 `file://` 拦截；主 API 补齐 `hmac.compare_digest`、Host 防 DNS Rebinding 与安全响应头
- **并发稳定性与前端体验**：修复工作台 2 秒轮询打断分屏 `<select>` 选档、`formDirty` 漏标与快切档串档；`workspace.py` 补齐 `_saved` 锁保护并降频进程扫描；`mihomo.py` 移出全局锁外下载、原子写盘、并发测速独立 ID 与 64 位 `OpenProcess` 签名；`sessions.py` 异常退出立刻唤醒队列等待者、安全 `detach` CDP 与并行 deadline join；`ProfileStore` 加锁原子写盘；`health.py` 升级 Canvas/WebRTC/WebGL/UA Client Hints 判定；`consistency.py` 全量 HTTPS
- **工程化与 CI**：`pyproject.toml` 补齐 `psutil` 与 `python-multipart`；新增 GitHub Actions CI（`.github/workflows/ci.yml`）

## 安装

本版本提供**两个安装包**，装出来的程序完全一样，都无需管理员权限，区别只在打包方式：

| 文件 | 启动速度 | 打包形式 | 适合场景 |
|---|---|---|---|
| `ZenCloak-Setup-0.10.0-dir.exe` | **约 1-2 秒** | 文件夹 | 日常使用（推荐） |
| `ZenCloak-Setup-0.10.0.exe` | 约 20 秒 | 单个文件 | 拷到 U 盘携带 |

单文件版每次启动都要先把内部依赖解压到临时目录，多出的约 18 秒就花在这里；文件夹版依赖已在磁盘上就位，启动即开。

安装时可选勾选「安装后立即下载 CloakBrowser 内核」；不勾选则首次启动 CloakBrowser 档案时自动下载约 200MB 内核到 `~/.cloakbrowser/`；若使用「Google Chrome（官方正式版）」内核，直接使用本机已安装的 Chrome，无需额外下载内核。

## 环境要求

Windows 10 / 11（x64）

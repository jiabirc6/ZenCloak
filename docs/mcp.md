# ZenCloak MCP Server

ZenCloak 内置 MCP（Model Context Protocol）服务器，让支持 MCP 的 AI 助手（ZCode、Claude Desktop、Cursor 等）直接操控你的指纹浏览器档案。

## 工作原理

```
AI 助手 (MCP 客户端)
   │  stdio
   ▼
zencloak-mcp 进程（本模块）
   │  HTTP + Bearer token（自动发现）
   ▼
ZenCloak 桌面应用（本地 FastAPI）
   │  会话队列
   ▼
CloakBrowser 指纹浏览器窗口
```

- MCP 服务器以 stdio 方式由 AI 客户端按需拉起，是一个独立的轻量进程。
- 它通过 `~/.zencloak/runtime/api.json` 自动发现正在运行的 ZenCloak（应用启动时写入 `base_url` + `token`，退出时删除）。**必须先启动 ZenCloak 桌面应用，MCP 工具才能工作。**
- 所有请求只访问 `127.0.0.1`，token 不出本机。

## 客户端配置

前提：`pip install -e .`（或安装包含新版的包）。

### ZCode

在 MCP 配置中添加：

```json
{
  "mcpServers": {
    "zencloak": {
      "command": "zencloak-mcp"
    }
  }
}
```

### Claude Desktop / Cursor 等

`claude_desktop_config.json`（或对应配置文件）：

```json
{
  "mcpServers": {
    "zencloak": {
      "command": "python",
      "args": ["-m", "zencloak.mcp"]
    }
  }
}
```

> 用打包版 EXE 的用户暂请使用开发模式（`python -m zencloak`）运行主程序；后续版本会把 MCP 入口一并打进安装包。

## 工具列表

| 工具 | 说明 |
|---|---|
| `list_profiles` | 列出全部指纹档案 |
| `list_sessions` | 列出会话状态（哪些在运行） |
| `launch_session` | 启动某档案的浏览器窗口 |
| `stop_session` | 停止某档案的浏览器窗口 |
| `open_url` | 在某档案浏览器里打开网址 |
| `list_pages` | 列出某档案当前打开的标签页（索引/URL/标题） |
| `read_page` | 读取某标签页正文文本（可限制长度） |
| `screenshot_page` | 对某标签页截图，返回 PNG 路径 |
| `fingerprint_health_check` | 跑指纹体检，返回 pass/warn/fail 检查项 |
| `check_consistency` | 检查时区/语言与代理出口 IP 的一致性 |

## 示例指令

配置好后可以直接对 AI 助手说：

- 「列出我的所有档案和运行状态」
- 「启动 2026.08.10 jabir 这个档案，打开 https://browserleaks.com/javascript，把页面里的语言和时区读给我」
- 「对所有运行中的档案跑一次指纹体检，汇总警告项」
- 「给某个档案的当前页面截图」

## 安全说明

- token 每次启动随机生成，只写入本机用户目录，MCP 进程与本机 API 通信。
- MCP 服务器没有任何网络监听；它只作为客户端去连 ZenCloak 的本地 API。
- AI 助手能做的事 = 上述工具能做的事，不会获得文件系统或 shell 权限。

---

## 远程 MCP（Streamable HTTP）

除本机 stdio 模式外，ZenCloak 还支持可选的 **远程 MCP（Streamable HTTP）** 入口，方便云端 AI 连接器通过你自己的加密隧道远程操控指纹档案。

### 架构与隔离

- **默认关闭**：未开启时不监听端口，`/mcp` 返回 `404`。
- **独立监听端口**：在设置页开启后，ZenCloak 按需启动独立轻量监听器（默认 `127.0.0.1:18923`，可在设置页修改），**仅挂载 `/mcp` 路径**，不暴露 `/api/*` 管理接口或桌面 UI。
- **与本地 stdio 完全独立**：远程令牌独立生成与吊销，不与 `~/.zencloak/runtime/api.json` 共用；本地 stdio MCP 不受任何影响。
- **截图行为差异**：远程模式下 `screenshot_page` 直接返回 PNG 图片的 base64 内容（MCP `ImageContent`），云端 AI 无需访问本机文件系统即可查看截图；本地 stdio 模式仍返回本地 PNG 路径。

### 开启方法

1. 打开 ZenCloak 桌面端，点击左下角 **「设置」** → 滚动到 **「远程 MCP（Streamable HTTP）」** 区块。
2. 在 **「独立访问令牌」** 中输入 AI 名称（如 `Muse`、`Claude`、`OpenClaw`）并点击 **「新增令牌」**，为每个 AI 生成独立 32 字节随机令牌（本机 DPAPI 加密保存，界面不明文展示，点击「复制」后填入对应 AI 的保险库/连接器；支持独立刷新、改名、吊销）。
3. 在 **「允许的隧道域名（Host 头白名单）」** 填入你的隧道访问域名（例如 `mcp.example.com`，每行一个；默认仅放行 `127.0.0.1` / `localhost` / `::1`）。
4. 勾选 **「开启远程 MCP 入口」** 并点击 **「保存远程 MCP 设置」**，确认状态变为 **「监听中」**（如 `http://127.0.0.1:18923/mcp`）。
5. 按需开启高级选项（均默认关闭）：
   - **「允许页面交互动作（`act_page`）」**：允许远程 AI 执行点击/填表/按键；
   - **「远程启动时后台无头运行」**：远程启动档案时不弹出浏览器窗口、不打扰日常工作（仅影响远程启动的新会话）。

### 隧道暴露示例

#### 方式一：Cloudflare Tunnel（推荐）

在 `cloudflared` 配置中将自定义域名指向本机独立 MCP 端口（**不要**指向主应用端口）：

```yaml
ingress:
  - hostname: <你的隧道域名>
    path: /mcp
    service: http://127.0.0.1:18923
  - service: http_status:404
```

> 记得把 `<你的隧道域名>` 填入 ZenCloak 设置页的 **Host 头白名单**，否则会被防 DNS Rebinding 机制以 `421` 拦截。

#### 方式二：Tailscale Serve / Funnel

```bash
# 仅在 Tailnet 内暴露
tailscale serve --bg --https=443 --set-path=/mcp http://127.0.0.1:18923/mcp
```

同样需将对应的 `*.ts.net` 域名加入 ZenCloak 设置页的 **Host 头白名单**。

### 云端连接器配置格式

- **传输协议**：MCP Streamable HTTP
- **端点 URL**：`https://<你的隧道域名>/mcp`
- **认证请求头**：`Authorization: Bearer <你在设置页生成的远程令牌>`

### 远程安全注意事项

- **开启后，持有令牌的人可远程操控你的浏览器档案**；令牌只存本机配置（Windows DPAPI 加密），绝不写入仓库、日志或加密备份，请通过保险库妥善保管，切勿发在聊天记录中。
- **默认只绑 `127.0.0.1`**：严禁无保护直接暴露到公网；仅在明确了解风险并二次确认后才可勾选 `0.0.0.0`。
- **权限分级与单 AI 细粒度白名单**：默认仅开放只读与会话基础类工具（`list_profiles`、`list_sessions`、`list_pages`、`read_page`、`screenshot_page`、`snapshot_page`、`wait_for_selector`、`fingerprint_health_check`、`batch_health_check`、`check_consistency`、`launch_session`、`stop_session`、`open_url`、`request_human_takeover`）；`act_page` 默认禁用。每个 AI 令牌还可在设置页点击「权限」单独配置「可访问的档案白名单」与 `act_page` 独立覆写（跟随全局 / 允许 / 禁止）。
- **人工接管协作（`request_human_takeover`）**：远程 AI 遇到滑块/验证码/2FA 时可调用 `request_human_takeover(profile_id, reason)`，ZenCloak 桌面端顶部将弹出接管横幅，支持一键「定位窗口」或「有头重启接管」（将无头会话切换为可见窗口供人工处理）。
- **限流、超时与审计**：内置「令牌 + 来源 IP」与「令牌全局」双维度每分钟 60 次限流（超限返回 `429`）、单次工具调用 120 秒超时保护；每次调用写入 `~/.zencloak/logs/remote_mcp_audit.jsonl`（仅记录时间、工具名、档案名、结果与耗时，不记录令牌和页面正文）。
- **随时熔断**：如怀疑令牌泄露，在设置页点击 **「吊销令牌」** 或关闭总开关即可立即生效。

/* ============================================================
   ZenCloak Remote MCP Settings UI (extracted from app.js)
   Depends on globals from app.js: $(), api(), toast()
   ============================================================ */

let remoteMcpLogsCache = [];

function renderRemoteMcpSettings(data) {
  if (!data || !$("remoteMcpEnabled")) return;
  $("remoteMcpEnabled").checked = Boolean(data.enabled);
  $("remoteMcpPort").value = String(data.port || 18923);
  $("remoteMcpBindAll").checked = data.host === "0.0.0.0";
  $("remoteMcpAllowedHosts").value = (data.allowed_hosts || []).join("\n");
  $("remoteMcpAllowActions").checked = Boolean(data.allow_actions);
  if ($("remoteMcpHeadlessLaunch")) {
    $("remoteMcpHeadlessLaunch").checked = Boolean(data.headless_launch);
  }

  const badge = $("remoteMcpBadge");
  const endpoint = $("remoteMcpEndpoint");
  const listener = data.listener || {};
  badge.classList.remove("is-live", "is-err");
  if (!data.enabled) {
    badge.textContent = "未开启";
    endpoint.textContent = "未监听";
  } else if (listener.listening) {
    badge.textContent = "监听中";
    badge.classList.add("is-live");
    endpoint.textContent = `http://${listener.bound_host}:${listener.bound_port}/mcp`;
  } else if (listener.error) {
    badge.textContent = "启动失败";
    badge.classList.add("is-err");
    endpoint.textContent = listener.error;
  } else {
    badge.textContent = "已开启";
    endpoint.textContent = `http://${data.host || "127.0.0.1"}:${data.port || 18923}/mcp`;
  }

  renderRemoteMcpTokenList(data.tokens || []);
}

function renderRemoteMcpTokenList(tokens) {
  const container = $("remoteMcpTokenList");
  if (!container) return;
  container.textContent = "";
  if (!tokens.length) {
    const empty = document.createElement("div");
    empty.className = "modal-hint";
    empty.textContent = "尚未生成令牌（远程请求将被全部拒绝）";
    container.appendChild(empty);
    return;
  }
  for (const item of tokens) {
    const card = document.createElement("div");
    card.className = "remote-mcp-token-card";

    const info = document.createElement("div");
    info.className = "remote-mcp-token-info";
    const nameEl = document.createElement("div");
    nameEl.className = "remote-mcp-token-name";
    nameEl.textContent = item.name || "未命名 AI";
    const metaEl = document.createElement("div");
    metaEl.className = "remote-mcp-token-meta";
    const usedText = item.last_used_at
      ? `最近调用 ${new Date(item.last_used_at).toLocaleString()}`
      : "尚未使用";
    const updText = item.updated_at
      ? `更新于 ${new Date(item.updated_at).toLocaleString()}`
      : "";
    metaEl.textContent = updText ? `•••••••• · ${usedText} · ${updText}` : `•••••••• · ${usedText}`;
    info.appendChild(nameEl);
    info.appendChild(metaEl);

    const btns = document.createElement("div");
    btns.className = "remote-mcp-token-btns";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn";
    copyBtn.textContent = "复制";
    copyBtn.addEventListener("click", () => copyRemoteMcpTokenById(item.id, item.name));

    const rotateBtn = document.createElement("button");
    rotateBtn.type = "button";
    rotateBtn.className = "btn";
    rotateBtn.textContent = "刷新";
    rotateBtn.addEventListener("click", () => rotateRemoteMcpTokenById(item.id, item.name));

    const renameBtn = document.createElement("button");
    renameBtn.type = "button";
    renameBtn.className = "btn";
    renameBtn.textContent = "改名";
    renameBtn.addEventListener("click", () => renameRemoteMcpTokenById(item.id, item.name));

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn danger";
    delBtn.textContent = "吊销";
    delBtn.addEventListener("click", () => deleteRemoteMcpTokenById(item.id, item.name));

    btns.appendChild(copyBtn);
    btns.appendChild(rotateBtn);
    btns.appendChild(renameBtn);
    btns.appendChild(delBtn);

    card.appendChild(info);
    card.appendChild(btns);
    container.appendChild(card);
  }
}

async function loadRemoteMcpSettings() {
  if (!$("remoteMcpSection")) return;
  try {
    const data = await api("/api/remote-mcp/settings");
    renderRemoteMcpSettings(data);
  } catch (err) {
    toast(`加载远程 MCP 设置失败: ${err.message}`, true);
  }
}

async function saveRemoteMcpSettings(partial) {
  const payload = partial || {
    enabled: $("remoteMcpEnabled").checked,
    port: Number($("remoteMcpPort").value) || 18923,
    host: $("remoteMcpBindAll").checked ? "0.0.0.0" : "127.0.0.1",
    allow_actions: $("remoteMcpAllowActions").checked,
    headless_launch: $("remoteMcpHeadlessLaunch")
      ? $("remoteMcpHeadlessLaunch").checked
      : false,
    allowed_hosts: $("remoteMcpAllowedHosts").value,
  };
  try {
    const data = await api("/api/remote-mcp/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    renderRemoteMcpSettings(data);
    toast(data.enabled ? "远程 MCP 设置已保存" : "远程 MCP 已关闭");
  } catch (err) {
    toast(`保存远程 MCP 设置失败: ${err.message}`, true);
    loadRemoteMcpSettings();
  }
}

async function copyTextToClipboard(text) {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  document.execCommand("copy");
  document.body.removeChild(ta);
}

async function createRemoteMcpToken() {
  const input = $("remoteMcpNewTokenName");
  const name = input ? input.value.trim() : "";
  try {
    const data = await api("/api/remote-mcp/tokens", {
      method: "POST",
      body: JSON.stringify({ name }),
    });
    if (input) input.value = "";
    renderRemoteMcpSettings(data.settings);
    const label = (data.token_meta && data.token_meta.name) || "新 AI";
    try {
      await copyTextToClipboard(data.token);
      toast(`已为「${label}」生成令牌并复制到剪贴板`);
    } catch {
      toast(`已为「${label}」生成令牌，请点击「复制」按钮复制`);
    }
  } catch (err) {
    toast(`新增令牌失败: ${err.message}`, true);
  }
}

async function copyRemoteMcpTokenById(tokenId, name) {
  try {
    const data = await api(`/api/remote-mcp/tokens/${encodeURIComponent(tokenId)}/copy`, {
      method: "POST",
    });
    await copyTextToClipboard(data.token);
    toast(`已复制「${name}」的令牌到剪贴板`);
  } catch (err) {
    toast(`复制令牌失败: ${err.message}`, true);
  }
}

async function rotateRemoteMcpTokenById(tokenId, name) {
  if (!window.confirm(`刷新「${name}」的令牌后，该 AI 的旧令牌将立即失效（不影响其他 AI）。确定继续？`)) {
    return;
  }
  try {
    const data = await api(`/api/remote-mcp/tokens/${encodeURIComponent(tokenId)}/rotate`, {
      method: "POST",
    });
    renderRemoteMcpSettings(data.settings);
    try {
      await copyTextToClipboard(data.token);
      toast(`「${name}」的新令牌已生成并复制到剪贴板`);
    } catch {
      toast(`「${name}」的新令牌已生成，请点击「复制」`);
    }
  } catch (err) {
    toast(`刷新令牌失败: ${err.message}`, true);
  }
}

async function renameRemoteMcpTokenById(tokenId, currentName) {
  const next = window.prompt("输入新的 AI 名称（用于区分日志来源）：", currentName || "");
  if (next === null) return;
  const trimmed = next.trim();
  if (!trimmed) {
    toast("AI 名称不能为空", true);
    return;
  }
  try {
    const data = await api(`/api/remote-mcp/tokens/${encodeURIComponent(tokenId)}`, {
      method: "PATCH",
      body: JSON.stringify({ name: trimmed }),
    });
    renderRemoteMcpSettings(data);
    toast(`已重命名为「${trimmed}」`);
  } catch (err) {
    toast(`重命名失败: ${err.message}`, true);
  }
}

async function deleteRemoteMcpTokenById(tokenId, name) {
  if (!window.confirm(`吊销「${name}」的令牌后，该 AI 将立即无法访问（不影响其他 AI）。确定吊销？`)) {
    return;
  }
  try {
    const data = await api(`/api/remote-mcp/tokens/${encodeURIComponent(tokenId)}`, {
      method: "DELETE",
    });
    renderRemoteMcpSettings(data);
    toast(`已吊销「${name}」的令牌`);
  } catch (err) {
    toast(`吊销令牌失败: ${err.message}`, true);
  }
}

function renderRemoteMcpLogs() {
  const container = $("remoteMcpLogList");
  if (!container) return;
  const filterSelect = $("remoteMcpLogFilter");
  const selectedClient = filterSelect ? filterSelect.value : "";

  const entries = selectedClient
    ? remoteMcpLogsCache.filter((item) => (item.client_name || "未知来源") === selectedClient)
    : remoteMcpLogsCache;

  container.textContent = "";
  if (!entries.length) {
    const empty = document.createElement("div");
    empty.className = "modal-hint";
    empty.textContent = selectedClient ? `暂无「${selectedClient}」的调用记录` : "暂无远程调用记录";
    container.appendChild(empty);
    return;
  }
  for (const item of entries) {
    const row = document.createElement("div");
    row.className = "remote-mcp-log-item";
    const left = document.createElement("span");
    const ts = item.timestamp ? new Date(item.timestamp).toLocaleTimeString() : "";
    left.appendChild(document.createTextNode(`${ts} · `));

    if (item.client_name) {
      const tag = document.createElement("span");
      tag.className = "remote-mcp-client-tag";
      tag.textContent = item.client_name;
      left.appendChild(tag);
    }

    const target = item.profile_name || item.profile_id || "-";
    left.appendChild(document.createTextNode(`${item.tool} (${target})`));

    const right = document.createElement("span");
    right.className = item.ok ? "remote-mcp-log-ok" : "remote-mcp-log-fail";
    right.textContent = item.ok
      ? `成功 ${item.duration_ms}ms`
      : `失败: ${item.error || "错误"}`;
    row.appendChild(left);
    row.appendChild(right);
    container.appendChild(row);
  }
}

async function loadRemoteMcpLogs() {
  const container = $("remoteMcpLogList");
  if (!container) return;
  try {
    const data = await api("/api/remote-mcp/logs?limit=50");
    remoteMcpLogsCache = data.entries || [];
    const filterSelect = $("remoteMcpLogFilter");
    if (filterSelect) {
      const prev = filterSelect.value;
      const names = Array.from(
        new Set(remoteMcpLogsCache.map((e) => e.client_name || "未知来源"))
      );
      filterSelect.textContent = "";
      const allOpt = document.createElement("option");
      allOpt.value = "";
      allOpt.textContent = "全部 AI";
      filterSelect.appendChild(allOpt);
      for (const n of names) {
        const opt = document.createElement("option");
        opt.value = n;
        opt.textContent = n;
        filterSelect.appendChild(opt);
      }
      if (names.includes(prev)) filterSelect.value = prev;
    }
    renderRemoteMcpLogs();
  } catch (err) {
    container.textContent = `日志加载失败: ${err.message}`;
  }
}

async function openRemoteMcpLogsDir() {
  try {
    await api("/api/remote-mcp/logs/open", { method: "POST" });
  } catch (err) {
    toast(`打开日志目录失败: ${err.message}`, true);
  }
}

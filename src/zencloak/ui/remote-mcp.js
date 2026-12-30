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
    const allowedCount = (item.allowed_profile_ids || []).length;
    const scopeText = allowedCount ? `仅限 ${allowedCount} 个档案` : "全部档案";
    const actText =
      item.allow_actions === true
        ? "允许交互"
        : item.allow_actions === false
          ? "仅只读"
          : "权限跟随全局";
    metaEl.textContent = `${scopeText} · ${actText} · ${usedText}`;
    info.appendChild(nameEl);
    info.appendChild(metaEl);

    const btns = document.createElement("div");
    btns.className = "remote-mcp-token-btns";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "btn";
    copyBtn.textContent = "复制";
    copyBtn.addEventListener("click", () => copyRemoteMcpTokenById(item.id, item.name));

    const permBtn = document.createElement("button");
    permBtn.type = "button";
    permBtn.className = "btn";
    permBtn.textContent = "权限";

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
    btns.appendChild(permBtn);
    btns.appendChild(rotateBtn);
    btns.appendChild(renameBtn);
    btns.appendChild(delBtn);

    const topRow = document.createElement("div");
    topRow.style.display = "flex";
    topRow.style.alignItems = "center";
    topRow.style.justifyContent = "space-between";
    topRow.style.gap = "8px";
    topRow.style.width = "100%";
    topRow.appendChild(info);
    topRow.appendChild(btns);

    const permPanel = document.createElement("div");
    permPanel.className = "token-perm-panel";
    permPanel.hidden = true;

    permBtn.addEventListener("click", () => {
      permPanel.hidden = !permPanel.hidden;
      if (!permPanel.hidden && !permPanel.dataset.built) {
        buildTokenPermPanel(permPanel, item);
        permPanel.dataset.built = "1";
      }
    });

    card.style.flexDirection = "column";
    card.style.alignItems = "stretch";
    card.appendChild(topRow);
    card.appendChild(permPanel);
    container.appendChild(card);
  }
}

function buildTokenPermPanel(panel, item) {
  panel.textContent = "";
  const actRow = document.createElement("div");
  actRow.className = "remote-mcp-actions";
  const actLabel = document.createElement("span");
  actLabel.className = "modal-hint";
  actLabel.textContent = "交互动作（act_page）：";
  const actSel = document.createElement("select");
  actSel.className = "remote-mcp-log-filter";
  for (const [val, text] of [
    ["", "跟随全局开关"],
    ["true", "允许该 AI 执行交互动作"],
    ["false", "禁止该 AI 执行交互动作（仅只读）"],
  ]) {
    const opt = document.createElement("option");
    opt.value = val;
    opt.textContent = text;
    actSel.appendChild(opt);
  }
  actSel.value =
    item.allow_actions === true ? "true" : item.allow_actions === false ? "false" : "";
  actRow.appendChild(actLabel);
  actRow.appendChild(actSel);

  const totpLabel = document.createElement("label");
  totpLabel.className = "token-perm-chip";
  const totpCb = document.createElement("input");
  totpCb.type = "checkbox";
  totpCb.checked = Boolean(item.allow_totp);
  const totpSpan = document.createElement("span");
  totpSpan.textContent = "允许读取 2FA 验证码（get_totp_code）";
  totpLabel.appendChild(totpCb);
  totpLabel.appendChild(totpSpan);
  actRow.appendChild(totpLabel);

  const hint = document.createElement("div");
  hint.className = "modal-hint";
  hint.textContent = "档案白名单（不勾选任何档案 = 允许访问全部档案）：";

  const chips = document.createElement("div");
  chips.className = "token-perm-profiles";
  const selectedSet = new Set(item.allowed_profile_ids || []);
  const profiles = (typeof state !== "undefined" && state.profiles) || [];
  for (const p of profiles) {
    const lbl = document.createElement("label");
    lbl.className = "token-perm-chip";
    const cb = document.createElement("input");
    cb.type = "checkbox";
    cb.value = p.id;
    cb.checked = selectedSet.has(p.id);
    const sp = document.createElement("span");
    sp.textContent = p.name;
    lbl.appendChild(cb);
    lbl.appendChild(sp);
    chips.appendChild(lbl);
  }

  const saveBtn = document.createElement("button");
  saveBtn.type = "button";
  saveBtn.className = "btn primary";
  saveBtn.textContent = "保存该 AI 权限";
  saveBtn.addEventListener("click", async () => {
    const allowed_profile_ids = Array.from(
      chips.querySelectorAll("input[type='checkbox']:checked")
    ).map((el) => el.value);
    const allow_actions =
      actSel.value === "true" ? true : actSel.value === "false" ? false : null;
    const allow_totp = Boolean(totpCb.checked);
    try {
      const data = await api(`/api/remote-mcp/tokens/${encodeURIComponent(item.id)}`, {
        method: "PATCH",
        body: JSON.stringify({ allowed_profile_ids, allow_actions, allow_totp }),
      });
      renderRemoteMcpSettings(data);
      toast(`已更新「${item.name}」的访问权限`);
    } catch (err) {
      toast(`保存权限失败: ${err.message}`, true);
    }
  });

  panel.appendChild(actRow);
  panel.appendChild(hint);
  panel.appendChild(chips);
  panel.appendChild(saveBtn);
}

/* ---------- Human Takeover Banner ---------- */
let _activeTakeover = null;
let _takeoverPollBusy = false;
let _takeoverGen = 0;

function clearActiveTakeover() {
  _takeoverGen += 1;
  _activeTakeover = null;
  const banner = $("takeoverBanner");
  if (banner) banner.hidden = true;
}

async function pollRemoteTakeovers() {
  const banner = $("takeoverBanner");
  if (!banner || _takeoverPollBusy) return;
  _takeoverPollBusy = true;
  const gen = _takeoverGen;
  try {
    const data = await api("/api/remote-mcp/takeovers");
    if (gen !== _takeoverGen) return;
    const items = (data && data.items) || [];
    if (!items.length) {
      _activeTakeover = null;
      banner.hidden = true;
      return;
    }
    const top = items[0];
    _activeTakeover = top;
    $("takeoverBannerTitle").textContent = `${top.client_name} 请求人工接管「${top.profile_name}」`;
    $("takeoverBannerDesc").textContent = top.reason || "请协助完成验证后继续";
    banner.hidden = false;
  } catch {
    // ignore transient poll errors
  } finally {
    _takeoverPollBusy = false;
  }
}

/* ---------- Mini-RPA Scheduled Tasks ---------- */
function populateTaskProfileSelect() {
  const sel = $("taskNewProfile");
  if (!sel || typeof state === "undefined") return;
  const prev = sel.value;
  sel.textContent = "";
  for (const p of state.profiles || []) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = p.name;
    sel.appendChild(opt);
  }
  if (prev) sel.value = prev;
}

async function loadScheduledTasks() {
  const container = $("taskList");
  if (!container) return;
  populateTaskProfileSelect();
  try {
    const tasks = await api("/api/tasks");
    container.textContent = "";
    if (!tasks.length) {
      const empty = document.createElement("div");
      empty.className = "modal-hint";
      empty.textContent = "暂无定时任务";
      container.appendChild(empty);
      return;
    }
    for (const t of tasks) {
      const card = document.createElement("div");
      card.className = "remote-mcp-token-card";
      const info = document.createElement("div");
      info.className = "remote-mcp-token-info";
      const nameEl = document.createElement("div");
      nameEl.className = "remote-mcp-token-name";
      nameEl.textContent = `${t.name}（${t.profile_name || t.profile_id}）`;
      const metaEl = document.createElement("div");
      metaEl.className = "remote-mcp-token-meta";
      const last = t.last_run_at
        ? `${new Date(t.last_run_at).toLocaleString()} · ${t.last_status === "ok" ? "成功" : "失败: " + (t.last_error || "")}`
        : "尚未运行";
      metaEl.textContent = `每 ${t.interval_minutes} 分钟 · ${t.enabled ? "已启用" : "已暂停"} · ${last}`;
      info.appendChild(nameEl);
      info.appendChild(metaEl);

      const btns = document.createElement("div");
      btns.className = "remote-mcp-token-btns";

      const runBtn = document.createElement("button");
      runBtn.type = "button";
      runBtn.className = "btn";
      runBtn.textContent = t.running ? "运行中..." : "立即运行";
      runBtn.disabled = Boolean(t.running);
      runBtn.addEventListener("click", async () => {
        runBtn.disabled = true;
        runBtn.textContent = "运行中...";
        try {
          await api(`/api/tasks/${encodeURIComponent(t.id)}/run`, { method: "POST" });
          toast(`任务「${t.name}」执行完成`);
        } catch (err) {
          toast(`任务执行失败: ${err.message}`, true);
        } finally {
          loadScheduledTasks();
        }
      });

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn";
      toggleBtn.textContent = t.enabled ? "暂停" : "启用";
      toggleBtn.addEventListener("click", async () => {
        toggleBtn.disabled = true;
        try {
          await api(`/api/tasks/${encodeURIComponent(t.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: !t.enabled }),
          });
          loadScheduledTasks();
        } catch (err) {
          toast(`更新任务状态失败: ${err.message}`, true);
        } finally {
          toggleBtn.disabled = false;
        }
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn danger";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", async () => {
        if (!window.confirm(`删除定时任务「${t.name}」？`)) return;
        delBtn.disabled = true;
        try {
          await api(`/api/tasks/${encodeURIComponent(t.id)}`, { method: "DELETE" });
          loadScheduledTasks();
        } catch (err) {
          toast(`删除任务失败: ${err.message}`, true);
          delBtn.disabled = false;
        }
      });

      btns.appendChild(runBtn);
      btns.appendChild(toggleBtn);
      btns.appendChild(delBtn);
      card.appendChild(info);
      card.appendChild(btns);
      container.appendChild(card);
    }
  } catch (err) {
    container.textContent = `加载定时任务失败: ${err.message}`;
  }
}

async function createScheduledTask() {
  const name = ($("taskNewName").value || "").trim();
  const profile_id = $("taskNewProfile").value;
  const url = ($("taskNewUrl").value || "").trim();
  const interval_minutes = Number($("taskNewInterval").value) || 60;
  const rawSteps = ($("taskNewSteps").value || "").trim();
  let steps = [];
  if (rawSteps) {
    try {
      steps = JSON.parse(rawSteps);
    } catch {
      toast("执行步骤 JSON 格式无效", true);
      return;
    }
  }
  try {
    await api("/api/tasks", {
      method: "POST",
      body: JSON.stringify({
        name,
        profile_id,
        url,
        interval_minutes,
        steps,
        headless: $("taskNewHeadless").checked,
        auto_stop: $("taskNewAutoStop").checked,
      }),
    });
    $("taskNewName").value = "";
    $("taskNewUrl").value = "";
    $("taskNewSteps").value = "";
    toast(`已添加定时任务「${name}」`);
    loadScheduledTasks();
  } catch (err) {
    toast(`添加任务失败: ${err.message}`, true);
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
    if (!item.ok && item.screenshot_id && typeof openAuditShotPreview === "function") {
      const shotBtn = document.createElement("button");
      shotBtn.type = "button";
      shotBtn.className = "btn shot-inline-btn";
      shotBtn.textContent = "查看现场";
      shotBtn.addEventListener("click", () => openAuditShotPreview(item.screenshot_id));
      right.appendChild(document.createTextNode(" "));
      right.appendChild(shotBtn);
    }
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

let _tunnelCheckBusy = false;

function renderTunnelHealth(data) {
  const banner = $("tunnelAlertBanner");
  const titleEl = $("tunnelAlertTitle");
  const descEl = $("tunnelAlertDesc");
  const badge = $("remoteMcpTunnelBadge");
  const hosts = (data && data.hosts) || [];
  if (!data || !data.enabled || !hosts.length) {
    if (banner) banner.hidden = true;
    if (badge) badge.hidden = true;
    return;
  }
  const failed = hosts.filter((h) => !h.ok);
  if (badge) {
    badge.hidden = false;
    badge.classList.remove("is-live", "is-err");
    if (failed.length) {
      badge.textContent = `隧道断连 (${failed[0].status_code ? "HTTP " + failed[0].status_code : "不可达"})`;
      badge.classList.add("is-err");
    } else {
      badge.textContent = `隧道在线 ${hosts[0].latency_ms || 0}ms`;
      badge.classList.add("is-live");
    }
  }
  if (banner) {
    if (failed.length) {
      const f = failed[0];
      if (titleEl) titleEl.textContent = `远程 MCP 隧道已断连（${f.host}）`;
      if (descEl) {
        descEl.textContent = `${f.error || "公网不可达"} · 云端 AI 当前无法连接 ZenCloak（请检查 cloudflared / 隧道服务）`;
      }
      banner.hidden = false;
    } else {
      banner.hidden = true;
    }
  }
}

async function checkRemoteTunnelHealth(force = false, notify = false) {
  if (_tunnelCheckBusy) return;
  _tunnelCheckBusy = true;
  const btn = $("remoteMcpTestTunnelBtn");
  const retryBtn = $("tunnelAlertRetryBtn");
  if (btn && force) btn.disabled = true;
  if (retryBtn && force) retryBtn.disabled = true;
  try {
    const data = await api(`/api/remote-mcp/tunnel-health?force=${force ? "true" : "false"}`);
    renderTunnelHealth(data);
    if (notify) {
      const hosts = (data && data.hosts) || [];
      if (!data.enabled) toast("远程 MCP 尚未开启", true);
      else if (!hosts.length) toast("请先在 Host 头白名单填写隧道域名", true);
      else if (data.all_ok) toast(`隧道连通正常（${hosts[0].host} · ${hosts[0].latency_ms}ms）`);
      else toast(`隧道断连：${hosts.find((h) => !h.ok)?.error || "不可达"}`, true);
    }
    if (force && typeof loadRemoteMcpLogs === "function") loadRemoteMcpLogs();
  } catch (err) {
    if (notify) toast(`检测隧道失败: ${err.message}`, true);
  } finally {
    _tunnelCheckBusy = false;
    if (btn) btn.disabled = false;
    if (retryBtn) retryBtn.disabled = false;
  }
}

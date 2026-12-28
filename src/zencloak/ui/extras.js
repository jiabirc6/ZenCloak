/* Global Extensions, Bookmarks, 2FA TOTP, Cookie Robot, Encrypted Sync, Action Recorder & Synchronizer UI */

/* ---------- 1. Global Extensions & Bookmarks ---------- */
async function loadGlobalExtensions() {
  const list = $("globalExtList");
  if (!list) return;
  try {
    const data = await api("/api/global-extensions");
    const items = (data && data.extensions) || [];
    list.textContent = "";
    if (!items.length) {
      const hint = document.createElement("div");
      hint.className = "modal-hint";
      hint.textContent = "尚未添加全局扩展（添加后可自动挂载到全部或指定标签档案）";
      list.appendChild(hint);
      return;
    }
    for (const ext of items) {
      const card = document.createElement("div");
      card.className = "remote-mcp-token-card";
      const info = document.createElement("div");
      info.className = "remote-mcp-token-info";
      const nameEl = document.createElement("div");
      nameEl.className = "remote-mcp-token-name";
      nameEl.textContent = `${ext.name} ${ext.version ? "v" + ext.version : ""}`;
      const metaEl = document.createElement("div");
      metaEl.className = "remote-mcp-token-meta";
      const scopeLabel =
        ext.scope === "all"
          ? "全部档案"
          : ext.scope === "tags"
          ? `仅标签: ${(ext.tags || []).join(", ") || "未指定"}`
          : "暂不挂载";
      metaEl.textContent = `${ext.enabled ? "已启用" : "已禁用"} · ${scopeLabel}`;
      info.appendChild(nameEl);
      info.appendChild(metaEl);

      const btns = document.createElement("div");
      btns.className = "remote-mcp-token-btns";

      const toggleBtn = document.createElement("button");
      toggleBtn.type = "button";
      toggleBtn.className = "btn";
      toggleBtn.textContent = ext.enabled ? "禁用" : "启用";
      toggleBtn.addEventListener("click", async () => {
        try {
          await api(`/api/global-extensions/${encodeURIComponent(ext.id)}`, {
            method: "PATCH",
            body: JSON.stringify({ enabled: !ext.enabled }),
          });
          loadGlobalExtensions();
        } catch (err) {
          toast(`切换状态失败: ${err.message}`, true);
        }
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "btn danger";
      delBtn.textContent = "删除";
      delBtn.addEventListener("click", async () => {
        if (!window.confirm(`从全局扩展库移除「${ext.name}」？`)) return;
        try {
          await api(`/api/global-extensions/${encodeURIComponent(ext.id)}`, {
            method: "DELETE",
          });
          loadGlobalExtensions();
          toast(`已移除全局扩展「${ext.name}」`);
        } catch (err) {
          toast(`删除失败: ${err.message}`, true);
        }
      });

      btns.appendChild(toggleBtn);
      btns.appendChild(delBtn);
      card.appendChild(info);
      card.appendChild(btns);
      list.appendChild(card);
    }
  } catch (err) {
    list.textContent = `加载全局扩展失败: ${err.message}`;
  }
}

async function importGlobalExtViaPicker(kind) {
  const endpoint =
    kind === "file" ? "/api/global-extensions/pick-file" : "/api/global-extensions/pick-dir";
  try {
    const picked = await api(endpoint, { method: "POST" });
    if (picked.cancelled || !picked.path) return;
    const scope = $("globalExtScope") ? $("globalExtScope").value : "all";
    const tags = $("globalExtTags") ? $("globalExtTags").value : "";
    await api("/api/global-extensions/import", {
      method: "POST",
      body: JSON.stringify({ path: picked.path, scope, tags }),
    });
    toast("已导入到全局扩展库（下次启动档案自动生效）");
    loadGlobalExtensions();
  } catch (err) {
    toast(`导入全局扩展失败: ${err.message}`, true);
  }
}

async function loadGlobalBookmarks() {
  const ta = $("globalBookmarksText");
  if (!ta) return;
  try {
    const data = await api("/api/global-bookmarks");
    const items = (data && data.bookmarks) || [];
    ta.value = items.map((b) => `${b.title} | ${b.url}`).join("\n");
  } catch {
    // ignore
  }
}

async function saveGlobalBookmarks() {
  const ta = $("globalBookmarksText");
  if (!ta) return;
  const lines = ta.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
  const bookmarks = [];
  for (const line of lines) {
    const sep = line.indexOf("|");
    if (sep >= 0) {
      bookmarks.push({
        title: line.slice(0, sep).trim(),
        url: line.slice(sep + 1).trim(),
      });
    } else {
      bookmarks.push({ title: line, url: line });
    }
  }
  try {
    await api("/api/global-bookmarks", {
      method: "PUT",
      body: JSON.stringify({ bookmarks }),
    });
    toast(`已保存 ${bookmarks.length} 条全局书签模板`);
    loadGlobalBookmarks();
  } catch (err) {
    toast(`保存书签失败: ${err.message}`, true);
  }
}

/* ---------- 2. Per-Profile 2FA TOTP Live Code ---------- */
let _totpTimer = null;

function stopTotpTimer() {
  if (_totpTimer) {
    clearInterval(_totpTimer);
    _totpTimer = null;
  }
}

async function refreshProfileTotp(profileId) {
  const box = $("totpLiveBox");
  const codeEl = $("totpCodeValue");
  const countEl = $("totpCountdown");
  if (!box || !codeEl || !countEl) return;
  if (!profileId || (typeof state !== "undefined" && state.selectedId !== profileId)) {
    stopTotpTimer();
    return;
  }
  try {
    const data = await api(`/api/profiles/${encodeURIComponent(profileId)}/totp`);
    const raw = String(data.code || "");
    codeEl.textContent = raw.length === 6 ? `${raw.slice(0, 3)} ${raw.slice(3)}` : raw;
    codeEl.dataset.rawCode = raw;
    countEl.textContent = `${data.remaining_seconds}s`;
    box.hidden = false;
  } catch {
    box.hidden = true;
    stopTotpTimer();
  }
}

function syncProfileTotpUI(profile) {
  stopTotpTimer();
  const box = $("totpLiveBox");
  const input = $("totpSecretInput");
  if (input) {
    input.value = "";
    input.placeholder = profile && profile.has_totp
      ? "已加密保存 2FA 密钥（留空保留原密钥，输入新密钥可覆盖）"
      : "输入 Base32 密钥或 otpauth://totp/... 链接（DPAPI 加密保存）";
  }
  if (!box) return;
  if (!profile || !profile.has_totp) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  const pid = profile.id;
  refreshProfileTotp(pid);
  _totpTimer = setInterval(() => {
    if (document.hidden) return;
    if (typeof state === "undefined" || state.selectedId !== pid) {
      stopTotpTimer();
      return;
    }
    refreshProfileTotp(pid);
  }, 1000);
}

/* ---------- 3. Cookie Robot Modal ---------- */
let _cookieRobotPollTimer = null;

function stopCookieRobotPoll() {
  if (_cookieRobotPollTimer) {
    clearInterval(_cookieRobotPollTimer);
    _cookieRobotPollTimer = null;
  }
}

async function openCookieRobotModal() {
  if (typeof state === "undefined" || !state.selectedId) {
    toast("请先选择一个档案", true);
    return;
  }
  const modal = $("cookieRobotModal");
  if (!modal) return;
  modal.hidden = false;
  await pollCookieRobotStatus();
  stopCookieRobotPoll();
  _cookieRobotPollTimer = setInterval(pollCookieRobotStatus, 1500);
}

function closeCookieRobotModal() {
  stopCookieRobotPoll();
  const modal = $("cookieRobotModal");
  if (modal) modal.hidden = true;
}

async function pollCookieRobotStatus() {
  const box = $("cookieRobotStatusBox");
  if (!box || typeof state === "undefined" || !state.selectedId) return;
  try {
    const st = await api(`/api/profiles/${encodeURIComponent(state.selectedId)}/cookie-robot/status`);
    const running = st.status === "running" || st.status === "stopping";
    if ($("cookieRobotStartBtn")) $("cookieRobotStartBtn").disabled = running;
    if ($("cookieRobotStopBtn")) $("cookieRobotStopBtn").disabled = !running;
    if (st.status === "idle") {
      box.textContent = "尚未运行。选择预设站或自定义网址后点击「开始养号」。";
    } else if (running) {
      box.textContent = `养号中 (${st.current_index}/${st.total}) · 已完成 ${st.visited} 个 · 正在浏览: ${st.current_url || "启动浏览器中..."}`;
    } else if (st.status === "done") {
      box.textContent = `养号完成！共成功浏览 ${st.visited}/${st.total} 个站点${st.failed ? `（失败 ${st.failed}）` : ""}。`;
    } else if (st.status === "stopped") {
      box.textContent = `已手动停止（已完成 ${st.visited}/${st.total} 个站点）。`;
    } else {
      box.textContent = `养号失败: ${st.error || "未知错误"}`;
    }
  } catch {
    // ignore transient poll error
  }
}

async function startCookieRobotRun() {
  if (typeof state === "undefined" || !state.selectedId) return;
  try {
    const preset = $("cookieRobotPreset") ? $("cookieRobotPreset").value : "general";
    const urls = $("cookieRobotUrls") ? $("cookieRobotUrls").value : "";
    await api(`/api/profiles/${encodeURIComponent(state.selectedId)}/cookie-robot/start`, {
      method: "POST",
      body: JSON.stringify({
        preset: preset || null,
        urls,
        dwell_seconds: Number($("cookieRobotDwell")?.value) || 8,
        scrolls: Number($("cookieRobotScrolls")?.value) || 3,
        headless: Boolean($("cookieRobotHeadless")?.checked),
        auto_stop: Boolean($("cookieRobotAutoStop")?.checked),
      }),
    });
    toast("Cookie Robot 养号任务已启动");
    pollCookieRobotStatus();
  } catch (err) {
    toast(`启动养号失败: ${err.message}`, true);
  }
}

async function stopCookieRobotRun() {
  if (typeof state === "undefined" || !state.selectedId) return;
  try {
    await api(`/api/profiles/${encodeURIComponent(state.selectedId)}/cookie-robot/stop`, {
      method: "POST",
    });
    toast("正在停止养号任务...");
    pollCookieRobotStatus();
  } catch (err) {
    toast(`停止失败: ${err.message}`, true);
  }
}

/* ---------- 4. Multi-Device Encrypted Sync ---------- */
function toggleSyncModeFields() {
  const mode = $("syncMode") ? $("syncMode").value : "folder";
  if ($("syncFolderRow")) $("syncFolderRow").hidden = mode !== "folder";
  if ($("syncWebdavFields")) $("syncWebdavFields").hidden = mode !== "webdav";
}

async function loadSyncConfig() {
  if (!$("syncMode")) return;
  try {
    const cfg = await api("/api/sync/config");
    $("syncMode").value = cfg.mode || "folder";
    $("syncFolderPath").value = cfg.folder_path || "";
    $("syncWebdavUrl").value = cfg.webdav_url || "";
    $("syncWebdavUser").value = cfg.webdav_username || "";
    $("syncWebdavPass").value = "";
    $("syncWebdavPass").placeholder = cfg.has_webdav_password ? "已加密保存（留空保留）" : "WebDAV 密码";
    $("syncPassphrase").value = "";
    $("syncPassphrase").placeholder = cfg.has_saved_passphrase
      ? "已加密记住口令（留空使用已存口令）"
      : "至少 8 位加密口令（双机需一致）";
    if ($("syncIncludeData")) $("syncIncludeData").checked = cfg.include_data !== false;
    toggleSyncModeFields();
    const parts = [];
    if (cfg.last_push_at) parts.push(`上次推送: ${new Date(cfg.last_push_at).toLocaleString()}`);
    if (cfg.last_pull_at) parts.push(`上次拉取: ${new Date(cfg.last_pull_at).toLocaleString()}`);
    if ($("syncStatusText")) {
      $("syncStatusText").textContent = parts.length ? parts.join(" · ") : `本机名: ${cfg.hostname || ""}`;
    }
  } catch {
    // ignore
  }
}

async function saveSyncConfig() {
  try {
    const payload = {
      mode: $("syncMode").value,
      folder_path: $("syncFolderPath").value.trim(),
      webdav_url: $("syncWebdavUrl").value.trim(),
      webdav_username: $("syncWebdavUser").value.trim(),
      include_data: Boolean($("syncIncludeData")?.checked),
    };
    if ($("syncWebdavPass").value) payload.webdav_password = $("syncWebdavPass").value;
    if ($("syncPassphrase").value) payload.passphrase = $("syncPassphrase").value;
    await api("/api/sync/config", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    toast("多机同步配置已保存");
    loadSyncConfig();
  } catch (err) {
    toast(`保存同步配置失败: ${err.message}`, true);
  }
}

async function checkRemoteSyncStatus() {
  const el = $("syncStatusText");
  try {
    const st = await api("/api/sync/status");
    if (!st.configured) {
      if (el) el.textContent = "尚未配置同步目录或 WebDAV 地址";
      return;
    }
    if (!st.has_remote || !st.meta) {
      if (el) el.textContent = "远端同步目录尚无归档（可直接点击推送）";
      return;
    }
    const m = st.meta;
    const mb = ((m.size_bytes || 0) / (1024 * 1024)).toFixed(2);
    const when = m.updated_at ? new Date(m.updated_at).toLocaleString() : "";
    if (el) {
      el.textContent = `远端最新：来自 ${m.hostname || "其他设备"} · ${m.profile_count || 0} 个档案 (${mb} MB) · ${when}`;
    }
    toast("已读取远端同步清单");
  } catch (err) {
    toast(`检测远端失败: ${err.message}`, true);
  }
}

async function runSyncPush() {
  const btn = $("syncPushBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/api/sync/push", {
      method: "POST",
      body: JSON.stringify({
        passphrase: $("syncPassphrase").value || undefined,
        include_data: Boolean($("syncIncludeData")?.checked),
      }),
    });
    const m = res.meta || {};
    toast(`推送完成：已加密上传 ${m.profile_count || 0} 个档案`);
    loadSyncConfig();
    checkRemoteSyncStatus();
  } catch (err) {
    toast(`推送失败: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runSyncPull() {
  const btn = $("syncPullBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/api/sync/pull", {
      method: "POST",
      body: JSON.stringify({
        passphrase: $("syncPassphrase").value || undefined,
        overwrite: Boolean($("syncOverwrite")?.checked),
      }),
    });
    const r = res.restore || {};
    const skippedCount =
      (r.skipped_existing || []).length + (r.skipped_running || []).length;
    toast(`拉取合并完成：恢复 ${(r.restored || []).length} 个，跳过 ${skippedCount} 个`);
    loadSyncConfig();
    if (typeof loadProfiles === "function") await loadProfiles();
  } catch (err) {
    toast(`拉取失败: ${err.message}`, true);
  } finally {
    if (btn) btn.disabled = false;
  }
}

/* ---------- 5. Action Recorder for Scheduled Tasks ---------- */
let _recordingProfileId = null;

async function startTaskRecording() {
  const pid = $("taskNewProfile") ? $("taskNewProfile").value : "";
  if (!pid) {
    toast("请先选择一个正在运行的档案", true);
    return;
  }
  try {
    await api(`/api/sessions/${encodeURIComponent(pid)}/recorder/start`, {
      method: "POST",
      body: JSON.stringify({ index: 0, capture_scroll: false }),
    });
    _recordingProfileId = pid;
    if ($("taskRecStartBtn")) $("taskRecStartBtn").hidden = true;
    if ($("taskRecStopBtn")) $("taskRecStopBtn").hidden = false;
    if ($("taskRecStatus")) {
      $("taskRecStatus").textContent = "录制中…请切换到浏览器执行点击/输入，完成后点「停止并填入」";
    }
    toast("已开始录制浏览器操作（密码框自动跳过）");
  } catch (err) {
    toast(`无法开始录制（请先启动该档案）: ${err.message}`, true);
  }
}

async function stopTaskRecording() {
  const pid = _recordingProfileId || ($("taskNewProfile") ? $("taskNewProfile").value : "");
  if (!pid) return;
  try {
    const res = await api(`/api/sessions/${encodeURIComponent(pid)}/recorder/stop`, {
      method: "POST",
      body: JSON.stringify({ index: 0 }),
    });
    const steps = (res && res.steps) || [];
    if ($("taskNewSteps")) {
      $("taskNewSteps").value = JSON.stringify(steps, null, 2);
    }
    if (res && res.url && $("taskNewUrl") && !$("taskNewUrl").value.trim()) {
      $("taskNewUrl").value = res.url;
    }
    toast(`录制完成，已填入 ${steps.length} 条步骤`);
  } catch (err) {
    toast(`停止录制失败: ${err.message}`, true);
  } finally {
    _recordingProfileId = null;
    if ($("taskRecStartBtn")) $("taskRecStartBtn").hidden = false;
    if ($("taskRecStopBtn")) $("taskRecStopBtn").hidden = true;
    if ($("taskRecStatus")) $("taskRecStatus").textContent = "";
  }
}

/* ---------- 6. Audit Error Screenshot Preview Modal ---------- */
let _lastShotObjectUrl = null;

async function openAuditShotPreview(shotId) {
  const modal = $("shotPreviewModal");
  const img = $("shotPreviewImg");
  if (!modal || !img) return;
  try {
    const token = typeof getApiToken === "function" ? await getApiToken() : "";
    const resp = await fetch(`/api/remote-mcp/logs/shot/${encodeURIComponent(shotId)}`, {
      headers: token ? { Authorization: `Bearer ${token}` } : {},
    });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const blob = await resp.blob();
    if (_lastShotObjectUrl) URL.revokeObjectURL(_lastShotObjectUrl);
    _lastShotObjectUrl = URL.createObjectURL(blob);
    img.src = _lastShotObjectUrl;
    modal.hidden = false;
  } catch (err) {
    toast(`加载报错现场截图失败: ${err.message}`, true);
  }
}

/* ---------- 8. Multi-Window Synchronizer (Workspace Grid) ---------- */
function refreshSyncMasterChoices() {
  const sel = $("wsSyncMasterSelect");
  if (!sel || typeof state === "undefined") return;
  const running = (state.profiles || []).filter((p) => {
    const st = typeof statusOf === "function" ? statusOf(p.id) : null;
    return st && st.status === "running";
  });
  const prev = sel.value;
  sel.textContent = "";
  if (!running.length) {
    const opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "无运行中窗口";
    sel.appendChild(opt);
    return;
  }
  for (const p of running) {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = `主控: ${p.name}`;
    sel.appendChild(opt);
  }
  if (running.some((p) => p.id === prev)) sel.value = prev;
}

async function pollWindowSyncStatus() {
  const btn = $("wsSyncToggleBtn");
  const badge = $("wsSyncBadge");
  if (!btn || !badge) return;
  refreshSyncMasterChoices();
  try {
    const st = await api("/api/workspace/sync/status");
    btn.dataset.active = st.active ? "1" : "0";
    btn.textContent = st.active ? "停止同步" : "开启同步";
    btn.classList.toggle("danger", Boolean(st.active));
    btn.classList.toggle("primary", !st.active);
    if (st.active) {
      badge.textContent = `同步中 · 1→${(st.slave_ids || []).length} · 已广播 ${st.events_replayed || 0}`;
      badge.classList.add("is-live");
    } else {
      badge.textContent = "未开启";
      badge.classList.remove("is-live");
    }
  } catch {
    // ignore
  }
}

async function toggleWindowSynchronizer() {
  const btn = $("wsSyncToggleBtn");
  if (!btn) return;
  const active = btn.dataset.active === "1";
  try {
    if (active) {
      await api("/api/workspace/sync/stop", { method: "POST" });
      toast("已停止多窗口同步");
    } else {
      const masterId = $("wsSyncMasterSelect") ? $("wsSyncMasterSelect").value : "";
      const runningIds = (state.profiles || [])
        .filter((p) => typeof statusOf === "function" && statusOf(p.id).status === "running")
        .map((p) => p.id);
      const slaveIds = runningIds.filter((id) => id !== masterId);
      if (!masterId || !slaveIds.length) {
        toast("请至少启动 2 个窗口后再开启多窗同步", true);
        return;
      }
      const jminRaw = Number($("wsSyncJitterMin")?.value);
      const jmaxRaw = Number($("wsSyncJitterMax")?.value);
      await api("/api/workspace/sync/start", {
        method: "POST",
        body: JSON.stringify({
          master_id: masterId,
          slave_ids: slaveIds,
          jitter_min_ms: Number.isFinite(jminRaw) ? jminRaw : 50,
          jitter_max_ms: Number.isFinite(jmaxRaw) ? jmaxRaw : 220,
        }),
      });
      toast(`已开启同步：主控操作将随机延迟同步到其余 ${slaveIds.length} 个窗口`);
    }
    pollWindowSyncStatus();
  } catch (err) {
    toast(`同步器操作失败: ${err.message}`, true);
  }
}

async function broadcastSyncUrl() {
  let url = ($("wsSyncBroadcastUrl")?.value || "").trim();
  if (!url) {
    toast("请输入要同步打开的网址", true);
    return;
  }
  if (!/^https?:\/\//i.test(url)) {
    url = "https://" + url;
  }
  const runningIds = (state.profiles || [])
    .filter((p) => typeof statusOf === "function" && statusOf(p.id).status === "running")
    .map((p) => p.id);
  if (!runningIds.length) {
    toast("当前没有运行中的窗口", true);
    return;
  }
  try {
    const jminRaw = Number($("wsSyncJitterMin")?.value);
    const jmaxRaw = Number($("wsSyncJitterMax")?.value);
    const res = await api("/api/workspace/sync/broadcast", {
      method: "POST",
      body: JSON.stringify({
        profile_ids: runningIds,
        steps: [{ action: "goto", url }],
        jitter_min_ms: Number.isFinite(jminRaw) ? jminRaw : 50,
        jitter_max_ms: Number.isFinite(jmaxRaw) ? jmaxRaw : 220,
      }),
    });
    const okCount = (res.results || []).filter((r) => r.ok).length;
    toast(`已同步打开网址（成功 ${okCount}/${runningIds.length}）`);
  } catch (err) {
    toast(`同步打开网址失败: ${err.message}`, true);
  }
}

/* ---------- Bind all extra UI events ---------- */
function bindExtraEvents() {
  if ($("globalExtPickDirBtn")) {
    $("globalExtPickDirBtn").addEventListener("click", () => importGlobalExtViaPicker("dir"));
  }
  if ($("globalExtPickFileBtn")) {
    $("globalExtPickFileBtn").addEventListener("click", () => importGlobalExtViaPicker("file"));
  }
  if ($("globalBookmarksSaveBtn")) {
    $("globalBookmarksSaveBtn").addEventListener("click", saveGlobalBookmarks);
  }
  if ($("totpCopyBtn")) {
    $("totpCopyBtn").addEventListener("click", async () => {
      const code = $("totpCodeValue")?.dataset.rawCode || "";
      if (!code) return;
      try {
        await copyTextToClipboard(code);
        toast(`已复制 2FA 验证码：${code}`);
      } catch (err) {
        toast(`复制失败: ${err.message}`, true);
      }
    });
  }
  if ($("totpClearBtn")) {
    $("totpClearBtn").addEventListener("click", async () => {
      if (typeof state === "undefined" || !state.selectedId) return;
      if (!window.confirm("清除该档案已保存的 2FA 密钥？")) return;
      try {
        const updated = await api(`/api/profiles/${encodeURIComponent(state.selectedId)}`, {
          method: "PUT",
          body: JSON.stringify({ clear_totp: true }),
        });
        const idx = state.profiles.findIndex((p) => p.id === updated.id);
        if (idx >= 0) state.profiles[idx] = updated;
        syncProfileTotpUI(updated);
        toast("已清除该档案 2FA 密钥");
      } catch (err) {
        toast(`清除失败: ${err.message}`, true);
      }
    });
  }
  if ($("cookieRobotBtn")) {
    $("cookieRobotBtn").addEventListener("click", () => {
      if (typeof closeMoreMenu === "function") closeMoreMenu();
      openCookieRobotModal();
    });
  }
  if ($("cookieRobotCloseBtn")) {
    $("cookieRobotCloseBtn").addEventListener("click", closeCookieRobotModal);
  }
  if ($("cookieRobotModal")) {
    $("cookieRobotModal").addEventListener("click", (e) => {
      if (e.target === e.currentTarget) closeCookieRobotModal();
    });
  }
  if ($("cookieRobotStartBtn")) {
    $("cookieRobotStartBtn").addEventListener("click", startCookieRobotRun);
  }
  if ($("cookieRobotStopBtn")) {
    $("cookieRobotStopBtn").addEventListener("click", stopCookieRobotRun);
  }
  if ($("syncMode")) $("syncMode").addEventListener("change", toggleSyncModeFields);
  if ($("syncPickFolderBtn")) {
    $("syncPickFolderBtn").addEventListener("click", async () => {
      try {
        const picked = await api("/api/sync/pick-folder", { method: "POST" });
        if (!picked.cancelled && picked.path && $("syncFolderPath")) {
          $("syncFolderPath").value = picked.path;
        }
      } catch (err) {
        toast(`选择目录失败: ${err.message}`, true);
      }
    });
  }
  if ($("syncSaveBtn")) $("syncSaveBtn").addEventListener("click", saveSyncConfig);
  if ($("syncCheckBtn")) $("syncCheckBtn").addEventListener("click", checkRemoteSyncStatus);
  if ($("syncPushBtn")) $("syncPushBtn").addEventListener("click", runSyncPush);
  if ($("syncPullBtn")) $("syncPullBtn").addEventListener("click", runSyncPull);
  if ($("taskRecStartBtn")) $("taskRecStartBtn").addEventListener("click", startTaskRecording);
  if ($("taskRecStopBtn")) $("taskRecStopBtn").addEventListener("click", stopTaskRecording);
  if ($("shotPreviewCloseBtn")) {
    $("shotPreviewCloseBtn").addEventListener("click", () => {
      $("shotPreviewModal").hidden = true;
    });
  }
  if ($("shotPreviewModal")) {
    $("shotPreviewModal").addEventListener("click", (e) => {
      if (e.target === e.currentTarget) $("shotPreviewModal").hidden = true;
    });
  }
  if ($("wsSyncToggleBtn")) $("wsSyncToggleBtn").addEventListener("click", toggleWindowSynchronizer);
  if ($("wsSyncBroadcastBtn")) $("wsSyncBroadcastBtn").addEventListener("click", broadcastSyncUrl);
}

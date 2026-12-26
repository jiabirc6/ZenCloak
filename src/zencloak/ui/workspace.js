/* Workspace UI: Muse / Multi-App docking, Proxy Pool, and 2/4 Split-Screen Workbench.
 *
 * Shares state and API helpers exposed by app.js on window.__zencloak so we
 * never duplicate profile/session/subscription polling.
 */
(function () {
  const $ = (id) => document.getElementById(id);

  const ws = {
    active: false, // false = Profiles view, true = Workspace view
    apps: [],
    activeAppId: "muse",
    activeSubtab: "single", // single | proxy | grid
    singleProfileId: null,
    gridMode: 2,
    gridSlots: [null, null, null, null],
    expandedSlot: null, // index 0..3 when a grid cell is maximized inside the grid
    tagFilter: "",
    accountSearch: "",
    selectedPoolId: null,
    poolNodesCache: {}, // sub_id -> nodes[]
    poolLatency: {}, // `${sub_id}:${node}` -> { ms, error }
    nodeFilter: "",
    manualHidden: false,
    overlayLocks: 0, // >0 while a <select> or modal is open so docked windows stay out of the way
    layoutTimer: null,
    lastLayoutKey: "",
    resizeObserver: null,
  };

  function core() {
    return window.__zencloak || null;
  }

  function api(path, options) {
    return core().api(path, options);
  }

  function toast(msg, isError, action) {
    return core().toast(msg, isError, action);
  }

  function profiles() {
    return (core() && core().state.profiles) || [];
  }

  function sessions() {
    return (core() && core().state.sessions) || [];
  }

  function subscriptions() {
    return (core() && core().state.subscriptions) || [];
  }

  function statusOf(pid) {
    return core() ? core().statusOf(pid) : { status: "stopped" };
  }

  function activeApp() {
    return (
      ws.apps.find((a) => a.id === ws.activeAppId) ||
      ws.apps[0] || {
        id: "muse",
        name: "Muse",
        url: "https://muse.ai/",
        icon: "M",
        color: "#2563eb",
        builtin: true,
      }
    );
  }

  function profileById(pid) {
    return profiles().find((p) => p.id === pid) || null;
  }

  function profileProxyLabel(p) {
    if (!p || !p.proxy_enabled) return "本机直连";
    if (p.proxy_mode === "mihomo") {
      if (p.proxy_node) return p.proxy_node;
      return "内置代理（未选节点）";
    }
    if (p.proxy && p.proxy.host) return `${p.proxy.type}://${p.proxy.host}:${p.proxy.port}`;
    return "手动代理";
  }

  function refreshIcons() {
    if (window.lucide) window.lucide.createIcons();
  }

  async function saveWorkspaceState() {
    try {
      await api("/api/workspace/state", {
        method: "PUT",
        body: JSON.stringify({
          active_app_id: ws.activeAppId,
          active_subtab: ws.activeSubtab,
          single_profile_id: ws.singleProfileId,
          grid_mode: ws.gridMode,
          grid_slots: ws.gridSlots,
          tag_filter: ws.tagFilter,
        }),
      });
    } catch (error) {
      // Best-effort state persistence
    }
  }

  async function loadWorkspaceState() {
    try {
      const data = await api("/api/workspace/state");
      ws.apps = Array.isArray(data.apps) ? data.apps : [];
      ws.activeAppId = data.active_app_id || "muse";
      ws.activeSubtab = data.active_subtab || "single";
      ws.singleProfileId = data.single_profile_id || null;
      ws.gridMode = data.grid_mode === 4 ? 4 : 2;
      ws.gridSlots = Array.isArray(data.grid_slots)
        ? data.grid_slots.slice(0, 4).concat([null, null, null, null]).slice(0, 4)
        : [null, null, null, null];
      ws.tagFilter = data.tag_filter || "";
    } catch (error) {
      if (!ws.apps.length) {
        ws.apps = [
          { id: "muse", name: "Muse", url: "https://muse.ai/", icon: "M", color: "#2563eb", builtin: true },
        ];
      }
    }
  }

  function hasAnyModalOpen() {
    const modals = document.querySelectorAll(".modal-backdrop");
    for (const el of modals) {
      if (!el.hidden) return true;
    }
    return false;
  }

  function collectVisibleDockSlots() {
    if (!ws.active || ws.manualHidden || ws.overlayLocks > 0 || hasAnyModalOpen()) {
      return { hidden: true, slots: [] };
    }
    const dpr = window.devicePixelRatio || 1;
    const slots = [];
    if (ws.activeSubtab === "single" && ws.singleProfileId) {
      const st = statusOf(ws.singleProfileId).status;
      if (st === "launching" || st === "running") {
        const box = $("wsSingleSlot");
        if (box) {
          const rect = box.getBoundingClientRect();
          if (rect.width >= 60 && rect.height >= 60) {
            slots.push({
              profile_id: ws.singleProfileId,
              x: rect.left,
              y: rect.top,
              width: rect.width,
              height: rect.height,
              dpr,
            });
          }
        }
      }
    } else if (ws.activeSubtab === "grid") {
      const count = ws.gridMode === 4 ? 4 : 2;
      const seen = new Set();
      for (let i = 0; i < count; i += 1) {
        if (ws.expandedSlot !== null && ws.expandedSlot !== i) continue;
        const pid = ws.gridSlots[i];
        if (!pid || seen.has(pid)) continue;
        const st = statusOf(pid).status;
        if (st !== "launching" && st !== "running") continue;
        const box = document.querySelector(`.ws-grid-slot-body[data-slot-index="${i}"]`);
        if (!box) continue;
        const rect = box.getBoundingClientRect();
        if (rect.width >= 60 && rect.height >= 60) {
          seen.add(pid);
          slots.push({
            profile_id: pid,
            x: rect.left,
            y: rect.top,
            width: rect.width,
            height: rect.height,
            dpr,
          });
        }
      }
    }
    return { hidden: slots.length === 0, slots };
  }

  function scheduleDockSync(force = false) {
    clearTimeout(ws.layoutTimer);
    ws.layoutTimer = setTimeout(() => syncDockNow(force), force ? 0 : 40);
  }

  async function syncDockNow(force = false) {
    const payload = collectVisibleDockSlots();
    const key = JSON.stringify(payload);
    if (!force && key === ws.lastLayoutKey) return;
    ws.lastLayoutKey = key;
    try {
      await api("/api/workspace/layout", {
        method: "POST",
        body: JSON.stringify(payload),
      });
    } catch (error) {
      // Ignore transient layout sync errors
    }
  }

  async function hideDockNow() {
    ws.lastLayoutKey = "";
    try {
      await api("/api/workspace/hide", { method: "POST" });
    } catch (error) {
      // Ignore
    }
  }

  const openSelectReleasers = new Set();
  let gradCounter = 0;

  function pushOverlayLock() {
    ws.overlayLocks += 1;
    if (ws.active) hideDockNow();
  }

  function popOverlayLock() {
    ws.overlayLocks = Math.max(0, ws.overlayLocks - 1);
    if (ws.active && ws.overlayLocks === 0) scheduleDockSync(true);
  }

  function releaseAllSelectLocks() {
    for (const fn of Array.from(openSelectReleasers)) {
      fn();
    }
    openSelectReleasers.clear();
  }

  function measureSlotRect(profileId, gridIndex = null) {
    const dpr = window.devicePixelRatio || 1;
    let box = null;
    if (gridIndex !== null && gridIndex !== undefined) {
      box = document.querySelector(`.ws-grid-slot-body[data-slot-index="${gridIndex}"]`);
    } else if (ws.activeSubtab === "single") {
      box = $("wsSingleSlot");
    }
    if (!box) return null;
    const rect = box.getBoundingClientRect();
    if (rect.width < 60 || rect.height < 60) return null;
    return {
      profile_id: profileId,
      x: rect.left,
      y: rect.top,
      width: rect.width,
      height: rect.height,
      dpr,
    };
  }

  let dockPollTimers = [];

  function clearDockPollTimers() {
    for (const tid of dockPollTimers) clearTimeout(tid);
    dockPollTimers = [];
  }

  async function waitForSessionStopped(profileId, timeoutMs = 6000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      await core().loadSessions();
      const st = statusOf(profileId).status;
      if (st === "stopped" || st === "error") return true;
      await new Promise((r) => setTimeout(r, 200));
    }
    return false;
  }

  async function openProfileInWorkspace(profileId, navigateIfNeeded = true, gridIndex = null) {
    const app = activeApp();
    const slotRect = measureSlotRect(profileId, gridIndex);
    clearDockPollTimers();
    try {
      const res = await api("/api/workspace/open", {
        method: "POST",
        body: JSON.stringify({
          profile_id: profileId,
          app_url: app.url,
          navigate_if_needed: navigateIfNeeded,
          slot: slotRect,
        }),
      });
      await core().loadSessions();
      renderAll();
      scheduleDockSync(true);
      // Fast follow-up polls to snap newly spawned off-screen windows into the slot
      dockPollTimers = [
        setTimeout(() => scheduleDockSync(true), 250),
        setTimeout(() => scheduleDockSync(true), 700),
        setTimeout(() => scheduleDockSync(true), 1600),
      ];
      if (!res.reused) {
        const p = profileById(profileId);
        toast(`正在启动 ${p ? p.name : "账号"} · ${app.name}`);
      }
    } catch (error) {
      toast(error.message, true);
    }
  }

  async function setWorkspaceVisible(show) {
    ws.active = Boolean(show);
    const appEl = document.querySelector(".app");
    const shell = $("workspaceShell");
    if (appEl) appEl.hidden = ws.active;
    if (shell) shell.hidden = !ws.active;

    $("modeProfilesBtn")?.classList.toggle("active", !ws.active);
    $("modeWorkspaceBtn")?.classList.toggle("active", ws.active);
    $("modeProfilesBtn")?.setAttribute("aria-selected", String(!ws.active));
    $("modeWorkspaceBtn")?.setAttribute("aria-selected", String(ws.active));

    if (ws.active) {
      ws.manualHidden = false;
      updateHideButton();
      await loadWorkspaceState();
      renderAll();
      scheduleDockSync(true);
    } else {
      await hideDockNow();
    }
  }

  function updateHideButton() {
    const btn = $("wsToggleHideBtn");
    if (!btn) return;
    btn.classList.toggle("active", ws.manualHidden);
    btn.title = ws.manualHidden ? "恢复显示内嵌浏览器窗口" : "临时隐藏内嵌浏览器窗口";
    btn.innerHTML = ws.manualHidden
      ? '<i data-lucide="eye-off"></i>'
      : '<i data-lucide="eye"></i>';
    refreshIcons();
  }

  function setSubtab(tab) {
    if (!["single", "proxy", "grid"].includes(tab)) return;
    ws.activeSubtab = tab;
    ws.expandedSlot = null;
    saveWorkspaceState();
    renderSubtabs();
    if (tab === "proxy") {
      hideDockNow();
      renderProxyPoolView();
    } else {
      renderAll();
      scheduleDockSync(true);
    }
  }

  function renderRunningBadge() {
    const badge = $("wsRunningBadge");
    if (!badge) return;
    const count = sessions().filter(
      (s) => s.status === "running" || s.status === "launching"
    ).length;
    badge.textContent = String(count);
    badge.hidden = count === 0;
  }

  const BRAND_LOGOS = {
    // Muse (Meta): signature flowing cobalt-blue ribbon M
    muse: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M3.4 17.6C4.1 13.5 5.4 7.8 6.9 6.6c1.1-.9 1.7.7 1.8 2.6.1 1.7.2 3.3.6 3.5.5.2 1.8-3.8 3.2-5.6 1-.1.3 1.9.1 2.2 1.8.2 1.5.4 3.4 1 3.5.7.2 2.4-4.2 3.5-5.6.9-1.1 1.7-.4 1.6 1.5-.1 2.3-.5 6-.4 8.2" stroke="#1877F2" stroke-width="2.35" stroke-linecap="round" stroke-linejoin="round"/>
    </svg>`,
    // OpenAI ChatGPT: 6-petal interlocking blossom
    chatgpt: `<svg viewBox="0 0 24 24" fill="#10A37F" aria-hidden="true">
      <path d="M22.28 9.82a5.98 5.98 0 0 0-.51-4.91 6.05 6.05 0 0 0-6.51-2.9A6.07 6.07 0 0 0 4.98 4.18a5.98 5.98 0 0 0-4 2.9 6.05 6.05 0 0 0 .74 7.1 5.98 5.98 0 0 0 .51 4.91 6.05 6.05 0 0 0 6.51 2.9 5.98 5.98 0 0 0 4.5 2.01 6.06 6.06 0 0 0 5.77-4.21 5.99 5.99 0 0 0 4-2.9 6.06 6.06 0 0 0-.73-7.07zm-9.02 12.61a4.48 4.48 0 0 1-2.88-1.04l.14-.08 4.78-2.76a.8.8 0 0 0 .39-.68v-6.74l2.02 1.17a.07.07 0 0 1 .04.05v5.58a4.5 4.5 0 0 1-4.49 4.5zM3.6 18.3a4.47 4.47 0 0 1-.54-3.01l.14.09 4.78 2.76a.77.77 0 0 0 .78 0l5.84-3.37v2.33a.08.08 0 0 1-.03.06L9.74 19.95a4.5 4.5 0 0 1-6.14-1.65zM2.34 7.9a4.49 4.49 0 0 1 2.37-1.97V11.6a.77.77 0 0 0 .39.68l5.81 3.35-2.02 1.17a.08.08 0 0 1-.07 0l-4.83-2.79A4.5 4.5 0 0 1 2.34 7.9zm16.6 3.86-5.84-3.37 2.02-1.16a.08.08 0 0 1 .07 0l4.83 2.79a4.49 4.49 0 0 1-.68 8.1v-5.68a.79.79 0 0 0-.4-.68zm2.01-3.02-.14-.09-4.77-2.78a.78.78 0 0 0-.79 0L9.41 9.23V6.9a.07.07 0 0 1 .03-.06l4.83-2.79a4.5 4.5 0 0 1 6.68 4.66zm-12.64 4.13-2.02-1.16a.08.08 0 0 1-.04-.06V6.07a4.5 4.5 0 0 1 7.38-3.45l-.14.08L8.7 5.46a.8.8 0 0 0-.39.68zm1.1-2.37 2.6-1.5 2.6 1.5v3l-2.6 1.5-2.6-1.5z"/>
    </svg>`,
    // Anthropic Claude: warm terracotta sunburst spark
    claude: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <g stroke="#D97757" stroke-width="2.1" stroke-linecap="round">
        <line x1="12" y1="2.8" x2="12" y2="8.2"/>
        <line x1="12" y1="15.8" x2="12" y2="21.2"/>
        <line x1="2.8" y1="12" x2="8.2" y2="12"/>
        <line x1="15.8" y1="12" x2="21.2" y2="12"/>
        <line x1="5.5" y1="5.5" x2="9.3" y2="9.3"/>
        <line x1="14.7" y1="14.7" x2="18.5" y2="18.5"/>
        <line x1="18.5" y1="5.5" x2="14.7" y2="9.3"/>
        <line x1="9.3" y1="14.7" x2="5.5" y2="18.5"/>
      </g>
      <circle cx="12" cy="12" r="2.2" fill="#D97757"/>
    </svg>`,
    // Google Gemini: 4-point blue-purple gradient sparkle
    gemini: `<svg viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="zcGemGrad" x1="2" y1="2" x2="22" y2="22" gradientUnits="userSpaceOnUse">
          <stop offset="0%" stop-color="#4285F4"/>
          <stop offset="55%" stop-color="#8E6CEF"/>
          <stop offset="100%" stop-color="#D96570"/>
        </linearGradient>
      </defs>
      <path d="M12 2.2c.6 5.2 4.6 9.2 9.8 9.8-5.2.6-9.2 4.6-9.8 9.8-.6-5.2-4.6-9.2-9.8-9.8 5.2-.6 9.2-4.6 9.8-9.8Z" fill="url(#zcGemGrad)"/>
    </svg>`,
    // X / Grok: crisp official X mark
    grok: `<svg viewBox="0 0 24 24" fill="#111827" aria-hidden="true">
      <path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z"/>
    </svg>`,
  };

  function renderAppBrandIcon(el, app) {
    let svg = BRAND_LOGOS[app.id];
    if (svg) {
      if (svg.includes("zcGemGrad")) {
        gradCounter += 1;
        const uid = `zcGemGrad_${gradCounter}`;
        svg = svg.replace(/zcGemGrad/g, uid);
      }
      el.classList.add("has-logo");
      el.style.background = "";
      el.innerHTML = svg;
    } else {
      el.classList.remove("has-logo");
      el.style.background = app.color || "#2563eb";
      el.textContent = app.icon || (app.name || "A").slice(0, 1).toUpperCase();
    }
  }

  function renderAppRail() {
    const rail = $("wsAppRail");
    if (!rail) return;
    rail.innerHTML = "";
    for (const app of ws.apps) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ws-app-item" + (app.id === ws.activeAppId ? " active" : "");
      btn.title = `${app.name} (${app.url})${app.builtin ? "" : " · 右键可删除"}`;
      btn.style.setProperty("--ws-app-color", app.color || "#2563eb");

      const icon = document.createElement("span");
      icon.className = "ws-app-icon";
      renderAppBrandIcon(icon, app);
      btn.appendChild(icon);

      btn.addEventListener("click", () => {
        ws.activeAppId = app.id;
        saveWorkspaceState();
        renderHeader();
        renderAppRail();
        if (ws.activeSubtab === "single" && ws.singleProfileId) {
          const st = statusOf(ws.singleProfileId).status;
          if (st === "running") {
            openProfileInWorkspace(ws.singleProfileId, true);
          }
        }
      });

      if (!app.builtin) {
        btn.addEventListener("contextmenu", async (ev) => {
          ev.preventDefault();
          pushOverlayLock();
          const ok = window.confirm(`删除自定义应用「${app.name}」？`);
          popOverlayLock();
          if (!ok) return;
          try {
            const res = await api(`/api/workspace/apps/${app.id}`, { method: "DELETE" });
            ws.apps = res.state.apps;
            ws.activeAppId = res.state.active_app_id;
            renderAll();
            toast(`已删除 ${app.name}`);
          } catch (error) {
            toast(error.message, true);
          }
        });
      }
      rail.appendChild(btn);
    }
  }

  function renderHeader() {
    const app = activeApp();
    const dot = $("wsActiveAppDot");
    if (dot) {
      renderAppBrandIcon(dot, app);
    }
    if ($("wsActiveAppName")) $("wsActiveAppName").textContent = app.name;
    if ($("wsActiveAppUrl")) $("wsActiveAppUrl").textContent = app.url;
    if ($("wsSingleAppTag")) $("wsSingleAppTag").textContent = app.name;
  }

  function renderSubtabs() {
    for (const btn of document.querySelectorAll(".ws-subtab")) {
      const on = btn.dataset.wsTab === ws.activeSubtab;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", String(on));
    }
    $("wsViewSingle").hidden = ws.activeSubtab !== "single";
    $("wsViewProxy").hidden = ws.activeSubtab !== "proxy";
    $("wsViewGrid").hidden = ws.activeSubtab !== "grid";
  }

  function filteredAccounts() {
    const q = ws.accountSearch.trim().toLowerCase();
    const list = profiles().filter((p) => {
      if (ws.tagFilter === "__running__") {
        const st = statusOf(p.id).status;
        if (st !== "running" && st !== "launching") return false;
      } else if (ws.tagFilter === "__fav__") {
        if (!p.favorite) return false;
      } else if (ws.tagFilter) {
        if (!(p.tags || []).includes(ws.tagFilter)) return false;
      }
      if (!q) return true;
      const hay = [
        p.name,
        p.notes || "",
        (p.tags || []).join(" "),
        profileProxyLabel(p),
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
    // Running first, then favorites, then muse-tagged, then original order
    return list.sort((a, b) => {
      const sa = ["running", "launching"].includes(statusOf(a.id).status) ? 1 : 0;
      const sb = ["running", "launching"].includes(statusOf(b.id).status) ? 1 : 0;
      if (sa !== sb) return sb - sa;
      const fa = a.favorite ? 1 : 0;
      const fb = b.favorite ? 1 : 0;
      if (fa !== fb) return fb - fa;
      return 0;
    });
  }

  function renderAccountTagChips() {
    const box = $("wsTagChips");
    if (!box) return;
    box.innerHTML = "";
    const allTags = new Set();
    for (const p of profiles()) {
      for (const t of p.tags || []) allTags.add(t);
    }
    const items = [
      { key: "", label: "全部" },
      { key: "__running__", label: "运行中" },
      { key: "__fav__", label: "星标" },
      ...Array.from(allTags).map((t) => ({ key: t, label: t })),
    ];
    for (const item of items) {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "ws-filter-chip" + (ws.tagFilter === item.key ? " active" : "");
      chip.textContent = item.label;
      chip.addEventListener("click", () => {
        ws.tagFilter = item.key;
        saveWorkspaceState();
        renderAccountTagChips();
        renderAccountList();
      });
      box.appendChild(chip);
    }
  }

  function renderAccountList() {
    const listEl = $("wsAccountList");
    if (!listEl) return;
    listEl.innerHTML = "";
    const all = profiles();
    const runningCount = all.filter((p) => {
      const s = statusOf(p.id).status;
      return s === "running" || s === "launching";
    }).length;
    const summaryEl = $("wsRunningSummary");
    if (summaryEl) {
      summaryEl.innerHTML = runningCount
        ? `<span class="ws-live-pill"><span class="ws-pulse-dot"></span>运行中 ${runningCount}</span><span class="muted">共 ${all.length} 个账号</span>`
        : `<span class="muted">当前无运行中账号 · 共 ${all.length} 个</span>`;
    }

    const items = filteredAccounts();
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "ws-empty-hint";
      empty.textContent = "暂无匹配账号，点击右上角「新建账号」或切换筛选条件";
      listEl.appendChild(empty);
      return;
    }

    for (const p of items) {
      const st = statusOf(p.id).status;
      const isRunning = st === "running";
      const isLaunching = st === "launching";
      const card = document.createElement("div");
      card.className =
        "ws-account-card" +
        (ws.singleProfileId === p.id ? " active" : "") +
        (isRunning ? " running" : isLaunching ? " launching" : "");

      const top = document.createElement("div");
      top.className = "ws-account-top";

      const colorDot = document.createElement("span");
      colorDot.className = "ws-color-dot";
      colorDot.style.background = p.color || "#138271";
      top.appendChild(colorDot);

      const name = document.createElement("span");
      name.className = "ws-account-name";
      name.textContent = p.name;
      top.appendChild(name);

      if (p.favorite) {
        const star = document.createElement("span");
        star.className = "ws-star";
        star.textContent = "★";
        top.appendChild(star);
      }

      const pill = document.createElement("span");
      if (isRunning) {
        pill.className = "ws-state-pill running";
        pill.innerHTML = '<span class="ws-pulse-dot"></span>运行中';
      } else if (isLaunching) {
        pill.className = "ws-state-pill launching";
        pill.textContent = "启动中";
      } else if (st === "error") {
        pill.className = "ws-state-pill error";
        pill.textContent = "异常";
      } else {
        pill.className = "ws-state-pill stopped";
        pill.textContent = "未运行";
      }
      top.appendChild(pill);
      card.appendChild(top);

      const sub = document.createElement("div");
      sub.className = "ws-account-meta";
      const proxySpan = document.createElement("span");
      proxySpan.className = "ws-meta-proxy";
      proxySpan.textContent = profileProxyLabel(p);
      sub.appendChild(proxySpan);

      if (ws.singleProfileId === p.id && isRunning) {
        const viewing = document.createElement("span");
        viewing.className = "ws-viewing-tag";
        viewing.textContent = "当前查看";
        sub.appendChild(viewing);
      }
      card.appendChild(sub);

      if ((p.tags || []).length) {
        const tagsRow = document.createElement("div");
        tagsRow.className = "ws-account-tags";
        for (const t of p.tags.slice(0, 3)) {
          const badge = document.createElement("span");
          badge.className = "ws-mini-tag";
          badge.textContent = t;
          tagsRow.appendChild(badge);
        }
        card.appendChild(tagsRow);
      }

      card.addEventListener("click", () => {
        ws.singleProfileId = p.id;
        saveWorkspaceState();
        renderSingleStage();
        renderAccountList();
        openProfileInWorkspace(p.id, true);
      });
      listEl.appendChild(card);
    }
  }

  function renderSingleStage() {
    const p = profileById(ws.singleProfileId);
    const st = p ? statusOf(p.id).status : "stopped";
    const isLive = st === "running" || st === "launching";
    const app = activeApp();

    const dot = $("wsSingleDot");
    if (dot) {
      dot.className = "dot" + (st === "running" ? " ok" : st === "error" ? " bad" : "");
    }
    $("wsSingleName").textContent = p ? p.name : "请选择左侧账号";
    $("wsSingleAppTag").textContent = app.name;

    const proxyTag = $("wsSingleProxyTag");
    if (proxyTag) {
      if (p) {
        proxyTag.hidden = false;
        proxyTag.textContent = profileProxyLabel(p);
      } else {
        proxyTag.hidden = true;
      }
    }

    $("wsSingleQuickProxyBtn").disabled = !p;
    $("wsSingleReloadBtn").disabled = st !== "running";
    $("wsSingleDetachBtn").disabled = !isLive;
    $("wsSingleStopBtn").disabled = !isLive;

    const slot = $("wsSingleSlot");
    if (!slot) return;
    if (!p) {
      slot.innerHTML = `
        <div class="ws-slot-placeholder">
          <i data-lucide="sparkles"></i>
          <h3>点击左侧任意账号即可直接进入 ${escapeHtml(app.name)}</h3>
          <p>自动复用该账号在 ZenCloak 中已配置好的指纹、独立 Mihomo 代理、浏览器扩展与登录状态。</p>
        </div>`;
    } else if (st === "launching") {
      slot.innerHTML = `
        <div class="ws-slot-placeholder">
          <i data-lucide="loader-2" class="spin"></i>
          <h3>正在启动「${escapeHtml(p.name)}」…</h3>
          <p>独立代理与指纹浏览器窗口就绪后将自动无缝贴合到此区域。</p>
        </div>`;
    } else if (st === "running") {
      slot.innerHTML = `
        <div class="ws-slot-placeholder">
          <i data-lucide="monitor-check"></i>
          <h3>「${escapeHtml(p.name)}」运行中</h3>
          <p>${ws.manualHidden ? "当前已手动隐藏内嵌窗口，点击左侧眼睛图标恢复显示。" : "真实浏览器窗口已贴合在此区域；如未显示，点击下方重新对齐。"}</p>
          <button type="button" class="btn ws-sm-btn" id="wsSingleRealignBtn">重新对齐窗口</button>
        </div>`;
      $("wsSingleRealignBtn")?.addEventListener("click", () => {
        ws.manualHidden = false;
        updateHideButton();
        scheduleDockSync(true);
      });
    } else {
      slot.innerHTML = `
        <div class="ws-slot-placeholder">
          <i data-lucide="play-circle"></i>
          <h3>「${escapeHtml(p.name)}」尚未启动</h3>
          <p>代理：${escapeHtml(profileProxyLabel(p))}</p>
          <button type="button" class="btn primary" id="wsSingleLaunchNowBtn">启动并进入 ${escapeHtml(app.name)}</button>
        </div>`;
      $("wsSingleLaunchNowBtn")?.addEventListener("click", () => {
        openProfileInWorkspace(p.id, true);
      });
    }
    refreshIcons();
  }

  /* ===== Proxy Pool Sub-view ===== */

  async function ensurePoolNodes(subId) {
    if (!subId) return [];
    if (ws.poolNodesCache[subId]) return ws.poolNodesCache[subId];
    try {
      const nodes = await api(`/api/proxy/subscriptions/${subId}/nodes`);
      ws.poolNodesCache[subId] = nodes || [];
      return ws.poolNodesCache[subId];
    } catch (error) {
      return [];
    }
  }

  async function renderProxyPoolView() {
    const subs = subscriptions();
    const allProfiles = profiles();
    const summary = $("wsPoolSummary");
    if (summary) {
      summary.textContent = `共 ${subs.length} 个代理池 · 复用 ZenCloak 内置 Mihomo`;
    }

    if (!ws.selectedPoolId || !subs.some((s) => s.id === ws.selectedPoolId)) {
      ws.selectedPoolId = subs[0] ? subs[0].id : null;
    }

    const poolList = $("wsPoolList");
    if (poolList) {
      poolList.innerHTML = "";
      if (!subs.length) {
        const empty = document.createElement("div");
        empty.className = "ws-empty-hint";
        empty.textContent = "还没有代理池，请在上方粘贴订阅链接或单链导入。";
        poolList.appendChild(empty);
      } else {
        for (const sub of subs) {
          const boundCount = allProfiles.filter(
            (p) => p.proxy_enabled && p.proxy_mode === "mihomo" && p.proxy_subscription_id === sub.id
          ).length;
          const card = document.createElement("div");
          card.className = "ws-pool-card" + (sub.id === ws.selectedPoolId ? " active" : "");
          card.innerHTML = `
            <div class="ws-pool-card-head">
              <strong>${escapeHtml(sub.name)}</strong>
              <span class="ws-mini-tag">${sub.node_count || 0} 节点</span>
            </div>
            <div class="ws-pool-card-meta">
              <span>已绑定 ${boundCount} 账号</span>
              <button type="button" class="ws-link-danger" data-del-sub="${escapeHtml(sub.id)}">删除</button>
            </div>`;
          card.addEventListener("click", (ev) => {
            if (ev.target && ev.target.dataset && ev.target.dataset.delSub) return;
            ws.selectedPoolId = sub.id;
            renderProxyPoolView();
          });
          card.querySelector("[data-del-sub]")?.addEventListener("click", async (ev) => {
            ev.stopPropagation();
            if (!window.confirm(`删除代理池「${sub.name}」？`)) return;
            try {
              await api(`/api/proxy/subscriptions/${encodeURIComponent(sub.id)}?force=true`, { method: "DELETE" });
              delete ws.poolNodesCache[sub.id];
              await core().loadSubscriptions();
              await core().loadProfiles();
              toast(`已删除 ${sub.name}`);
              renderProxyPoolView();
            } catch (error) {
              toast(error.message, true);
            }
          });
          poolList.appendChild(card);
        }
      }
    }

    await renderSelectedPoolNodes();
    await renderProxyBindings();
    refreshIcons();
  }

  async function renderSelectedPoolNodes() {
    const box = $("wsPoolNodes");
    if (!box) return;
    const sub = subscriptions().find((s) => s.id === ws.selectedPoolId);
    $("wsSelectedPoolName").textContent = sub ? `${sub.name} · 节点池` : "节点列表";
    $("wsSelectedPoolMeta").textContent = sub ? `共 ${sub.node_count || 0} 个节点` : "";
    $("wsPoolTestBtn").disabled = !sub;
    $("wsPoolRefreshBtn").disabled = !sub;

    box.innerHTML = "";
    if (!sub) {
      box.innerHTML = '<div class="ws-empty-hint">选择左侧代理池查看可用节点</div>';
      return;
    }

    const nodes = await ensurePoolNodes(sub.id);
    const filterTerms = ws.nodeFilter
      .split("|")
      .map((part) => part.trim().toLowerCase())
      .filter(Boolean);
    const visible = nodes.filter((n) => {
      if (!filterTerms.length) return true;
      const text = `${n.name} ${n.region || ""} ${n.type || ""}`.toLowerCase();
      return filterTerms.some((term) => text.includes(term));
    });

    if (!visible.length) {
      box.innerHTML = '<div class="ws-empty-hint">没有匹配的节点</div>';
      return;
    }

    for (const node of visible) {
      const row = document.createElement("div");
      row.className = "ws-node-chip";
      const key = `${sub.id}:${node.name}`;
      const lat = ws.poolLatency[key];
      const latText = lat
        ? lat.error
          ? "超时"
          : `${lat.ms} ms`
        : "";
      const latClass = lat
        ? lat.error
          ? "bad"
          : lat.ms < 250
          ? "good"
          : "warn"
        : "";
      row.innerHTML = `
        <span class="ws-node-proto">${escapeHtml((node.type || "proxy").toUpperCase())}</span>
        <span class="ws-node-label" title="${escapeHtml(node.name)}">${escapeHtml(node.name)}</span>
        ${latText ? `<span class="ws-node-lat ${latClass}">${escapeHtml(latText)}</span>` : ""}`;
      box.appendChild(row);
    }
  }

  async function renderProxyBindings() {
    const box = $("wsProxyBindings");
    if (!box) return;
    box.innerHTML = "";
    const subs = subscriptions();
    const list = profiles();

    // Preload nodes for every subscription referenced by profiles or currently selected
    const subIdsToLoad = new Set(subs.map((s) => s.id));
    await Promise.all(Array.from(subIdsToLoad).map((id) => ensurePoolNodes(id)));

    if (!list.length) {
      box.innerHTML = '<div class="ws-empty-hint">暂无账号档案</div>';
      return;
    }

    for (const p of list) {
      const st = statusOf(p.id).status;
      const row = document.createElement("div");
      row.className = "ws-bind-row";

      const info = document.createElement("div");
      info.className = "ws-bind-info";
      info.innerHTML = `
        <span class="ws-status-dot ${escapeHtml(st)}"></span>
        <strong title="${escapeHtml(p.name)}">${escapeHtml(p.name)}</strong>`;
      row.appendChild(info);

      const enableLabel = document.createElement("label");
      enableLabel.className = "ws-bind-toggle";
      const enableChk = document.createElement("input");
      enableChk.type = "checkbox";
      enableChk.checked = Boolean(p.proxy_enabled && p.proxy_mode === "mihomo");
      enableLabel.appendChild(enableChk);
      enableLabel.append("代理");
      row.appendChild(enableLabel);

      const subSel = document.createElement("select");
      subSel.className = "ws-bind-select";
      const emptyOpt = document.createElement("option");
      emptyOpt.value = "";
      emptyOpt.textContent = "选择代理池";
      subSel.appendChild(emptyOpt);
      for (const s of subs) {
        const opt = document.createElement("option");
        opt.value = s.id;
        opt.textContent = s.name;
        if (s.id === p.proxy_subscription_id) opt.selected = true;
        subSel.appendChild(opt);
      }
      row.appendChild(subSel);

      const nodeSel = document.createElement("select");
      nodeSel.className = "ws-bind-select ws-bind-node";
      const populateNodes = (sid, chosenNode) => {
        nodeSel.innerHTML = "";
        const nodes = ws.poolNodesCache[sid] || [];
        const def = document.createElement("option");
        def.value = "";
        def.textContent = nodes.length ? "选择出口节点" : "无节点";
        nodeSel.appendChild(def);
        for (const n of nodes) {
          const opt = document.createElement("option");
          opt.value = n.name;
          const lat = ws.poolLatency[`${sid}:${n.name}`];
          const suffix = lat && !lat.error ? ` (${lat.ms}ms)` : "";
          opt.textContent = `${n.name}${suffix}`;
          if (n.name === chosenNode) opt.selected = true;
          nodeSel.appendChild(opt);
        }
      };
      populateNodes(subSel.value, p.proxy_node || "");
      subSel.addEventListener("change", () => {
        if (subSel.value) enableChk.checked = true;
        populateNodes(subSel.value, "");
      });
      row.appendChild(nodeSel);

      const saveBtn = document.createElement("button");
      saveBtn.type = "button";
      saveBtn.className = "btn ws-sm-btn primary";
      saveBtn.textContent = "应用";
      saveBtn.addEventListener("click", async () => {
        saveBtn.disabled = true;
        try {
          const enabled = enableChk.checked;
          const sid = subSel.value || null;
          const nodeName = nodeSel.value || null;
          if (enabled && !sid) {
            toast("启用代理前请先选择一个代理池", true);
            return;
          }
          const res = await api(`/api/workspace/profiles/${encodeURIComponent(p.id)}/proxy-bind`, {
            method: "POST",
            body: JSON.stringify({
              proxy_enabled: enabled,
              proxy_mode: "mihomo",
              proxy_subscription_id: sid,
              proxy_node: nodeName,
            }),
          });
          await core().loadProfiles();
          if (res.restart_required) {
            toast(`已更新 ${p.name} 节点（重启会话生效）`, false, {
              label: "立即重启",
              onClick: async () => {
                await api(`/api/sessions/${encodeURIComponent(p.id)}/stop`, { method: "POST" });
                await waitForSessionStopped(p.id);
                await openProfileInWorkspace(p.id, true);
              },
            });
          } else {
            toast(`已绑定 ${p.name} → ${enabled ? nodeName || "代理池" : "本机直连"}`);
          }
          renderAccountList();
          renderSingleStage();
        } catch (error) {
          toast(error.message, true);
        } finally {
          saveBtn.disabled = false;
        }
      });
      row.appendChild(saveBtn);
      box.appendChild(row);
    }
  }

  /* ===== Multi-screen Grid Workbench ===== */

  function renderGridView() {
    const container = $("wsGridContainer");
    if (!container) return;
    const count = ws.gridMode === 4 ? 4 : 2;
    $("wsGrid2Btn")?.classList.toggle("active", count === 2);
    $("wsGrid4Btn")?.classList.toggle("active", count === 4);

    container.className =
      "ws-grid-container " +
      (ws.expandedSlot !== null ? "expanded-one" : count === 4 ? "cols-4" : "cols-2");
    // Release any held <select> overlay locks before rebuilding DOM so the
    // 2s session poll cannot permanently wedge ws.overlayLocks > 0.
    releaseAllSelectLocks();
    container.innerHTML = "";

    const allProfiles = profiles();
    const app = activeApp();

    for (let i = 0; i < count; i += 1) {
      if (ws.expandedSlot !== null && ws.expandedSlot !== i) continue;
      const pid = ws.gridSlots[i];
      const p = profileById(pid);
      const st = p ? statusOf(p.id).status : "stopped";
      const isLive = st === "running" || st === "launching";

      const cell = document.createElement("div");
      cell.className = "ws-grid-cell" + (isLive ? " live" : "");

      const head = document.createElement("div");
      head.className = "ws-grid-cell-head";

      const dot = document.createElement("span");
      dot.className = `ws-status-dot ${st}`;
      head.appendChild(dot);

      const sel = document.createElement("select");
      sel.className = "ws-slot-select";
      const optEmpty = document.createElement("option");
      optEmpty.value = "";
      optEmpty.textContent = `+ 选择格子 ${i + 1} 账号...`;
      sel.appendChild(optEmpty);
      const sortedForSelect = [...allProfiles].sort((a, b) => {
        const ra = ["running", "launching"].includes(statusOf(a.id).status) ? 1 : 0;
        const rb = ["running", "launching"].includes(statusOf(b.id).status) ? 1 : 0;
        return rb - ra;
      });
      for (const item of sortedForSelect) {
        const opt = document.createElement("option");
        opt.value = item.id;
        const itemSt = statusOf(item.id).status;
        const prefix = itemSt === "running" ? "🟢 [运行中] " : itemSt === "launching" ? "🟡 [启动中] " : "";
        opt.textContent = `${prefix}${item.name} · ${profileProxyLabel(item)}`;
        if (item.id === pid) opt.selected = true;
        sel.appendChild(opt);
      }
      // Temporarily hide docked native windows while the dropdown is open so
      // they never cover the native <select> popup list. Guarded with a
      // per-select flag + releaser set so Escape / DOM rebuilds never leak.
      let selectLockHeld = false;
      const acquireSelectLock = () => {
        if (selectLockHeld) return;
        selectLockHeld = true;
        openSelectReleasers.add(releaseSelectLock);
        pushOverlayLock();
      };
      const releaseSelectLock = () => {
        if (!selectLockHeld) return;
        selectLockHeld = false;
        openSelectReleasers.delete(releaseSelectLock);
        popOverlayLock();
      };
      sel.addEventListener("mousedown", acquireSelectLock);
      sel.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") {
          releaseSelectLock();
        } else if (ev.key === " " || ev.key === "ArrowDown" || ev.key === "ArrowUp") {
          acquireSelectLock();
        }
      });
      sel.addEventListener("blur", releaseSelectLock);
      sel.addEventListener("change", async () => {
        const chosen = sel.value || null;
        // Prevent the same profile from occupying two slots at once
        if (chosen) {
          for (let j = 0; j < 4; j += 1) {
            if (j !== i && ws.gridSlots[j] === chosen) ws.gridSlots[j] = null;
          }
        }
        ws.gridSlots[i] = chosen;
        saveWorkspaceState();
        releaseSelectLock();
        renderGridView();
        if (chosen) {
          await openProfileInWorkspace(chosen, true, i);
        } else {
          scheduleDockSync(true);
        }
      });
      head.appendChild(sel);

      const actions = document.createElement("div");
      actions.className = "ws-grid-cell-actions";

      const reloadBtn = document.createElement("button");
      reloadBtn.type = "button";
      reloadBtn.className = "ws-icon-btn";
      reloadBtn.title = "刷新该格页面";
      reloadBtn.disabled = st !== "running";
      reloadBtn.innerHTML = '<i data-lucide="refresh-cw"></i>';
      reloadBtn.addEventListener("click", async () => {
        if (!pid) return;
        try {
          await api(`/api/workspace/profiles/${pid}/reload`, { method: "POST" });
        } catch (error) {
          toast(error.message, true);
        }
      });
      actions.appendChild(reloadBtn);

      const expandBtn = document.createElement("button");
      expandBtn.type = "button";
      expandBtn.className = "ws-icon-btn";
      expandBtn.title = ws.expandedSlot === i ? "还原分屏" : "单格放大";
      expandBtn.innerHTML =
        ws.expandedSlot === i
          ? '<i data-lucide="minimize-2"></i>'
          : '<i data-lucide="maximize-2"></i>';
      expandBtn.addEventListener("click", () => {
        ws.expandedSlot = ws.expandedSlot === i ? null : i;
        renderGridView();
        scheduleDockSync(true);
      });
      actions.appendChild(expandBtn);

      const detachBtn = document.createElement("button");
      detachBtn.type = "button";
      detachBtn.className = "ws-icon-btn";
      detachBtn.title = "弹出为独立窗口";
      detachBtn.disabled = !isLive;
      detachBtn.innerHTML = '<i data-lucide="external-link"></i>';
      detachBtn.addEventListener("click", async () => {
        if (!pid) return;
        try {
          await api(`/api/workspace/profiles/${encodeURIComponent(pid)}/detach`, { method: "POST" });
          ws.gridSlots[i] = null;
          saveWorkspaceState();
          renderGridView();
          scheduleDockSync(true);
          toast(`已将 ${p ? p.name : "账号"} 弹出为独立窗口`);
        } catch (error) {
          toast(error.message, true);
        }
      });
      actions.appendChild(detachBtn);

      const clearBtn = document.createElement("button");
      clearBtn.type = "button";
      clearBtn.className = "ws-icon-btn";
      clearBtn.title = "移出该格";
      clearBtn.disabled = !pid;
      clearBtn.innerHTML = '<i data-lucide="x"></i>';
      clearBtn.addEventListener("click", () => {
        ws.gridSlots[i] = null;
        if (ws.expandedSlot === i) ws.expandedSlot = null;
        saveWorkspaceState();
        renderGridView();
        scheduleDockSync(true);
      });
      actions.appendChild(clearBtn);

      head.appendChild(actions);
      cell.appendChild(head);

      const body = document.createElement("div");
      body.className = "ws-grid-slot-body ws-dock-slot";
      body.dataset.slotIndex = String(i);
      if (!p) {
        body.innerHTML = `
          <div class="ws-slot-placeholder compact">
            <strong>格子 ${i + 1}</strong>
            <p>在顶部下拉选择任意账号，即可以独立指纹与代理打开 ${escapeHtml(app.name)}</p>
          </div>`;
      } else if (st === "launching") {
        body.innerHTML = `
          <div class="ws-slot-placeholder compact">
            <i data-lucide="loader-2" class="spin"></i>
            <strong>正在启动 ${escapeHtml(p.name)}…</strong>
          </div>`;
      } else if (st === "running") {
        body.innerHTML = `
          <div class="ws-slot-placeholder compact">
            <strong>${escapeHtml(p.name)} 运行中</strong>
            <p>${ws.manualHidden ? "已临时隐藏窗口" : "窗口已贴合在此格"}</p>
          </div>`;
      } else {
        body.innerHTML = `
          <div class="ws-slot-placeholder compact">
            <strong>${escapeHtml(p.name)} 未运行</strong>
            <button type="button" class="btn ws-sm-btn primary">启动并贴合</button>
          </div>`;
        body.querySelector("button")?.addEventListener("click", () => {
          openProfileInWorkspace(p.id, true, i);
        });
      }
      cell.appendChild(body);
      container.appendChild(cell);
    }

    refreshIcons();
    observeDockTargets();
  }

  function observeDockTargets() {
    if (typeof ResizeObserver === "undefined") return;
    if (ws.resizeObserver) ws.resizeObserver.disconnect();
    ws.resizeObserver = new ResizeObserver(() => {
      if (ws.active) scheduleDockSync(false);
    });
    const single = $("wsSingleSlot");
    if (single) ws.resizeObserver.observe(single);
    for (const el of document.querySelectorAll(".ws-grid-slot-body")) {
      ws.resizeObserver.observe(el);
    }
  }

  function renderAll() {
    renderRunningBadge();
    if (!ws.active) return;
    renderHeader();
    renderAppRail();
    renderSubtabs();
    if (ws.activeSubtab === "single") {
      renderAccountTagChips();
      renderAccountList();
      renderSingleStage();
    } else if (ws.activeSubtab === "proxy") {
      renderProxyPoolView();
    } else if (ws.activeSubtab === "grid") {
      renderGridView();
    }
    observeDockTargets();
  }

  function escapeHtml(value) {
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function bindWorkspaceEvents() {
    $("modeProfilesBtn")?.addEventListener("click", () => setWorkspaceVisible(false));
    $("modeWorkspaceBtn")?.addEventListener("click", () => setWorkspaceVisible(true));
    $("wsBackBtn")?.addEventListener("click", () => setWorkspaceVisible(false));
    $("wsReturnProfilesBtn")?.addEventListener("click", () => setWorkspaceVisible(false));

    for (const btn of document.querySelectorAll(".ws-subtab")) {
      btn.addEventListener("click", () => setSubtab(btn.dataset.wsTab));
    }

    $("wsToggleHideBtn")?.addEventListener("click", () => {
      ws.manualHidden = !ws.manualHidden;
      updateHideButton();
      if (ws.manualHidden) hideDockNow();
      else scheduleDockSync(true);
      renderSingleStage();
      if (ws.activeSubtab === "grid") renderGridView();
    });

    $("wsSettingsBtn")?.addEventListener("click", () => {
      if (ws.active) hideDockNow();
      $("settingsBtn")?.click();
    });

    $("wsNewProfileBtn")?.addEventListener("click", async () => {
      const app = activeApp();
      try {
        const created = await api("/api/profiles", {
          method: "POST",
          body: JSON.stringify({
            name: `${app.name} 账号 ${profiles().length + 1}`,
            tags: [app.id],
            start_url: app.url,
          }),
        });
        await core().loadProfiles();
        ws.singleProfileId = created.id;
        saveWorkspaceState();
        renderAll();
        toast(`已新建账号「${created.name}」，可先在「代理池」绑定节点`);
      } catch (error) {
        toast(error.message, true);
      }
    });

    $("wsAccountSearch")?.addEventListener("input", (ev) => {
      ws.accountSearch = ev.target.value || "";
      renderAccountList();
    });

    $("wsSingleQuickProxyBtn")?.addEventListener("click", () => setSubtab("proxy"));

    $("wsSingleReloadBtn")?.addEventListener("click", async () => {
      if (!ws.singleProfileId) return;
      try {
        await api(`/api/workspace/profiles/${ws.singleProfileId}/reload`, { method: "POST" });
      } catch (error) {
        toast(error.message, true);
      }
    });

    $("wsSingleDetachBtn")?.addEventListener("click", async () => {
      if (!ws.singleProfileId) return;
      const pid = ws.singleProfileId;
      try {
        await api(`/api/workspace/profiles/${encodeURIComponent(pid)}/detach`, { method: "POST" });
        ws.singleProfileId = null;
        saveWorkspaceState();
        renderAll();
        scheduleDockSync(true);
        toast("已弹出为独立浏览器窗口");
      } catch (error) {
        toast(error.message, true);
      }
    });

    $("wsSingleStopBtn")?.addEventListener("click", async () => {
      if (!ws.singleProfileId) return;
      try {
        await api(`/api/sessions/${ws.singleProfileId}/stop`, { method: "POST" });
        await core().loadSessions();
        renderAll();
        scheduleDockSync(true);
        toast("已停止会话");
      } catch (error) {
        toast(error.message, true);
      }
    });

    // Proxy pool sub-view controls
    $("wsSubImportBtn")?.addEventListener("click", async () => {
      const source = ($("wsSubSource").value || "").trim();
      const name = ($("wsSubName").value || "").trim();
      if (!source) {
        toast("请输入订阅地址或节点链接", true);
        return;
      }
      const btn = $("wsSubImportBtn");
      btn.disabled = true;
      try {
        const sub = await api("/api/proxy/subscriptions/import", {
          method: "POST",
          body: JSON.stringify({ source, name: name || undefined }),
        });
        $("wsSubSource").value = "";
        $("wsSubName").value = "";
        delete ws.poolNodesCache[sub.id];
        ws.selectedPoolId = sub.id;
        await core().loadSubscriptions();
        await renderProxyPoolView();
        toast(`已导入代理池「${sub.name}」（${sub.node_count || 0} 个节点）`);
      } catch (error) {
        toast(error.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    $("wsNodeFilter")?.addEventListener("input", (ev) => {
      ws.nodeFilter = ev.target.value || "";
      renderSelectedPoolNodes();
    });

    $("wsPoolRefreshBtn")?.addEventListener("click", async () => {
      if (!ws.selectedPoolId) return;
      const btn = $("wsPoolRefreshBtn");
      btn.disabled = true;
      try {
        const meta = await api(`/api/proxy/subscriptions/${ws.selectedPoolId}/refresh`, {
          method: "POST",
        });
        delete ws.poolNodesCache[ws.selectedPoolId];
        await core().loadSubscriptions();
        await renderProxyPoolView();
        toast(`已刷新「${meta.name}」（${meta.node_count || 0} 节点）`);
      } catch (error) {
        toast(error.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    $("wsPoolTestBtn")?.addEventListener("click", async () => {
      if (!ws.selectedPoolId) return;
      const nodes = await ensurePoolNodes(ws.selectedPoolId);
      if (!nodes.length) return;
      const btn = $("wsPoolTestBtn");
      btn.disabled = true;
      toast(`正在并发测速 ${nodes.length} 个节点...`);
      try {
        const res = await api("/api/proxy/nodes/test-batch", {
          method: "POST",
          body: JSON.stringify({
            subscription_id: ws.selectedPoolId,
            nodes: nodes.map((n) => n.name),
          }),
        });
        for (const item of res.results || []) {
          ws.poolLatency[`${ws.selectedPoolId}:${item.node}`] = {
            ms: item.latency_ms,
            error: item.error,
          };
        }
        await renderSelectedPoolNodes();
        await renderProxyBindings();
        toast("节点批量测速完成");
      } catch (error) {
        toast(error.message, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Grid controls
    $("wsGrid2Btn")?.addEventListener("click", () => {
      ws.gridMode = 2;
      ws.expandedSlot = null;
      saveWorkspaceState();
      renderGridView();
      scheduleDockSync(true);
    });
    $("wsGrid4Btn")?.addEventListener("click", () => {
      ws.gridMode = 4;
      ws.expandedSlot = null;
      saveWorkspaceState();
      renderGridView();
      scheduleDockSync(true);
    });
    $("wsGridClearBtn")?.addEventListener("click", () => {
      ws.gridSlots = [null, null, null, null];
      ws.expandedSlot = null;
      saveWorkspaceState();
      renderGridView();
      hideDockNow();
    });

    // Add custom app modal
    $("wsAddAppBtn")?.addEventListener("click", () => {
      pushOverlayLock();
      $("wsNewAppName").value = "";
      $("wsNewAppUrl").value = "";
      $("wsNewAppIcon").value = "";
      $("wsAddAppModal").hidden = false;
      $("wsNewAppName").focus();
    });
    const closeAddApp = () => {
      $("wsAddAppModal").hidden = true;
      popOverlayLock();
    };
    $("wsAddAppCloseBtn")?.addEventListener("click", closeAddApp);
    $("wsAddAppModal")?.addEventListener("click", (ev) => {
      if (ev.target === $("wsAddAppModal")) closeAddApp();
    });
    $("wsAddAppSaveBtn")?.addEventListener("click", async () => {
      try {
        const res = await api("/api/workspace/apps", {
          method: "POST",
          body: JSON.stringify({
            name: $("wsNewAppName").value,
            url: $("wsNewAppUrl").value,
            icon: $("wsNewAppIcon").value,
            color: $("wsNewAppColor").value,
          }),
        });
        ws.apps = res.state.apps;
        ws.activeAppId = res.app.id;
        saveWorkspaceState();
        closeAddApp();
        renderAll();
        toast(`已添加应用「${res.app.name}」`);
      } catch (error) {
        toast(error.message, true);
      }
    });

    // Watch settings/other modals closing so docked windows return automatically
    const modalObserver = new MutationObserver(() => {
      if (!ws.active) return;
      if (hasAnyModalOpen()) hideDockNow();
      else scheduleDockSync(true);
    });
    for (const el of document.querySelectorAll(".modal-backdrop")) {
      modalObserver.observe(el, { attributes: true, attributeFilter: ["hidden"] });
    }

    window.addEventListener("resize", () => {
      if (ws.active) scheduleDockSync(false);
    });
    window.addEventListener("zencloak:state", (ev) => {
      renderRunningBadge();
      if (!ws.active) return;
      const kind = ev.detail && ev.detail.kind;
      if (kind === "sessions") {
        // Never destroy interactive dropdowns while the user has a <select> open
        if (ws.overlayLocks.size > 0) return;
        if (ws.activeSubtab === "single") {
          renderAccountList();
          renderSingleStage();
        } else if (ws.activeSubtab === "grid") {
          renderGridView();
        }
        scheduleDockSync(false);
      } else if (kind === "profiles" || kind === "subscriptions") {
        renderAll();
      }
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindWorkspaceEvents();
    refreshIcons();
  });
})();

const PALETTE = [
  "#ef4444",
  "#f97316",
  "#eab308",
  "#22c55e",
  "#06b6d4",
  "#3b82f6",
  "#a855f7",
];

const STATUS_TEXT = {
  launching: "启动中",
  running: "运行中",
  stopping: "停止中",
  stopped: "已停止",
  error: "异常",
};

const state = {
  profiles: [],
  sessions: [],
  metrics: {},
  subscriptions: [],
  nodes: [],
  nodeLatency: {},
  selectedId: null,
  selectedColor: PALETTE[0],
  engine: { available: false, version: null },
  selectedIds: new Set(),
  // Sidebar filtering. Kept in state so a re-render (a status tick, a save)
  // does not silently drop what the user typed or which tags they picked.
  search: "",
  activeTags: new Set(),
};

const $ = (id) => document.getElementById(id);

let formDirty = false;
let cachedApiToken = null;

/**
 * Appearance.
 *
 * Three choices are offered - light, dark, follow the system - but only two
 * palettes exist, in styles.css under `:root` (dark) and
 * `:root[data-theme="light"]`. "system" is resolved here rather than in CSS so
 * the stored preference stays a single value and the resolved theme is always
 * readable from <html>.
 */
const THEME_KEY = "zencloak_theme";
const THEME_CHOICES = ["light", "dark", "system"];

const prefersDark = () =>
  window.matchMedia("(prefers-color-scheme: dark)").matches;

function storedTheme() {
  const raw = localStorage.getItem(THEME_KEY);
  return THEME_CHOICES.includes(raw) ? raw : "light";
}

function resolveTheme(choice) {
  return choice === "system" ? (prefersDark() ? "dark" : "light") : choice;
}

function markThemeCards(choice) {
  // Scoped to .theme-card on purpose. The resolved choice is also written to
  // <html> as data-theme-pref, and a bare [data-theme-choice] selector matched
  // that element too - which then had "selected" applied to it.
  document.querySelectorAll(".theme-card[data-theme-choice]").forEach((card) => {
    const selected = card.dataset.themeChoice === choice;
    card.classList.toggle("selected", selected);
    card.setAttribute("aria-checked", selected ? "true" : "false");
  });
}

function applyTheme(choice) {
  const wanted = THEME_CHOICES.includes(choice) ? choice : "light";
  document.documentElement.dataset.theme = resolveTheme(wanted);
  document.documentElement.dataset.themePref = wanted;
  localStorage.setItem(THEME_KEY, wanted);
  markThemeCards(wanted);
}

function applyUiStyle(styleChoice) {
  const wanted = styleChoice === "classic" ? "classic" : "glass";
  document.documentElement.dataset.uiStyle = wanted;
  localStorage.setItem("zencloak_ui_style", wanted);
  for (const card of document.querySelectorAll(".style-card[data-style-choice]")) {
    const active = card.dataset.styleChoice === wanted;
    card.classList.toggle("selected", active);
    card.setAttribute("aria-checked", active ? "true" : "false");
  }
}

function initTheme() {
  applyTheme(storedTheme());
  applyUiStyle(localStorage.getItem("zencloak_ui_style") || "glass");
  // Re-resolve when the OS flips, but only while "system" is the choice.
  const media = window.matchMedia("(prefers-color-scheme: dark)");
  const onChange = () => {
    if (storedTheme() === "system") applyTheme("system");
  };
  if (media.addEventListener) media.addEventListener("change", onChange);
  else if (media.addListener) media.addListener(onChange);
}


function waitForPywebview() {
  return new Promise((resolve) => {
    if (!window.pywebview || window.pywebview.api) {
      resolve();
      return;
    }
    const onReady = () => {
      window.removeEventListener("pywebviewready", onReady);
      resolve();
    };
    window.addEventListener("pywebviewready", onReady);
    setTimeout(resolve, 1500);
  });
}

async function getApiToken() {
  if (cachedApiToken) return cachedApiToken;
  await waitForPywebview();
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    try {
      if (window.pywebview && window.pywebview.api) {
        const bridge = window.pywebview.api;
        const getter = bridge.get_api_token || bridge.getApiToken;
        if (typeof getter === "function") {
          const token = await getter();
          if (token) {
            cachedApiToken = token;
            return token;
          }
        }
      }
    } catch (error) {
      // bridge not ready yet; retry below
    }
    const token = localStorage.getItem("zencloak_api_token") || "";
    if (token) {
      cachedApiToken = token;
      return token;
    }
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  return localStorage.getItem("zencloak_api_token") || "";
}

async function api(path, options = {}) {
  const token = await getApiToken();
  const headers = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  const response = await fetch(path, {
    headers,
    ...options,
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data && (data.detail || data.message);
    throw new Error(detail || `请求失败 (${response.status})`);
  }
  return data;
}

/**
 * Show a message, optionally with an action button.
 *
 * ``textContent`` is used for the message so a profile name cannot inject
 * markup, and the action is added afterwards as a real element. A toast
 * carrying an action stays up longer: 2.6s is not enough time to notice a
 * button and click it.
 */
function toast(message, isError = false, action = null) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.classList.add("show");
  if (action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "toast-action";
    button.textContent = action.label;
    button.addEventListener("click", action.onClick);
    el.appendChild(button);
  }
  clearTimeout(toast._timer);
  const hold = action ? 8000 : 2600;
  toast._timer = setTimeout(() => el.classList.remove("show"), hold);
}

function statusOf(profileId) {
  return state.sessions.find((s) => s.profile_id === profileId) || {
    status: "stopped",
    started_at: null,
    stopped_at: null,
    error: null,
  };
}

function formatTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
}

async function loadEngine() {
  state.engine = await api("/api/engine");
  const dot = $("engineDot");
  const version = $("engineVersion");
  const label = $("engineLabel");
  dot.classList.toggle("ok", state.engine.available);
  dot.classList.toggle("bad", !state.engine.available);
  const appVer = state.engine.app_version ? ` v${state.engine.app_version}` : "";
  version.textContent = state.engine.available
    ? `ZenCloak${appVer}`
    : `ZenCloak${appVer}（引擎不可用）`;
  label.textContent = state.engine.available ? "引擎就绪" : "引擎检测中";
}

async function loadKernels() {
  try {
    const kernels = await api("/api/kernels");
    for (const item of kernels) {
      const option = $("kernel").querySelector(`option[value="${item.id}"]`);
      if (!option) continue;
      option.disabled = !item.available;
      option.title = item.available
        ? item.label
        : `${item.label}：${item.reason || "不可用"}`;
    }
  } catch (error) {
    // 内核列表拉取失败不阻塞表单，保持全部可选
  }
}

async function loadProfiles() {
  state.profiles = await api("/api/profiles");
  const activeIds = new Set(state.profiles.map((p) => p.id));
  for (const id of state.selectedIds) {
    if (!activeIds.has(id)) state.selectedIds.delete(id);
  }
  updateBatchButtons();
  if (!state.selectedId || !state.profiles.some((p) => p.id === state.selectedId)) {
    state.selectedId = state.profiles[0] ? state.profiles[0].id : null;
  }
  renderTagFilter();
  renderProfileList();
  renderForm();
  window.dispatchEvent(new CustomEvent("zencloak:state", { detail: { kind: "profiles" } }));
}

function renderProfileList() {
  const list = $("profileList");
  list.innerHTML = "";
  const visible = visibleProfiles();
  if (!visible.length && state.profiles.length) {
    const empty = document.createElement("p");
    empty.className = "list-empty";
    empty.textContent = "没有匹配的档案";
    list.appendChild(empty);
  }
  const indexMap = new Map(state.profiles.map((p, idx) => [p.id, idx + 1]));
  for (const profile of visible) {
    const rawNum = indexMap.get(profile.id);
    const numBadge = rawNum
      ? rawNum <= 20
        ? String.fromCharCode(0x245f + rawNum)
        : `#${rawNum}`
      : "";
    const item = document.createElement("button");
    item.className = "profile-item" + (profile.id === state.selectedId ? " active" : "");
    item.type = "button";
    item.dataset.profileId = profile.id;
    const status = statusOf(profile.id);
    const mem = state.metrics[profile.id];
    const memText = status.status === "running" && mem ? ` · ${mem.memory_mb} MB` : "";
    const tags = (profile.tags || [])
      .map((tag) => `<span class="ptag">${escapeHtml(tag)}</span>`)
      .join("");
    const safeId = escapeHtml(profile.id);
    const safeColor = escapeHtml(profile.color || "#0f766e");
    const safeStatus = escapeHtml(status.status || "stopped");
    item.innerHTML = `
      <input type="checkbox" class="profile-check" data-profile-id="${safeId}" aria-label="选择档案">
      <span class="pcolor" style="background:${safeColor}"></span>
      <span class="pname"><span class="pindex">${numBadge}</span>${escapeHtml(profile.name)}<small class="pmeta">指纹 ${escapeHtml(profile.seed)}${escapeHtml(memText)}</small>${
        tags ? `<span class="ptags">${tags}</span>` : ""
      }</span>
      <span role="button" tabindex="0" class="fav-btn${profile.favorite ? " active" : ""}" title="${profile.favorite ? "取消常用置顶" : "设为常用置顶"}" aria-label="常用置顶">${profile.favorite ? "★" : "☆"}</span>
      <span class="pstatus ${safeStatus}"></span>
    `;
    const favBtn = item.querySelector(".fav-btn");
    favBtn.addEventListener("click", (event) => {
      event.stopPropagation();
      toggleFavorite(profile.id);
    });
    favBtn.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") {
        event.preventDefault();
        event.stopPropagation();
        toggleFavorite(profile.id);
      }
    });
    const check = item.querySelector(".profile-check");
    check.checked = state.selectedIds.has(profile.id);
    check.addEventListener("click", (event) => event.stopPropagation());
    check.addEventListener("change", () => {
      if (check.checked) {
        state.selectedIds.add(profile.id);
      } else {
        state.selectedIds.delete(profile.id);
      }
      updateBatchButtons();
    });
    item.addEventListener("click", () => selectProfile(profile.id));
    list.appendChild(item);
  }
  $("profileTitle").textContent = state.selectedId
    ? state.profiles.find((p) => p.id === state.selectedId)?.name || "未选择档案"
    : "未选择档案";
}

/**
 * Profiles matching the current search text and tag selection.
 *
 * Filtering happens on the client: the whole list is already loaded, and
 * round-tripping each keystroke to the server would add a request for every
 * character typed without changing the result.
 */
function visibleProfiles() {
  const needle = (state.search || "").trim().toLowerCase();
  const tags = state.activeTags || new Set();
  const filtered = state.profiles.filter((profile) => {
    if (tags.size) {
      const own = new Set((profile.tags || []).map((t) => t.toLowerCase()));
      for (const wanted of tags) {
        if (!own.has(wanted)) return false;
      }
    }
    if (!needle) return true;
    const haystack = [
      profile.name,
      profile.notes,
      String(profile.seed),
      ...(profile.tags || []),
    ]
      .join(" ")
      .toLowerCase();
    return haystack.includes(needle);
  });
  return filtered.sort((a, b) => Number(Boolean(b.favorite)) - Number(Boolean(a.favorite)));
}

/** Every tag in use, so the filter bar can offer them without a tag registry. */
function allTags() {
  const seen = new Map();
  for (const profile of state.profiles) {
    for (const tag of profile.tags || []) {
      const key = tag.toLowerCase();
      if (!seen.has(key)) seen.set(key, tag);
    }
  }
  return [...seen.values()].sort((a, b) => a.localeCompare(b, "zh"));
}

function renderTagFilter() {
  const bar = $("tagFilter");
  const tags = allTags();
  bar.innerHTML = "";
  bar.hidden = tags.length === 0;
  for (const tag of tags) {
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "tag-chip" + (state.activeTags.has(tag.toLowerCase()) ? " active" : "");
    chip.textContent = tag;
    chip.addEventListener("click", () => {
      const key = tag.toLowerCase();
      if (state.activeTags.has(key)) state.activeTags.delete(key);
      else state.activeTags.add(key);
      renderTagFilter();
      renderProfileList();
    });
    bar.appendChild(chip);
  }
}

function updateBatchButtons() {
  const hasSelection = state.selectedIds.size > 0;
  $("batchLaunchBtn").disabled = !hasSelection;
  $("batchStopBtn").disabled = !hasSelection;
}

function updateProfileStatuses() {
  for (const item of document.querySelectorAll(".profile-item")) {
    const profileId = item.dataset.profileId;
    if (!profileId) continue;
    const status = statusOf(profileId);
    const dot = item.querySelector(".pstatus");
    if (dot) dot.className = "pstatus " + status.status;
    const meta = item.querySelector(".pmeta");
    if (meta) {
      const profile = state.profiles.find((p) => p.id === profileId);
      const mem = state.metrics[profileId];
      const memText = status.status === "running" && mem ? ` · ${mem.memory_mb} MB` : "";
      if (profile) meta.textContent = `指纹 ${profile.seed}${memText}`;
    }
  }
}

/** Split the tag input into a clean list. Accepts commas or full-width commas. */
function parseTagInput(value) {
  return String(value || "")
    .split(/[,，]/)
    .map((part) => part.trim())
    .filter(Boolean);
}

function selectProfile(id) {
  if (state.selectedId === id) {
    loadSessions();
    return;
  }
  if (formDirty) {
    const keep = window.confirm("当前档案有未保存的修改，确定放弃吗？");
    if (!keep) return;
    formDirty = false;
  }
  state.selectedId = id;
  renderProfileList();
  renderForm();
  loadSessions();
}

function renderForm() {
  const profile = state.profiles.find((p) => p.id === state.selectedId);
  const hasProfile = Boolean(profile);
  $("saveBtn").disabled = !hasProfile;
  $("launchBtn").disabled = !hasProfile;
  $("deleteBtn").disabled = !hasProfile;
  $("locateBtn").disabled = true;
  $("stopBtn").disabled = true;
  $("duplicateBtn").disabled = !hasProfile;
  $("exportBtn").disabled = !hasProfile;
  $("downloadsBtn").disabled = !hasProfile;
  $("clearCacheBtn").disabled = !hasProfile;
  if (!profile) {
    $("profileForm").reset();
    $("colorPicker").innerHTML = "";
    $("statusBadge").textContent = "已停止";
    formDirty = false;
    return;
  }
  $("name").value = profile.name || "";
  $("startUrl").value = profile.start_url || "";
  $("notes").value = profile.notes || "";
  $("tags").value = (profile.tags || []).join(", ");
  $("kernel").value = profile.kernel === "chromium" ? "chrome" : (profile.kernel || "cloak");
  $("seed").value = profile.seed;
  $("timezone").value = profile.timezone;
  $("locale").value = profile.locale;
  $("screen").value = `${profile.screen_width}x${profile.screen_height}`;
  $("hardwareConcurrency").value = String(profile.hardware_concurrency);
  $("deviceMemory").value = String(profile.device_memory);
  $("userAgent").value = profile.user_agent || "";
  $("humanize").checked = Boolean(profile.humanize);
  $("autoTimezone").checked = Boolean(profile.auto_timezone);
  $("humanPreset").value = profile.human_preset || "default";
  $("translateButton").checked = Boolean(profile.translate_button);
  $("cdpAttach").checked = Boolean(profile.cdp_attach);
  $("spoofVoices").checked = profile.spoof_voices !== false;
  $("cnDirect").checked = profile.cn_direct !== false;
  $("downloadDir").value = profile.download_dir || "";
  $("exportDir").value = profile.export_dir || "";
  loadExtensions();
  const proxy = profile.proxy;
  const builtinProxy = Boolean(profile.proxy_enabled) && profile.proxy_mode === "mihomo";
  $("proxyBuiltin").checked = builtinProxy;
  state.selectedSubscriptionId = profile.proxy_subscription_id || "";
  $("proxySubscription").value = state.selectedSubscriptionId || "";
  $("proxyRegion").value = profile.proxy_region || "";
  setNodeValue(profile.proxy_node);
  setProxyBuiltinEnabled(builtinProxy);
  if (state.selectedSubscriptionId) {
    loadNodes(state.selectedSubscriptionId).then(() => {
      $("proxyRegion").value = profile.proxy_region || "";
      setNodeValue(profile.proxy_node);
    });
  } else {
    state.nodes = [];
    renderRegionOptions();
    renderNodeOptions();
  }
  $("proxyEnabled").checked = Boolean(proxy);
  $("proxyType").value = proxy ? proxy.type : "http";
  $("proxyHost").value = proxy ? proxy.host : "";
  $("proxyPort").value = proxy ? proxy.port : "";
  $("proxyUsername").value = proxy ? proxy.username || "" : "";
  $("proxyPassword").value = proxy ? proxy.password || "" : "";
  $("proxyRotationUrl").value = profile.proxy_rotation_url || "";
  renderColorSwatches(profile.color || PALETTE[0]);
  setProxyEnabled(Boolean(proxy));
  formDirty = false;
  renderSessionControls();
}

function renderColorSwatches(activeColor) {
  state.selectedColor = activeColor;
  const picker = $("colorPicker");
  picker.innerHTML = "";
  for (const color of PALETTE) {
    const swatch = document.createElement("button");
    swatch.type = "button";
    swatch.className = "swatch" + (color === activeColor ? " active" : "");
    swatch.style.background = color;
    swatch.title = color;
    swatch.addEventListener("click", () => {
      state.selectedColor = color;
      formDirty = true;
      renderColorSwatches(color);
    });
    picker.appendChild(swatch);
  }
}

function setProxyEnabled(enabled) {
  $("proxyType").disabled = !enabled;
  $("proxyHost").disabled = !enabled;
  $("proxyPort").disabled = !enabled;
  $("proxyUsername").disabled = !enabled;
  $("proxyPassword").disabled = !enabled;
}

function setProxyBuiltinEnabled(enabled) {
  $("builtinProxySection").hidden = !enabled;
  $("manualProxySection").hidden = Boolean(enabled);
  $("proxyImportUrl").disabled = !enabled;
  $("proxyImportBtn").disabled = !enabled;
  $("proxyImportUriBtn").disabled = !enabled;
  $("proxySubscription").disabled = !enabled;
  $("proxyRegion").disabled = !enabled;
  setNodeDisabled(!enabled);
  $("proxyTestBtn").disabled = !enabled;
  $("proxyTrafficBtn").disabled = !enabled;
  $("proxyRefreshBtn").disabled = !enabled;
  $("proxyDeleteBtn").disabled = !enabled;
}

const REGION_LABELS = {
  US: "🇺🇸 美国",
  HK: "🇭🇰 香港",
  JP: "🇯🇵 日本",
  SG: "🇸🇬 新加坡",
  TW: "🇹🇼 台湾",
  KR: "🇰🇷 韩国",
  DE: "🇩🇪 德国",
  GB: "🇬🇧 英国",
};

function regionLabel(region) {
  return REGION_LABELS[region] || region;
}

function renderSubscriptionOptions() {
  const select = $("proxySubscription");
  select.innerHTML = "";
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = "选择订阅";
  select.appendChild(empty);
  for (const item of state.subscriptions) {
    const option = document.createElement("option");
    option.value = item.id;
    const count = (item.nodes || []).length;
    option.textContent = `${item.name || item.id}（${count} 节点）`;
    select.appendChild(option);
  }
  select.value = state.selectedSubscriptionId || "";
  if (select.value) {
    loadNodes(select.value);
  } else {
    state.nodes = [];
    renderNodeOptions();
  }
}

function nodeLatencyHtml(name) {
  const latency = state.nodeLatency[name];
  if (!latency) return "";
  if (latency.error) return `<span class="node-latency fail">连接失败</span>`;
  return `<span class="node-latency ok">${escapeHtml(latency.ms)} ms</span>`;
}

function getNodeValue() {
  return state.selectedNode || "";
}

function setNodeValue(name) {
  state.selectedNode = name || "";
  renderNodeOptions();
}

function setNodeDisabled(disabled) {
  $("proxyNodeTrigger").disabled = disabled;
  if (disabled) closeNodeList();
}

function renderNodeOptions() {
  const region = $("proxyRegion").value;
  const filtered = region
    ? state.nodes.filter((node) => node.region === region)
    : state.nodes;
  if (!filtered.some((node) => node.name === state.selectedNode)) {
    state.selectedNode = "";
  }
  const trigger = $("proxyNodeTrigger");
  trigger.innerHTML = state.selectedNode
    ? `<span class="node-name">${escapeHtml(state.selectedNode)}</span>${nodeLatencyHtml(state.selectedNode)}`
    : `<span class="node-name placeholder">${filtered.length ? `选择节点（${filtered.length} 个）` : "选择节点"}</span>`;
  const list = $("proxyNodeList");
  list.innerHTML = "";
  for (const node of filtered) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "node-row" + (node.name === state.selectedNode ? " active" : "");
    row.innerHTML =
      `<span class="node-name">${escapeHtml(node.name)}</span>` +
      `<span class="node-meta">${escapeHtml(node.type || "")}${node.region ? ` · ${escapeHtml(regionLabel(node.region))}` : ""}</span>` +
      nodeLatencyHtml(node.name);
    row.addEventListener("click", () => {
      state.selectedNode = node.name;
      markFormDirty();
      renderNodeOptions();
      closeNodeList();
    });
    list.appendChild(row);
  }
}

function closeNodeList() {
  const list = $("proxyNodeList");
  if (list) list.hidden = true;
}

function closeMoreMenu() {
  const menu = $("moreMenu");
  if (!menu) return;
  menu.hidden = true;
  $("moreBtn").setAttribute("aria-expanded", "false");
}

function renderRegionOptions() {
  const select = $("proxyRegion");
  select.innerHTML = "";
  const empty = document.createElement("option");
  empty.value = "";
  empty.textContent = "全部地区";
  select.appendChild(empty);
  const regions = Array.from(new Set(state.nodes.map((node) => node.region).filter(Boolean)));
  for (const region of regions) {
    const option = document.createElement("option");
    option.value = region;
    const count = state.nodes.filter((node) => node.region === region).length;
    option.textContent = `${regionLabel(region)}（${count}）`;
    select.appendChild(option);
  }
}

async function loadSubscriptions() {
  try {
    state.subscriptions = await api("/api/proxy/subscriptions");
  } catch (error) {
    state.subscriptions = [];
  }
  renderSubscriptionOptions();
  window.dispatchEvent(new CustomEvent("zencloak:state", { detail: { kind: "subscriptions" } }));
}

async function loadNodes(subscriptionId) {
  state.nodeLatency = {};
  if (!subscriptionId) {
    state.nodes = [];
    renderNodeOptions();
    renderRegionOptions();
    return;
  }
  try {
    state.nodes = await api(`/api/proxy/subscriptions/${subscriptionId}/nodes`);
  } catch (error) {
    state.nodes = [];
    toast(error.message, true);
  }
  renderRegionOptions();
  renderNodeOptions();
}

async function importSubscription() {
  const url = $("proxyImportUrl").value.trim();
  if (!url) return;
  const customName = $("proxyImportName").value.trim();
  try {
    const meta = await api("/api/proxy/subscriptions/import", {
      method: "POST",
      body: JSON.stringify({ url, name: customName || subscriptionNameFromUrl(url) }),
    });
    state.subscriptions.push(meta);
    state.selectedSubscriptionId = meta.id;
    $("proxyImportName").value = "";
    $("proxyImportUrl").value = "";
    renderSubscriptionOptions();
    toast(`订阅已导入（${meta.nodes.length} 节点）`);
  } catch (error) {
    toast(error.message, true);
  }
}

function openProxyUriModal() {
  $("proxyUriName").value = $("proxyImportName").value.trim() || "自建节点池";
  $("proxyUriText").value = "";
  $("proxyUriModal").hidden = false;
  $("proxyUriText").focus();
}

async function submitProxyUris() {
  const source = $("proxyUriText").value.trim();
  const name = $("proxyUriName").value.trim() || "自建节点池";
  if (!source) {
    toast("请先粘贴至少一条代理链接", true);
    return;
  }
  const btn = $("proxyUriRunBtn");
  btn.disabled = true;
  try {
    const meta = await api("/api/proxy/subscriptions/import", {
      method: "POST",
      body: JSON.stringify({ source, name }),
    });
    state.subscriptions.push(meta);
    state.selectedSubscriptionId = meta.id;
    $("proxyUriModal").hidden = true;
    renderSubscriptionOptions();
    await loadNodes(meta.id);
    toast(`节点池已导入（${meta.nodes.length} 节点）`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function openProxyTrafficModal() {
  if (!state.selectedId) return;
  $("proxyTrafficModal").hidden = false;
  await loadProxyTraffic();
}

async function loadProxyTraffic() {
  if (!state.selectedId) return;
  const list = $("proxyTrafficList");
  list.innerHTML = '<div class="health-item"><span class="health-title">读取外联记录中…</span></div>';
  try {
    const data = await api(`/api/sessions/${state.selectedId}/proxy/traffic?limit=80`);
    const items = data.items || [];
    if (!items.length) {
      list.innerHTML =
        '<div class="health-item"><span class="health-detail">暂无记录（请先启动内置代理档案并访问网页）</span></div>';
      return;
    }
    list.innerHTML = items
      .map(
        (item) =>
          `<div class="health-item">` +
          `<span class="health-badge ${item.outbound === "DIRECT" ? "pass" : "warn"}">${escapeHtml(item.outbound)}</span>` +
          `<span class="health-title">${escapeHtml(item.proto)} ${escapeHtml(item.target)}</span>` +
          `<span class="health-detail">${escapeHtml(item.rule || "")}</span>` +
          `</div>`
      )
      .join("");
  } catch (error) {
    list.innerHTML = `<div class="health-item"><span class="health-detail">${escapeHtml(error.message)}</span></div>`;
  }
}

async function rotateProfileProxy() {
  if (!state.selectedId) return;
  if (formDirty) {
    const saved = await saveProfile();
    if (!saved) return;
  }
  const btn = $("proxyRotateBtn");
  btn.disabled = true;
  try {
    const res = await api(`/api/profiles/${state.selectedId}/rotate-proxy`, { method: "POST" });
    state.consistency = null;
    state.consistencyKey = null;
    toast(`换 IP 请求成功（HTTP ${res.status_code}）`);
    updateConsistencyBanner();
  } catch (error) {
    toast(error.message, true);
  } finally {
    btn.disabled = false;
  }
}

async function renameSubscription() {
  const subId = $("proxySubscription").value;
  if (!subId) return;
  const sub = state.subscriptions.find((item) => item.id === subId);
  const currentName = sub ? sub.name || "" : "";
  const nextName = window.prompt("输入新的订阅名称：", currentName);
  if (nextName === null) return;
  const trimmed = nextName.trim();
  if (!trimmed) {
    toast("订阅名称不能为空", true);
    return;
  }
  try {
    const meta = await api(`/api/proxy/subscriptions/${subId}`, {
      method: "PATCH",
      body: JSON.stringify({ name: trimmed }),
    });
    const index = state.subscriptions.findIndex((item) => item.id === meta.id);
    if (index >= 0) state.subscriptions[index] = meta;
    renderSubscriptionOptions();
    toast("订阅已重命名");
  } catch (error) {
    toast(error.message, true);
  }
}

function subscriptionNameFromUrl(url) {
  try {
    return new URL(url).hostname;
  } catch (error) {
    return "我的订阅";
  }
}

async function refreshSubscription() {  const subId = $("proxySubscription").value;
  if (!subId) return;
  const button = $("proxyRefreshBtn");
  button.disabled = true;
  try {
    const meta = await api(`/api/proxy/subscriptions/${subId}/refresh`, {
      method: "POST",
    });
    const index = state.subscriptions.findIndex((item) => item.id === meta.id);
    if (index >= 0) state.subscriptions[index] = meta;
    renderSubscriptionOptions();
    await loadNodes(subId);
    const failed = Object.entries(meta.providers || {}).filter(([, status]) =>
      !status.startsWith("ok")
    );
    toast(
      failed.length
        ? `已刷新 ${meta.nodes.length} 节点，${failed.length} 个机场失败`
        : `已刷新 ${meta.nodes.length} 节点`
    );
  } catch (error) {
    toast(error.message, true);
  } finally {
    button.disabled = false;
  }
}

async function deleteSubscription() {
  const subId = $("proxySubscription").value;
  if (!subId) return;
  const sub = state.subscriptions.find((item) => item.id === subId);
  const label = sub ? sub.name || subId : subId;
  if (!window.confirm(`删除订阅「${label}」？档案将不再能使用它的节点。`)) return;
  try {
    try {
      await api(`/api/proxy/subscriptions/${subId}`, { method: "DELETE" });
    } catch (error) {
      if (!String(error.message || "").includes("正被")) throw error;
      if (!window.confirm(`${error.message}\n\n是否强制删除并自动清除这些档案的订阅绑定？`)) {
        return;
      }
      await api(`/api/proxy/subscriptions/${subId}?force=true`, { method: "DELETE" });
      await loadProfiles();
    }
    state.subscriptions = state.subscriptions.filter((item) => item.id !== subId);
    if (state.selectedSubscriptionId === subId) {
      state.selectedSubscriptionId = "";
      $("proxySubscription").value = "";
      await loadNodes("");
    }
    renderSubscriptionOptions();
    toast("订阅已删除");
  } catch (error) {
    toast(error.message, true);
  }
}

async function testNode() {
  const subId = $("proxySubscription").value;
  const node = getNodeValue();
  const region = $("proxyRegion").value;
  if (!subId) return;
  const targets = region
    ? state.nodes.filter((item) => item.region === region).map((item) => item.name)
    : node
      ? [node]
      : [];
  if (!targets.length) {
    toast("请先选择地区或节点", true);
    return;
  }
  const status = $("proxyStatusText");
  const button = $("proxyTestBtn");
  button.disabled = true;
  try {
    if (targets.length === 1 && !region) {
      const result = await api("/api/proxy/nodes/test", {
        method: "POST",
        body: JSON.stringify({ subscription_id: subId, node: targets[0] }),
      });
      state.nodeLatency[targets[0]] = { ms: result.latency_ms };
      status.textContent = `${targets[0]} 延迟 ${result.latency_ms} ms`;
    } else {
      status.textContent = `正在测速 ${targets.length} 个节点…`;
      const response = await api("/api/proxy/nodes/test-batch", {
        method: "POST",
        body: JSON.stringify({ subscription_id: subId, nodes: targets }),
      });
      let ok = 0;
      for (const item of response.results) {
        if (item.error) {
          state.nodeLatency[item.node] = { error: item.error };
        } else {
          state.nodeLatency[item.node] = { ms: item.latency_ms };
          ok += 1;
        }
      }
      const best = response.results
        .filter((item) => item.latency_ms != null)
        .sort((a, b) => a.latency_ms - b.latency_ms)[0];
      status.textContent = best
        ? `已测 ${response.results.length} 个（${ok} 个连通），最快：${best.node} ${best.latency_ms} ms`
        : `已测 ${response.results.length} 个，全部连接失败`;
    }
    renderNodeOptions();
  } catch (error) {
    toast(error.message, true);
    status.textContent = "";
  } finally {
    button.disabled = false;
  }
}

let _loadSessionsInFlight = false;
let _lastSessionsSignature = "";

async function loadSessions() {
  if (_loadSessionsInFlight || document.hidden) return;
  _loadSessionsInFlight = true;
  try {
    try {
      state.sessions = await api("/api/sessions");
    } catch (error) {
      return;
    }
    const hasRunning = state.sessions.some((s) => s.status === "running");
    if (hasRunning) {
      try {
        const res = await api("/api/sessions/metrics");
        state.metrics = res.metrics || {};
      } catch (error) {
        state.metrics = {};
      }
    } else {
      state.metrics = {};
    }
    updateProfileStatuses();
    renderSessionControls();
    const sig = JSON.stringify(
      state.sessions.map((s) => [s.profile_id, s.status, s.error || ""])
    );
    if (sig !== _lastSessionsSignature) {
      _lastSessionsSignature = sig;
      window.dispatchEvent(new CustomEvent("zencloak:state", { detail: { kind: "sessions" } }));
    }
  } finally {
    _loadSessionsInFlight = false;
  }
}

function renderSessionControls() {
  if (!state.selectedId) return;
  const session = statusOf(state.selectedId);
  const badge = $("statusBadge");
  badge.className = "badge " + session.status;
  badge.textContent = STATUS_TEXT[session.status] || session.status;
  if (session.status === "error" && session.error) {
    badge.title = session.error;
    $("statusTime").textContent = session.error;
  } else {
    badge.title = "";
    $("statusTime").textContent =
      session.status === "running" && session.started_at
        ? `启动于 ${formatTime(session.started_at)}`
        : session.status === "stopped" && session.stopped_at
          ? `停止于 ${formatTime(session.stopped_at)}`
          : "";
  }
  const running = session.status === "running" || session.status === "launching";
  $("launchBtn").disabled = running;
  $("locateBtn").disabled = session.status !== "running";
  $("stopBtn").disabled = !running;
  $("deleteBtn").disabled = Boolean(running);
  $("healthBtn").disabled = session.status !== "running";
  if (session.status === "running") {
    const mem = state.metrics[state.selectedId];
    if (mem && session.started_at) {
      $("statusTime").textContent = `启动于 ${formatTime(session.started_at)} · 内存 ${mem.memory_mb} MB`;
    }
  }
  updateConsistencyBanner();
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

// 一致性预检按 (档案, 本次启动) 缓存，避免轮询时反复请求 IP 归属接口
async function updateConsistencyBanner() {
  const banner = $("consistencyBanner");
  if (!banner || !state.selectedId) return;
  const session = statusOf(state.selectedId);
  const key = `${state.selectedId}:${session.started_at || ""}`;
  if (session.status !== "running") {
    state.consistencyKey = key;
    state.consistency = null;
    banner.hidden = true;
    return;
  }
  if (state.consistencyKey === key && state.consistency) {
    renderConsistencyBanner(state.consistency);
    return;
  }
  state.consistencyKey = key;
  state.consistency = { checked: false };
  banner.hidden = true;
  try {
    const data = await api(`/api/sessions/${state.selectedId}/consistency`);
    if (statusOf(state.selectedId).started_at !== session.started_at) return;
    state.consistency = data;
    renderConsistencyBanner(data);
  } catch (error) {
    // 检测是尽力而为，失败保持静默，直到下次启动或切换档案再重试
  }
}

function renderConsistencyBanner(data) {
  const banner = $("consistencyBanner");
  if (!data || !data.checked) {
    banner.hidden = true;
    return;
  }
  if (!data.warnings.length) {
    banner.hidden = false;
    banner.className = "consistency-banner ok";
    const place = data.country ? `（${escapeHtml(data.country)}）` : "";
    banner.innerHTML =
      `<i data-lucide="shield-check"></i>` +
      `<span>出口 IP ${escapeHtml(data.ip)}${place} 与档案指纹一致</span>`;
    if (window.lucide) lucide.createIcons();
    return;
  }
  banner.hidden = false;
  banner.className = "consistency-banner warn";
  banner.innerHTML = data.warnings
    .map((warning) => {
      const fix =
        warning.kind === "timezone"
          ? `<button class="btn mini" data-fix-tz="${escapeHtml(warning.suggested_timezone)}">` +
            `改为 ${escapeHtml(warning.suggested_timezone)}</button>`
          : "";
      return (
        `<div class="consistency-item">` +
        `<i data-lucide="alert-triangle"></i>` +
        `<span>${escapeHtml(warning.message)}</span>${fix}</div>`
      );
    })
    .join("");
  if (window.lucide) lucide.createIcons();
  banner.querySelectorAll("[data-fix-tz]").forEach((btn) => {
    btn.addEventListener("click", () => applyIpTimezone(btn.dataset.fixTz));
  });
}

async function applyIpTimezone() {
  try {
    const result = await api(`/api/sessions/${state.selectedId}/apply-ip-timezone`, {
      method: "POST",
    });
    const updated = result.profile;
    const index = state.profiles.findIndex((p) => p.id === updated.id);
    if (index >= 0) state.profiles[index] = updated;
    renderTagFilter();
    renderProfileList();
    renderForm();
    toast(`时区已改为 ${result.timezone}`);
    state.consistency = null;
    state.consistencyKey = null;
    updateConsistencyBanner();
  } catch (error) {
    toast(error.message, true);
  }
}

/**
 * Ask the backend to write the cookies out, then say where they went.
 *
 * The backend writes the file rather than the browser downloading it: inside
 * pywebview a Blob download is cancelled silently unless ALLOW_DOWNLOADS is
 * turned on, and the default is off, so this produced no file at all while
 * looking like it had worked.
 */
async function exportCookies() {
  if (!state.selectedId) return;
  try {
    const profile = state.profiles.find((p) => p.id === state.selectedId);
    const result = await api(`/api/profiles/${state.selectedId}/cookies/export`, {
      method: "POST",
      body: JSON.stringify({ name: profile ? profile.name : "" }),
    });
    const names = result.files.map((f) => f.name).join("、");
    toast(
      result.undecrypted
        ? `已导出 ${result.count} 条到 ${names}（${result.undecrypted} 条无法解密）`
        : `已导出 ${result.count} 条到 ${names}`,
      false,
      {
        label: "打开所在文件夹",
        onClick: () => revealExports(result.files[0].path),
      }
    );
  } catch (error) {
    toast(error.message, true);
  }
}

/** Reveal a written export in Explorer so the file can actually be found. */
async function revealExports(path) {
  try {
    await api("/api/exports/open", {
      method: "POST",
      body: JSON.stringify({ path: path || "" }),
    });
  } catch (error) {
    toast(error.message, true);
  }
}

async function importCookiesFromFile(file) {
  if (!file || !state.selectedId) return;
  try {
    const content = await file.text();
    const result = await api(`/api/profiles/${state.selectedId}/cookies`, {
      method: "POST",
      body: JSON.stringify({ content }),
    });
    toast(`已导入 ${result.imported} 条 Cookie`);
  } catch (error) {
    toast(error.message, true);
  } finally {
    $("cookieFile").value = "";
  }
}

function readForm() {
  const screen = $("screen").value.split("x").map(Number);
  const proxyEnabled = $("proxyEnabled").checked;
  const builtinProxy = $("proxyBuiltin").checked;
  const current = state.profiles.find((p) => p.id === state.selectedId);
  return {
    name: $("name").value.trim() || "未命名档案",
    color: state.selectedColor,
    notes: $("notes").value,
    favorite: Boolean(current && current.favorite),
    tags: parseTagInput($("tags").value),
    kernel: $("kernel").value,
    seed: Number($("seed").value),
    timezone: $("timezone").value,
    locale: $("locale").value,
    screen_width: screen[0],
    screen_height: screen[1],
    hardware_concurrency: Number($("hardwareConcurrency").value),
    device_memory: Number($("deviceMemory").value),
    user_agent: $("userAgent").value.trim() || null,
    start_url: $("startUrl").value.trim() || null,
    proxy_enabled: builtinProxy,
    proxy_mode: builtinProxy ? "mihomo" : "manual",
    proxy_subscription_id: builtinProxy ? $("proxySubscription").value || null : null,
    proxy_region: builtinProxy ? $("proxyRegion").value || null : null,
    proxy_node: builtinProxy ? getNodeValue() || null : null,
    proxy_rotation_url: $("proxyRotationUrl").value.trim() || null,
    proxy: proxyEnabled
      ? {
          type: $("proxyType").value,
          host: $("proxyHost").value.trim(),
          port: Number($("proxyPort").value),
          username: $("proxyUsername").value.trim(),
          password: $("proxyPassword").value,
        }
      : null,
    humanize: $("humanize").checked,
    auto_timezone: $("autoTimezone").checked,
    human_preset: $("humanPreset").value,
    translate_button: $("translateButton").checked,
    cdp_attach: $("cdpAttach").checked,
    spoof_voices: $("spoofVoices").checked,
    cn_direct: $("cnDirect").checked,
    download_dir: $("downloadDir").value.trim() || null,
    export_dir: $("exportDir").value.trim() || null,
    headless: false,
  };
}

async function createProfile() {
  try {
    const created = await api("/api/profiles", {
      method: "POST",
      body: JSON.stringify({ name: "新档案" }),
    });
    state.selectedId = created.id;
    await loadProfiles();
    await loadSessions();
    toast("已创建新档案");
  } catch (error) {
    toast(error.message, true);
  }
}

async function saveProfile() {
  if (!state.selectedId) return false;
  try {
    const payload = readForm();
    if (payload.proxy && (!payload.proxy.host || !payload.proxy.port)) {
      toast("已启用手动代理，请填写主机和端口（或取消勾选「启用手动代理」）", true);
      return false;
    }
    const updated = await api(`/api/profiles/${state.selectedId}`, {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    const index = state.profiles.findIndex((p) => p.id === updated.id);
    if (index >= 0) state.profiles[index] = updated;
    renderTagFilter();
    renderProfileList();
    renderForm();
    formDirty = false;
    toast("档案已保存");
    return true;
  } catch (error) {
    toast(error.message, true);
    return false;
  }
}

async function deleteProfile() {
  if (!state.selectedId) return;
  const profile = state.profiles.find((p) => p.id === state.selectedId);
  if (!window.confirm(`将档案「${profile ? profile.name : ""}」移入回收站？`)) return;
  try {
    await api(`/api/profiles/${state.selectedId}`, { method: "DELETE" });
    state.selectedId = null;
    await loadProfiles();
    await loadSessions();
    toast("档案已移入回收站");
  } catch (error) {
    toast(error.message, true);
  }
}

async function duplicateProfile() {
  if (!state.selectedId) return;
  try {
    const duplicated = await api(`/api/profiles/${state.selectedId}/duplicate`, {
      method: "POST",
    });
    state.selectedId = duplicated.id;
    await loadProfiles();
    await loadSessions();
    toast("已复制档案");
  } catch (error) {
    toast(error.message, true);
  }
}

/** Save one profile as JSON, written by the backend (see exportCookies). */
async function exportProfile() {
  if (!state.selectedId) return;
  try {
    const profile = state.profiles.find((p) => p.id === state.selectedId);
    const result = await api(`/api/profiles/${state.selectedId}/export`, {
      method: "POST",
      body: JSON.stringify({ name: profile ? profile.name : "" }),
    });
    toast(`档案已导出到 ${result.files[0].name}`, false, {
      label: "打开所在文件夹",
      onClick: () => revealExports(result.files[0].path),
    });
  } catch (error) {
    toast(error.message, true);
  }
}

async function openDownloadsFolder() {
  if (!state.selectedId) return;
  try {
    const result = await api(`/api/profiles/${state.selectedId}/open-downloads`, {
      method: "POST",
    });
    toast(result.path ? `下载目录：${result.path}` : "已打开下载目录");
  } catch (error) {
    toast(error.message, true);
  }
}

function pickImportFile() {
  $("importFile").click();
}

async function importProfileFromFile(event) {
  const file = event.target.files && event.target.files[0];
  if (!file) return;
  try {
    const text = await file.text();
    const data = JSON.parse(text);
    const created = await api("/api/profiles/import", {
      method: "POST",
      body: JSON.stringify(data),
    });
    state.selectedId = created.id;
    await loadProfiles();
    await loadSessions();
    toast("档案已导入");
  } catch (error) {
    toast(error.message, true);
  } finally {
    event.target.value = "";
  }
}

async function batchLaunch() {
  const ids = Array.from(state.selectedIds);
  if (!ids.length) return;
  try {
    const results = await api("/api/sessions/batch-launch", {
      method: "POST",
      body: JSON.stringify({ ids }),
    });
    const failed = results.filter((item) => !item.ok);
    toast(failed.length ? `${failed.length} 个档案启动失败` : "已批量启动");
    await loadSessions();
  } catch (error) {
    toast(error.message, true);
  }
}

async function batchStop() {
  const ids = Array.from(state.selectedIds);
  if (!ids.length) return;
  try {
    const results = await api("/api/sessions/batch-stop", {
      method: "POST",
      body: JSON.stringify({ ids }),
    });
    const failed = results.filter((item) => !item.ok);
    toast(failed.length ? `${failed.length} 个档案停止失败` : "已批量停止");
    await loadSessions();
  } catch (error) {
    toast(error.message, true);
  }
}

function formatDateTime(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleString("zh-CN", { hour12: false });
}

async function showRecycleBin() {
  $("recycleView").hidden = false;
  document.querySelector(".panel").hidden = true;
  document.querySelector(".detect-wrap").hidden = true;
  document.querySelector(".toolbar").hidden = true;
  await loadRecycleBin();
}

function hideRecycleBin() {
  $("recycleView").hidden = true;
  document.querySelector(".panel").hidden = false;
  document.querySelector(".detect-wrap").hidden = false;
  document.querySelector(".toolbar").hidden = false;
}

async function loadRecycleBin() {
  try {
    const items = await api("/api/recycle-bin");
    const list = $("recycleList");
    list.innerHTML = "";
    if (!items.length) {
      const empty = document.createElement("div");
      empty.className = "recycle-empty";
      empty.textContent = "回收站是空的";
      list.appendChild(empty);
      return;
    }
    for (const item of items) {
      const row = document.createElement("div");
      row.className = "recycle-item";
      row.innerHTML = `
        <div class="recycle-info">
          <strong>${escapeHtml(item.name)}</strong>
          <small>${escapeHtml(formatDateTime(item.deleted_at))}</small>
        </div>
        <div class="recycle-actions">
          <button class="btn" type="button" data-action="restore"><i data-lucide="rotate-ccw"></i>恢复</button>
          <button class="btn danger" type="button" data-action="delete"><i data-lucide="trash-2"></i>永久删除</button>
        </div>
      `;
      row
        .querySelector('[data-action="restore"]')
        .addEventListener("click", () => restoreProfile(item.id));
      row
        .querySelector('[data-action="delete"]')
        .addEventListener("click", () => permanentDeleteProfile(item.id));
      list.appendChild(row);
    }
    if (window.lucide) window.lucide.createIcons();
  } catch (error) {
    toast(error.message, true);
  }
}

async function restoreProfile(profileId) {
  try {
    await api(`/api/recycle-bin/${profileId}/restore`, { method: "POST" });
    toast("已恢复档案");
    await loadRecycleBin();
    await loadProfiles();
  } catch (error) {
    toast(error.message, true);
  }
}

async function permanentDeleteProfile(profileId) {
  if (!window.confirm("永久删除后无法恢复，确定吗？")) return;
  try {
    await api(`/api/recycle-bin/${profileId}`, { method: "DELETE" });
    toast("已永久删除");
    await loadRecycleBin();
  } catch (error) {
    toast(error.message, true);
  }
}

async function launchProfile() {
  if (!state.selectedId) return;
  if ($("proxyBuiltin").checked && !$("autoTimezone").checked) {
    const nodeName = getNodeValue();
    const node = state.nodes.find((item) => item.name === nodeName);
    const region = node ? node.region : "";
    const tz = $("timezone").value;
    const cnRegions = new Set(["CN", "HK", "TW", "MO", "SG", "MY"]);
    if (region && !cnRegions.has(region) && tz === "Asia/Shanghai") {
      const autoFix = window.confirm(
        `检测到所选节点为「${regionLabel(region)}」，但当前时区仍为 ${tz} 且未开启「跟随出口 IP 自动匹配时区」。\n\n点击「确定」开启自动时区对齐并启动，点击「取消」保持原设置继续启动。`
      );
      if (autoFix) {
        $("autoTimezone").checked = true;
        formDirty = true;
      }
    }
  }
  if (formDirty) {
    const saved = await saveProfile();
    if (!saved) return;
  }
  try {
    await api(`/api/sessions/${state.selectedId}/launch`, { method: "POST" });
    await loadSessions();
    toast("浏览器正在启动");
  } catch (error) {
    toast(error.message, true);
  }
}

async function stopProfile() {
  if (!state.selectedId) return;
  try {
    await api(`/api/sessions/${state.selectedId}/stop`, { method: "POST" });
    await loadSessions();
    toast("浏览器已停止");
  } catch (error) {
    toast(error.message, true);
  }
}

async function clearProfileCache() {
  if (!state.selectedId) return;
  try {
    await api(`/api/sessions/${state.selectedId}/stop?clear_cache=true`, {
      method: "POST",
    });
    await loadSessions();
    toast("已清理缓存（登录态已保留）");
  } catch (error) {
    toast(error.message, true);
  }
}

async function toggleFavorite(profileId) {
  const profile = state.profiles.find((p) => p.id === profileId);
  if (!profile) return;
  try {
    const updated = await api(`/api/profiles/${profileId}`, {
      method: "PUT",
      body: JSON.stringify({ ...profile, favorite: !profile.favorite }),
    });
    const idx = state.profiles.findIndex((p) => p.id === profileId);
    if (idx >= 0) state.profiles[idx] = updated;
    renderProfileList();
  } catch (error) {
    toast(error.message, true);
  }
}

async function locateProfile() {
  if (!state.selectedId) return;
  try {
    await api(`/api/sessions/${state.selectedId}/locate`, { method: "POST" });
    toast("已唤醒窗口");
  } catch (error) {
    toast(error.message, true);
  }
}

async function arrangeWindows(mode) {
  closeMoreMenu();
  try {
    const res = await api("/api/sessions/arrange", {
      method: "POST",
      body: JSON.stringify({ mode }),
    });
    toast(res.arranged ? `已排布 ${res.arranged} 个窗口` : "当前没有运行中的窗口");
  } catch (error) {
    toast(error.message, true);
  }
}

async function openDetectUrl(url) {
  if (!state.selectedId) return;
  const session = statusOf(state.selectedId);
  if (session.status !== "running") {
    toast("请先启动档案", true);
    return;
  }
  try {
    const result = await api(`/api/sessions/${state.selectedId}/open`, {
      method: "POST",
      body: JSON.stringify({ url }),
    });
    if (result && result.opened === false) {
      toast("页面打开失败", true);
      return;
    }
    toast("页面已打开");
  } catch (error) {
    toast(error.message, true);
  }
}

async function quitApp() {
  try {
    await api("/api/shutdown", { method: "POST" });
  } catch (error) {
    toast(error.message, true);
  }
}

const HEALTH_STATUS_TEXT = { pass: "通过", warn: "警告", fail: "风险" };

async function runHealthCheck() {
  if (!state.selectedId) return;
  const session = statusOf(state.selectedId);
  if (session.status !== "running") {
    toast("请先启动档案", true);
    return;
  }
  $("healthModal").hidden = false;
  $("healthSummary").textContent = "正在体检…";
  $("healthList").innerHTML = "";
  try {
    const report = await api(`/api/sessions/${state.selectedId}/health-check`, {
      method: "POST",
    });
    renderHealthReport(report);
  } catch (error) {
    closeHealthModal();
    toast(error.message, true);
  }
}

function renderHealthReport(report) {
  const { pass, warn, fail } = report.summary;
  $("healthSummary").innerHTML =
    `<span class="health-pill pass">通过 ${Number(pass) || 0}</span>` +
    `<span class="health-pill warn">警告 ${Number(warn) || 0}</span>` +
    `<span class="health-pill fail">风险 ${Number(fail) || 0}</span>`;
  $("healthList").innerHTML = report.checks
    .map((check) => {
      const st = escapeHtml(check.status || "warn");
      const label = escapeHtml(HEALTH_STATUS_TEXT[check.status] || check.status || "");
      return `
      <div class="health-item ${st}">
        <span class="health-dot"></span>
        <div class="health-text">
          <strong>${escapeHtml(check.title)}</strong>
          <small>${escapeHtml(check.detail)}</small>
        </div>
        <span class="health-status">${label}</span>
      </div>`;
    })
    .join("");
  if (window.lucide) window.lucide.createIcons();
}

function closeHealthModal() {
  $("healthModal").hidden = true;
}

/* ===== Backup / Restore ===== */

async function uploadApi(path, formData) {
  const token = await getApiToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const response = await fetch(path, { method: "POST", headers, body: formData });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error((data && (data.detail || data.message)) || `请求失败 (${response.status})`);
  }
  return data;
}

function openBackupModal() {
  $("backupPass").value = "";
  $("backupPass2").value = "";
  $("backupModal").hidden = false;
}

function openSettingsModal() {
  // Reflect the stored choice, not the resolved theme, so "system" stays
  // selected even though <html> carries light or dark.
  markThemeCards(storedTheme());
  $("settingsModal").hidden = false;
  loadRemoteMcpSettings();
  loadRemoteMcpLogs();
}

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

let remoteMcpLogsCache = [];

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
    const tsNode = document.createTextNode(`${ts} · `);
    left.appendChild(tsNode);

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

async function runBackup() {
  const pass = $("backupPass").value;
  if (pass.length < 8) {
    toast("口令至少 8 位", true);
    return;
  }
  if (pass !== $("backupPass2").value) {
    toast("两次口令不一致", true);
    return;
  }
  $("backupRunBtn").disabled = true;
  try {
    const result = await api("/api/backup/export", {
      method: "POST",
      body: JSON.stringify({
        passphrase: pass,
        include_data: $("backupIncludeData").checked,
      }),
    });
    const skipped = result.skipped_running.length
      ? `（跳过 ${result.skipped_running.length} 个运行中）`
      : "";
    toast(`备份完成${skipped}：${result.path}`);
    $("backupModal").hidden = true;
  } catch (error) {
    toast(error.message, true);
  } finally {
    $("backupRunBtn").disabled = false;
  }
}

function openRestoreModal(file) {
  state.pendingRestoreFile = file;
  const sizeMb = Math.round((file.size / 1048576) * 10) / 10;
  $("restoreFileName").textContent = `已选择：${file.name}（${sizeMb} MB）`;
  $("restorePass").value = "";
  $("restoreOverwrite").checked = false;
  $("restoreModal").hidden = false;
}

async function runRestore() {
  const file = state.pendingRestoreFile;
  if (!file) return;
  $("restoreRunBtn").disabled = true;
  try {
    const form = new FormData();
    form.append("file", file);
    form.append("passphrase", $("restorePass").value);
    form.append("overwrite", String($("restoreOverwrite").checked));
    const result = await uploadApi("/api/backup/import", form);
    const parts = [`恢复 ${result.restored.length} 个档案`];
    if (result.data_restored.length) parts.push(`含 ${result.data_restored.length} 份登录态`);
    if (result.skipped_existing.length) parts.push(`跳过已存在 ${result.skipped_existing.length}`);
    if (result.skipped_running.length) parts.push(`跳过运行中 ${result.skipped_running.length}`);
    toast(parts.join("，"));
    $("restoreModal").hidden = true;
    state.pendingRestoreFile = null;
    await loadProfiles();
  } catch (error) {
    toast(error.message, true);
  } finally {
    $("restoreRunBtn").disabled = false;
  }
}

function markFormDirty() {
  formDirty = true;
}

function bindEvents() {
  $("newProfileBtn").addEventListener("click", createProfile);
  $("saveBtn").addEventListener("click", saveProfile);
  $("launchBtn").addEventListener("click", launchProfile);
  $("locateBtn").addEventListener("click", locateProfile);
  $("stopBtn").addEventListener("click", stopProfile);
  $("arrangeGridBtn").addEventListener("click", () => arrangeWindows("grid"));
  $("arrangeSplitBtn").addEventListener("click", () => arrangeWindows("split-grid"));
  $("arrangeMaxBtn").addEventListener("click", () => arrangeWindows("maximize"));
  $("deleteBtn").addEventListener("click", deleteProfile);
  $("duplicateBtn").addEventListener("click", duplicateProfile);
  $("exportBtn").addEventListener("click", exportProfile);
  $("downloadsBtn").addEventListener("click", openDownloadsFolder);
  $("clearCacheBtn").addEventListener("click", clearProfileCache);
  $("importProfileBtn").addEventListener("click", pickImportFile);
  $("importFile").addEventListener("change", importProfileFromFile);
  $("profileSearch").addEventListener("input", (event) => {
    state.search = event.target.value;
    renderProfileList();
  });
  $("exportCookiesBtn").addEventListener("click", exportCookies);
  $("importCookiesBtn").addEventListener("click", () => $("cookieFile").click());
  $("cookieFile").addEventListener("change", (event) => {
    importCookiesFromFile(event.target.files && event.target.files[0]);
  });
  $("batchLaunchBtn").addEventListener("click", batchLaunch);
  $("batchStopBtn").addEventListener("click", batchStop);
  $("recycleBinBtn").addEventListener("click", showRecycleBin);
  $("settingsBtn").addEventListener("click", openSettingsModal);
  $("settingsCloseBtn").addEventListener("click", () => {
    $("settingsModal").hidden = true;
  });
  $("settingsModal").addEventListener("click", (event) => {
    // Click the backdrop (but not the dialog itself) to dismiss.
    if (event.target === $("settingsModal")) $("settingsModal").hidden = true;
  });
  document.querySelectorAll(".theme-card[data-theme-choice]").forEach((card) => {
    card.addEventListener("click", () => applyTheme(card.dataset.themeChoice));
  });
  document.querySelectorAll(".style-card[data-style-choice]").forEach((card) => {
    card.addEventListener("click", () => applyUiStyle(card.dataset.styleChoice));
  });
  document.querySelectorAll(".settings-tab[data-settings-tab]").forEach((tab) => {
    tab.addEventListener("click", () => {
      const target = tab.dataset.settingsTab;
      document.querySelectorAll(".settings-tab[data-settings-tab]").forEach((t) => {
        const active = t.dataset.settingsTab === target;
        t.classList.toggle("active", active);
        t.setAttribute("aria-selected", String(active));
      });
      document.querySelectorAll(".settings-pane[data-settings-pane]").forEach((p) => {
        p.classList.toggle("active", p.dataset.settingsPane === target);
      });
    });
  });
  if ($("seedRandomBtn")) {
    $("seedRandomBtn").addEventListener("click", () => {
      $("seed").value = String(Math.floor(10000 + Math.random() * 90000));
      markFormDirty();
    });
  }
  if ($("remoteMcpBindAll")) {
    $("remoteMcpBindAll").addEventListener("change", (event) => {
      if (event.target.checked) {
        const ok = window.confirm(
          "高风险提示：监听 0.0.0.0 会向局域网或公网网卡暴露远程 MCP 端口。\n\n建议保持 127.0.0.1 并通过 Cloudflare Tunnel / Tailscale / ZeroTier 转发。\n\n确定要切换为 0.0.0.0 吗？"
        );
        if (!ok) {
          event.target.checked = false;
        }
      }
    });
  }
  if ($("remoteMcpSaveBtn")) {
    $("remoteMcpSaveBtn").addEventListener("click", () => saveRemoteMcpSettings());
  }
  if ($("remoteMcpEnabled")) {
    $("remoteMcpEnabled").addEventListener("change", () => saveRemoteMcpSettings());
  }
  if ($("remoteMcpAllowActions")) {
    $("remoteMcpAllowActions").addEventListener("change", () => saveRemoteMcpSettings());
  }
  if ($("remoteMcpHeadlessLaunch")) {
    $("remoteMcpHeadlessLaunch").addEventListener("change", () =>
      saveRemoteMcpSettings()
    );
  }
  if ($("remoteMcpCreateTokenBtn")) {
    $("remoteMcpCreateTokenBtn").addEventListener("click", createRemoteMcpToken);
  }
  if ($("remoteMcpNewTokenName")) {
    $("remoteMcpNewTokenName").addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        createRemoteMcpToken();
      }
    });
  }
  if ($("remoteMcpLogFilter")) {
    $("remoteMcpLogFilter").addEventListener("change", renderRemoteMcpLogs);
  }
  if ($("remoteMcpRefreshLogsBtn")) {
    $("remoteMcpRefreshLogsBtn").addEventListener("click", loadRemoteMcpLogs);
  }
  if ($("remoteMcpOpenLogsBtn")) {
    $("remoteMcpOpenLogsBtn").addEventListener("click", openRemoteMcpLogsDir);
  }
  $("quitBtn").addEventListener("click", quitApp);
  $("recycleBackBtn").addEventListener("click", hideRecycleBin);
  $("profileForm").addEventListener("input", markFormDirty);
  $("profileForm").addEventListener("change", markFormDirty);
  $("proxyEnabled").addEventListener("change", (event) => {
    formDirty = true;
    setProxyEnabled(event.target.checked);
  });
  $("proxyBuiltin").addEventListener("change", (event) => {
    formDirty = true;
    setProxyBuiltinEnabled(event.target.checked);
  });
  $("proxyImportBtn").addEventListener("click", importSubscription);
  $("proxyImportUriBtn").addEventListener("click", openProxyUriModal);
  $("proxyUriCloseBtn").addEventListener("click", () => {
    $("proxyUriModal").hidden = true;
  });
  $("proxyUriRunBtn").addEventListener("click", submitProxyUris);
  $("proxyUriModal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) $("proxyUriModal").hidden = true;
  });
  $("proxyTrafficBtn").addEventListener("click", openProxyTrafficModal);
  $("proxyTrafficRefreshBtn").addEventListener("click", loadProxyTraffic);
  $("proxyTrafficCloseBtn").addEventListener("click", () => {
    $("proxyTrafficModal").hidden = true;
  });
  $("proxyTrafficModal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) $("proxyTrafficModal").hidden = true;
  });
  $("proxyRotateBtn").addEventListener("click", rotateProfileProxy);
  $("proxyRenameBtn").addEventListener("click", renameSubscription);
  $("proxySubscription").addEventListener("change", (event) => {
    state.selectedSubscriptionId = event.target.value;
    loadNodes(event.target.value);
    markFormDirty();
  });
  $("proxyRegion").addEventListener("change", () => {
    renderNodeOptions();
    markFormDirty();
  });
  $("proxyNodeTrigger").addEventListener("click", () => {
    const list = $("proxyNodeList");
    list.hidden = !list.hidden;
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest(".node-select")) closeNodeList();
    if (!event.target.closest(".more-menu")) closeMoreMenu();
  });
  $("moreBtn").addEventListener("click", () => {
    const menu = $("moreMenu");
    menu.hidden = !menu.hidden;
    $("moreBtn").setAttribute("aria-expanded", String(!menu.hidden));
  });
  $("proxyTestBtn").addEventListener("click", testNode);
  $("proxyRefreshBtn").addEventListener("click", refreshSubscription);
  $("proxyDeleteBtn").addEventListener("click", deleteSubscription);
  $("healthBtn").addEventListener("click", runHealthCheck);
  $("healthCloseBtn").addEventListener("click", closeHealthModal);
  $("healthModal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) closeHealthModal();
  });
  $("backupBtn").addEventListener("click", openBackupModal);
  $("backupCloseBtn").addEventListener("click", () => {
    $("backupModal").hidden = true;
  });
  $("backupRunBtn").addEventListener("click", runBackup);
  $("backupModal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) $("backupModal").hidden = true;
  });
  $("restoreBtn").addEventListener("click", () => $("backupFile").click());
  $("backupFile").addEventListener("change", (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    if (file) openRestoreModal(file);
  });
  $("restoreCloseBtn").addEventListener("click", () => {
    $("restoreModal").hidden = true;
  });
  $("restoreRunBtn").addEventListener("click", runRestore);
  $("restoreModal").addEventListener("click", (event) => {
    if (event.target === event.currentTarget) $("restoreModal").hidden = true;
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !$("healthModal").hidden) closeHealthModal();
    if (event.key === "Escape" && !$("moreMenu").hidden) closeMoreMenu();
    if (event.key === "Escape" && !$("backupModal").hidden) $("backupModal").hidden = true;
    if (event.key === "Escape" && !$("restoreModal").hidden) $("restoreModal").hidden = true;
    if (event.key === "Escape" && !$("proxyUriModal").hidden) $("proxyUriModal").hidden = true;
    if (event.key === "Escape" && !$("proxyTrafficModal").hidden) $("proxyTrafficModal").hidden = true;
    if (event.key === "Escape" && !$("settingsModal").hidden) $("settingsModal").hidden = true;
  });

  for (const tab of document.querySelectorAll(".tab")) {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach((t) => {
        t.classList.toggle("active", t === tab);
        t.setAttribute("aria-selected", String(t === tab));
      });
      document.querySelectorAll(".view").forEach((view) => {
        view.classList.toggle("active", view.dataset.view === tab.dataset.tab);
      });
    });
  }

  for (const button of document.querySelectorAll(".detect-btn")) {
    button.addEventListener("click", () => openDetectUrl(button.dataset.url));
  }

  $("pickDownloadDir").addEventListener("click", pickDownloadDir);
  $("openDownloadDir").addEventListener("click", openDownloadDir);
  $("pickExportDir").addEventListener("click", pickExportDir);
  $("openExportDir").addEventListener("click", openExportDir);
  $("clearExportDir").addEventListener("click", () => {
    $("exportDir").value = "";
    markFormDirty();
    toast("已恢复为默认导出目录，点击「保存」生效");
  });
  $("clearDownloadDir").addEventListener("click", () => {
    $("downloadDir").value = "";
    markFormDirty();
    toast("已恢复为默认下载目录，保存后生效");
  });
  $("importExtensionDir").addEventListener("click", () => importExtension("dir"));
  $("importExtensionCrx").addEventListener("click", () => importExtension("crx"));
}

async function loadExtensions() {
  const targetId = state.selectedId;
  if (!targetId) return;
  const list = $("extensionList");
  if (!list) return;
  list.innerHTML = "";
  try {
    const result = await api(`/api/profiles/${encodeURIComponent(targetId)}/extensions`);
    if (state.selectedId !== targetId) return;
    const extensions = result.extensions || [];
    if (!extensions.length) {
      list.innerHTML = '<p class="hint">还没有导入扩展。</p>';
      return;
    }
    for (const ext of extensions) {
      const row = document.createElement("div");
      row.className = "extension-row";
      row.innerHTML =
        `<span class="extension-name">${escapeHtml(ext.name)}` +
        (ext.version ? ` <small>v${escapeHtml(ext.version)}</small>` : "") +
        `</span>` +
        `<button class="btn danger" type="button" data-ext-id="${escapeHtml(ext.id)}">` +
        `<i data-lucide="trash-2"></i>删除</button>`;
      row.querySelector("button").addEventListener("click", () => removeExtension(ext.id, ext.name));
      list.appendChild(row);
    }
    if (window.lucide) lucide.createIcons();
  } catch (error) {
    if (state.selectedId !== targetId) return;
    list.innerHTML = "";
    toast(error.message, true);
  }
}

async function importExtension(kind) {
  if (!state.selectedId) return;
  try {
    const picked = await api(
      `/api/profiles/${state.selectedId}/extensions/${kind === "crx" ? "pick-file" : "pick-dir"}`,
      { method: "POST" }
    );
    if (picked.cancelled || !picked.path) return;
    const result = await api(
      `/api/profiles/${state.selectedId}/extensions/import`,
      {
        method: "POST",
        body: JSON.stringify({
          path: picked.path,
          store_id: $("extensionStoreId").value.trim() || null,
        }),
      }
    );
    toast(`已导入 ${result.extension.name}，${result.restart_required ? "重启档案后生效" : "下次启动档案生效"}`);
    loadExtensions();
  } catch (error) {
    toast(error.message, true);
  }
}

async function removeExtension(extId, extName) {
  if (!state.selectedId) return;
  if (!confirm(`删除扩展 ${extName}？`)) return;
  try {
    const result = await api(
      `/api/profiles/${state.selectedId}/extensions/${encodeURIComponent(extId)}`,
      { method: "DELETE" }
    );
    toast(result.restart_required ? "已删除，重启档案后不再加载" : "已删除");
    loadExtensions();
  } catch (error) {
    toast(error.message, true);
  }
}

async function pickDownloadDir() {
  const targetId = state.selectedId;
  if (!targetId) return;
  try {
    const result = await api(
      `/api/profiles/${encodeURIComponent(targetId)}/pick-download-dir`,
      { method: "POST" }
    );
    if (result.cancelled || state.selectedId !== targetId) return;
    $("downloadDir").value = result.path || "";
    markFormDirty();
    toast("已选择目录，点击「保存」生效");
  } catch (error) {
    toast(error.message, true);
  }
}

async function openDownloadDir() {
  if (!state.selectedId) return;
  const typed = $("downloadDir").value.trim();
  try {
    if (typed) {
      await api(`/api/profiles/${state.selectedId}/open-download-dir`, {
        method: "POST",
        body: JSON.stringify({ path: typed }),
      });
      return;
    }
    // Nothing chosen yet: fall back to the profile's built-in folder, which
    // is what the browser would use anyway.
    await api(`/api/profiles/${state.selectedId}/open-downloads`, {
      method: "POST",
    });
  } catch (error) {
    toast(error.message, true);
  }
}

async function pickExportDir() {
  const targetId = state.selectedId;
  if (!targetId) return;
  try {
    const result = await api(
      `/api/profiles/${encodeURIComponent(targetId)}/pick-export-dir`,
      { method: "POST" }
    );
    if (result.cancelled || state.selectedId !== targetId) return;
    $("exportDir").value = result.path || "";
    markFormDirty();
    toast("已选择导出目录，点击「保存」生效");
  } catch (error) {
    toast(error.message, true);
  }
}

async function openExportDir() {
  if (!state.selectedId) return;
  const typed = $("exportDir").value.trim();
  try {
    await api(`/api/profiles/${state.selectedId}/open-export-dir`, {
      method: "POST",
      body: JSON.stringify({ path: typed }),
    });
  } catch (error) {
    toast(error.message, true);
  }
}

async function init() {
  initTheme();
  bindEvents();
  if (window.lucide) window.lucide.createIcons();
  try {
    await getApiToken();
    await Promise.all([loadEngine(), loadKernels(), loadProfiles(), loadSessions(), loadSubscriptions()]);
    if (state.selectedId) renderForm();
  } catch (error) {
    toast(error.message, true);
  }
  setInterval(loadSessions, 2000);
}

window.__zencloak = {
  state,
  api,
  toast,
  statusOf,
  loadProfiles,
  loadSessions,
  loadSubscriptions,
};

init();

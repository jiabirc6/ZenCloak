/* ZenCloak Motion & Interaction Engine
 *
 * Crafted following d3-skill & dongtai-skill principles:
 * - Single shared anchor while active pills and hover highlights glide cleanly
 * - Direction-aware tab & pane transitions (interruption-safe, never blocking clicks)
 * - In-place button feedback (preserves button width, no layout jitter)
 * - Live TOTP countdown progress bar + crisp digit roll on code rotation
 * - Dice spin micro-interaction on fingerprint seed randomization
 * - Complete prefers-reduced-motion compliance
 */
(function () {
  "use strict";

  const reducedMotion = () =>
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---------- 1. Shared Sliding Pill Indicator ---------- */
  function attachSlidingPill(container, itemSelector, activeClass = "active") {
    if (!container) return null;
    if (container.dataset.zcPillReady === "1") return null;
    container.dataset.zcPillReady = "1";
    container.classList.add("zc-pill-host");

    const thumb = document.createElement("span");
    thumb.className = "zc-pill-thumb";
    thumb.setAttribute("aria-hidden", "true");
    container.insertBefore(thumb, container.firstChild);

    let lastActive = null;
    let placedOnce = false;
    let rafId = 0;

    function measure(instant = false) {
      const items = Array.from(container.querySelectorAll(itemSelector));
      const active = items.find((el) => el.classList.contains(activeClass));
      if (!active || container.offsetParent === null || container.getClientRects().length === 0) {
        thumb.style.opacity = "0";
        return;
      }

      const cRect = container.getBoundingClientRect();
      const aRect = active.getBoundingClientRect();
      if (aRect.width === 0 || aRect.height === 0) {
        thumb.style.opacity = "0";
        return;
      }

      const x = aRect.left - cRect.left + container.scrollLeft;
      const y = aRect.top - cRect.top + container.scrollTop;

      if (instant || !placedOnce || reducedMotion()) {
        thumb.style.transition = "none";
      } else {
        thumb.style.transition = "";
      }

      thumb.style.width = `${aRect.width.toFixed(1)}px`;
      thumb.style.height = `${aRect.height.toFixed(1)}px`;
      thumb.style.transform = `translate3d(${x.toFixed(1)}px, ${y.toFixed(1)}px, 0)`;
      thumb.style.opacity = "1";

      if (instant || !placedOnce || reducedMotion()) {
        // Force reflow once before re-enabling transitions so initial paint never slides from (0,0)
        void thumb.offsetWidth;
        thumb.style.transition = "";
      }

      // Compute directional hint for sibling pane transitions
      if (lastActive && lastActive !== active && !reducedMotion()) {
        const oldIdx = items.indexOf(lastActive);
        const newIdx = items.indexOf(active);
        if (oldIdx !== -1 && newIdx !== -1 && oldIdx !== newIdx) {
          container.dispatchEvent(
            new CustomEvent("zc:tabdir", {
              detail: { dir: newIdx > oldIdx ? 1 : -1, index: newIdx },
            })
          );
        }
      }

      lastActive = active;
      placedOnce = true;
    }

    function schedule(instant = false) {
      if (rafId) cancelAnimationFrame(rafId);
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        measure(instant);
      });
    }

    const mo = new MutationObserver(() => schedule(false));
    mo.observe(container, {
      attributes: true,
      subtree: true,
      attributeFilter: ["class", "hidden"],
      childList: true,
    });

    if (typeof ResizeObserver === "function") {
      const ro = new ResizeObserver(() => schedule(true));
      ro.observe(container);
    }

    window.addEventListener("resize", () => schedule(true), { passive: true });
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => schedule(true)).catch(() => {});
    }

    schedule(true);
    return { refresh: schedule };
  }

  /* ---------- 2. Directional Pane Reveal ---------- */
  function attachDirectionalPanes(tabContainer, paneSelector, activeClass = "active") {
    if (!tabContainer) return;
    tabContainer.addEventListener("zc:tabdir", (ev) => {
      if (reducedMotion()) return;
      const dir = ev.detail && ev.detail.dir === -1 ? -1 : 1;
      const cls = dir > 0 ? "zc-enter-right" : "zc-enter-left";
      requestAnimationFrame(() => {
        document.querySelectorAll(paneSelector).forEach((pane) => {
          if (!pane.classList.contains(activeClass)) {
            pane.classList.remove("zc-enter-right", "zc-enter-left");
            return;
          }
          pane.classList.remove("zc-enter-right", "zc-enter-left");
          void pane.offsetWidth;
          pane.classList.add(cls);
          window.setTimeout(() => pane.classList.remove(cls), 360);
        });
      });
    });
  }

  /* ---------- 3. Gliding Hover Highlight for Sidebar Profile List ---------- */
  function attachProfileListHover() {
    const list = document.getElementById("profileList");
    if (!list || list.dataset.zcHoverReady === "1") return;
    list.dataset.zcHoverReady = "1";
    list.classList.add("zc-hover-host");

    const ghost = document.createElement("span");
    ghost.className = "zc-hover-ghost";
    ghost.setAttribute("aria-hidden", "true");
    list.insertBefore(ghost, list.firstChild);

    let hoveredRow = null;
    let visible = false;

    function moveTo(row, instant = false) {
      if (!row || !list.contains(row)) {
        ghost.style.opacity = "0";
        visible = false;
        return;
      }
      const lRect = list.getBoundingClientRect();
      const rRect = row.getBoundingClientRect();
      const top = rRect.top - lRect.top + list.scrollTop;
      const left = rRect.left - lRect.left + list.scrollLeft;

      if (instant || !visible || reducedMotion()) {
        ghost.style.transition = "opacity 0.16s ease";
      } else {
        ghost.style.transition = "";
      }

      ghost.style.width = `${rRect.width.toFixed(1)}px`;
      ghost.style.height = `${rRect.height.toFixed(1)}px`;
      ghost.style.transform = `translate3d(${left.toFixed(1)}px, ${top.toFixed(1)}px, 0)`;
      ghost.style.opacity = "1";

      if (instant || !visible || reducedMotion()) {
        void ghost.offsetWidth;
        ghost.style.transition = "";
      }
      visible = true;
    }

    function ensureGhostAttached() {
      if (!ghost.parentNode) {
        list.insertBefore(ghost, list.firstChild);
      }
    }

    list.addEventListener("pointermove", (ev) => {
      ensureGhostAttached();
      const row = ev.target.closest(".profile-item");
      if (!row || !list.contains(row)) {
        if (hoveredRow) {
          hoveredRow = null;
          ghost.style.opacity = "0";
          visible = false;
        }
        return;
      }
      if (row !== hoveredRow) {
        hoveredRow = row;
        moveTo(row, !visible);
      }
    });

    list.addEventListener("pointerleave", () => {
      hoveredRow = null;
      ghost.style.opacity = "0";
      visible = false;
    });

    list.addEventListener(
      "scroll",
      () => {
        if (hoveredRow && list.contains(hoveredRow)) {
          moveTo(hoveredRow, true);
        }
      },
      { passive: true }
    );

    const mo = new MutationObserver(() => {
      ensureGhostAttached();
      if (hoveredRow && !list.contains(hoveredRow)) {
        hoveredRow = null;
        ghost.style.opacity = "0";
        visible = false;
      }
    });
    mo.observe(list, { childList: true });
  }

  /* ---------- 4. Seed Roll Micro-Interaction ---------- */
  function attachSeedRoll() {
    const btn = document.getElementById("seedRandomBtn");
    const input = document.getElementById("seed");
    if (!btn || btn.dataset.zcSeedReady === "1") return;
    btn.dataset.zcSeedReady = "1";

    btn.addEventListener("click", () => {
      if (reducedMotion()) return;
      btn.classList.remove("zc-dice-spin");
      void btn.offsetWidth;
      btn.classList.add("zc-dice-spin");
      window.setTimeout(() => btn.classList.remove("zc-dice-spin"), 480);

      if (input) {
        input.classList.remove("zc-value-flash");
        void input.offsetWidth;
        input.classList.add("zc-value-flash");
        window.setTimeout(() => input.classList.remove("zc-value-flash"), 420);
      }
    });
  }

  /* ---------- 5. In-place Button Confirmation (stable width) ---------- */
  function attachButtonFeedback(id, confirmText, durationMs = 1400) {
    const btn = document.getElementById(id);
    if (!btn || btn.dataset.zcFbReady === "1") return;
    btn.dataset.zcFbReady = "1";
    let timer = 0;

    btn.addEventListener("click", () => {
      if (btn.disabled) return;
      if (timer) clearTimeout(timer);

      const originalWidth = btn.getBoundingClientRect().width;
      const originalHtml = btn.dataset.zcOrigHtml || btn.innerHTML;
      btn.dataset.zcOrigHtml = originalHtml;

      if (originalWidth > 0) {
        btn.style.minWidth = `${Math.ceil(originalWidth)}px`;
      }
      btn.classList.add("zc-confirmed");
      if (confirmText) {
        btn.textContent = confirmText;
      }

      timer = window.setTimeout(() => {
        btn.classList.remove("zc-confirmed");
        if (confirmText && btn.dataset.zcOrigHtml) {
          btn.innerHTML = btn.dataset.zcOrigHtml;
        }
        btn.style.minWidth = "";
        timer = 0;
      }, durationMs);
    });
  }

  /* ---------- 6. Live 2FA TOTP Progress Bar, SVG Ring & Code Roll ---------- */
  function attachTotpEnhancer() {
    const box = document.getElementById("totpLiveBox");
    const codeEl = document.getElementById("totpCodeValue");
    const countEl = document.getElementById("totpCountdown");
    const fill = document.getElementById("totpProgressFill");
    const arc = document.getElementById("totpRingArc");
    if (!box || !codeEl || !countEl) return;

    const RING_CIRCUMFERENCE = 94.25; // 2 * pi * 15
    let lastCode = "";

    function syncProgress() {
      const m = String(countEl.textContent || "").match(/(\d+)/);
      const secs = m ? Math.max(0, Math.min(30, parseInt(m[1], 10))) : 30;
      const ratio = secs / 30;
      const pct = ratio * 100;
      if (fill) {
        fill.style.width = `${pct.toFixed(1)}%`;
      }
      if (arc) {
        arc.style.strokeDashoffset = `${(RING_CIRCUMFERENCE * (1 - ratio)).toFixed(2)}`;
      }
      box.classList.toggle("is-warn", secs <= 8 && secs > 4);
      box.classList.toggle("is-urgent", secs <= 4);

      const currentCode = (codeEl.textContent || "").trim();
      if (lastCode && currentCode && currentCode !== lastCode && currentCode !== "--- ---") {
        if (!reducedMotion()) {
          codeEl.classList.remove("zc-code-roll");
          void codeEl.offsetWidth;
          codeEl.classList.add("zc-code-roll");
          window.setTimeout(() => codeEl.classList.remove("zc-code-roll"), 380);
        }
      }
      if (currentCode && currentCode !== "--- ---") {
        lastCode = currentCode;
      }
    }

    const mo = new MutationObserver(syncProgress);
    mo.observe(countEl, { childList: true, characterData: true, subtree: true });
    mo.observe(codeEl, { childList: true, characterData: true, subtree: true });
    syncProgress();
  }

  /* ---------- 6b. Reactive Toolbar Identity Hero & Virtual Device Spec Card ---------- */
  function attachIdentityAndDeviceMirror() {
    const avatar = document.getElementById("zcProfileAvatar");
    const titleEl = document.getElementById("profileTitle");
    const chipsEl = document.getElementById("zcMetaChips");
    const seedEl = document.getElementById("seed");
    const kernelEl = document.getElementById("kernel");
    const tzEl = document.getElementById("timezone");
    const localeEl = document.getElementById("locale");
    const screenEl = document.getElementById("screen");
    const cpuEl = document.getElementById("hardwareConcurrency");
    const memEl = document.getElementById("deviceMemory");
    const statusSel = document.getElementById("accountStatus");
    const totpBox = document.getElementById("totpLiveBox");
    const deviceCard = document.getElementById("zcDeviceCard");
    const listEl = document.getElementById("profileList");

    const KERNEL_SHORT = {
      cloak: "CloakBrowser",
      camoufox: "Camoufox",
      chrome: "Google Chrome",
    };
    const STATUS_MAP = {
      normal: { label: "账号正常", cls: "is-accent" },
      verify: { label: "待验证", cls: "is-warn" },
      limited: { label: "受限", cls: "is-warn" },
      banned: { label: "已封禁", cls: "is-bad" },
    };

    let lastTitle = "";
    let lastSeed = "";

    function activeProfileColor() {
      const activeDot = document.querySelector("#profileList .profile-item.active .pcolor");
      if (activeDot && activeDot.style && activeDot.style.background) {
        return activeDot.style.background;
      }
      const activeSwatch = document.querySelector("#colorPicker .swatch.active");
      if (activeSwatch && activeSwatch.style && activeSwatch.style.background) {
        return activeSwatch.style.background;
      }
      return "#138271";
    }

    function sync(pulseDevice = false) {
      const title = (titleEl && titleEl.textContent || "Z").trim();
      const color = activeProfileColor();
      if (avatar) {
        const ch = title && title !== "未选择档案" ? title.slice(0, 1).toUpperCase() : "Z";
        avatar.textContent = ch;
        avatar.style.setProperty("--zc-avatar-color", color);
        if (lastTitle && lastTitle !== title && !reducedMotion()) {
          avatar.classList.remove("zc-avatar-pop");
          void avatar.offsetWidth;
          avatar.classList.add("zc-avatar-pop");
          window.setTimeout(() => avatar.classList.remove("zc-avatar-pop"), 260);
        }
      }
      lastTitle = title;

      const kernelVal = kernelEl ? kernelEl.value : "cloak";
      const kernelLabel = KERNEL_SHORT[kernelVal] || kernelVal;
      const seedVal = seedEl && seedEl.value ? seedEl.value : "-----";

      if (chipsEl) {
        if (!title || title === "未选择档案") {
          chipsEl.innerHTML = "";
        } else {
          const chips = [
            `<span class="zc-chip">${kernelLabel}</span>`,
            `<span class="zc-chip">SEED #${seedVal}</span>`,
          ];
          const st = statusSel ? STATUS_MAP[statusSel.value] : null;
          if (st) {
            chips.push(`<span class="zc-chip ${st.cls}">${st.label}</span>`);
          }
          if (totpBox && !totpBox.hidden) {
            chips.push(`<span class="zc-chip is-accent">2FA 已启用</span>`);
          }
          chipsEl.innerHTML = chips.join("");
        }
      }

      const dKernel = document.getElementById("zcDevKernel");
      const dSeed = document.getElementById("zcDevSeed");
      const dScreen = document.getElementById("zcDevScreen");
      const dCpu = document.getElementById("zcDevCpu");
      const dMem = document.getElementById("zcDevMem");
      const dRegion = document.getElementById("zcDevRegion");

      if (dKernel) dKernel.textContent = kernelLabel;
      if (dSeed) dSeed.textContent = seedVal;
      if (dScreen && screenEl) dScreen.textContent = String(screenEl.value || "").replace("x", " × ");
      if (dCpu && cpuEl) dCpu.textContent = `${cpuEl.value || 8} 核`;
      if (dMem && memEl) dMem.textContent = `${memEl.value || 16} GB`;
      if (dRegion && localeEl && tzEl) {
        dRegion.textContent = `${localeEl.value || "zh-CN"} · ${tzEl.value || "Asia/Shanghai"}`;
      }

      if (deviceCard && !reducedMotion() && (pulseDevice || (lastSeed && lastSeed !== seedVal))) {
        deviceCard.classList.remove("zc-spec-pulse");
        void deviceCard.offsetWidth;
        deviceCard.classList.add("zc-spec-pulse");
        window.setTimeout(() => deviceCard.classList.remove("zc-spec-pulse"), 480);
      }
      lastSeed = seedVal;
    }

    [seedEl, kernelEl, tzEl, localeEl, screenEl, cpuEl, memEl, statusSel].forEach((el) => {
      if (!el) return;
      el.addEventListener("input", () => sync(false));
      el.addEventListener("change", () => sync(true));
    });

    const randBtn = document.getElementById("seedRandomBtn");
    if (randBtn) {
      randBtn.addEventListener("click", () => window.setTimeout(() => sync(true), 30));
    }

    if (titleEl) {
      new MutationObserver(() => sync(false)).observe(titleEl, {
        childList: true,
        characterData: true,
        subtree: true,
      });
    }
    if (totpBox) {
      new MutationObserver(() => sync(false)).observe(totpBox, {
        attributes: true,
        attributeFilter: ["hidden"],
      });
    }
    if (listEl) {
      new MutationObserver(() => window.setTimeout(() => sync(false), 30)).observe(listEl, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["class"],
      });
    }
    const picker = document.getElementById("colorPicker");
    if (picker) {
      picker.addEventListener("click", () => window.setTimeout(() => sync(false), 20));
    }

    window.setTimeout(() => sync(false), 120);
    window.setTimeout(() => sync(false), 500);
  }

  /* ---------- 7. Smooth Workspace Shell & Settings Modal Reveal ---------- */
  function attachModalAndMenuSync(pillControllers) {
    const refreshAll = () => {
      pillControllers.forEach((ctrl) => ctrl && ctrl.refresh(true));
    };

    const settingsModal = document.getElementById("settingsModal");
    if (settingsModal) {
      const mo = new MutationObserver(() => {
        if (!settingsModal.hidden) {
          refreshAll();
          window.setTimeout(refreshAll, 60);
        }
      });
      mo.observe(settingsModal, { attributes: true, attributeFilter: ["hidden"] });
    }

    const wsShell = document.getElementById("workspaceShell");
    if (wsShell) {
      const mo = new MutationObserver(() => {
        if (!wsShell.hidden) {
          wsShell.classList.remove("zc-shell-in");
          if (!reducedMotion()) {
            void wsShell.offsetWidth;
            wsShell.classList.add("zc-shell-in");
            window.setTimeout(() => wsShell.classList.remove("zc-shell-in"), 340);
          }
          refreshAll();
          window.setTimeout(refreshAll, 80);
        }
      });
      mo.observe(wsShell, { attributes: true, attributeFilter: ["hidden"] });
    }

    const appShell = document.querySelector(".app");
    if (appShell) {
      const mo = new MutationObserver(() => {
        if (!appShell.hidden) {
          appShell.classList.remove("zc-shell-in");
          if (!reducedMotion()) {
            void appShell.offsetWidth;
            appShell.classList.add("zc-shell-in");
            window.setTimeout(() => appShell.classList.remove("zc-shell-in"), 340);
          }
          refreshAll();
          window.setTimeout(refreshAll, 80);
        }
      });
      mo.observe(appShell, { attributes: true, attributeFilter: ["hidden"] });
    }

    // Re-measure pills whenever UI style or theme changes
    const rootMo = new MutationObserver(() => {
      window.setTimeout(refreshAll, 40);
    });
    rootMo.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-ui-style", "data-theme"],
    });
  }

  /* ---------- Init ---------- */
  function init() {
    const profileTabs = document.querySelector(".panel .tabs");
    const modeNav = document.querySelector(".mode-nav");
    const settingsTabs = document.querySelector(".settings-tabs");
    const wsSubtabs = document.querySelector(".ws-subtabs");

    const ctrls = [
      attachSlidingPill(profileTabs, ".tab"),
      attachSlidingPill(modeNav, ".mode-btn"),
      attachSlidingPill(settingsTabs, ".settings-tab"),
      attachSlidingPill(wsSubtabs, ".ws-subtab"),
    ];

    attachDirectionalPanes(profileTabs, "#profileForm .view");
    attachDirectionalPanes(settingsTabs, "#settingsModal .settings-pane");
    attachDirectionalPanes(wsSubtabs, "#workspaceShell .ws-view");

    attachProfileListHover();
    attachSeedRoll();
    attachButtonFeedback("totpCopyBtn", "已复制 ✓", 1400);
    attachButtonFeedback("saveBtn", null, 950);
    attachTotpEnhancer();
    attachIdentityAndDeviceMirror();
    attachModalAndMenuSync(ctrls);

    // Expose tiny helper for debugging or manual pill refreshes
    window.__zencloakMotion = {
      refreshPills: () => ctrls.forEach((c) => c && c.refresh(true)),
    };
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

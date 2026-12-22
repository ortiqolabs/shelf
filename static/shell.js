/* Shared shell: toasts, download notifications and D-pad spatial navigation. */
(() => {
  "use strict";

  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  function stack() {
    let node = document.getElementById("toast-stack");
    if (!node) {
      node = document.createElement("div");
      node.id = "toast-stack";
      node.className = "toast-stack";
      node.setAttribute("aria-live", "polite");
      document.body.appendChild(node);
    }
    return node;
  }

  function toast(message, options = {}) {
    const node = document.createElement("div");
    node.className = "toast";
    node.dataset.tone = options.tone || "info";
    const text = document.createElement("span");
    text.className = "toast-text";
    text.textContent = message;
    node.appendChild(text);
    if (typeof options.progress === "number") {
      const bar = document.createElement("div");
      bar.className = "toast-bar";
      const fill = document.createElement("i");
      fill.style.width = `${Math.max(0, Math.min(100, options.progress))}%`;
      bar.appendChild(fill);
      node.appendChild(bar);
      node._fill = fill;
    }
    stack().appendChild(node);
    const ttl = typeof options.ttl === "number" ? options.ttl : 4200;
    const timer = ttl > 0 ? window.setTimeout(() => node.remove(), ttl) : null;
    return {
      node,
      update(nextMessage, progress) {
        text.textContent = nextMessage;
        if (node._fill && typeof progress === "number") {
          node._fill.style.width = `${Math.max(0, Math.min(100, progress))}%`;
        }
      },
      close() {
        if (timer) window.clearTimeout(timer);
        node.remove();
      },
    };
  }

  function formatBytes(n) {
    const value = Number(n);
    if (!Number.isFinite(value) || value <= 0) return "0 B";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = value;
    let i = 0;
    while (size >= 1024 && i < units.length - 1) { size /= 1024; i += 1; }
    return `${size < 10 && i > 0 ? size.toFixed(1) : Math.round(size)} ${units[i]}`;
  }

  function notify(title, body) {
    try {
      if ("Notification" in window && Notification.permission === "granted") {
        new Notification(title, { body, icon: "/icon-192.png", tag: "shelf-download" });
      }
    } catch { /* notification unavailable */ }
  }

  function enableNotifications() {
    if (!("Notification" in window)) return Promise.resolve("unsupported");
    if (Notification.permission === "granted") return Promise.resolve("granted");
    try {
      const result = Notification.requestPermission();
      if (result && typeof result.then === "function") return result.catch(() => Notification.permission);
      return new Promise((resolve) => {
        Notification.requestPermission((permission) => resolve(permission || Notification.permission));
      });
    } catch {
      return Promise.resolve(Notification.permission || "denied");
    }
  }

  /* Watch downloads over SSE and announce starts, milestones and completions. */
  function watchDownloads() {
    const known = new Map();
    const toasts = new Map();
    const milestones = new Map();
    let first = true;
    let source = null;

    function handle(state) {
      const items = Array.isArray(state && state.items) ? state.items : [];
      const present = new Set();
      for (const item of items) {
        const gid = item.gid;
        if (!gid) continue;
        present.add(gid);
        const prev = known.get(gid);
        const name = item.name || "Download";
        if (!prev) {
          // On the first snapshot only announce work that is still running.
          if (!first && item.bucket !== "done") {
            const t = toast(`Download started · ${name}`, { progress: item.percent || 0, ttl: 0 });
            toasts.set(gid, t);
            notify("Download started", name);
          }
        } else if (item.bucket !== prev.bucket) {
          if (item.bucket === "done") {
            const t = toasts.get(gid);
            if (t) {
              t.update(`Download complete · ${name}`, 100);
              window.setTimeout(() => t.close(), 5000);
              toasts.delete(gid);
            } else {
              toast(`Download complete · ${name}`, { tone: "ok", ttl: 6000 });
            }
            notify("Download complete", name);
          } else if (item.bucket === "failed") {
            const t = toasts.get(gid);
            if (t) {
              t.update(`Download failed · ${name}`, item.percent || 0);
              window.setTimeout(() => t.close(), 5000);
              toasts.delete(gid);
            } else {
              toast(`Download failed · ${name}`, { tone: "bad", ttl: 6000 });
            }
          }
        }
        if (item.bucket === "active") {
          const t = toasts.get(gid);
          if (t) {
            t.update(
              `Downloading · ${name} · ${(item.percent || 0).toFixed(0)}%${item.down ? ` · ${formatBytes(item.down)}/s` : ""}`,
              item.percent || 0
            );
          }
          const seen = milestones.get(gid) || 0;
          for (const mark of [25, 50, 75]) {
            if (seen < mark && (item.percent || 0) >= mark) {
              milestones.set(gid, mark);
              if (Notification.permission === "granted") {
                notify(`Download ${mark}%`, `${name} · ${(item.percent || 0).toFixed(0)}%`);
              }
            }
          }
        }
        known.set(gid, item);
      }
      for (const gid of [...known.keys()]) {
        if (!present.has(gid)) {
          known.delete(gid);
          milestones.delete(gid);
          const t = toasts.get(gid);
          if (t) { t.close(); toasts.delete(gid); }
        }
      }
      first = false;
    }

    if (typeof EventSource === "function") {
      try {
        source = new EventSource("/api/events");
        source.onmessage = (event) => {
          try { handle(JSON.parse(event.data)); } catch { /* ignore malformed */ }
        };
      } catch { source = null; }
    }
    return { close() { if (source) source.close(); } };
  }

  /* ---------- D-pad / arrow-key spatial navigation ---------- */

  const FOCUSABLE = [
    "a[href]",
    "button:not([disabled])",
    "input:not([disabled]):not([type='hidden'])",
    "select:not([disabled])",
    "[tabindex]:not([tabindex='-1'])",
  ].join(",");

  function visible(el) {
    if (!el || el.closest("[hidden]")) return false;
    if (el.closest("[inert]")) return false;
    const rect = el.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return false;
    const style = getComputedStyle(el);
    return style.visibility !== "hidden" && style.display !== "none";
  }

  function activeScope() {
    const dialog = document.querySelector("dialog[open]");
    if (dialog) return dialog;
    for (const id of ["vlc-layer", "detail-layer", "profile-gate"]) {
      const layer = document.getElementById(id);
      if (layer && !layer.hidden) return layer;
    }
    return document;
  }

  function moveFocus(event) {
    const key = event.key;
    const dirs = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    const dir = dirs[key];
    if (!dir) return;
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const player = document.getElementById("player");
    if (player && !player.hidden) return;
    const target = event.target;
    if (target && typeof target.closest === "function") {
      if (target.closest("select, textarea")) return;
      if (target.closest("input")) {
        const type = (target.getAttribute("type") || "").toLowerCase();
        if (!(type === "search" && (key === "ArrowDown" || key === "ArrowUp"))) return;
      }
    }
    const scope = activeScope();
    const nodes = [...scope.querySelectorAll(FOCUSABLE)].filter(visible);
    if (!nodes.length) return;
    let current = document.activeElement;
    if (!current || !nodes.includes(current)) {
      if (key === "ArrowDown" || key === "ArrowRight") {
        event.preventDefault();
        nodes[0].focus();
        nodes[0].scrollIntoView({ block: "nearest", behavior: reduceMotion.matches ? "auto" : "smooth" });
      }
      return;
    }
    const from = current.getBoundingClientRect();
    const fx = from.left + from.width / 2;
    const fy = from.top + from.height / 2;
    let best = null;
    let bestScore = Infinity;
    for (const node of nodes) {
      if (node === current) continue;
      const rect = node.getBoundingClientRect();
      const nx = rect.left + rect.width / 2;
      const ny = rect.top + rect.height / 2;
      const dx = nx - fx;
      const dy = ny - fy;
      const along = dx * dir[0] + dy * dir[1];
      if (along <= 4) continue;
      const across = Math.abs(dx * dir[1]) + Math.abs(dy * dir[0]);
      // keep vertical movement inside the same visual column when possible
      const score = along + across * 2.2;
      if (score < bestScore) {
        bestScore = score;
        best = node;
      }
    }
    if (!best) return;
    event.preventDefault();
    best.focus({ preventScroll: true });
    best.scrollIntoView({ block: "nearest", inline: "nearest", behavior: reduceMotion.matches ? "auto" : "smooth" });
  }

  document.addEventListener("keydown", moveFocus);

  function initProfileChip() {
    const link = document.querySelector("[data-shell-profile]");
    if (!link) return;
    let saved = "";
    try { saved = localStorage.getItem("shelf.profile") || ""; } catch { saved = ""; }
    if (!saved) return;
    fetch("/api/profiles", { headers: { Accept: "application/json" } })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        const profile = data && Array.isArray(data.profiles)
          ? data.profiles.find((entry) => entry.id === saved) : null;
        if (!profile) return;
        const img = document.getElementById("shell-avatar");
        const name = document.getElementById("shell-name");
        if (img) img.src = `/api/avatar/${encodeURIComponent(profile.avatar)}.svg`;
        if (name) name.textContent = profile.name;
      })
      .catch(() => {});
  }

  function initNotificationButtons() {
    for (const button of document.querySelectorAll("[data-enable-notifications]")) {
      const statusNode = document.getElementById("notify-status");
      const setStatus = (message) => {
        if (statusNode) statusNode.textContent = message || "";
      };
      const sync = () => {
        if (!("Notification" in window)) {
          button.textContent = "Notifications not supported";
          button.disabled = true;
          return;
        }
        if (Notification.permission === "granted") {
          button.textContent = "Notifications allowed";
          button.disabled = true;
        } else {
          // default or denied: keep it clickable so it can prompt again
          button.textContent = "Allow notifications";
          button.disabled = false;
        }
      };
      sync();
      button.addEventListener("click", () => {
        button.disabled = true;
        enableNotifications().then((permission) => {
          sync();
          if (permission === "granted") {
            setStatus("Notifications allowed on this device.");
            toast("Notifications allowed", { tone: "ok" });
          } else if (permission === "unsupported") {
            setStatus("This browser does not support notifications.");
          } else {
            const message = window.isSecureContext === false
              ? "Allow notifications for this site in browser settings, or open Shelf over HTTPS."
              : "Allow notifications for this site in your browser settings, then click Allow notifications again.";
            setStatus(message);
            toast(message, { ttl: 6000 });
          }
        }).catch(() => {
          sync();
          setStatus("Could not prompt for notification permission.");
        });
      });
    }
  }

  function initNetworkBadge() {
    if (!document.getElementById("rail-status")) return;
    const update = () => {
      const status = document.getElementById("rail-status");
      const label = document.getElementById("rail-status-text");
      if (!status || !label) return;
      const ok = navigator.onLine !== false;
      status.dataset.state = ok ? "ok" : "bad";
      label.textContent = ok ? "Connected" : "Offline";
    };
    window.addEventListener("online", update);
    window.addEventListener("offline", update);
  }

  window.ShelfUI = { toast, notify, enableNotifications, watchDownloads, formatBytes };
  initProfileChip();
  initNotificationButtons();
  initNetworkBadge();
})();

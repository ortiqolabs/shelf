(() => {
  "use strict";

  const form = document.getElementById("settings-form");
  const statusEl = document.getElementById("status");
  const updateStatus = document.getElementById("update-status");
  const saveButton = form.querySelector('button[type="submit"]');
  const checkButton = document.getElementById("update-check");
  const applyButton = document.getElementById("update-apply");
  const autoInput = document.getElementById("autoUpdate");

  function say(message, tone = "") {
    statusEl.textContent = message;
    statusEl.dataset.tone = tone;
  }

  function sayUpdate(message, tone = "") {
    updateStatus.textContent = message;
    updateStatus.dataset.tone = tone;
  }

  function setConnection(ok) {
    const rail = document.getElementById("rail-status");
    const railText = document.getElementById("rail-status-text");
    const head = document.getElementById("conn-status");
    const headText = document.getElementById("conn-text");
    if (rail) rail.dataset.state = ok ? "ok" : "bad";
    if (railText) railText.textContent = ok ? "Connected" : "Server offline";
    if (head) head.dataset.state = ok ? "ok" : "bad";
    if (headText) headText.textContent = ok ? "Connected" : "Offline";
  }

  function selectedPlayer() {
    const checked = form.querySelector('input[name="player"]:checked');
    return checked ? checked.value : "vlc";
  }

  function fill(settings) {
    document.getElementById("downloadDir").value = settings.downloadDir || "";
    document.getElementById("maxConcurrent").value = settings.maxConcurrent ?? 4;
    document.getElementById("maxDownloadLimit").value = settings.maxDownloadLimit || "0";
    document.getElementById("serverUrl").value = settings.serverUrl || "";
    autoInput.checked = settings.autoUpdate !== false;
    for (const radio of form.querySelectorAll('input[name="player"]')) {
      radio.checked = radio.value === (settings.player || "vlc");
    }
    document.getElementById("version").textContent = `Shelf ${settings.version || ""}`.trim();
    document.getElementById("configPath").textContent = settings.configPath
      ? `aria2 configuration: ${settings.configPath}`
      : "";
  }

  function readForm() {
    return {
      downloadDir: document.getElementById("downloadDir").value.trim(),
      maxConcurrent: Number(document.getElementById("maxConcurrent").value),
      maxDownloadLimit: document.getElementById("maxDownloadLimit").value.trim() || "0",
      serverUrl: document.getElementById("serverUrl").value.trim(),
      player: selectedPlayer(),
      autoUpdate: Boolean(autoInput.checked),
    };
  }

  function markInvalid(id, invalid) {
    const input = document.getElementById(id);
    if (input) input.setAttribute("aria-invalid", invalid ? "true" : "false");
  }

  async function checkHealth() {
    try {
      const response = await fetch("/api/health", { cache: "no-store" });
      setConnection(response.ok);
    } catch {
      setConnection(false);
    }
  }

  async function checkUpdates(force) {
    checkButton.disabled = true;
    sayUpdate(force ? "Checking GitHub…" : "");
    try {
      const response = await fetch(`/api/update/check${force ? "?force=true" : ""}`, { cache: "no-store" });
      const data = await response.json();
      if (data.error) {
        sayUpdate(data.error, "error");
        applyButton.hidden = true;
        return;
      }
      if (data.available) {
        sayUpdate(`Update available: ${data.latest} (you have ${data.current})`, "ok");
        applyButton.hidden = false;
        document.getElementById("update-detail").textContent = `Latest release on GitHub: ${data.latest}`;
      } else {
        sayUpdate(`Up to date (${data.current})`, "ok");
        applyButton.hidden = true;
        document.getElementById("update-detail").textContent = "You are running the latest release.";
      }
    } catch {
      sayUpdate("Could not check for updates", "error");
    } finally {
      checkButton.disabled = false;
    }
  }

  checkButton.addEventListener("click", () => checkUpdates(true));
  applyButton.addEventListener("click", async () => {
    applyButton.disabled = true;
    sayUpdate("Updating…");
    try {
      const response = await fetch("/api/update/apply", { method: "POST" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) {
        sayUpdate(data.detail || data.error || "Update failed", "error");
        applyButton.disabled = false;
        return;
      }
      sayUpdate(data.updated ? "Updated — restarting Shelf…" : "Already up to date.", "ok");
      applyButton.hidden = true;
      if (data.updated) window.setTimeout(() => window.location.reload(), 4000);
    } catch {
      sayUpdate("Update request failed", "error");
      applyButton.disabled = false;
    }
  });

  fetch("/api/settings", { headers: { Accept: "application/json" } })
    .then((response) => {
      if (!response.ok) throw new Error("Could not load settings");
      return response.json();
    })
    .then((settings) => {
      fill(settings);
      setConnection(true);
      checkUpdates(false);
    })
    .catch((error) => say(error.message, "error"));

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    ["downloadDir", "maxConcurrent", "maxDownloadLimit", "serverUrl"].forEach((id) => markInvalid(id, false));
    saveButton.disabled = true;
    say("Saving");
    try {
      const response = await fetch("/api/settings", {
        method: "PUT",
        headers: { "content-type": "application/json" },
        body: JSON.stringify(readForm()),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        if (body.field) markInvalid(body.field, true);
        say(body.detail || "Could not save the settings", "error");
        return;
      }
      fill(body);
      say("Saved", "ok");
      setConnection(true);
    } catch {
      say("Cannot reach the server", "error");
      setConnection(false);
    } finally {
      saveButton.disabled = false;
    }
  });

  checkHealth();
  window.setInterval(checkHealth, 30000);
})();

const state = {
  filter: "all",
  videos: [],
  editingVideoId: null,
  settingsLoaded: false,
  autostart: null,
};

const el = (id) => document.getElementById(id);

function showToast(message, isError = false) {
  const toast = el("toast");
  toast.textContent = message;
  toast.className = isError ? "toast error" : "toast";
  setTimeout(() => {
    toast.classList.add("hidden");
  }, 4500);
}

async function api(path, options = {}) {
  const resp = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await resp.json().catch(() => ({}));
  if (!resp.ok) {
    throw new Error(data.detail || `Request failed (${resp.status})`);
  }
  return data;
}

function formatBytes(bytes) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  let idx = 0;
  let val = bytes;
  while (val >= 1024 && idx < units.length - 1) {
    val /= 1024;
    idx += 1;
  }
  return `${val.toFixed(1)} ${units[idx]}`;
}

function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text || "";
  return div.innerHTML;
}

function renderStats(data) {
  const { counts, worker } = data;
  el("statTotal").textContent = counts.total ?? 0;
  el("statPending").textContent = (counts.queued ?? 0) + (counts.ready ?? 0);
  el("statPublished24h").textContent = worker.local_published_24h ?? 0;
  el("statSafeRemaining").textContent = `${worker.remaining_safe_today} / ${worker.safe_daily_cap}`;

  if (worker.meta_quota_total !== null && worker.meta_quota_total !== undefined) {
    el("statMetaQuota").textContent = `Meta 24h quota: ${worker.meta_quota_usage} / ${worker.meta_quota_total}`;
  } else {
    el("statMetaQuota").textContent = "Meta quota: click 'Test Meta Connection'";
  }

  const badge = el("workerBadge");
  const badgeMap = {
    idle: ["Paused / Idle", "badge-idle"],
    generating: ["Generating Caption", "badge-generating"],
    waiting_delay: ["Cooldown Active", "badge-waiting_delay"],
    limit_reached: ["Daily Safe Cap Reached", "badge-limit_reached"],
    uploading: ["Uploading Reel", "badge-uploading"],
    error: ["Attention Needed", "badge-error"],
  };
  const [label, cls] = badgeMap[worker.state] || [worker.state, "badge-idle"];
  badge.textContent = worker.auto_run && worker.state === "idle" ? "Auto-Upload Active" : label;
  badge.className = `badge ${worker.auto_run && worker.state === "idle" ? "badge-published" : cls}`;

  el("workerStatusBanner").textContent = worker.status_message;

  const toggleBtn = el("toggleAutoBtn");
  toggleBtn.textContent = worker.auto_run ? "Pause Auto-Upload" : "Start Auto-Upload";
  toggleBtn.dataset.running = worker.auto_run ? "true" : "false";
}

function renderConfig(cfg) {
  const geminiBadge = el("geminiKeyBadge");
  geminiBadge.textContent = cfg.has_gemini_key ? "Saved" : "Missing";
  geminiBadge.className = `key-status ${cfg.has_gemini_key ? "saved" : "missing"}`;

  const igBadge = el("igTokenBadge");
  igBadge.textContent = cfg.has_ig_token ? "Saved" : "Missing";
  igBadge.className = `key-status ${cfg.has_ig_token ? "saved" : "missing"}`;

  if (state.settingsLoaded) return;
  el("folderPath").value = cfg.folder_path || "";
  el("includeSubfolders").checked = Boolean(cfg.include_subfolders);
  el("geminiModel").value = cfg.gemini_model || "gemini-3.5-flash-lite";
  el("igUserId").value = cfg.ig_user_id || "";
  el("maxUploads24h").value = cfg.max_uploads_per_24h ?? 9;
  el("delayMinutes").value = cfg.delay_minutes ?? 25;
  el("hashtagCount").value = cfg.hashtag_count ?? 8;
  el("nicheHint").value = cfg.niche_hint || "";
  el("captionTone").value = cfg.caption_tone || "engaging, concise, creator-friendly";
  el("shareToFeed").checked = Boolean(cfg.share_to_feed);
  state.settingsLoaded = true;
}

function renderVideos(videos) {
  state.videos = videos;
  const filtered = videos.filter((v) => {
    if (state.filter === "pending") return ["queued", "generating", "ready", "uploading"].includes(v.status);
    if (state.filter === "published") return v.status === "published";
    if (state.filter === "failed") return v.status === "failed";
    return true;
  });

  const container = el("videoList");
  if (!filtered.length) {
    container.innerHTML = '<div class="empty-state">No videos match this filter.</div>';
    return;
  }

  container.innerHTML = filtered
    .map((v) => {
      const captionBlock = v.full_caption
        ? `<div class="video-caption">${escapeHtml(v.full_caption)}</div>`
        : `<div class="video-meta">Caption & hashtags will be generated automatically by Gemini before upload.</div>`;

      const errorBlock = v.error_message
        ? `<div class="video-error">Error: ${escapeHtml(v.error_message)}</div>`
        : "";

      const mediaInfo = v.ig_media_id
        ? ` • IG Media ID: ${escapeHtml(v.ig_media_id)}`
        : "";

      const actions = [];
      actions.push(`<button class="btn btn-secondary btn-sm" onclick="openModal(${v.id})">Preview / Edit</button>`);
      if (v.status !== "published" && v.status !== "uploading") {
        actions.push(`<button class="btn btn-secondary btn-sm" onclick="generateCaption(${v.id})">${v.full_caption ? "Regenerate Caption" : "Generate Caption"}</button>`);
        actions.push(`<button class="btn btn-primary btn-sm" onclick="publishNow(${v.id})">Upload Now</button>`);
      }
      if (v.status === "failed" || v.status === "skipped") {
        actions.push(`<button class="btn btn-secondary btn-sm" onclick="retryVideo(${v.id})">Re-Queue</button>`);
      } else if (v.status === "queued" || v.status === "ready") {
        actions.push(`<button class="btn btn-secondary btn-sm" onclick="skipVideo(${v.id})">Skip</button>`);
      }
      if (v.status !== "uploading") {
        actions.push(`<button class="btn btn-danger btn-sm" onclick="deleteVideo(${v.id})">Remove</button>`);
      }

      return `
        <div class="video-card">
          <div class="video-top">
            <div>
              <div class="video-title">${escapeHtml(v.file_name)}</div>
              <div class="video-meta">${formatBytes(v.file_size)} • ${escapeHtml(v.file_path)}${mediaInfo}</div>
            </div>
            <span class="badge badge-${escapeHtml(v.status)}">${escapeHtml(v.status)}</span>
          </div>
          ${captionBlock}
          ${errorBlock}
          <div class="video-actions">${actions.join("")}</div>
        </div>
      `;
    })
    .join("");
}

function renderLogs(logs) {
  const container = el("logList");
  if (!logs.length) {
    container.innerHTML = '<div class="log-line">No activity yet.</div>';
    return;
  }
  container.innerHTML = logs
    .map((l) => {
      const ts = l.created_at ? l.created_at.slice(11, 19) : "";
      return `<div class="log-line">[${ts}] <span class="lvl-${escapeHtml(l.level)}">${escapeHtml(l.level)}</span> ${escapeHtml(l.message)}</div>`;
    })
    .join("");
}

async function refreshState() {
  try {
    const data = await api("/api/state");
    renderStats(data);
    renderConfig(data.config);
    renderVideos(data.videos);
    renderLogs(data.logs);
  } catch (err) {
    console.error("Failed to refresh state:", err);
  }
}

async function saveSettings() {
  const payload = {
    folder_path: el("folderPath").value.trim(),
    include_subfolders: el("includeSubfolders").checked,
    gemini_api_key: el("geminiApiKey").value.trim(),
    gemini_model: el("geminiModel").value.trim(),
    ig_user_id: el("igUserId").value.trim(),
    ig_access_token: el("igAccessToken").value.trim(),
    max_uploads_per_24h: Number(el("maxUploads24h").value),
    delay_minutes: Number(el("delayMinutes").value),
    hashtag_count: Number(el("hashtagCount").value),
    niche_hint: el("nicheHint").value.trim(),
    caption_tone: el("captionTone").value.trim(),
    share_to_feed: el("shareToFeed").checked,
  };
  await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
  el("geminiApiKey").value = "";
  el("igAccessToken").value = "";
  showToast("Settings saved.");
  await refreshState();
}

window.generateCaption = async (id) => {
  try {
    showToast("Generating caption with Gemini...");
    await api(`/api/videos/${id}/generate`, { method: "POST" });
    showToast("Caption & hashtags generated!");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
    await refreshState();
  }
};

window.publishNow = async (id) => {
  try {
    showToast("Uploading Reel to Instagram (this can take ~30-90s)...");
    await api(`/api/videos/${id}/publish`, {
      method: "POST",
      body: JSON.stringify({ bypass_delay: true }),
    });
    showToast("Reel published to Instagram!");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
    await refreshState();
  }
};

window.retryVideo = async (id) => {
  await api(`/api/videos/${id}/retry`, { method: "POST" });
  await refreshState();
};

window.skipVideo = async (id) => {
  await api(`/api/videos/${id}/skip`, { method: "POST" });
  await refreshState();
};

window.deleteVideo = async (id) => {
  await api(`/api/videos/${id}`, { method: "DELETE" });
  await refreshState();
};

window.openModal = (id) => {
  const video = state.videos.find((v) => v.id === id);
  if (!video) return;
  state.editingVideoId = id;
  el("modalTitle").textContent = video.file_name;
  el("modalVideo").src = `/api/videos/${id}/stream`;
  el("modalCaption").value = video.caption || "";
  el("modalHashtags").value = video.hashtags || "";
  el("modalBackdrop").classList.remove("hidden");
};

function closeModal() {
  el("modalVideo").pause();
  el("modalVideo").removeAttribute("src");
  el("modalBackdrop").classList.add("hidden");
  state.editingVideoId = null;
}

el("closeModalBtn").addEventListener("click", closeModal);
el("saveModalBtn").addEventListener("click", async () => {
  if (!state.editingVideoId) return;
  try {
    await api(`/api/videos/${state.editingVideoId}`, {
      method: "PATCH",
      body: JSON.stringify({
        caption: el("modalCaption").value,
        hashtags: el("modalHashtags").value,
      }),
    });
    closeModal();
    showToast("Caption updated.");
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

el("saveSettingsBtn").addEventListener("click", async () => {
  try {
    await saveSettings();
  } catch (err) {
    showToast(err.message, true);
  }
});

el("scanBtn").addEventListener("click", async () => {
  try {
    const res = await api("/api/scan", {
      method: "POST",
      body: JSON.stringify({
        folder_path: el("folderPath").value.trim(),
        include_subfolders: el("includeSubfolders").checked,
      }),
    });
    const { added, skipped_existing, rejected } = res.scan;
    showToast(`Scan complete: ${added} added, ${skipped_existing} already tracked, ${rejected.length} rejected.`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

el("verifyBtn").addEventListener("click", async () => {
  try {
    await saveSettings();
    const res = await api("/api/verify-instagram", { method: "POST" });
    showToast(`Connected @${res.account.username || res.account.id} — Safe cap: ${res.safe_daily_cap}/day (Meta quota ${res.quota_usage}/${res.quota_total})`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

el("toggleAutoBtn").addEventListener("click", async () => {
  try {
    const isRunning = el("toggleAutoBtn").dataset.running === "true";
    if (!isRunning) {
      await saveSettings();
      await api("/api/worker/start", { method: "POST" });
      showToast("Auto-upload started! Processing one video at a time.");
    } else {
      await api("/api/worker/pause", { method: "POST" });
      showToast("Auto-upload paused.");
    }
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

el("filterTabs").addEventListener("click", (e) => {
  if (!e.target.classList.contains("tab")) return;
  document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
  e.target.classList.add("active");
  state.filter = e.target.dataset.filter;
  renderVideos(state.videos);
});

el("retryFailedBtn").addEventListener("click", async () => {
  try {
    const res = await api("/api/videos/retry-failed", { method: "POST" });
    showToast(`Re-queued ${res.requeued} failed video(s).`);
    await refreshState();
  } catch (err) {
    showToast(err.message, true);
  }
});

el("toggleAutostartBtn").addEventListener("click", async () => {
  try {
    const isEnabled = Boolean(state.autostart && state.autostart.enabled);
    const endpoint = isEnabled ? "/api/autostart/disable" : "/api/autostart/enable";
    const info = await api(endpoint, { method: "POST" });
    renderAutostart(info);
    showToast(
      info.enabled
        ? "Windows Auto-Start enabled."
        : "Windows Auto-Start disabled. It will not launch on future logins."
    );
  } catch (err) {
    showToast(err.message, true);
  }
});

el("stopServerBtn").addEventListener("click", async () => {
  try {
    await api("/api/server/stop", { method: "POST" });
    showToast("Background server is stopping...");
    el("workerBadge").textContent = "Stopped";
    el("workerBadge").className = "badge badge-idle";
    el("workerStatusBanner").textContent =
      "Background server stopped. Run scripts\\setup_autostart.ps1 -Action Start to start it again.";
  } catch (err) {
    showToast(err.message, true);
  }
});

function renderAutostart(info) {
  state.autostart = info;
  const banner = el("autostartBanner");
  const text = el("autostartText");
  const toggleBtn = el("toggleAutostartBtn");

  if (!info || !info.supported) {
    banner.classList.add("hidden");
    return;
  }

  banner.classList.remove("hidden");
  if (!info.installed) {
    banner.classList.add("disabled");
    text.textContent = "Windows Auto-Start task (InstaKgramAutoReels) is not installed.";
    toggleBtn.classList.add("hidden");
    return;
  }

  toggleBtn.classList.remove("hidden");
  if (info.enabled) {
    banner.classList.remove("disabled");
    text.textContent =
      'Reminder: Windows Task Scheduler ("InstaKgramAutoReels") starts this background server automatically whenever you log into Windows.';
    toggleBtn.textContent = "Disable Auto-Start";
  } else {
    banner.classList.add("disabled");
    text.textContent =
      'Windows Auto-Start ("InstaKgramAutoReels") is disabled — it will not start automatically on next login.';
    toggleBtn.textContent = "Enable Auto-Start";
  }
}

async function refreshAutostart() {
  try {
    const info = await api("/api/autostart");
    renderAutostart(info);
  } catch (err) {
    console.error("Failed to fetch autostart status:", err);
  }
}

refreshState();
refreshAutostart();
setInterval(refreshState, 4000);

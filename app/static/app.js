/* CloudPulse Frontend Controller — Zero-build SPA */

const STATE = {
  dashboard: null,
  settings: null,
  currentTab: "dashboard",
  matchStatus: "pending",
  matchSearch: "",
  matchTaskId: "",
  progressPollTimer: null,
  qrPollTimer: null,
  qrUnikey: "",
  bindTargetNeteaseId: "",
  nePlaylistsCache: null,
  amPlaylistsCache: null,
  notifyChannels: [],
};

const SOURCE_LABELS = {
  heartbeat: "心动模式",
  daily_recommend: "每日推荐",
  personal_radar: "私人雷达",
  liked: "我喜欢的音乐",
  playlist: "自选歌单",
};

const MODE_LABELS = {
  replace: "歌单全覆盖",
  incremental: "增量同步",
  append_only: "仅追加去重",
  daily_archive: "每日归档新建",
};

const STATUS_LABELS = {
  success: "成功",
  partial: "部分待审核",
  failed: "失败",
  dry_run: "仅匹配",
  running: "运行中",
  matched: "自动匹配",
  manual: "人工绑定",
  review: "需确认",
  unmatched: "未命中",
  ignored: "已忽略",
};

const TRIGGER_LABELS = {
  manual: "手动同步",
  scheduled: "每日定时",
  batch: "批量同步",
  dry_run: "仅匹配",
};

// ---------- Helpers ----------

function $(sel) {
  return document.querySelector(sel);
}

function $$(sel) {
  return Array.from(document.querySelectorAll(sel));
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function fmtDuration(ms) {
  if (!ms || ms <= 0) return "--:--";
  const s = Math.round(ms / 1000);
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}:${String(rem).padStart(2, "0")}`;
}

function appleSongUrl(songId, storefront = "") {
  const sf = (storefront || STATE.dashboard?.apple?.storefront || "cn").toLowerCase();
  return `https://music.apple.com/${encodeURIComponent(sf)}/song/${encodeURIComponent(String(songId || ""))}`;
}

function fmtTime(iso) {
  if (!iso) return "尚未运行";
  try {
    const d = new Date(iso);
    return d.toLocaleString("zh-CN", {
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

function toast(msg, type = "info") {
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = msg;
  $("#toast-container").appendChild(el);
  setTimeout(() => {
    el.style.opacity = "0";
    setTimeout(() => el.remove(), 220);
  }, 3600);
}

async function api(path, options = {}) {
  const opts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  const resp = await fetch(path, opts);
  if (
    resp.status === 401 &&
    resp.headers.get("X-Auth-Required") === "web-password" &&
    !path.startsWith("/api/auth/")
  ) {
    $("#auth-overlay").classList.remove("hidden");
    throw new Error("需要登录验证");
  }
  const text = await resp.text();
  let data = {};
  try {
    data = text ? JSON.parse(text) : {};
  } catch {
    data = { detail: text };
  }
  if (!resp.ok) {
    throw new Error(data.detail || `请求失败 (${resp.status})`);
  }
  return data;
}

// ---------- Custom Spring Floating Dropdown ----------

const CHEVRON_SVG = `<svg class="cp-select-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>`;
const CHECK_SVG = `<svg class="cp-select-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>`;

function closeAllCustomSelects(except = null) {
  $$(".cp-select.open").forEach((el) => {
    if (el !== except) el.classList.remove("open");
  });
}

function refreshCustomSelect(sel) {
  if (!sel) return;
  const wrap = sel._cpSelectWrap;
  if (!wrap) return;
  const valueEl = wrap.querySelector(".cp-select-value");
  const menuEl = wrap.querySelector(".cp-select-menu");
  const options = Array.from(sel.options);
  const selectedOpt = options.find((o) => o.value === sel.value) || options[0];
  valueEl.textContent = selectedOpt ? selectedOpt.textContent : "";

  menuEl.innerHTML = options
    .map((opt) => {
      const isSel = opt.value === sel.value;
      return `<button type="button" class="cp-select-item ${isSel ? "selected" : ""}" data-val="${escapeHtml(opt.value)}">
        <span>${escapeHtml(opt.textContent)}</span>${CHECK_SVG}
      </button>`;
    })
    .join("");

  menuEl.querySelectorAll(".cp-select-item").forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const nextVal = btn.dataset.val;
      if (sel.value !== nextVal) {
        sel.value = nextVal;
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
      refreshCustomSelect(sel);
      wrap.classList.remove("open");
    });
  });
}

function setCustomSelectVisible(sel, visible) {
  if (!sel) return;
  if (sel._cpSelectWrap) {
    sel._cpSelectWrap.classList.toggle("hidden", !visible);
  } else {
    sel.classList.toggle("hidden", !visible);
  }
}

function enhanceSelect(sel) {
  if (!sel || sel._cpSelectWrap) return;
  const initiallyHidden = sel.classList.contains("hidden");
  sel.classList.remove("hidden");
  sel.classList.add("cp-select-native");

  const wrap = document.createElement("div");
  wrap.className = `cp-select${initiallyHidden ? " hidden" : ""}`;
  if (sel.classList.contains("mb-xs")) {
    wrap.classList.add("mb-xs");
    sel.classList.remove("mb-xs");
  }
  wrap.innerHTML = `
    <button type="button" class="cp-select-trigger" aria-haspopup="listbox">
      <span class="cp-select-value"></span>
      ${CHEVRON_SVG}
    </button>
    <div class="cp-select-menu" role="listbox"></div>
  `;

  sel.parentNode.insertBefore(wrap, sel);
  wrap.appendChild(sel);
  sel._cpSelectWrap = wrap;

  const trigger = wrap.querySelector(".cp-select-trigger");
  trigger.addEventListener("click", (e) => {
    e.stopPropagation();
    const willOpen = !wrap.classList.contains("open");
    closeAllCustomSelects(wrap);
    wrap.classList.toggle("open", willOpen);
  });

  refreshCustomSelect(sel);
}

document.addEventListener("click", () => closeAllCustomSelects());
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeAllCustomSelects();
});

// ---------- Theme Management ----------

const COLOR_MODE_INDEX = { auto: 0, light: 1, dark: 2 };
const SYSTEM_DARK_MQ = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;

function syncFavicon(colorMode) {
  const isDark = colorMode === "dark" || (colorMode === "auto" && Boolean(SYSTEM_DARK_MQ?.matches));
  const variant = isDark ? "on-dark" : "on-light";
  const svgLink = $("#favicon-svg");
  const pngLink = $("#favicon-png");
  if (svgLink) svgLink.href = `/static/icons/cloudpulse-icon-${variant}.svg`;
  if (pngLink) pngLink.href = `/static/icons/cloudpulse-icon-${variant}.png`;
}

if (SYSTEM_DARK_MQ) {
  const onSystemSchemeChange = () => {
    if ((document.documentElement.dataset.colorMode || "auto") === "auto") {
      syncFavicon("auto");
    }
  };
  if (SYSTEM_DARK_MQ.addEventListener) {
    SYSTEM_DARK_MQ.addEventListener("change", onSystemSchemeChange);
  } else if (SYSTEM_DARK_MQ.addListener) {
    SYSTEM_DARK_MQ.addListener(onSystemSchemeChange);
  }
}

function applyTheme(theme, colorMode) {
  const t = theme === "apple-music" ? "apple-music" : "soft-expressive";
  const m = ["auto", "light", "dark"].includes(colorMode) ? colorMode : "auto";
  document.documentElement.dataset.theme = t;
  document.documentElement.dataset.colorMode = m;
  localStorage.setItem("cloudpulse_theme", t);
  localStorage.setItem("cloudpulse_color_mode", m);
  syncFavicon(m);

  const topSwitch = $("#topbar-mode-switch");
  if (topSwitch) {
    topSwitch.dataset.index = String(COLOR_MODE_INDEX[m] ?? 0);
    topSwitch.querySelectorAll(".mode-pill-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === m);
    });
  }

  $$(".theme-option").forEach((el) => {
    const active = el.dataset.themeCard === t;
    el.classList.toggle("selected", active);
    const radio = el.querySelector("input");
    if (radio) radio.checked = active;
  });
  $$("#color-mode-seg .seg-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.mode === m);
  });
}

async function saveThemePreference(theme, colorMode) {
  applyTheme(theme, colorMode);
  try {
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ ui_theme: theme, ui_color_mode: colorMode }),
    });
  } catch {
    // Saved in localStorage even before login
  }
}

// ---------- Navigation ----------

function switchTab(tabName) {
  STATE.currentTab = tabName;
  $$(".nav-pill").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabName));
  $$(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabName}`));

  if (tabName === "matches") loadMatches();
  if (tabName === "logs") loadLogs();
  if (tabName === "settings") loadSettings();
  if (tabName === "dashboard" || tabName === "tasks" || tabName === "accounts") loadDashboard();
}

// ---------- Dashboard & Accounts Rendering ----------

async function loadDashboard() {
  try {
    const data = await api("/api/dashboard");
    STATE.dashboard = data;

    if (data.ui) {
      applyTheme(data.ui.theme, data.ui.color_mode);
    }

    // Pending badge
    const pending = data.matches?.pending || 0;
    const badge = $("#nav-pending-badge");
    badge.textContent = String(pending);
    badge.classList.toggle("hidden", pending <= 0);

    // NetEase card
    const ne = data.netease || {};
    $("#dash-ne-dot").className = `status-dot ${ne.connected ? "on" : "off"}`;
    $("#dash-ne-name").textContent = ne.connected ? (ne.profile?.nickname || "已登录") : "未连接";
    $("#dash-ne-meta").textContent = ne.connected
      ? `UID ${ne.profile?.uid || "-"} · 红心歌单已就绪`
      : "前往账号连接页扫码登录";

    $("#acc-ne-badge").className = `status-pill ${ne.connected ? "on" : "off"}`;
    $("#acc-ne-badge").textContent = ne.connected ? "已登录" : "未登录";
    $("#btn-ne-logout").classList.toggle("hidden", !ne.connected);
    $("#acc-ne-profile").classList.toggle("hidden", !ne.connected);
    if (ne.connected && ne.profile) {
      $("#acc-ne-nickname").textContent = ne.profile.nickname || "网易云用户";
      $("#acc-ne-uid").textContent = `UID: ${ne.profile.uid || "-"}`;
      $("#acc-ne-avatar").src = ne.profile.avatar_url || "";
    }

    // Apple Music card
    const am = data.apple || {};
    $("#dash-am-dot").className = `status-dot ${am.connected ? "on" : "off"}`;
    $("#dash-am-name").textContent = am.connected ? `已连接 (${(am.storefront || "cn").toUpperCase()})` : "未连接";
    $("#dash-am-meta").textContent = am.connected
      ? `Developer Token: ${am.developer_token_mode === "manual" ? "手动指定" : "自动抓取"}`
      : "需配置 Media-User-Token";

    $("#acc-am-badge").className = `status-pill ${am.connected ? "on" : "off"}`;
    $("#acc-am-badge").textContent = am.connected ? "已配置" : "未配置";
    $("#btn-am-logout").classList.toggle("hidden", !am.connected);
    $("#acc-am-info").classList.toggle("hidden", !am.connected);
    $("#am-sf-input").value = am.storefront || "cn";
    if (am.connected) {
      $("#acc-am-mut-mask").textContent = am.media_user_token_masked
        ? `已加密保存 (${am.media_user_token_masked})`
        : "已加密保存";
      $("#am-mut-input").placeholder =
        `已加密保存 (${am.media_user_token_masked || "****"})，无需重复输入；仅在 Token 过期需更换时粘贴新值`;
      $("#acc-am-sf").textContent = (am.storefront || "cn").toUpperCase();
      $("#acc-am-dev-mode").textContent =
        am.developer_token_mode === "manual"
          ? "手动覆盖"
          : am.developer_token_mode === "auto"
          ? "自动缓存"
          : "首次调用自动抓取";
      $("#acc-am-pl-count").textContent = am.verified_info
        ? `验证通过（检测到 ${am.verified_info.playlist_sample_count ?? 0}+ 个歌单）`
        : "尚未校验，建议点下方一键校验";
    } else {
      $("#am-mut-input").placeholder =
        "从 music.apple.com 网络请求头中复制 Media-User-Token 的完整值";
    }

    // Match stats (scoped to current active tasks so red badge never counts stale/deleted playlists)
    const m = data.matches || {};
    const okMatches = (m.matched || 0) + (m.manual || 0);
    $("#dash-match-rate").textContent = `${okMatches} 首`;
    $("#dash-match-meta").textContent = `当前任务 ${m.total || 0} 首 · ${m.pending || 0} 待审（总缓存 ${m.cache_total ?? m.total ?? 0}）`;

    // Scheduler
    const sc = data.scheduler || {};
    $("#dash-sched-time").textContent = sc.enabled ? sc.time || "07:00" : "已暂停";
    $("#dash-sched-next").textContent = sc.next_run
      ? `下次运行：${fmtTime(sc.next_run)}`
      : "未开启定时计划";
    $("#hero-schedule-line").textContent = sc.enabled
      ? `每日 ${sc.time} (${sc.timezone}) 自动同步 · 下次触发：${fmtTime(sc.next_run)}`
      : "每日定时同步已关闭，可在「设置」中随时重新开启。";

    renderDashboardTasks(data.tasks || []);
    renderTasksGrid(data.tasks || []);
    renderDashboardRuns(data.recent_runs || []);
    syncMatchTaskFilterOptions(data.tasks || []);
  } catch (err) {
    if (err.message !== "需要登录验证") {
      toast(err.message, "err");
    }
  }
}

function syncMatchTaskFilterOptions(tasks) {
  const sel = $("#match-task-filter");
  if (!sel) return;
  const current = STATE.matchTaskId || sel.value || "";
  sel.innerHTML =
    `<option value="">全部当前任务</option>` +
    tasks
      .map((t) => `<option value="${t.id}">${escapeHtml(t.name)}</option>`)
      .join("") +
    `<option value="archive">全部历史缓存（含旧歌单）</option>`;
  const validValues = new Set(["", "archive", ...tasks.map((t) => String(t.id))]);
  sel.value = validValues.has(String(current)) ? String(current) : "";
  STATE.matchTaskId = sel.value;
  refreshCustomSelect(sel);

  // Also sync the Settings → Matcher rematch playlist selector
  const rematchSel = $("#rematch-task-filter");
  if (rematchSel) {
    const prev = rematchSel.value || "";
    rematchSel.innerHTML =
      `<option value="">全部歌单</option>` +
      tasks.map((t) => `<option value="${t.id}">${escapeHtml(t.name)}</option>`).join("");
    const rematchValid = new Set(["", ...tasks.map((t) => String(t.id))]);
    rematchSel.value = rematchValid.has(String(prev)) ? String(prev) : "";
    refreshCustomSelect(rematchSel);
  }
}

function renderProgressBanner(prog) {
  const banner = $("#live-progress-banner");
  if (!prog || !prog.running) {
    banner.classList.add("hidden");
    return;
  }
  banner.classList.remove("hidden");

  const jobs = prog.jobs || [];
  const batch = prog.batch;
  const activeJob = jobs[0] || null;

  if (batch && batch.running) {
    $("#prog-mode-pill").textContent = `${batch.mode || "同步"}汇总 (${batch.completed_tasks}/${batch.total_tasks})`;
    const pillsBox = $("#prog-batch-pills");
    pillsBox.classList.remove("hidden");
    pillsBox.innerHTML = (batch.items || [])
      .map((it) => {
        const cls =
          it.status === "running"
            ? "running"
            : it.status === "failed"
            ? "failed"
            : it.status === "queued"
            ? ""
            : "done";
        const icon =
          it.status === "running" ? "●" : it.status === "failed" ? "✕" : it.status === "queued" ? "○" : "✓";
        const countInfo = it.total ? ` (${it.matched}/${it.total})` : "";
        return `<span class="batch-pill ${cls}">${icon} ${escapeHtml(it.task_name)}${countInfo}</span>`;
      })
      .join("");
  } else {
    $("#prog-mode-pill").textContent = activeJob ? `${activeJob.mode}中` : "处理中";
    $("#prog-batch-pills").classList.add("hidden");
  }

  if (activeJob) {
    const pct = activeJob.total > 0 ? activeJob.percent : 8;
    $("#prog-title").textContent = activeJob.task_name || "正在执行任务";
    $("#prog-phase").textContent = activeJob.phase || "";
    $("#prog-percent").textContent = activeJob.total > 0 ? `${activeJob.percent}%` : "...";
    $("#prog-bar-fill").style.width = `${pct}%`;
    $("#prog-counts").textContent =
      activeJob.total > 0
        ? `进度 ${activeJob.current}/${activeJob.total} 首 · 匹配 ${activeJob.matched} · 待审 ${activeJob.review} · 未命中 ${activeJob.unmatched}`
        : activeJob.phase || "正在准备曲目列表...";
    $("#prog-current-track").textContent = activeJob.current_track
      ? `正在处理：${activeJob.current_track}`
      : "";
  } else if (batch) {
    const pct = batch.total_tasks > 0 ? Math.round((batch.completed_tasks / batch.total_tasks) * 100) : 0;
    $("#prog-title").textContent = batch.current_task_name || "批量任务调度中";
    $("#prog-phase").textContent = `已完成 ${batch.completed_tasks}/${batch.total_tasks} 个任务`;
    $("#prog-percent").textContent = `${pct}%`;
    $("#prog-bar-fill").style.width = `${pct}%`;
    $("#prog-counts").textContent = `正在汇总全部${batch.mode || "同步"}任务`;
    $("#prog-current-track").textContent = "";
  }
}

async function pollProgressOnce() {
  try {
    const prog = await api("/api/progress");
    renderProgressBanner(prog);
    return !!prog.running;
  } catch {
    return false;
  }
}

function startProgressPolling() {
  if (STATE.progressPollTimer) return;
  pollProgressOnce();
  STATE.progressPollTimer = setInterval(async () => {
    const stillRunning = await pollProgressOnce();
    if (!stillRunning) {
      stopProgressPolling();
    }
  }, 750);
}

function stopProgressPolling() {
  if (STATE.progressPollTimer) {
    clearInterval(STATE.progressPollTimer);
    STATE.progressPollTimer = null;
  }
  $("#live-progress-banner").classList.add("hidden");
}

function renderDashboardTasks(tasks) {
  const box = $("#dash-tasks-list");
  if (!tasks.length) {
    box.innerHTML = `<div class="empty-state">还没有同步任务，点击右上角「一键添加推荐任务」即可快速配置心动模式、每日推荐、私人雷达与红心歌单。</div>`;
    return;
  }
  box.innerHTML = tasks
    .map(
      (t) => `
      <div class="list-row">
        <div class="list-row-info">
          <div class="list-row-title">
            <strong>${escapeHtml(t.name)}</strong>
            <span class="entity-pill accent">${SOURCE_LABELS[t.source_type] || t.source_type}</span>
            ${t.last_status ? `<span class="status-pill ${t.last_status}">${STATUS_LABELS[t.last_status] || t.last_status}</span>` : ""}
          </div>
          <div class="list-row-meta" title="目标：${escapeHtml(t.target_playlist_name)} · ${MODE_LABELS[t.update_mode] || t.update_mode} · 上次：${fmtTime(t.last_sync_at)}">
            ${escapeHtml(t.target_playlist_name)} · ${MODE_LABELS[t.update_mode] || t.update_mode} · ${fmtTime(t.last_sync_at)}
          </div>
        </div>
        <div class="list-row-actions">
          <button class="btn btn-secondary btn-sm" onclick="runSingleTask(${t.id}, true)">仅匹配</button>
          <button class="btn btn-primary btn-sm" onclick="runSingleTask(${t.id}, false)">同步</button>
        </div>
      </div>`
    )
    .join("");
}

function renderDashboardRuns(runs) {
  const box = $("#dash-runs-list");
  if (!runs.length) {
    box.innerHTML = `<div class="empty-state">暂无运行记录。你可以先点「仅匹配全部」测试歌曲匹配准确度。</div>`;
    return;
  }
  box.innerHTML = runs
    .slice(0, 6)
    .map(
      (r) => `
      <div class="list-row clickable" onclick="inspectRun(${r.id})">
        <div>
          <div class="row-gap-sm">
            <strong>${escapeHtml(r.task_name || "任务")}</strong>
            <span class="status-pill ${r.status}">${STATUS_LABELS[r.status] || r.status}</span>
          </div>
          <div class="log-meta-row muted small mt-xs">
            <span>${fmtTime(r.started_at)}</span>
            <span class="log-stat-pill review">待审核 ${r.review_tracks || 0}</span>
            <span class="log-stat-pill failed">失败 ${r.unmatched_tracks || 0}</span>
            <span class="log-stat-pill matched">成功 ${r.matched_tracks || 0}</span>
            <span>+${r.added_tracks}/-${r.removed_tracks}</span>
          </div>
        </div>
        <span class="muted small">详情 →</span>
      </div>`
    )
    .join("");
}

function renderTasksGrid(tasks) {
  const grid = $("#tasks-grid");
  if (!tasks.length) {
    grid.innerHTML = `<div class="surface-card panel-card empty-state" style="grid-column:1/-1">尚未创建同步任务。点击「✨ 一键导入常用预设」或「+ 新建同步任务」开始。</div>`;
    return;
  }
  grid.innerHTML = tasks
    .map(
      (t) => `
      <div class="surface-card task-card">
        <div class="task-card-top">
          <div>
            <h3>${escapeHtml(t.name)}</h3>
            <div class="task-badges mt-xs">
              <span class="entity-pill ne">${SOURCE_LABELS[t.source_type] || t.source_type}</span>
              <span class="entity-pill am">${MODE_LABELS[t.update_mode] || t.update_mode}</span>
              ${t.last_status ? `<span class="status-pill ${t.last_status}">${STATUS_LABELS[t.last_status] || t.last_status}</span>` : ""}
            </div>
          </div>
          <input type="checkbox" class="switch" ${t.enabled ? "checked" : ""} onchange="toggleTaskEnabled(${t.id}, this.checked)" title="启用/暂停定时同步" />
        </div>
        <div class="task-meta">
          <div>目标 Apple 歌单：<strong>${escapeHtml(t.target_playlist_name)}</strong> ${t.target_playlist_id ? `<code>${escapeHtml(t.target_playlist_id)}</code>` : "(首次自动创建)"}</div>
          ${t.source_type === "heartbeat" ? `<div>心动数量：${t.heartbeat_count} 首 · 种子：${t.heartbeat_seed_song_id || "每日随机红心"}</div>` : ""}
          <div>上次运行：${fmtTime(t.last_sync_at)}</div>
        </div>
        <div class="task-actions">
          <div class="row-gap-sm">
            <button class="btn btn-primary btn-sm" onclick="runSingleTask(${t.id}, false)">立即同步</button>
            <button class="btn btn-secondary btn-sm" onclick="runSingleTask(${t.id}, true)">仅匹配</button>
          </div>
          <div class="row-gap-sm">
            <button class="btn btn-ghost btn-sm" onclick="openEditTask(${t.id})">编辑</button>
            <button class="btn btn-danger-ghost btn-sm" onclick="deleteTask(${t.id})">删除</button>
          </div>
        </div>
      </div>`
    )
    .join("");
}

// ---------- Task Actions ----------

async function runSingleTask(taskId, dryRun) {
  toast(dryRun ? "正在执行仅匹配，请查看上方实时进度条..." : "正在执行同步，请查看上方实时进度条...");
  startProgressPolling();
  try {
    const res = await api(`/api/tasks/${taskId}/run?dry_run=${dryRun ? "true" : "false"}`, { method: "POST" });
    const run = res.run;
    if (run.status === "failed") {
      toast(`执行失败：${run.error_message || "请查看日志"}`, "err");
    } else {
      toast(
        `${dryRun ? "仅匹配" : "同步"}完成：匹配 ${run.matched_tracks}/${run.total_tracks}，+${run.added_tracks}/-${run.removed_tracks}`,
        "ok"
      );
    }
    await loadDashboard();
    if (STATE.currentTab === "matches") loadMatches();
    if (dryRun) inspectRun(run.id);
  } catch (err) {
    toast(err.message, "err");
  } finally {
    await pollProgressOnce();
  }
}

async function runAllTasks(dryRun) {
  toast(dryRun ? "正在仅匹配所有已启用任务..." : "正在同步所有已启用任务...");
  startProgressPolling();
  try {
    const res = await api(`/api/tasks/run-all?dry_run=${dryRun ? "true" : "false"}`, { method: "POST" });
    toast(`全部任务${dryRun ? "仅匹配" : "同步"}完成，共 ${res.runs.length} 个任务`, "ok");
    await loadDashboard();
    if (STATE.currentTab === "matches") loadMatches();
  } catch (err) {
    toast(err.message, "err");
  } finally {
    await pollProgressOnce();
  }
}

async function bootstrapPresets() {
  try {
    const res = await api("/api/tasks/bootstrap", { method: "POST" });
    toast(`已添加 ${res.created.length} 个推荐同步任务`, "ok");
    await loadDashboard();
  } catch (err) {
    toast(err.message, "err");
  }
}

async function toggleTaskEnabled(taskId, enabled) {
  try {
    await api(`/api/tasks/${taskId}`, { method: "PUT", body: JSON.stringify({ enabled }) });
    toast(enabled ? "已启用该任务的每日同步" : "已暂停该任务的每日同步", "ok");
  } catch (err) {
    toast(err.message, "err");
    loadDashboard();
  }
}

async function deleteTask(taskId) {
  if (!confirm("确定删除此同步任务吗？（不会删除 Apple Music 中已有的歌单）")) return;
  try {
    await api(`/api/tasks/${taskId}`, { method: "DELETE" });
    toast("任务已删除", "ok");
    await loadDashboard();
  } catch (err) {
    toast(err.message, "err");
  }
}

const DEFAULT_PLAYLIST_DESC_TEMPLATE =
  "CloudPulse · 同步自「{task_name}」\\n{time} · {matched}成功 {review}待核验 {unmatched}失败";

function renderDescTemplatePreview() {
  const previewEl = $("#tf-desc-template-preview");
  if (!previewEl) return;
  const rawTpl = ($("#tf-desc-template")?.value || "").trim() || DEFAULT_PLAYLIST_DESC_TEMPLATE;
  const taskName = ($("#tf-name")?.value || "").trim() || "网易云 · 每日推荐";
  const targetName = ($("#tf-target-name")?.value || "").trim() || taskName;
  const now = new Date();
  const pad = (n) => String(n).padStart(2, "0");
  const dateStr = `${now.getFullYear()}/${pad(now.getMonth() + 1)}/${pad(now.getDate())}`;
  const timeStr = `${dateStr} ${pad(now.getHours())}:${pad(now.getMinutes())}`;
  const vars = {
    task_name: taskName,
    target_name: targetName,
    time: timeStr,
    date: dateStr,
    matched: "62",
    review: "2",
    unmatched: "16",
    total: "80",
    ignored: "0",
  };
  previewEl.textContent = rawTpl
    .replace(/\{([a-zA-Z0-9_]+)\}/g, (m, key) =>
      Object.prototype.hasOwnProperty.call(vars, key) ? vars[key] : m
    )
    .replace(/\\n/g, "\n");
}

function updateTaskFormVisibility() {
  const src = $("#tf-source-type").value;
  const mode = $("#tf-update-mode").value;
  $("#tf-heartbeat-group").classList.toggle("hidden", src !== "heartbeat");
  $("#tf-source-playlist-group").classList.toggle("hidden", src === "daily_recommend");
  $("#tf-incremental-group").classList.toggle("hidden", mode !== "incremental");
  $("#tf-archive-group").classList.toggle("hidden", mode !== "daily_archive");
  $("#tf-desc-template-group").classList.toggle("hidden", mode === "daily_archive");
}

function openTaskModal(task = null) {
  $("#task-modal-title").textContent = task ? "编辑同步任务" : "新建同步任务";
  $("#tf-id").value = task ? task.id : "";
  $("#tf-name").value = task ? task.name : "";
  $("#tf-source-type").value = task ? task.source_type : "heartbeat";
  $("#tf-update-mode").value = task ? task.update_mode : "replace";
  $("#tf-source-playlist-id").value = task ? task.source_playlist_id || "" : "";
  $("#tf-hb-count").value = task ? task.heartbeat_count || 40 : 40;
  $("#tf-hb-seed").value = task ? task.heartbeat_seed_song_id || "" : "";
  $("#tf-target-name").value = task ? task.target_playlist_name : "";
  $("#tf-target-id").value = task ? task.target_playlist_id || "" : "";
  $("#tf-desc-template").value =
    task && task.playlist_description_template
      ? task.playlist_description_template
      : DEFAULT_PLAYLIST_DESC_TEMPLATE;
  $("#tf-desc-template-help").classList.add("hidden");
  $("#btn-desc-template-help").classList.remove("active");
  $("#btn-desc-template-help").setAttribute("aria-expanded", "false");
  $("#tf-sync-delete").checked = task ? !!task.sync_delete : false;
  $("#tf-retention").value = task ? task.archive_retention_days || 7 : 7;
  $("#tf-enabled").checked = task ? !!task.enabled : true;
  setCustomSelectVisible($("#tf-ne-playlist-select"), false);
  setCustomSelectVisible($("#tf-am-playlist-select"), false);
  refreshCustomSelect($("#tf-source-type"));
  refreshCustomSelect($("#tf-update-mode"));
  updateTaskFormVisibility();
  renderDescTemplatePreview();
  $("#task-modal").classList.remove("hidden");
}

function openEditTask(taskId) {
  const task = (STATE.dashboard?.tasks || []).find((t) => t.id === taskId);
  if (task) openTaskModal(task);
}

// ---------- NetEase QR & Cookie Auth ----------

function stopQrPolling() {
  if (STATE.qrPollTimer) {
    clearInterval(STATE.qrPollTimer);
    STATE.qrPollTimer = null;
  }
}

async function startQrLogin() {
  stopQrPolling();
  $("#qr-status").textContent = "正在生成二维码...";
  try {
    const res = await api("/api/netease/qr/create", { method: "POST" });
    STATE.qrUnikey = res.unikey;
    $("#qr-preview").innerHTML = `<img src="${res.qr_svg}" alt="网易云扫码登录二维码" />`;
    $("#qr-status").textContent = "请使用手机网易云音乐 App 扫码";

    STATE.qrPollTimer = setInterval(async () => {
      try {
        const chk = await api(`/api/netease/qr/check?unikey=${encodeURIComponent(STATE.qrUnikey)}`);
        if (chk.code === 800) {
          stopQrPolling();
          $("#qr-status").textContent = "二维码已过期，请重新生成";
        } else if (chk.code === 801) {
          $("#qr-status").textContent = "等待扫码...";
        } else if (chk.code === 802) {
          $("#qr-status").textContent = `已扫码（${chk.nickname || ""}），请在手机上点击确认登录`;
        } else if (chk.code === 803) {
          stopQrPolling();
          $("#qr-status").textContent = "登录成功！";
          toast("网易云音乐扫码登录成功", "ok");
          await loadDashboard();
        }
      } catch (err) {
        stopQrPolling();
        $("#qr-status").textContent = `轮询异常：${err.message}`;
      }
    }, 2200);
  } catch (err) {
    $("#qr-status").textContent = err.message;
    toast(err.message, "err");
  }
}

// ---------- Match Review Queue ----------

async function loadMatches() {
  const q = encodeURIComponent(STATE.matchSearch || "");
  let filterParams = "&scope=active";
  if (STATE.matchTaskId === "archive") {
    filterParams = "&scope=archive";
  } else if (STATE.matchTaskId) {
    filterParams = `&task_id=${encodeURIComponent(STATE.matchTaskId)}`;
  }
  try {
    const data = await api(`/api/matches?status=${STATE.matchStatus}&q=${q}${filterParams}`);
    const c = data.counts || {};
    $("#cnt-pending").textContent = c.pending || 0;
    $("#cnt-review").textContent = c.review || 0;
    $("#cnt-unmatched").textContent = c.unmatched || 0;
    $("#cnt-matched").textContent = c.matched || 0;
    $("#cnt-manual").textContent = c.manual || 0;
    $("#cnt-ignored").textContent = c.ignored || 0;

    const list = $("#matches-list");
    const items = data.items || [];
    const sf = data.storefront || STATE.dashboard?.apple?.storefront || "cn";
    if (!items.length) {
      list.innerHTML = `<div class="surface-card panel-card empty-state">当前筛选下没有歌曲记录。</div>`;
      return;
    }

    list.innerHTML = items
      .map((item) => {
        const cands = item.candidates || [];
        const boundUrl = item.apple_song_id ? appleSongUrl(item.apple_song_id, sf) : "";
        const boundLine =
          item.apple_song_id && ["matched", "manual"].includes(item.status)
            ? `<div class="sub-card">
                 <div class="kv-row">
                   <div>
                     <strong><a class="bound-am-link" href="${escapeHtml(boundUrl)}" target="_blank" rel="noopener noreferrer" title="在 Apple Music 网页端打开">Apple Music：${escapeHtml(item.apple_title)} <span class="cand-ext">↗</span></a></strong>
                     <div class="muted small">${escapeHtml(item.apple_artist)} · ${escapeHtml(item.apple_album || "-")} · ${fmtDuration(item.apple_duration_ms)} · ID <code>${escapeHtml(item.apple_song_id)}</code></div>
                   </div>
                   <span class="status-pill ${item.status}">${item.score} 分</span>
                 </div>
               </div>`
            : "";

        const candHtml =
          ["review", "unmatched"].includes(item.status) && cands.length
            ? `<div class="cand-list">
                ${cands
                  .map((cand) => {
                    const amUrl = cand.url || appleSongUrl(cand.id, sf);
                    return `
                  <div class="cand-item">
                    <a class="cand-link" href="${escapeHtml(amUrl)}" target="_blank" rel="noopener noreferrer" title="在 Apple Music 网页端试听 / 查看">
                      ${cand.artwork_url ? `<img class="cand-cover" src="${escapeHtml(cand.artwork_url)}" alt="" />` : `<div class="cand-cover"></div>`}
                      <div class="cand-info">
                        <div class="cand-title" title="${escapeHtml(cand.title)}">${escapeHtml(cand.title)}<span class="cand-ext">↗</span></div>
                        <div class="cand-sub">${escapeHtml(cand.artist)} · ${fmtDuration(cand.duration_ms)}</div>
                        <div class="cand-sub">${cand.score} 分 · 差 ${(cand.duration_delta_ms / 1000).toFixed(1)}s</div>
                      </div>
                    </a>
                    <button class="btn btn-primary btn-sm" onclick='bindCandidate(${JSON.stringify(item.netease_song_id)}, ${JSON.stringify(cand)})'>绑定</button>
                  </div>`;
                  })
                  .join("")}
              </div>`
            : "";

        return `
          <div class="surface-card match-card">
            <div class="match-head">
              <div class="match-head-info">
                <div class="row-gap-sm">
                  <strong>${escapeHtml(item.netease_title)}</strong>
                  <span class="status-pill ${item.status}">${STATUS_LABELS[item.status] || item.status}</span>
                </div>
                <div class="muted small mt-xs">
                  网易云：${escapeHtml(item.netease_artist)} · ${escapeHtml(item.netease_album || "-")} · ${fmtDuration(item.netease_duration_ms)}
                  ${item.netease_aliases?.length ? ` · 别名：${escapeHtml(item.netease_aliases.join(" / "))}` : ""}
                </div>
                <div class="muted small mt-xs">${escapeHtml(item.reason || "")}</div>
              </div>
              <div class="match-head-actions">
                <button class="btn btn-secondary btn-sm" onclick='openManualBind(${JSON.stringify(item.netease_song_id)}, ${JSON.stringify(item.netease_title + " " + item.netease_artist)})'>手动搜索</button>
                <button class="btn btn-ghost btn-sm" onclick='rematchSong(${JSON.stringify(item.netease_song_id)})'>重匹配</button>
                ${item.status !== "ignored" ? `<button class="btn btn-danger-ghost btn-sm" onclick='ignoreSong(${JSON.stringify(item.netease_song_id)})'>忽略</button>` : ""}
              </div>
            </div>
            ${boundLine}
            ${candHtml}
          </div>`;
      })
      .join("");
  } catch (err) {
    toast(err.message, "err");
  }
}

async function bindCandidate(neteaseSongId, cand) {
  try {
    await api(`/api/matches/${encodeURIComponent(neteaseSongId)}/bind`, {
      method: "POST",
      body: JSON.stringify({
        apple_song_id: String(cand.id),
        apple_title: cand.title || "",
        apple_artist: cand.artist || "",
        apple_album: cand.album || "",
        apple_duration_ms: Number(cand.duration_ms || 0),
        apple_artwork_url: cand.artwork_url || "",
      }),
    });
    toast("已永久绑定该曲目映射", "ok");
    $("#bind-modal").classList.add("hidden");
    loadMatches();
    loadDashboard();
  } catch (err) {
    toast(err.message, "err");
  }
}

async function ignoreSong(neteaseSongId) {
  try {
    await api(`/api/matches/${encodeURIComponent(neteaseSongId)}/ignore`, { method: "POST" });
    toast("已标记忽略该曲目", "ok");
    loadMatches();
    loadDashboard();
  } catch (err) {
    toast(err.message, "err");
  }
}

async function rematchSong(neteaseSongId) {
  toast("正在重新检索 Apple Music 目录...");
  try {
    const res = await api(`/api/matches/${encodeURIComponent(neteaseSongId)}/rematch`, { method: "POST" });
    toast(`重新匹配完成：${STATUS_LABELS[res.match.status] || res.match.status}`, "ok");
    loadMatches();
    loadDashboard();
  } catch (err) {
    toast(err.message, "err");
  }
}

function openManualBind(neteaseSongId, defaultQuery) {
  STATE.bindTargetNeteaseId = neteaseSongId;
  $("#bind-source-label").textContent = `网易云曲目：${defaultQuery} (ID: ${neteaseSongId})`;
  $("#bind-search-input").value = defaultQuery;
  $("#bind-results").innerHTML = `<div class="empty-state">点击搜索以查找 Apple Music 目录曲目</div>`;
  $("#bind-modal").classList.remove("hidden");
  performManualAppleSearch();
}

async function performManualAppleSearch() {
  const q = $("#bind-search-input").value.trim();
  if (!q) return;
  $("#bind-results").innerHTML = `<div class="empty-state">正在搜索 Apple Music...</div>`;
  try {
    const res = await api(`/api/apple/search?q=${encodeURIComponent(q)}&limit=15`);
    const items = res.results || [];
    const sf = res.storefront || STATE.dashboard?.apple?.storefront || "cn";
    if (!items.length) {
      $("#bind-results").innerHTML = `<div class="empty-state">未搜索到结果，可尝试更换英文/日文原名或仅搜歌名。</div>`;
      return;
    }
    $("#bind-results").innerHTML = items
      .map((t) => {
        const amUrl = t.url || appleSongUrl(t.id, sf);
        return `
        <div class="cand-item">
          <a class="cand-link" href="${escapeHtml(amUrl)}" target="_blank" rel="noopener noreferrer" title="在 Apple Music 网页端试听 / 查看">
            ${t.artwork_url ? `<img class="cand-cover" src="${escapeHtml(t.artwork_url)}" alt="" />` : `<div class="cand-cover"></div>`}
            <div class="cand-info">
              <div class="cand-title">${escapeHtml(t.title)}<span class="cand-ext">↗</span></div>
              <div class="cand-sub">${escapeHtml(t.artist)} · ${escapeHtml(t.album || "-")} · ${fmtDuration(t.duration_ms)}</div>
            </div>
          </a>
          <button class="btn btn-primary btn-sm" onclick='bindCandidate(${JSON.stringify(STATE.bindTargetNeteaseId)}, ${JSON.stringify(t)})'>选择绑定</button>
        </div>`;
      })
      .join("");
  } catch (err) {
    $("#bind-results").innerHTML = `<div class="empty-state error-text">${escapeHtml(err.message)}</div>`;
  }
}

// ---------- Logs & Run Details ----------

async function loadLogs() {
  try {
    const res = await api("/api/runs?limit=50");
    const runs = res.runs || [];
    const box = $("#logs-list");
    if (!runs.length) {
      box.innerHTML = `<div class="surface-card panel-card empty-state">暂无同步日志。</div>`;
      return;
    }
    box.innerHTML = runs
      .map(
        (r) => `
        <div class="surface-card list-row clickable" onclick="inspectRun(${r.id})">
          <div>
            <div class="row-gap-sm">
              <strong>#${r.id} · ${escapeHtml(r.task_name || "同步任务")}</strong>
              <span class="status-pill ${r.status}">${STATUS_LABELS[r.status] || r.status}</span>
              <span class="muted small">(${escapeHtml(TRIGGER_LABELS[r.trigger_type] || r.trigger_type)})</span>
            </div>
            <div class="log-meta-row muted small mt-xs">
              <span>开始：${fmtTime(r.started_at)}</span>
              <span class="log-stat-pill review">待审核 ${r.review_tracks || 0}</span>
              <span class="log-stat-pill failed">失败 ${r.unmatched_tracks || 0}</span>
              <span class="log-stat-pill matched">成功 ${r.matched_tracks || 0}</span>
              <span>共 ${r.total_tracks} 首（+${r.added_tracks}/-${r.removed_tracks}）</span>
            </div>
            ${r.error_message ? `<div class="error-text small mt-xs">${escapeHtml(r.error_message)}</div>` : ""}
          </div>
          <span class="muted small">查看明细 →</span>
        </div>`
      )
      .join("");
  } catch (err) {
    toast(err.message, "err");
  }
}

async function inspectRun(runId) {
  try {
    const res = await api(`/api/runs/${runId}`);
    const r = res.run;
    const d = r.details || {};
    const summary = d.summary || {};
    const reviewCnt = r.review_tracks ?? (d.review ? d.review.length : 0);
    const failedCnt = r.unmatched_tracks ?? (d.unmatched ? d.unmatched.length : 0);
    const matchedCnt = r.matched_tracks ?? (d.matched ? d.matched.length : 0);

    $("#run-modal-title").textContent = `#${r.id} · ${r.task_name}`;
    $("#run-modal-sub").textContent = `${STATUS_LABELS[r.status] || r.status} · ${fmtTime(r.started_at)} · 共 ${r.total_tracks} 首（+${r.added_tracks}/-${r.removed_tracks}）`;

    const sections = [];
    // Top 3-metric summary strip: Review -> Failed -> Matched
    sections.push(`
      <div class="run-summary-grid">
        <div class="run-summary-box review">
          <span class="rs-label">待审核</span>
          <span class="rs-val">${reviewCnt} 首</span>
        </div>
        <div class="run-summary-box failed">
          <span class="rs-label">匹配失败</span>
          <span class="rs-val">${failedCnt} 首</span>
        </div>
        <div class="run-summary-box matched">
          <span class="rs-label">匹配成功</span>
          <span class="rs-val">${matchedCnt} 首</span>
        </div>
      </div>
    `);

    if (r.error_message) {
      sections.push(`<div class="sub-card error-text"><strong>错误信息：</strong>${escapeHtml(r.error_message)}</div>`);
    }
    if (summary.heartbeat_seed) {
      sections.push(`<div class="sub-card small">心动模式本次种子歌曲：<strong>${escapeHtml(summary.heartbeat_seed)}</strong></div>`);
    }
    if (summary.notes?.length) {
      sections.push(`<div class="sub-card small">${summary.notes.map((n) => `<div>• ${escapeHtml(n)}</div>`).join("")}</div>`);
    }

    const renderGroup = (title, arr, formatter) => {
      if (!arr || !arr.length) return "";
      return `
        <div class="sub-card">
          <h4 class="mb-xs">${title} (${arr.length})</h4>
          <div class="stack-sm">
            ${arr.map(formatter).join("")}
          </div>
        </div>`;
    };

    // Strict order: 1. 待审核 (top) -> 2. 匹配失败 (middle) -> 3. 匹配成功 (bottom)
    sections.push(
      renderGroup(
        "待审核",
        d.review,
        (x) => `<div class="small">? <strong>${escapeHtml(x.netease_title)}</strong> - ${escapeHtml(x.netease_artist)} · <span class="muted">${escapeHtml(x.reason || "")}</span></div>`
      )
    );
    sections.push(
      renderGroup(
        "匹配失败",
        d.unmatched,
        (x) => `<div class="small">✕ <strong>${escapeHtml(x.netease_title)}</strong> - ${escapeHtml(x.netease_artist)} · <span class="muted">${escapeHtml(x.reason || "")}</span></div>`
      )
    );
    sections.push(
      renderGroup(
        "匹配成功",
        d.matched,
        (x) => `<div class="small">✓ <strong>${escapeHtml(x.netease_title)}</strong> - ${escapeHtml(x.netease_artist)} → ${escapeHtml(x.apple_title)} (${x.score}分${x.cached ? ", 缓存" : ""})</div>`
      )
    );

    $("#run-modal-body").innerHTML = sections.filter(Boolean).join("") || `<div class="empty-state">无更多明细</div>`;
    $("#run-modal").classList.remove("hidden");
  } catch (err) {
    toast(err.message, "err");
  }
}

// ---------- Multi-Channel Notifications (MAA-inspired) ----------

const EYE_OPEN_SVG = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12s3.8-6.5 10-6.5S22 12 22 12s-3.8 6.5-10 6.5S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>`;
const EYE_CLOSED_SVG = `<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3l18 18"/><path d="M10.6 10.7A3 3 0 0 0 13.3 13.4"/><path d="M9.9 5.2A10.7 10.7 0 0 1 12 5.5c6.2 0 10 6.5 10 6.5a18.2 18.2 0 0 1-3.1 3.9"/><path d="M6.6 6.6A18.4 18.4 0 0 0 2 12s3.8 6.5 10 6.5a10.4 10.4 0 0 0 4.3-.9"/></svg>`;
const TRASH_SVG = `<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>`;

const WEBHOOK_PRESETS = {
  custom: {
    label: "自定义",
    headers: "",
    body_template: "",
  },
  wxpusher: {
    label: "WxPusher",
    url: "https://wxpusher.zjiecode.com/api/send/message",
    headers: "Content-Type: application/json",
    body_template: `{
  "appToken": "AT_替换为你的AppToken",
  "summary": "{title}",
  "content": "{content}",
  "contentType": 1,
  "uids": ["UID_xxxxxx"]
}`,
  },
  wecom: {
    label: "企业微信机器人",
    headers: "Content-Type: application/json",
    body_template: `{"msgtype": "markdown", "markdown": {"content": "### {title}\\n{content}"}}`,
  },
  feishu: {
    label: "飞书机器人",
    headers: "Content-Type: application/json",
    body_template: `{"msg_type": "text", "content": {"text": "{title}\\n{content}"}}`,
  },
  pushplus: {
    label: "PushPlus",
    url: "https://www.pushplus.plus/send",
    headers: "Content-Type: application/json",
    body_template: `{"token": "替换为你的Token", "title": "{title}", "content": "{content}", "template": "txt"}`,
  },
  ntfy: {
    label: "ntfy",
    headers: "Title: {title}\nPriority: default",
    body_template: `{content}`,
  },
};

const NOTIFY_CHANNEL_DEFS = {
  serverchan: {
    title: "Server Chan",
    defaults: { send_key: "" },
    fields: [{ key: "send_key", label: "Server Chan 发送密钥", type: "secret", placeholder: "SCT... 或 sctp..." }],
  },
  telegram: {
    title: "Telegram",
    defaults: { bot_token: "", chat_id: "", topic_id: "" },
    fields: [
      { key: "bot_token", label: "机器人 Token", type: "secret", placeholder: "123456:ABC-DEF..." },
      { key: "chat_id", label: "聊天 ID", type: "text", placeholder: "用户或群组 Chat ID" },
      { key: "topic_id", label: "话题ID（可选）", type: "text", placeholder: "超级群组 Topic Thread ID" },
    ],
  },
  discord: {
    title: "Discord",
    defaults: { bot_token: "", user_id: "", webhook_url: "" },
    fields: [
      { key: "bot_token", label: "机器人 Token", type: "secret", placeholder: "使用私信推送时填写" },
      { key: "user_id", label: "用户 ID", type: "text", placeholder: "使用私信推送时填写" },
      { key: "webhook_url", label: "Webhook URL", type: "secret", placeholder: "优先使用频道 Webhook URL" },
    ],
  },
  dingtalk: {
    title: "DingTalk",
    defaults: { access_token: "", secret: "" },
    fields: [
      { key: "access_token", label: "Access Token", type: "secret", placeholder: "钉钉自定义机器人 Token" },
      { key: "secret", label: "加签密钥", type: "secret", placeholder: "SEC...（未开启加签可留空）" },
    ],
  },
  smtp: {
    title: "SMTP",
    defaults: { use_ssl: true, need_login: true, host: "", port: "465", sender: "", recipient: "", username: "", password: "" },
    checks: [
      { key: "use_ssl", label: "使用 SSL" },
      { key: "need_login", label: "需要登录" },
    ],
    fields: [
      { key: "host", label: "SMTP 服务器", type: "text", placeholder: "例如 smtp.qq.com" },
      { key: "port", label: "端口", type: "text", placeholder: "465 或 587" },
      { key: "sender", label: "发件人", type: "text", placeholder: "sender@example.com" },
      { key: "recipient", label: "收件人", type: "text", placeholder: "receiver@example.com" },
      { key: "username", label: "用户名", type: "text", placeholder: "留空默认使用发件人", authOnly: true },
      { key: "password", label: "密码 / 授权码", type: "secret", placeholder: "邮箱 SMTP 授权码", authOnly: true },
    ],
  },
  bark: {
    title: "Bark",
    defaults: { server: "https://api.day.app", device_key: "" },
    fields: [
      { key: "server", label: "Bark 服务器", type: "text", placeholder: "https://api.day.app" },
      { key: "device_key", label: "Bark 发送密钥", type: "secret", placeholder: "你的 Bark Device Key" },
    ],
  },
  qmsg: {
    title: "Qmsg",
    defaults: { server: "https://qmsg.zendee.cn", key: "", user_qq: "", bot_qq: "" },
    fields: [
      { key: "server", label: "Server", type: "text", placeholder: "https://qmsg.zendee.cn" },
      { key: "key", label: "Key", type: "secret", placeholder: "Qmsg Key" },
      { key: "user_qq", label: "用户 QQ", type: "text", placeholder: "接收消息的 QQ 号" },
      { key: "bot_qq", label: "机器人 QQ", type: "text", placeholder: "可选" },
    ],
  },
  gotify: {
    title: "Gotify",
    defaults: { server_url: "", token: "" },
    fields: [
      { key: "server_url", label: "服务器 URL", type: "text", placeholder: "https://gotify.example.com" },
      { key: "token", label: "应用程序令牌", type: "secret", placeholder: "Gotify App Token" },
    ],
  },
  webhook: {
    title: "自定义 Webhook",
    defaults: { preset: "custom", url: "", headers: "", body_template: "" },
    fields: [
      { key: "preset", label: "预置模板", type: "webhook-preset" },
      { key: "url", label: "Webhook URL", type: "text", placeholder: "https://..." },
      { key: "headers", label: "Webhook Headers", type: "textarea", placeholder: "每行一条，格式：名称: 值" },
      { key: "body_template", label: "消息体模板", type: "textarea", placeholder: "可用占位符：{title}、{content}、{time}" },
    ],
  },
};

function makeChannelId() {
  return "ch_" + Math.random().toString(36).slice(2, 10);
}

function addNotifyChannel(type) {
  const def = NOTIFY_CHANNEL_DEFS[type];
  if (!def) return;
  STATE.notifyChannels.push({
    id: makeChannelId(),
    type,
    enabled: true,
    config: { ...def.defaults },
  });
  renderNotifyChannels();
}

function removeNotifyChannel(id) {
  STATE.notifyChannels = STATE.notifyChannels.filter((c) => c.id !== id);
  renderNotifyChannels();
}

function renderNotifyChannels() {
  const container = $("#notify-channels-list");
  if (!container) return;
  const list = STATE.notifyChannels || [];
  if (!list.length) {
    container.innerHTML = `<div class="notify-empty-hint">暂未添加推送渠道，点击上方「添加推送」可添加 ServerChan、Telegram、Discord、DingTalk、SMTP、Bark、Qmsg、Gotify 或自定义 Webhook。</div>`;
    return;
  }

  container.innerHTML = list
    .map((ch) => {
      const def = NOTIFY_CHANNEL_DEFS[ch.type];
      if (!def) return "";
      const cfg = ch.config || {};

      const checksHtml = def.checks
        ? `<div class="notify-check-row">
            ${def.checks
              .map(
                (ck) => `
              <label class="notify-checkbox">
                <input type="checkbox" data-ch-id="${escapeHtml(ch.id)}" data-field="${escapeHtml(ck.key)}" ${cfg[ck.key] ? "checked" : ""} />
                <span>${escapeHtml(ck.label)}</span>
              </label>`
              )
              .join("")}
          </div>`
        : "";

      const fieldsHtml = def.fields
        .map((f) => {
          const val = cfg[f.key] ?? "";
          const hideAuth = f.authOnly && !cfg.need_login;
          const rowCls = `notify-field-row${f.type === "textarea" ? " align-top" : ""}${hideAuth ? " hidden" : ""}`;
          let inputHtml = "";

          if (f.type === "secret") {
            inputHtml = `
              <div class="secret-input-wrap">
                <input type="password" class="input" autocomplete="off" data-ch-id="${escapeHtml(ch.id)}" data-field="${escapeHtml(f.key)}" value="${escapeHtml(String(val))}" placeholder="${escapeHtml(f.placeholder || "")}" />
                <button type="button" class="secret-toggle-btn" data-toggle-secret title="显示/隐藏">${EYE_CLOSED_SVG}</button>
              </div>`;
          } else if (f.type === "textarea") {
            inputHtml = `<textarea class="input textarea" rows="3" data-ch-id="${escapeHtml(ch.id)}" data-field="${escapeHtml(f.key)}" placeholder="${escapeHtml(f.placeholder || "")}">${escapeHtml(String(val))}</textarea>`;
          } else if (f.type === "webhook-preset") {
            const opts = Object.entries(WEBHOOK_PRESETS)
              .map(([k, p]) => `<option value="${escapeHtml(k)}" ${val === k ? "selected" : ""}>${escapeHtml(p.label)}</option>`)
              .join("");
            inputHtml = `<select class="input notify-preset-select" data-ch-id="${escapeHtml(ch.id)}" data-field="preset">${opts}</select>`;
          } else {
            inputHtml = `<input type="text" class="input" data-ch-id="${escapeHtml(ch.id)}" data-field="${escapeHtml(f.key)}" value="${escapeHtml(String(val))}" placeholder="${escapeHtml(f.placeholder || "")}" />`;
          }

          return `
            <div class="${rowCls}"${f.authOnly ? ` data-auth-row="${escapeHtml(ch.id)}"` : ""}>
              <label>${escapeHtml(f.label)}</label>
              <div>${inputHtml}</div>
            </div>`;
        })
        .join("");

      return `
        <div class="notify-ch-block" data-ch-block="${escapeHtml(ch.id)}">
          <div class="notify-ch-head">
            <span class="notify-ch-title">${escapeHtml(def.title)}</span>
            <span class="notify-ch-line"></span>
            <button type="button" class="notify-del-btn" data-del-ch="${escapeHtml(ch.id)}" title="移除此推送渠道">${TRASH_SVG}</button>
          </div>
          ${checksHtml}
          ${fieldsHtml}
        </div>`;
    })
    .join("");

  // Wire field inputs -> STATE.notifyChannels
  container.querySelectorAll("[data-ch-id][data-field]").forEach((el) => {
    const chId = el.dataset.chId;
    const field = el.dataset.field;
    const syncVal = () => {
      const ch = STATE.notifyChannels.find((c) => c.id === chId);
      if (!ch) return;
      if (el.type === "checkbox") {
        ch.config[field] = el.checked;
        if (ch.type === "smtp" && field === "need_login") {
          container.querySelectorAll(`[data-auth-row="${chId}"]`).forEach((r) => r.classList.toggle("hidden", !el.checked));
        }
        if (ch.type === "smtp" && field === "use_ssl") {
          const portEl = container.querySelector(`[data-ch-id="${chId}"][data-field="port"]`);
          if (portEl && (portEl.value === "465" || portEl.value === "587" || !portEl.value)) {
            portEl.value = el.checked ? "465" : "587";
            ch.config.port = portEl.value;
          }
        }
      } else {
        ch.config[field] = el.value;
        if (ch.type === "webhook" && field === "preset") {
          const preset = WEBHOOK_PRESETS[el.value];
          if (preset && el.value !== "custom") {
            if (preset.url) {
              ch.config.url = preset.url;
              const uEl = container.querySelector(`[data-ch-id="${chId}"][data-field="url"]`);
              if (uEl) uEl.value = preset.url;
            }
            ch.config.headers = preset.headers;
            ch.config.body_template = preset.body_template;
            const hEl = container.querySelector(`[data-ch-id="${chId}"][data-field="headers"]`);
            const bEl = container.querySelector(`[data-ch-id="${chId}"][data-field="body_template"]`);
            if (hEl) hEl.value = preset.headers;
            if (bEl) bEl.value = preset.body_template;
          }
        }
      }
    };
    el.addEventListener("input", syncVal);
    el.addEventListener("change", syncVal);
  });

  // Wire eye-toggle buttons
  container.querySelectorAll("[data-toggle-secret]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const inp = btn.parentElement.querySelector("input");
      if (!inp) return;
      const showing = inp.type === "text";
      inp.type = showing ? "password" : "text";
      btn.innerHTML = showing ? EYE_CLOSED_SVG : EYE_OPEN_SVG;
    });
  });

  // Wire delete buttons
  container.querySelectorAll("[data-del-ch]").forEach((btn) => {
    btn.addEventListener("click", () => removeNotifyChannel(btn.dataset.delCh));
  });

  // Enhance webhook preset selects with our custom floating dropdown
  container.querySelectorAll(".notify-preset-select").forEach((sel) => enhanceSelect(sel));
}

async function saveNotifySettings(silent = false) {
  const payload = {
    notify_on_error: $("#set-notify-err").checked,
    notify_on_success: $("#set-notify-ok").checked,
    notify_channels: STATE.notifyChannels || [],
  };
  const updated = await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
  STATE.settings = updated;
  STATE.notifyChannels = Array.isArray(updated.notify_channels) ? updated.notify_channels : [];
  renderNotifyChannels();
  if (!silent) {
    toast("通知渠道配置已加密保存", "ok");
  }
  return updated;
}

// ---------- Settings ----------

async function loadSettings() {
  try {
    const s = await api("/api/settings");
    STATE.settings = s;
    $("#set-sched-enabled").checked = !!s.schedule_enabled;
    $("#set-sched-time").value = s.schedule_time || "07:00";
    $("#set-sched-tz").value = s.schedule_timezone || "Asia/Shanghai";
    $("#set-next-run").textContent = s.next_run ? fmtTime(s.next_run) : "未启用";
    $("#set-notify-err").checked = !!s.notify_on_error;
    $("#set-notify-ok").checked = !!s.notify_on_success;
    $("#set-ne-api-url").value = s.netease_api_base_url || "";
    STATE.notifyChannels = Array.isArray(s.notify_channels) ? s.notify_channels : [];
    renderNotifyChannels();
    applyTheme(s.ui_theme, s.ui_color_mode);
    if (s.matcher_config) {
      populateMatcherForm(s.matcher_config);
    }
  } catch (err) {
    toast(err.message, "err");
  }
}

const PRESET_LABELS = {
  strict: "严格防误配",
  balanced: "均衡推荐",
  loose: "宽松高召回",
  custom: "自定义参数",
};

function updateMatcherLabels(presetName = null) {
  $("#val-auto-score").textContent = `${$("#mc-auto-score").value} 分`;
  $("#val-review-score").textContent = `${$("#mc-review-score").value} 分`;
  $("#val-title-sim").textContent = `${$("#mc-title-sim").value}%`;
  $("#val-artist-sim").textContent = `${$("#mc-artist-sim").value}%`;
  $("#val-amb-gap").textContent = `${$("#mc-amb-gap").value} 分`;
  $("#val-max-dur").textContent = `${$("#mc-max-dur").value} 秒`;
  $("#val-exact-dur").textContent = `${$("#mc-exact-dur").value} 秒`;
  if (presetName) {
    $("#matcher-preset-badge").textContent = PRESET_LABELS[presetName] || presetName;
    $$("#matcher-preset-seg .seg-btn").forEach((b) =>
      b.classList.toggle("active", b.dataset.preset === presetName)
    );
  }
}

function setSegValue(selector, val) {
  $$(`${selector} .seg-btn`).forEach((b) => b.classList.toggle("active", b.dataset.val === val));
}

function getSegValue(selector, fallback = "off") {
  const active = $(`${selector} .seg-btn.active`);
  return active ? active.dataset.val : fallback;
}

function populateMatcherForm(cfg) {
  $("#mc-auto-score").value = cfg.auto_match_score ?? 82;
  $("#mc-review-score").value = cfg.review_score ?? 55;
  $("#mc-title-sim").value = Math.round((cfg.min_title_sim ?? 0.55) * 100);
  $("#mc-artist-sim").value = Math.round((cfg.min_artist_sim ?? 0.45) * 100);
  $("#mc-amb-gap").value = cfg.ambiguity_gap ?? 5;
  $("#mc-max-dur").value = Math.round(cfg.max_duration_diff_sec ?? 15);
  $("#mc-exact-dur").value = Math.round(cfg.exact_title_max_duration_diff_sec ?? 35);
  $("#mc-strict-ver").checked = cfg.strict_version_tags !== false;

  const bridgeMode =
    cfg.allow_cross_title_duration_bridge === false
      ? "off"
      : cfg.auto_match_duration_bridge !== false
      ? "auto"
      : "review";
  setSegValue("#mc-bridge-mode-seg", bridgeMode);

  const tvMode =
    cfg.allow_tv_size_fallback === false
      ? "off"
      : cfg.auto_match_tv_size_fallback
      ? "auto"
      : "review";
  setSegValue("#mc-tv-mode-seg", tvMode);

  updateMatcherLabels(cfg.preset || "balanced");
}

function readMatcherForm(presetOverride = null) {
  const activeBtn = $("#matcher-preset-seg .seg-btn.active");
  const preset = presetOverride || (activeBtn ? activeBtn.dataset.preset : "custom");
  const bridgeMode = getSegValue("#mc-bridge-mode-seg", "auto");
  const tvMode = getSegValue("#mc-tv-mode-seg", "review");
  return {
    preset,
    auto_match_score: Number($("#mc-auto-score").value),
    review_score: Number($("#mc-review-score").value),
    min_title_sim: Number($("#mc-title-sim").value) / 100,
    min_artist_sim: Number($("#mc-artist-sim").value) / 100,
    ambiguity_gap: Number($("#mc-amb-gap").value),
    max_duration_diff_sec: Number($("#mc-max-dur").value),
    exact_title_max_duration_diff_sec: Number($("#mc-exact-dur").value),
    strict_version_tags: $("#mc-strict-ver").checked,
    allow_cross_title_duration_bridge: bridgeMode !== "off",
    auto_match_duration_bridge: bridgeMode === "auto",
    allow_tv_size_fallback: tvMode !== "off",
    auto_match_tv_size_fallback: tvMode === "auto",
  };
}

// ---------- Event Wiring ----------

function bindEvents() {
  // Navigation
  $$(".nav-pill").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.tab)));
  $$("[data-goto]").forEach((btn) => btn.addEventListener("click", () => switchTab(btn.dataset.goto)));

  // Top-bar 3-way color mode slider
  $$("#topbar-mode-switch .mode-pill-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      saveThemePreference(document.documentElement.dataset.theme || "soft-expressive", btn.dataset.mode);
    });
  });

  // Theme cards in settings
  $$(".theme-option").forEach((card) => {
    card.addEventListener("click", () => {
      const next = card.dataset.themeCard;
      saveThemePreference(next, document.documentElement.dataset.colorMode || "auto");
    });
  });

  $$("#color-mode-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      saveThemePreference(document.documentElement.dataset.theme || "soft-expressive", btn.dataset.mode);
    });
  });

  // Login / Logout
  $("#login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    $("#login-error").classList.add("hidden");
    try {
      await api("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ password: $("#login-password").value }),
      });
      $("#auth-overlay").classList.add("hidden");
      $("#login-password").value = "";
      $("#logout-btn").classList.remove("hidden");
      loadDashboard();
    } catch (err) {
      $("#login-error").textContent = err.message;
      $("#login-error").classList.remove("hidden");
    }
  });

  $("#logout-btn").addEventListener("click", async () => {
    await api("/api/auth/logout", { method: "POST" });
    $("#auth-overlay").classList.remove("hidden");
  });

  // Dashboard buttons
  $("#btn-run-all").addEventListener("click", () => runAllTasks(false));
  $("#btn-dry-run-all").addEventListener("click", () => runAllTasks(true));
  $("#btn-bootstrap-presets").addEventListener("click", bootstrapPresets);
  $("#btn-tasks-bootstrap").addEventListener("click", bootstrapPresets);
  $("#btn-new-task").addEventListener("click", () => openTaskModal(null));
  $("#btn-refresh-logs").addEventListener("click", loadLogs);
  $("#btn-clear-logs").addEventListener("click", async () => {
    if (!confirm("确定清空全部历史同步日志吗？（不会影响已匹配的歌曲缓存与同步任务）")) return;
    try {
      const res = await api("/api/runs", { method: "DELETE" });
      toast(`已清空 ${res.deleted || 0} 条同步日志`, "ok");
      await loadLogs();
      await loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Task Modal
  $("#close-task-modal").addEventListener("click", () => $("#task-modal").classList.add("hidden"));
  $("#cancel-task-modal").addEventListener("click", () => $("#task-modal").classList.add("hidden"));
  $("#tf-source-type").addEventListener("change", updateTaskFormVisibility);
  $("#tf-update-mode").addEventListener("change", updateTaskFormVisibility);

  $("#btn-load-ne-playlists").addEventListener("click", async () => {
    try {
      const res = await api("/api/netease/playlists");
      STATE.nePlaylistsCache = res.playlists || [];
      const sel = $("#tf-ne-playlist-select");
      sel.innerHTML =
        `<option value="">-- 选择网易云歌单 --</option>` +
        STATE.nePlaylistsCache
          .map((p) => `<option value="${escapeHtml(p.id)}" data-name="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${p.track_count}首)</option>`)
          .join("");
      setCustomSelectVisible(sel, true);
      refreshCustomSelect(sel);
      toast(`已拉取 ${STATE.nePlaylistsCache.length} 个网易云歌单`, "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#tf-ne-playlist-select").addEventListener("change", (e) => {
    const opt = e.target.selectedOptions[0];
    if (e.target.value) {
      $("#tf-source-playlist-id").value = e.target.value;
      if (!$("#tf-name").value.trim()) $("#tf-name").value = `网易云 · ${opt.dataset.name}`;
      if (!$("#tf-target-name").value.trim()) $("#tf-target-name").value = opt.dataset.name;
    }
  });

  $("#btn-load-am-playlists").addEventListener("click", async () => {
    try {
      const res = await api("/api/apple/playlists");
      STATE.amPlaylistsCache = res.playlists || [];
      const sel = $("#tf-am-playlist-select");
      sel.innerHTML =
        `<option value="">-- 绑定已有 Apple Music 歌单 --</option>` +
        STATE.amPlaylistsCache
          .map((p) => `<option value="${escapeHtml(p.id)}" data-name="${escapeHtml(p.name)}">${escapeHtml(p.name)} (${escapeHtml(p.id)})</option>`)
          .join("");
      setCustomSelectVisible(sel, true);
      refreshCustomSelect(sel);
      toast(`已拉取 ${STATE.amPlaylistsCache.length} 个 Apple Music 歌单`, "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#tf-am-playlist-select").addEventListener("change", (e) => {
    const opt = e.target.selectedOptions[0];
    if (e.target.value) {
      $("#tf-target-id").value = e.target.value;
      $("#tf-target-name").value = opt.dataset.name || $("#tf-target-name").value;
    }
  });

  $("#btn-desc-template-help").addEventListener("click", () => {
    const panel = $("#tf-desc-template-help");
    const btn = $("#btn-desc-template-help");
    const willShow = panel.classList.contains("hidden");
    panel.classList.toggle("hidden", !willShow);
    btn.classList.toggle("active", willShow);
    btn.setAttribute("aria-expanded", willShow ? "true" : "false");
    if (willShow) renderDescTemplatePreview();
  });

  $("#btn-desc-template-reset").addEventListener("click", () => {
    $("#tf-desc-template").value = DEFAULT_PLAYLIST_DESC_TEMPLATE;
    renderDescTemplatePreview();
  });

  ["#tf-desc-template", "#tf-name", "#tf-target-name"].forEach((sel) => {
    $(sel).addEventListener("input", renderDescTemplatePreview);
  });

  $$(".help-var-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      const token = chip.dataset.var || "";
      const input = $("#tf-desc-template");
      if (!token || !input) return;
      const start = input.selectionStart ?? input.value.length;
      const end = input.selectionEnd ?? input.value.length;
      input.value = input.value.slice(0, start) + token + input.value.slice(end);
      const nextPos = start + token.length;
      input.focus();
      input.setSelectionRange(nextPos, nextPos);
      renderDescTemplatePreview();
    });
  });

  $("#task-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = $("#tf-id").value;
    const payload = {
      name: $("#tf-name").value.trim(),
      source_type: $("#tf-source-type").value,
      source_playlist_id: $("#tf-source-playlist-id").value.trim(),
      heartbeat_count: Number($("#tf-hb-count").value || 40),
      heartbeat_seed_song_id: $("#tf-hb-seed").value.trim(),
      target_playlist_name: $("#tf-target-name").value.trim(),
      target_playlist_id: $("#tf-target-id").value.trim(),
      playlist_description_template: $("#tf-desc-template").value.trim(),
      update_mode: $("#tf-update-mode").value,
      sync_delete: $("#tf-sync-delete").checked,
      archive_retention_days: Number($("#tf-retention").value || 7),
      enabled: $("#tf-enabled").checked,
    };
    try {
      if (id) {
        await api(`/api/tasks/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        toast("任务更新成功", "ok");
      } else {
        await api("/api/tasks", { method: "POST", body: JSON.stringify(payload) });
        toast("任务创建成功", "ok");
      }
      $("#task-modal").classList.add("hidden");
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Accounts
  $("#btn-ne-qr").addEventListener("click", startQrLogin);

  $("#ne-cookie-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const res = await api("/api/netease/cookie", {
        method: "POST",
        body: JSON.stringify({ cookie: $("#ne-cookie-input").value }),
      });
      $("#ne-cookie-input").value = "";
      toast(`网易云 Cookie 验证成功：${res.profile?.nickname || ""}`, "ok");
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-ne-logout").addEventListener("click", async () => {
    await api("/api/netease/logout", { method: "POST" });
    toast("已退出网易云登录", "ok");
    loadDashboard();
  });

  $("#am-cred-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      media_user_token: $("#am-mut-input").value.trim(),
      storefront: $("#am-sf-input").value.trim().toLowerCase() || "cn",
    };
    const devVal = $("#am-dev-input").value.trim();
    if (devVal) payload.developer_token = devVal;
    try {
      await api("/api/apple/credentials", { method: "POST", body: JSON.stringify(payload) });
      $("#am-mut-input").value = "";
      $("#am-dev-input").value = "";
      toast("Apple Music 凭据已加密保存", "ok");
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-am-verify").addEventListener("click", async () => {
    toast("正在校验 Apple Music 凭据并自动同步 Developer Token...");
    try {
      const mutVal = $("#am-mut-input").value.trim();
      const devVal = $("#am-dev-input").value.trim();
      const sfVal = $("#am-sf-input").value.trim().toLowerCase() || "cn";
      if (mutVal || devVal) {
        const savePayload = { media_user_token: mutVal, storefront: sfVal };
        if (devVal) savePayload.developer_token = devVal;
        await api("/api/apple/credentials", { method: "POST", body: JSON.stringify(savePayload) });
        $("#am-mut-input").value = "";
        $("#am-dev-input").value = "";
      }
      const res = await api("/api/apple/verify", { method: "POST" });
      toast(`校验成功！检测到区服 ${(res.detected_storefront || "").toUpperCase()}`, "ok");
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-am-logout").addEventListener("click", async () => {
    await api("/api/apple/logout", { method: "POST" });
    toast("已清除 Apple Music 凭据", "ok");
    loadDashboard();
  });

  // Match filters & search
  $$("#match-filter-bar .chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      STATE.matchStatus = chip.dataset.status;
      $$("#match-filter-bar .chip").forEach((c) => c.classList.toggle("active", c === chip));
      loadMatches();
    });
  });

  let searchTimer = null;
  $("#match-search-input").addEventListener("input", (e) => {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => {
      STATE.matchSearch = e.target.value;
      loadMatches();
    }, 250);
  });

  $("#match-task-filter").addEventListener("change", (e) => {
    STATE.matchTaskId = e.target.value;
    loadMatches();
  });

  // Bind modal & Run modal
  $("#close-bind-modal").addEventListener("click", () => $("#bind-modal").classList.add("hidden"));
  $("#bind-search-form").addEventListener("submit", (e) => {
    e.preventDefault();
    performManualAppleSearch();
  });
  $("#close-run-modal").addEventListener("click", () => $("#run-modal").classList.add("hidden"));

  // Settings form (schedule & external NetEase API)
  $("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      schedule_enabled: $("#set-sched-enabled").checked,
      schedule_time: $("#set-sched-time").value,
      schedule_timezone: $("#set-sched-tz").value.trim() || "Asia/Shanghai",
      netease_api_base_url: $("#set-ne-api-url").value.trim(),
    };
    try {
      const updated = await api("/api/settings", { method: "PUT", body: JSON.stringify(payload) });
      $("#set-next-run").textContent = updated.next_run ? fmtTime(updated.next_run) : "未启用";
      toast("定时与高级设置已保存并生效", "ok");
      loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    }
  });

  // Multi-channel Notification Add Menu + Save + Test
  const notifyWrap = $("#notify-add-wrap");
  const btnAddNotify = $("#btn-add-notify-menu");
  if (btnAddNotify && notifyWrap) {
    btnAddNotify.addEventListener("click", (e) => {
      e.stopPropagation();
      const willOpen = !notifyWrap.classList.contains("open");
      notifyWrap.classList.toggle("open", willOpen);
      btnAddNotify.setAttribute("aria-expanded", willOpen ? "true" : "false");
    });
    $$("#add-notify-menu .notify-menu-item").forEach((item) => {
      item.addEventListener("click", () => {
        notifyWrap.classList.remove("open");
        btnAddNotify.setAttribute("aria-expanded", "false");
        addNotifyChannel(item.dataset.channel);
      });
    });
    document.addEventListener("click", (e) => {
      if (!notifyWrap.contains(e.target)) {
        notifyWrap.classList.remove("open");
        btnAddNotify.setAttribute("aria-expanded", "false");
      }
    });
  }

  $("#btn-save-notify").addEventListener("click", async () => {
    try {
      await saveNotifySettings(false);
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-test-notify").addEventListener("click", async () => {
    const btn = $("#btn-test-notify");
    const orig = btn.textContent;
    btn.disabled = true;
    btn.textContent = "发送中...";
    try {
      await saveNotifySettings(true);
      const res = await api("/api/settings/test-notify", { method: "POST" });
      const results = res.results || [];
      const okCnt = results.filter((r) => r.ok).length;
      const failList = results.filter((r) => !r.ok);
      if (failList.length === 0) {
        toast(`测试通知发送成功（共 ${okCnt} 个渠道）`, "ok");
      } else if (okCnt > 0) {
        toast(`部分渠道成功（${okCnt}/${results.length}），失败：${failList.map((f) => `${f.label}(${f.error || f.status})`).join("、")}`, "err");
      } else {
        toast(`测试通知发送失败：${failList.map((f) => `${f.label}(${f.error || f.status})`).join("、")}`, "err");
      }
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btn.disabled = false;
      btn.textContent = orig;
    }
  });

  // Matcher strictness tuning
  $$("#matcher-preset-seg .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = btn.dataset.preset;
      const presets = STATE.settings?.matcher_presets || {};
      if (presets[preset]) {
        populateMatcherForm(presets[preset]);
      } else {
        updateMatcherLabels(preset);
      }
    });
  });

  $$("#matcher-form .range-input, #matcher-form .switch").forEach((el) => {
    el.addEventListener("input", () => updateMatcherLabels("custom"));
    el.addEventListener("change", () => updateMatcherLabels("custom"));
  });

  ["#mc-bridge-mode-seg", "#mc-tv-mode-seg"].forEach((segSel) => {
    $$(`${segSel} .seg-btn`).forEach((btn) => {
      btn.addEventListener("click", () => {
        setSegValue(segSel, btn.dataset.val);
        updateMatcherLabels("custom");
      });
    });
  });

  $("#matcher-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const cfg = readMatcherForm();
      const updated = await api("/api/settings", {
        method: "PUT",
        body: JSON.stringify({ matcher_config: cfg }),
      });
      STATE.settings = updated;
      populateMatcherForm(updated.matcher_config);
      toast("匹配算法参数已保存生效", "ok");
    } catch (err) {
      toast(err.message, "err");
    }
  });

  const runBatchRematch = async (scope, triggerBtn) => {
    const btnPending = $("#btn-rematch-pending");
    const btnAll = $("#btn-rematch-all");
    const rematchSel = $("#rematch-task-filter");
    const taskId = rematchSel ? rematchSel.value : "";
    const taskLabel =
      rematchSel && rematchSel.selectedOptions[0] ? rematchSel.selectedOptions[0].textContent : "全部歌单";
    const origText = triggerBtn.textContent;
    btnPending.disabled = true;
    btnAll.disabled = true;
    triggerBtn.textContent = "重匹配中...";
    try {
      const cfg = readMatcherForm();
      await api("/api/settings", { method: "PUT", body: JSON.stringify({ matcher_config: cfg }) });
      toast(`正在按新参数重匹配「${taskLabel}」（已有候选瞬时重算）...`);
      startProgressPolling();
      const qs = taskId ? `scope=${scope}&task_id=${encodeURIComponent(taskId)}` : `scope=${scope}`;
      const res = await api(`/api/matches/rematch-batch?${qs}`, { method: "POST" });
      if (res.rate_limited) {
        toast(
          `部分联网补搜触发 Apple 限流 (429) 已熔断，已完成本地重算 ${res.local_rescored || 0} 首，请稍后再试`,
          "err"
        );
      } else {
        toast(
          `「${res.task_name || taskLabel}」重匹配完成：共 ${res.processed} 首（本地瞬时重算 ${res.local_rescored || 0} 首 · 联网检索 ${res.api_searched || 0} 首），待处理 ${res.counts?.pending ?? 0} 首`,
          "ok"
        );
      }
      await loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      btnPending.disabled = false;
      btnAll.disabled = false;
      triggerBtn.textContent = origText;
      await pollProgressOnce();
    }
  };
  $("#btn-rematch-pending").addEventListener("click", (e) => runBatchRematch("pending", e.currentTarget));
  $("#btn-rematch-all").addEventListener("click", (e) => runBatchRematch("all", e.currentTarget));

  // Full Config Export & Import
  $("#btn-export-config").addEventListener("click", async () => {
    const incTasks = $("#exp-include-tasks").checked;
    const incSecrets = $("#exp-include-secrets").checked;
    try {
      const data = await api(
        `/api/settings/export?include_tasks_and_matches=${incTasks ? "true" : "false"}&include_secrets=${incSecrets ? "true" : "false"}`
      );
      const now = new Date();
      const stamp =
        `${now.getFullYear()}${String(now.getMonth() + 1).padStart(2, "0")}${String(now.getDate()).padStart(2, "0")}-` +
        `${String(now.getHours()).padStart(2, "0")}${String(now.getMinutes()).padStart(2, "0")}`;
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = `cloudpulse-config-${stamp}.json`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      toast(
        `已导出配置（${(data.tasks || []).length} 个任务，${(data.track_matches || []).length} 条曲目映射${incSecrets ? "，含凭据与密钥" : "，已脱敏"}）`,
        "ok"
      );
    } catch (err) {
      toast(err.message, "err");
    }
  });

  $("#btn-import-config").addEventListener("click", () => {
    const fileInput = $("#import-config-file");
    fileInput.value = "";
    fileInput.click();
  });

  $("#import-config-file").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      let parsed;
      try {
        parsed = JSON.parse(text);
      } catch {
        throw new Error("所选文件不是合法的 JSON 格式");
      }
      if (!parsed || parsed.schema !== "cloudpulse_backup") {
        throw new Error("不是 CloudPulse 导出的配置文件");
      }
      const replaceTasks = $("#imp-replace-tasks").checked;
      const summaryPreview = [
        "确认导入此配置文件吗？",
        `• 文件：${file.name}`,
        `• 包含同步任务：${Array.isArray(parsed.tasks) ? parsed.tasks.length : 0} 个（${replaceTasks ? "覆盖现有任务" : "智能合并"}）`,
        `• 包含歌曲映射：${Array.isArray(parsed.track_matches) ? parsed.track_matches.length : 0} 条`,
        `• 包含账号凭据与推送密钥：${parsed.includes_secrets ? "是" : "否"}`,
      ].join("\n");
      if (!confirm(summaryPreview)) return;

      const res = await api("/api/settings/import", {
        method: "POST",
        body: JSON.stringify({ backup: parsed, replace_tasks: replaceTasks }),
      });
      const sm = res.summary || {};
      toast(
        `配置导入成功：已恢复全局设置、${sm.tasks_imported || 0} 个任务、${sm.matches_imported || 0} 条映射${sm.credentials_restored ? "及账号凭据" : ""}`,
        "ok"
      );
      await loadSettings();
      await loadDashboard();
    } catch (err) {
      toast(err.message, "err");
    } finally {
      e.target.value = "";
    }
  });
}

// ---------- Custom Themed 24h Time Picker ----------

function initTimePicker() {
  const wrap = $("#sched-time-picker");
  const input = $("#set-sched-time");
  const btn = $("#btn-time-picker");
  const hoursEl = $("#tp-hours");
  const minsEl = $("#tp-minutes");
  if (!wrap || !input || !btn || !hoursEl || !minsEl) return;

  hoursEl.innerHTML = Array.from({ length: 24 }, (_, h) => {
    const val = String(h).padStart(2, "0");
    return `<button type="button" class="tp-item" data-hour="${val}">${val}</button>`;
  }).join("");

  minsEl.innerHTML = Array.from({ length: 60 }, (_, m) => {
    const val = String(m).padStart(2, "0");
    return `<button type="button" class="tp-item" data-min="${val}">${val}</button>`;
  }).join("");

  const parseHM = () => {
    const m = /^(\d{1,2}):(\d{1,2})$/.exec((input.value || "").trim());
    let hh = m ? Math.min(23, Math.max(0, parseInt(m[1], 10))) : 7;
    let mm = m ? Math.min(59, Math.max(0, parseInt(m[2], 10))) : 0;
    return [String(hh).padStart(2, "0"), String(mm).padStart(2, "0")];
  };

  const syncSelection = (scroll = false) => {
    const [hh, mm] = parseHM();
    hoursEl.querySelectorAll(".tp-item").forEach((el) => {
      const sel = el.dataset.hour === hh;
      el.classList.toggle("selected", sel);
      if (sel && scroll) el.scrollIntoView({ block: "nearest" });
    });
    minsEl.querySelectorAll(".tp-item").forEach((el) => {
      const sel = el.dataset.min === mm;
      el.classList.toggle("selected", sel);
      if (sel && scroll) el.scrollIntoView({ block: "nearest" });
    });
  };

  const setOpen = (open) => {
    wrap.classList.toggle("open", open);
    btn.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) syncSelection(true);
  };

  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    setOpen(!wrap.classList.contains("open"));
  });

  input.addEventListener("focus", () => setOpen(true));
  input.addEventListener("input", () => syncSelection(false));
  input.addEventListener("blur", () => {
    const [hh, mm] = parseHM();
    input.value = `${hh}:${mm}`;
  });

  hoursEl.addEventListener("click", (e) => {
    const item = e.target.closest(".tp-item");
    if (!item) return;
    const [, mm] = parseHM();
    input.value = `${item.dataset.hour}:${mm}`;
    syncSelection(false);
  });

  minsEl.addEventListener("click", (e) => {
    const item = e.target.closest(".tp-item");
    if (!item) return;
    const [hh] = parseHM();
    input.value = `${hh}:${item.dataset.min}`;
    syncSelection(false);
    setOpen(false);
  });

  document.addEventListener("click", (e) => {
    if (!wrap.contains(e.target)) setOpen(false);
  });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") setOpen(false);
  });
}

// ---------- Boot ----------

async function init() {
  applyTheme(
    localStorage.getItem("cloudpulse_theme") || "soft-expressive",
    localStorage.getItem("cloudpulse_color_mode") || "auto"
  );
  // Enhance all <select> controls with spring-animated custom floating dropdowns
  [
    "#match-task-filter",
    "#rematch-task-filter",
    "#tf-source-type",
    "#tf-update-mode",
    "#tf-ne-playlist-select",
    "#tf-am-playlist-select",
  ].forEach((sel) => enhanceSelect($(sel)));
  initTimePicker();
  bindEvents();

  try {
    const st = await api("/api/auth/status");
    if (st.password_enabled) {
      $("#logout-btn").classList.remove("hidden");
    }
  } catch {
    // ignore
  }
  await loadDashboard();
  const running = await pollProgressOnce();
  if (running) startProgressPolling();
}

window.runSingleTask = runSingleTask;
window.openEditTask = openEditTask;
window.deleteTask = deleteTask;
window.toggleTaskEnabled = toggleTaskEnabled;
window.inspectRun = inspectRun;
window.bindCandidate = bindCandidate;
window.ignoreSong = ignoreSong;
window.rematchSong = rematchSong;
window.openManualBind = openManualBind;

init();

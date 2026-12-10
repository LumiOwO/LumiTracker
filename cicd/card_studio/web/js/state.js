// Studio-internal Chinese lookup labels (internal maintainer tool; no multi-locale layer)
const NO_BATCH_MSG = "请先选择或拉取一个更新批次";
const APP_ONLY_VERSION = "_app_release";
function isAppOnlyMode() {
    return state.version === APP_ONLY_VERSION || state.batch?.mode === "app_only";
}

function mergeAppOnlyWorkflow(batch) {
    if (!isAppOnlyMode() || !state.batch || !batch) return;
    if (state.batch.app_props_key !== batch.app_props_key) {
        state.batch.manual_checklist = batch.manual_checklist || {};
        state.batch.app_props_key = batch.app_props_key || "";
        state.pipelineProgress = null;
        state.s3ReleaseSummary = null;
        resetUndo();
    }
    state.batch.workflow_state = { ...batch.workflow_state };
    if (state.batch.changelog_draft !== batch.changelog_draft || state.batch.patch_notes_draft !== batch.patch_notes_draft) {
        state.batch.workflow_state.release_dry_run_ok = false;
    }
}
const SOURCE_NAMES = {
    yatta: "Yatta 三语库",
    cardsquare: "卡牌广场",
    obc: "米游社 OBC",
    miyoushe: "米游社公告",
};
const TOKEN_DECISION_LABELS = {
    pending: "待定",
    include: "收录",
    ignore_non_hand: "忽略",
    defer_variant: "暂存",
};

const state = {
    meta: null,
    batches: [],
    version: "",
    batch: null,
    reviewHints: null,
    qqPaste: null,
    rollbackInfo: { available: false },
    dirty: false,
    pendingSave: false,
    saveError: false,
    editRevision: 0,
    undoStack: [],
    logSeq: 0,
    stage: 1,
    s2Mode: "detail", // "ai" | "detail" | "overview"
    onlyNewCards: false,
    activeOverviewDeck: 0,
    shareDecodeErrors: [],
    expandedAiGroups: {},
    selected: null,   // { kind: "characters"|"actions"|"tokens"|"token_candidates"|"artifacts"|"patches", index: 0 }
    expandArtifacts: false,
    imgBust: Date.now(),
    online: true,
    serverIdentity: null,
    activeJob: null,
    activeJobs: new Map(),
    busyDomains: new Map(),
    stage1Busy: "",
    stage3Busy: false,
    pipelineProgress: null,
    s3Summary: null,
    testDecks: [],
    s3ReleaseSummary: null,
    eagleStatus: null,
    credVerify: null,
    credVerifying: false,
    uiTasks: new Map(),
    buttonTaskSnapshots: new Map(),
    qqRemoteDiff: null,
    qqRemoteResult: null,
    manualPatchOpen: false,
    manualPatchDraft: { kind: "action", query: "", cardId: "", mode: "cost_elem", field: "cost", newElement: "", newCost: "", newValue: "" },
    enrichingTokenIdx: null,
    s2SeenSnapshots: new Set(),
};

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");

function svgIcon(name, size = 14) {
    if (name === "spinner") {
        return `<span class="btn-spinner" style="width:${size}px;height:${size}px" aria-hidden="true"></span>`;
    }
    if (name === "play") {
        return `<svg class="ui-icon" width="${size}" height="${size}" viewBox="0 0 16 16" fill="currentColor" stroke="none" aria-hidden="true"><path d="M4.5 3.1L12.8 8L4.5 12.9Z"/></svg>`;
    }
    const paths = {
        check: "M3 8.2L6.4 11.5L13 4.8",
        cross: "M4 4l8 8M12 4l-8 8",
        pause: "M5.5 3.5v9M10.5 3.5v9",
        chevron: "M6 3.5L10.5 8L6 12.5",
        rollback: "M3.5 6.5H10a3.5 3.5 0 1 1 0 7H6M3.5 6.5L6.5 3.5M3.5 6.5L6.5 9.5",
    };
    const d = paths[name] || paths.check;
    return `<svg class="ui-icon" width="${size}" height="${size}" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${d}"/></svg>`;
}

function toast(msg, kind = "info") {
    const el = $("toast");
    el.textContent = msg;
    el.className = "toast " + (kind === "ok" ? "ok" : kind === "err" ? "err" : "");
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.add("hidden"), 3000);
}
let saveInFlight = null;
let saveQueued = false;
let saveTimer = null;
let undoCoalesce = { key: "", at: 0 };
const DRAFT_WORKFLOW_KEYS = [
    "share_ids_reviewed",
    "snapshots_reviewed",
    "triage_reviewed",
    "artifacts_reviewed",
    "patches_reviewed",
];
function draftWorkflow(workflow) {
    return Object.fromEntries(DRAFT_WORKFLOW_KEYS.filter(key => key in (workflow || {})).map(key => [key, workflow[key]]));
}
let lastSaveUiKey = "";
function renderSaveStatus() {
    const offline = state.pendingSave && !state.online;
    const key = `${offline ? 1 : 0}|${state.saveError ? 1 : 0}|${state.pendingSave ? 1 : 0}|${state.undoStack.length}`;
    if (key === lastSaveUiKey) return;
    lastSaveUiKey = key;
    const status = $("saveStatus");
    const wrap = $("saveStateWrap");
    const visible = offline || state.saveError || state.pendingSave;
    if (wrap) wrap.classList.toggle("hidden", !visible);
    if (status) {
        status.className = offline ? "save-offline" : state.saveError ? "save-error" : state.pendingSave ? "save-busy" : "muted";
        status.classList.toggle("hidden", !visible);
        if (offline) {
            status.textContent = "断线暂存（重连后自动保存）";
            status.title = status.textContent;
        } else if (state.saveError) {
            status.textContent = "保存失败";
            status.title = status.textContent;
        } else if (state.pendingSave) {
            status.textContent = "保存中...";
            status.title = status.textContent;
        } else {
            status.textContent = "";
            status.title = "";
        }
    }
    $("btnRetrySave").classList.toggle("hidden", !state.saveError || offline);
    $("btnUndoDraft").disabled = !state.undoStack.length;
}
function setDirty(flag = true, immediate = false, scope = "draft") {
    state.dirty = flag;
    state.pendingSave = flag;
    if (flag) {
        state.editRevision++;
        if (state.batch && state.batch.workflow_state) {
            if (scope === "changelog") {
                state.batch.workflow_state.release_dry_run_ok = false;
            } else if (scope !== "checklist" && !state.batch.workflow_state.applied) {
                state.batch.workflow_state.dry_run_ok = false;
            }
            updateTopStageBadges();
        }
        scheduleAutoSave(immediate);
    } else {
        state.saveError = false;
        renderSaveStatus();
    }
}
function pushUndoSnapshot(coalesceKey = "") {
    if (!state.batch) return;
    const now = Date.now();
    if (!coalesceKey || coalesceKey !== undoCoalesce.key || now - undoCoalesce.at >= 800) {
        state.undoStack.push(JSON.parse(JSON.stringify(state.batch)));
        if (state.undoStack.length > 30) state.undoStack.shift();
    }
    undoCoalesce = { key: coalesceKey, at: now };
    renderSaveStatus();
}
function resetUndo() {
    state.undoStack = [];
    state.onlyNewCards = false;
    state.activeOverviewDeck = 0;
    state.shareDecodeErrors = [];
    state.expandedAiGroups = {};
    undoCoalesce = { key: "", at: 0 };
    renderSaveStatus();
}
function undoDraftEdit() {
    if (!state.undoStack.length) return;
    const current = state.batch;
    state.batch = state.undoStack.pop();
    state.batch.workflow_state = { ...current.workflow_state, ...draftWorkflow(state.batch.workflow_state) };
    state.batch.announcement = current.announcement;
    state.batch.sources_status = current.sources_status;
    undoCoalesce = { key: "", at: 0 };
    $("changelogInput").value = state.batch.changelog_draft || "";
    if ($("patchNotesInput")) $("patchNotesInput").value = state.batch.patch_notes_draft || "";
    const notesChanged = current.changelog_draft !== state.batch.changelog_draft
        || current.patch_notes_draft !== state.batch.patch_notes_draft;
    if (notesChanged) setDirty(true, false, "changelog");
    else setDirty(true, true);
    renderAll();
    toast("已撤销上一步修改", "ok");
}
function scheduleAutoSave(immediate = false) {
    if (!state.batch) return;
    state.pendingSave = true;
    state.saveError = false;
    clearTimeout(saveTimer);
    renderSaveStatus();
    if (!state.online) return;
    if (saveInFlight) { saveQueued = true; return; }
    if (immediate) return flushAutoSave();
    saveTimer = setTimeout(flushAutoSave, 400);
}
async function flushAutoSave() {
    clearTimeout(saveTimer);
    if (saveInFlight) {
        saveQueued = state.pendingSave;
        return saveInFlight;
    }
    if (!state.batch || !state.pendingSave) return true;
    if (!state.online) { renderSaveStatus(); return false; }
    saveInFlight = (async () => {
        do {
            saveQueued = false;
            const revision = state.editRevision;
            const version = state.version;
            const payload = {
                ...state.batch,
                ...(isAppOnlyMode() ? { app_props_key: state.batch.app_props_key || "" } : {}),
                share_codes: state.batch.share_codes ?? { input_codes: [], analysis: null },
                changelog_draft: state.batch.changelog_draft ?? "",
                patch_notes_draft: state.batch.patch_notes_draft ?? "",
                manual_checklist: state.batch.manual_checklist ?? {},
                hints_review: state.batch.hints_review ?? null,
                workflow_state: draftWorkflow(state.batch.workflow_state),
            };
            // Server-owned announcement and execution checkpoints are not draft edits.
            delete payload.announcement;
            const res = await api(`/api/batch/${encodeURIComponent(version)}/save`, {
                method: "POST", body: JSON.stringify(payload),
            });
            if (!res.ok) {
                state.saveError = !res.network_error;
                state.pendingSave = true;
                renderSaveStatus();
                return false;
            }
            if (version === APP_ONLY_VERSION && version === state.version) mergeAppOnlyWorkflow(res.batch);
            // Responses acknowledge snapshots; they never replace a newer draft.
            if (revision === state.editRevision && version === state.version) { saveQueued = false; setDirty(false); }
            else saveQueued = true;
        } while (saveQueued && state.online);
        return !state.pendingSave;
    })();
    try { return await saveInFlight; }
    finally {
        saveInFlight = null;
        renderSaveStatus();
        if (saveQueued && state.pendingSave && state.online && !state.saveError) return await flushAutoSave();
    }
}
async function api(url, opts = {}) {
    try {
        const res = await fetch(url, { headers: { "Content-Type": "application/json" }, ...opts });
        const data = await res.json().catch(() => ({ ok: false, error: `HTTP ${res.status}` }));
        if (!res.ok && data.ok !== false) data.ok = false;
        data.http_status = res.status;
        if (!url.startsWith("/api/logs") && (opts.method && opts.method !== "GET" || !res.ok)) void refreshLogs();
        return data;
    } catch (err) {
        setOnline(false);
        if (!url.startsWith("/api/logs")) void refreshLogs();
        return { ok: false, network_error: true, error: "后台服务已断开，请重新启动后重试。" };
    }
}

let lastOnlineUi = null;
function updateDisconnectBannerText() {
    const el = $("disconnectBannerText");
    if (!el) return;
    el.textContent = state.shuttingDown
        ? "Card Studio 服务已手动关闭，可安全关闭此标签页；如需继续使用请重新双击 cicd/card_studio.bat 后点击重连。"
        : "后台服务已断开（可能关闭了控制台窗口）。重新双击 cicd/card_studio.bat 启动后将自动重连，当前界面修改将暂存，重连后自动保存。";
}
function setOnline(online) {
    state.online = online;
    if (online) state.shuttingDown = false;
    updateDisconnectBannerText();
    if (lastOnlineUi !== online) {
        lastOnlineUi = online;
        const conn = $("connectionStatus");
        if (conn) {
            conn.className = `pill ${online ? "ok" : "warn offline"}`;
            conn.classList.toggle("hidden", online);
            conn.innerHTML = `<span class="dot-ind ${online ? "dot-ok" : "dot-err"}"></span>${online ? "服务在线" : "服务已断开"}`;
        }
        $("disconnectBanner").classList.toggle("hidden", online);
    }
    renderSaveStatus();
}

function openLogBar() {
    const bar = $("logBar");
    if (!bar) return;
    bar.classList.remove("collapsed");
    void refreshLogs();
}

function classifyLogLine(line) {
    const raw = String(line || "");
    const stripped = raw.replace(/\berror=\s*$/i, "");
    if (
        /Failed to dispose a retired game watcher|Game watcher did not finish orderly shutdown/i.test(stripped) ||
        /\[exit 3\]（含预期 OBSERVED\/XFAIL/.test(stripped)
    ) {
        return "";
    }
    if (
        /(?:error|exception)\b/i.test(stripped) ||
        /\b(fatal|traceback|failed)\b/i.test(stripped) ||
        /\bstatus=[45]\d\d\b/i.test(stripped) ||
        /\berror=\S/i.test(stripped) ||
        /\[exit\s+[1-9]\d*\]/i.test(stripped)
    ) {
        return "log-err";
    }
    if (/\b(warn|warning|skipped|timeout)\b/i.test(stripped) || /已中断|警告/.test(stripped)) {
        return "log-warn";
    }
    if (/===\s*\[.*\]\s*===/.test(stripped)) {
        return "log-head";
    }
    if (/:\s*PASS\b|\bcompleted:|Database Updated\./i.test(stripped)) {
        return "log-ok";
    }
    return "";
}

function appendLogLines(lines, reset = false) {
    const body = $("logBarBody");
    if (!body) return;
    const list = Array.isArray(lines) ? lines : [String(lines ?? "")];
    const html = list.map(line => {
        const cls = classifyLogLine(line);
        return `<div class="log-line${cls ? " " + cls : ""}">${esc(line)}</div>`;
    }).join("");
    if (reset) {
        body.innerHTML = html;
    } else if (html) {
        if (typeof body.insertAdjacentHTML === "function") body.insertAdjacentHTML("beforeend", html);
        else body.innerHTML = (body.innerHTML || "") + html;
    }
}

function syncPrimaryActiveJob() {
    const first = state.activeJobs.values().next().value || null;
    state.activeJob = first;
}

function interruptActiveJob(onlyJobId = null) {
    if (onlyJobId) {
        const entry = state.activeJobs.get(onlyJobId);
        if (!entry) return;
        clearTimeout(entry.timer);
        state.activeJobs.delete(onlyJobId);
        endDomainBusy(entry.domain);
        endUiTask(entry.taskKey);
        syncPrimaryActiveJob();
        if (!state.activeJobs.size) {
            state.stage1Busy = "";
            state.stage3Busy = false;
        }
        appendLogLines(["[系统] 后台服务已重启，原进行中的任务已中断"], false);
        if (typeof renderFetchButton === "function") renderFetchButton();
        if (typeof renderStage3 === "function") renderStage3();
        return;
    }
    const hadAny = state.activeJobs.size > 0 || !!state.activeJob;
    if (!hadAny) return;
    for (const entry of state.activeJobs.values()) {
        clearTimeout(entry.timer);
        endDomainBusy(entry.domain);
        endUiTask(entry.taskKey);
    }
    state.activeJobs.clear();
    if (state.activeJob) {
        clearTimeout(state.activeJob.timer);
        if (state.activeJob.id) endUiTask(`job:${state.activeJob.id}`);
        state.activeJob = null;
    }
    state.busyDomains.clear();
    state.stage1Busy = "";
    state.stage3Busy = false;
    appendLogLines(["[系统] 后台服务已重启，原进行中的任务已中断"], false);
    if (typeof renderFetchButton === "function") renderFetchButton();
    if (typeof renderStage3 === "function") renderStage3();
}

let heartbeatBusy = false;
async function checkHeartbeat(force = false) {
    if (heartbeatBusy || (state.shuttingDown && !force)) return;
    heartbeatBusy = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 2500);
    try {
        const ping = await api("/api/ping", { signal: controller.signal });
        if (!ping.ok || ping.app !== "lumitracker-card-studio") { setOnline(false); return; }
        const identity = `${ping.pid}:${ping.started_at}`;
        const restarted = state.serverIdentity !== null && state.serverIdentity !== identity;
        const reconnected = !state.online;
        state.serverIdentity = identity;
        setOnline(true);
        const subText = ping.worktree_name || "Card Studio";
        if ($("metaSub").textContent !== subText) $("metaSub").textContent = subText;
        if (reconnected || restarted) {
            await refreshLogs(restarted);
            if (restarted) interruptActiveJob();
            const hadPendingSave = state.pendingSave || state.dirty;
            if (hadPendingSave) await flushAutoSave();
            else {
                const res = await api("/api/state");
                if (res.ok) updateStudioMeta(res);
                await refreshBatchList();
                if (state.version && !state.dirty) await loadBatchByVersion(state.version, false, true);
            }
            if (state.online) toast(hadPendingSave
                ? "已重新连接后台服务，保留的修改正在自动保存。"
                : "已重新连接后台服务。", "ok");
        }
        if (state.stage === 3 && state.online && typeof refreshEagleOnlineStatus === "function") {
            void refreshEagleOnlineStatus(true);
        }
    } finally {
        clearTimeout(timeout);
        heartbeatBusy = false;
    }
}

$("btnReconnect").addEventListener("click", () => { state.shuttingDown = false; void checkHeartbeat(true); });
window.addEventListener("focus", () => { if (!state.shuttingDown) void checkHeartbeat(); });
document.addEventListener("visibilitychange", () => { if (!document.hidden && !state.shuttingDown) void checkHeartbeat(); });
setInterval(() => { if (!document.hidden && !state.shuttingDown) void checkHeartbeat(); }, 4000);

const DEFAULT_FONT_SIZE = 16;
function applyFontSize(value, syncInput = true) {
    const parsed = Number.parseFloat(value);
    const size = Number.isFinite(parsed) && Number.isFinite(Number(value))
        ? Math.round(Math.min(20, Math.max(12, parsed)) * 10) / 10 : DEFAULT_FONT_SIZE;
    document.documentElement.style.fontSize = `${size}px`;
    // Preserve typed tenths on the thumb; slider gestures still snap to half pixels.
    $("fontSizeRange").step = Number.isInteger(size * 2) ? "0.5" : "0.1";
    $("fontSizeRange").value = String(size);
    if (syncInput) $("fontSizeInput").value = String(size);
    try { localStorage.setItem("lumitracker.card_studio.fontSize", String(size)); } catch (err) {}
}
try { applyFontSize(localStorage.getItem("lumitracker.card_studio.fontSize")); } catch (err) { applyFontSize(DEFAULT_FONT_SIZE); }
$("fontSizeRange").addEventListener("input", e => applyFontSize(Math.round(Number(e.target.value) * 2) / 2));
$("fontSizeInput").addEventListener("input", e => applyFontSize(e.target.value, false));
$("fontSizeInput").addEventListener("change", e => applyFontSize(e.target.value));
$("btnResetFontSize").addEventListener("click", () => applyFontSize(DEFAULT_FONT_SIZE));
function closeSettings() {
    $("settingsPopover").classList.add("hidden");
    $("btnSettings").setAttribute("aria-expanded", "false");
}
$("btnSettings").addEventListener("click", () => {
    const hidden = $("settingsPopover").classList.toggle("hidden");
    $("btnSettings").setAttribute("aria-expanded", String(!hidden));
    if (!hidden && typeof renderCredentialsSettings === "function") renderCredentialsSettings();
});
document.addEventListener("click", e => {
    if (!$("settingsPopover").contains(e.target) && !$("btnSettings").contains(e.target)) closeSettings();
});
document.addEventListener("keydown", e => { if (e.key === "Escape") closeSettings(); });

const CRED_SOURCE_LABELS = {
    override: "已设置",
    env: "环境变量",
    legacy_file: "本地令牌",
    git_gcm: "Git 凭证",
    none: "未配置",
};
const CRED_FIELDS = [
    { key: "GITHUB_TOKEN", inputId: "credGithubToken", badgeId: "credSourceGithub", clearId: "btnClearGithubToken" },
    { key: "GITEE_TOKEN", inputId: "credGiteeToken", badgeId: "credSourceGitee", clearId: "btnClearGiteeToken" },
    { key: "TENCENT_DOCS_TOKEN", inputId: "credQqToken", badgeId: null, clearId: "btnClearQqToken" },
    { key: "TENCENT_DOCS_FILE_ID", inputId: "credQqFileId", badgeId: null, clearId: "btnClearQqFileId" },
];
function credSourceLabel(source) {
    return CRED_SOURCE_LABELS[source] || "未配置";
}
function openSettingsPopover(e) {
    if (e && typeof e.stopPropagation === "function") e.stopPropagation();
    $("settingsPopover").classList.remove("hidden");
    $("btnSettings").setAttribute("aria-expanded", "true");
    renderCredentialsSettings();
}
function renderCredentialVerifyLines() {
    const res = state.credVerify;
    const mapping = [
        ["GITHUB_TOKEN", "credVerifyGithub"],
        ["GITEE_TOKEN", "credVerifyGitee"],
        ["QQ_DOCS", "credVerifyQq"],
    ];
    for (const [key, elId] of mapping) {
        const el = $(elId);
        if (!el) continue;
        const item = res?.[key];
        if (!item) {
            el.className = "cred-verify hidden";
            el.innerHTML = "";
            continue;
        }
        const cls = item.ok ? "ok" : (item.status === "missing" ? "warn" : "err");
        el.className = `cred-verify ${cls}`;
        el.innerHTML = `${svgIcon(item.ok ? "check" : "cross", 11)}<span>${esc(item.message || "")}</span>`;
    }
    const vBtn = $("btnVerifyCredentials");
    if (vBtn && !isButtonTaskActive("btnVerifyCredentials")) {
        vBtn.disabled = !!state.credVerifying;
        vBtn.textContent = state.credVerifying ? "检测中..." : "测试有效性";
    }
}
function renderCredentialsSettings() {
    const keys = state.meta?.credentials?.keys || {};
    for (const item of CRED_FIELDS) {
        const info = keys[item.key] || { configured: false, source: "none", has_override: false, default_source: "none" };
        if (item.badgeId) {
            const badge = $(item.badgeId);
            if (badge) {
                badge.className = `pill ${info.configured ? "ok" : "warn"}`;
                badge.textContent = credSourceLabel(info.source);
                badge.title = info.has_override && info.default_configured
                    ? `本地设置保存（已覆盖默认来源：${credSourceLabel(info.default_source)}）`
                    : info.configured ? `当前来源：${credSourceLabel(info.source)}` : "未配置";
            }
        }
        const clr = $(item.clearId);
        if (clr) clr.disabled = !info.has_override;
    }
    const qqBadge = $("credSourceQq");
    if (qqBadge) {
        const tok = keys.TENCENT_DOCS_TOKEN || { configured: false, source: "none" };
        const fid = keys.TENCENT_DOCS_FILE_ID || { configured: false, source: "none" };
        if (tok.configured && fid.configured) {
            qqBadge.className = "pill ok";
            qqBadge.textContent = (tok.source === "override" || fid.source === "override") ? "已设置" : "环境变量";
            qqBadge.title = `Token: ${credSourceLabel(tok.source)}；文档链接: ${credSourceLabel(fid.source)}`;
        } else if (tok.configured) {
            qqBadge.className = "pill warn";
            qqBadge.textContent = "缺文档链接";
            qqBadge.title = "Token 已填写，还需填入 QQ 文档表格链接或 File ID";
        } else if (fid.configured) {
            qqBadge.className = "pill warn";
            qqBadge.textContent = "缺 Token";
            qqBadge.title = "文档链接已填写，还需填入 QQ 文档个人 Token";
        } else {
            qqBadge.className = "pill warn";
            qqBadge.textContent = "未配置";
            qqBadge.title = "请同时填入 QQ 文档个人 Token 与表格链接";
        }
    }
    renderCredentialVerifyLines();
}
async function verifyCredentialsOnline() {
    if (state.credVerifying) return;
    state.credVerifying = true;
    renderCredentialVerifyLines();
    try {
        await runTrackedTask(
            "cred-verify",
            "检测凭证有效性",
            async () => {
                const statusRes = await api("/api/credentials");
                if (statusRes.ok) {
                    state.meta = { ...(state.meta || {}), credentials: statusRes };
                    renderCredentialsSettings();
                    if (typeof renderStage3Release === "function") renderStage3Release();
                }
                const res = await api("/api/credentials/verify", { method: "POST", body: "{}" });
                if (!res.ok) {
                    openLogBar();
                    toast(res.error || "凭证有效性检测失败", "err");
                    return;
                }
                state.credVerify = res.results || {};
                renderCredentialVerifyLines();
                const items = Object.values(state.credVerify).filter(i => i.configured);
                const failed = items.filter(i => !i.ok);
                if (!items.length) {
                    toast("尚未配置任何外部凭证", "info");
                } else if (failed.length) {
                    openLogBar();
                    toast(`发现 ${failed.length} 项凭证无效或受限，请查看设置面板提示`, "err");
                } else {
                    toast(`已配置凭证全部有效 (${items.length}/${items.length})`, "ok");
                }
            },
            { btnId: "btnVerifyCredentials", busyText: "检测中..." }
        );
    } finally {
        state.credVerifying = false;
        renderCredentialVerifyLines();
    }
}
async function saveLocalCredentials() {
    const updates = {};
    for (const item of CRED_FIELDS) {
        const inp = $(item.inputId);
        const val = String(inp?.value || "").trim();
        if (val) updates[item.key] = val;
    }
    if (!Object.keys(updates).length) {
        toast("请输入需要保存的凭证或链接", "info");
        return;
    }
    const res = await api("/api/credentials", { method: "POST", body: JSON.stringify({ updates }) });
    if (!res.ok) {
        toast(res.error || "保存凭证失败", "err");
        return;
    }
    for (const item of CRED_FIELDS) {
        const inp = $(item.inputId);
        if (inp) inp.value = "";
    }
    state.credVerify = null;
    state.meta = { ...(state.meta || {}), credentials: res };
    renderCredentialsSettings();
    if (typeof renderStage3Release === "function") renderStage3Release();
    toast("本地凭证已保存（已清空输入框）", "ok");
}
async function clearLocalCredential(key) {
    const res = await api("/api/credentials", { method: "POST", body: JSON.stringify({ clear: [key] }) });
    if (!res.ok) {
        toast(res.error || "清除失败", "err");
        return;
    }
    state.credVerify = null;
    state.meta = { ...(state.meta || {}), credentials: res };
    renderCredentialsSettings();
    if (typeof renderStage3Release === "function") renderStage3Release();
    toast("已清除该项本地设置", "ok");
}
async function shutdownStudioServer() {
    if (state.activeJobs.size > 0 || state.busyDomains.size > 0) {
        toast("当前仍有任务正在运行，请等待任务完成后再关闭 Card Studio。", "warn");
        return;
    }
    if (!window.confirm("确定要关闭本地 Card Studio 服务吗？关闭后如需继续使用，请重新双击 cicd\\card_studio.bat 启动。")) {
        return;
    }
    if (state.online && (state.dirty || state.pendingSave)) {
        const saved = await flushAutoSave();
        if (!saved) {
            toast("自动保存未完成，已取消关闭服务。", "err");
            return;
        }
    }
    const btn = $("btnShutdownStudio");
    if (btn) btn.disabled = true;
    try {
        const res = await api("/api/shutdown", { method: "POST", body: "{}" });
        if (!res.ok) {
            toast(res.error || "关闭服务失败", "err");
            return;
        }
        closeSettings();
        state.shuttingDown = true;
        setOnline(false);
        toast("Card Studio 服务已关闭", "ok");
    } finally {
        if (btn) btn.disabled = false;
    }
}
$("btnVerifyCredentials")?.addEventListener("click", () => verifyCredentialsOnline());
$("btnSaveCredentials")?.addEventListener("click", () => saveLocalCredentials());
$("btnShutdownStudio")?.addEventListener("click", () => shutdownStudioServer());
for (const item of CRED_FIELDS) {
    $(item.clearId)?.addEventListener("click", () => clearLocalCredential(item.key));
}
function imgUrl(stem) {
    if (!state.version || !stem) return "";
    return `/batch-images/${encodeURIComponent(state.version)}/${encodeURIComponent(stem + ".png")}?t=${state.imgBust}`;
}
function oldAvatarUrl(internalId) {
    if (internalId === null || internalId === undefined || internalId === "") return "";
    return `/assets/avatars/${encodeURIComponent(String(internalId))}.png`;
}
function oldSnapshotUrl(internalId) {
    if (internalId === null || internalId === undefined || internalId === "") return "";
    return `/assets/snapshots/${encodeURIComponent(String(internalId))}.jpg`;
}
const ELEMENT_LABELS = { Cryo:"冰", Hydro:"水", Pyro:"火", Electro:"雷", Anemo:"风", Geo:"岩", Dendro:"草", Same:"同色", Any:"任意" };
const TYPE_LABELS = { Talent:"天赋", Token:"衍生牌", Catalyst:"法器", Bow:"弓", Claymore:"大剑", Polearm:"长柄武器", Sword:"单手剑", Artifact:"圣遗物", Technique:"特技", Location:"场地", Companion:"伙伴", Item:"道具", ArcaneLegend:"秘传", Transfiguration:"元素幻变", Resonance:"元素共鸣", Event:"事件", Food:"料理" };
const CHARACTER_ELEMENTS = Object.keys(ELEMENT_LABELS).filter(key => !["Same", "Any"].includes(key));
function elementLabel(key, bilingual = false) {
    const label = state.meta?.element_labels?.[key] || ELEMENT_LABELS[key];
    return typeof label === "string" ? (bilingual ? `${label} (${key})` : label) : String(key || "");
}
function typeLabel(key, bilingual = false) {
    const label = state.meta?.type_labels?.[key] || TYPE_LABELS[key];
    return typeof label === "string" ? (bilingual ? `${label} (${key})` : label) : String(key || "");
}
function enumOptions(options, current, label) {
    const values = current && !options.includes(current) ? [...options, current] : options;
    return values.map(value => `<option value="${esc(value)}" ${value === current ? "selected" : ""}>${esc(label(value, true))}</option>`).join("");
}
function costIconUrl(el, cost) {
    const attack = String(cost || "").includes(",") && CHARACTER_ELEMENTS.includes(el);
    return `/assets/costs/${encodeURIComponent((el || "Same") + (attack ? "Attack" : "") + ".png")}`;
}
function costDisplay(cost) {
    const s = String(cost ?? "0").trim();
    if (!s) return "0";
    return s.includes(",") ? s.split(",").reduce((a, b) => a + (parseInt(b, 10) || 0), 0) : s;
}
// Stage Switching & Auto-Resume (3 stages: 1 Fetch, 2 Review, 3 Apply & Release)
function switchStage(num) {
    const n = Number(num);
    if (n === 2 && isAppOnlyMode()) return;
    state.stage = n >= 3 ? 3 : (n <= 1 ? 1 : 2);
    maybeOpenAiOverview();
    document.querySelectorAll(".stage-btn").forEach(b => b.classList.toggle("active", Number(b.dataset.stage) === state.stage));
    document.querySelectorAll(".stage-view").forEach(v => v.classList.toggle("active", v.id === `stage-${state.stage}`));
    if (state.stage === 2 && typeof renderStage2Checklist === "function") {
        renderStage2Checklist();
    }
    if (state.stage === 3) {
        if (typeof renderStage3Local === "function") renderStage3Local();
        if (state.online && typeof refreshEagleOnlineStatus === "function") {
            void refreshEagleOnlineStatus(true, true);
        }
    }
}

function autoPickStageAndSelection() {
    if (isAppOnlyMode()) { switchStage(3); return; }
    const b = state.batch;
    if (!b) { switchStage(1); return; }
    const wf = b.workflow_state || {};
    if (!wf.fetched) {
        switchStage(1);
    } else if (!wf.applied) {
        switchStage(2);
        autoSelectFirstWorkItem();
    } else {
        switchStage(3);
    }
}

function autoSelectFirstWorkItem() {
    const b = state.batch;
    if (!b) return;
    const actions = b.actions || [];
    const tier3Idx = actions.findIndex(a => (a.snapshot_tier || 3) >= 2);
    if (tier3Idx >= 0) { state.selected = { kind: "actions", index: tier3Idx }; return; }
    if ((b.characters || []).length) { state.selected = { kind: "characters", index: 0 }; return; }
    if (actions.length) { state.selected = { kind: "actions", index: 0 }; return; }
    if ((b.token_candidates || []).length) { state.selected = { kind: "token_candidates", index: 0 }; return; }
    state.selected = { kind: "patches", index: 0 };
}

document.querySelectorAll(".stage-btn").forEach(btn => {
    btn.addEventListener("click", () => switchStage(btn.dataset.stage));
});

// Log Bar
let logRefreshInFlight = null;
let logResetQueued = false;
async function refreshLogs(reset = false) {
    if (logRefreshInFlight) {
        logResetQueued ||= reset;
        return logRefreshInFlight;
    }
    logRefreshInFlight = (async () => {
        const res = await api(`/api/logs?since=${reset ? 0 : state.logSeq}`);
        if (!res.ok) return;
        const body = $("logBarBody");
        const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 50;
        const lines = res.lines || [];
        if (reset || state.logSeq === 0) appendLogLines(lines, true);
        else if (lines.length) appendLogLines(lines, false);
        state.logSeq = res.next_seq;
        if (nearBottom || reset) body.scrollTop = body.scrollHeight;
    })();
    try { await logRefreshInFlight; }
    finally {
        logRefreshInFlight = null;
        if (logResetQueued) { logResetQueued = false; await refreshLogs(true); }
    }
}
$("logBarToggle").addEventListener("click", () => {
    const bar = $("logBar");
    bar.classList.toggle("collapsed");
    if (!bar.classList.contains("collapsed")) void refreshLogs();
});
$("btnClearLogs")?.addEventListener("click", e => {
    e.stopPropagation();
    $("logBarBody").innerHTML = "";
});
$("logBarResize")?.addEventListener("mousedown", e => {
    e.preventDefault();
    const bar = $("logBar");
    const body = $("logBarBody");
    if (!bar || !body || bar.classList.contains("collapsed")) return;
    const startY = e.clientY;
    const startH = body.clientHeight || 155;
    bar.classList.add("resizing");
    const onMove = ev => {
        const maxH = Math.max(260, Math.round((window.innerHeight || 900) * 0.6));
        const nextH = Math.max(120, Math.min(maxH, startH + (startY - ev.clientY)));
        bar.style.setProperty?.("--log-h", `${nextH}px`);
    };
    const onUp = () => {
        bar.classList.remove("resizing");
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
});
function isButtonTaskActive(btnId) {
    if (!btnId) return false;
    for (const task of state.uiTasks.values()) {
        if (task.btnId === btnId) return true;
    }
    return false;
}

function closeTaskListPopover() {
    const pop = $("taskListPopover");
    if (pop) pop.classList.add("hidden");
    $("globalTaskPill")?.setAttribute("aria-expanded", "false");
}

function renderTaskListPopover(tasks = null) {
    const pop = $("taskListPopover");
    if (!pop) return;
    const list = Array.isArray(tasks) ? tasks : [...state.uiTasks.values()];
    if (list.length < 2) {
        closeTaskListPopover();
        pop.innerHTML = "";
        return;
    }
    if (pop.classList.contains("hidden")) return;
    const rows = list.map(t => {
        const detail = t.detail ? ` · ${t.detail}` : "";
        const hasPct = typeof t.pct === "number" && Number.isFinite(t.pct);
        const pct = hasPct ? Math.max(0, Math.min(100, Math.round(t.pct))) : null;
        const barHtml = pct !== null
            ? `<div class="task-pop-bar-row"><span class="global-task-track"><span class="global-task-bar" style="width:${pct}%"></span></span><span class="global-task-pct">${pct}%</span></div>`
            : "";
        return `<div class="task-pop-row">
            <div class="task-pop-meta">${svgIcon("spinner", 12)}<span>${esc(t.label + detail)}</span></div>
            ${barHtml}
        </div>`;
    }).join("");
    pop.innerHTML = `
        <div class="task-pop-head"><span>并发任务进度 (${list.length})</span><button type="button" class="xs ghost" onclick="closeTaskListPopover()">收起</button></div>
        <div class="task-pop-list">${rows}</div>
        <div class="task-pop-foot"><button type="button" class="xs tonal" onclick="closeTaskListPopover();toggleLogBarDrawer()">展开/收起实时日志</button></div>`;
}

function toggleLogBarDrawer() {
    const bar = $("logBar");
    if (!bar) return;
    bar.classList.toggle("collapsed");
    if (!bar.classList.contains("collapsed")) void refreshLogs();
}

function renderGlobalTaskPill() {
    const pill = $("globalTaskPill");
    if (!pill) return;
    const tasks = [...state.uiTasks.values()];
    const textEl = $("globalTaskText");
    const meterEl = $("globalTaskMeter");
    const barEl = $("globalTaskBar");
    const pctEl = $("globalTaskPct");
    const moreEl = $("globalTaskMore");
    if (!tasks.length) {
        pill.classList.add("hidden");
        if (textEl) textEl.textContent = "";
        if (meterEl) meterEl.classList.add("hidden");
        if (barEl) barEl.style.width = "0%";
        if (pctEl) pctEl.textContent = "";
        if (moreEl) { moreEl.classList.add("hidden"); moreEl.textContent = ""; }
        closeTaskListPopover();
        return;
    }
    const active = tasks[0];
    const detail = active.detail ? ` · ${active.detail}` : "";
    const hasPct = typeof active.pct === "number" && Number.isFinite(active.pct);
    const pct = hasPct ? Math.max(0, Math.min(100, Math.round(active.pct))) : null;
    const text = `${active.label}${detail}`;
    const multi = tasks.length > 1;
    const title = multi
        ? `${text}${pct !== null ? ` (${pct}%)` : ""}（共 ${tasks.length} 项任务运行中，点击展开全部进度）`
        : `${text}${pct !== null ? ` (${pct}%)` : ""} — 点击展开/收起实时日志`;
    pill.classList.remove("hidden");
    if (pill.title !== title) pill.title = title;
    if (textEl && textEl.textContent !== text) textEl.textContent = text;
    if (meterEl) meterEl.classList.toggle("hidden", pct === null);
    if (barEl) barEl.style.width = pct !== null ? `${pct}%` : "0%";
    if (pctEl) {
        const pctText = pct !== null ? `${pct}%` : "";
        if (pctEl.textContent !== pctText) pctEl.textContent = pctText;
    }
    if (moreEl) {
        moreEl.classList.toggle("hidden", !multi);
        const moreText = multi ? `+${tasks.length - 1} ▾` : "";
        if (moreEl.textContent !== moreText) moreEl.textContent = moreText;
    }
    if (multi) {
        renderTaskListPopover(tasks);
    } else {
        closeTaskListPopover();
    }
}

function beginUiTask(id, label, opts = {}) {
    const taskId = String(id || `task-${Date.now()}`);
    const btnId = opts.btnId || "";
    const busyText = opts.busyText || label;
    if (btnId) {
        const btn = $(btnId);
        if (btn) {
            if (!state.buttonTaskSnapshots.has(btnId)) {
                state.buttonTaskSnapshots.set(btnId, { html: btn.innerHTML, disabled: !!btn.disabled });
            }
            btn.disabled = true;
            btn.innerHTML = `${svgIcon("spinner", 12)}<span>${esc(busyText)}</span>`;
        }
    }
    state.uiTasks.set(taskId, {
        id: taskId,
        label: String(label || "执行中..."),
        detail: String(opts.detail || ""),
        pct: typeof opts.pct === "number" ? opts.pct : null,
        btnId,
        busyText,
    });
    renderGlobalTaskPill();
    return taskId;
}

function updateUiTask(id, patch = {}) {
    const task = state.uiTasks.get(String(id));
    if (!task) return;
    let changed = false;
    if (patch.label !== undefined) {
        const next = String(patch.label || task.label);
        if (next !== task.label) { task.label = next; changed = true; }
    }
    if (patch.detail !== undefined) {
        const next = String(patch.detail || "");
        if (next !== task.detail) { task.detail = next; changed = true; }
    }
    if (patch.pct !== undefined) {
        const next = typeof patch.pct === "number" && Number.isFinite(patch.pct) ? patch.pct : null;
        if (next !== task.pct) { task.pct = next; changed = true; }
    }
    if (changed) renderGlobalTaskPill();
}

function endUiTask(id) {
    const taskId = String(id);
    const task = state.uiTasks.get(taskId);
    if (!task) return;
    state.uiTasks.delete(taskId);
    if (task.btnId && !isButtonTaskActive(task.btnId)) {
        const snap = state.buttonTaskSnapshots.get(task.btnId);
        state.buttonTaskSnapshots.delete(task.btnId);
        const btn = $(task.btnId);
        if (btn && snap) {
            btn.innerHTML = snap.html;
            btn.disabled = snap.disabled;
        }
    }
    renderGlobalTaskPill();
}

async function runTrackedTask(id, label, asyncFn, opts = {}) {
    beginUiTask(id, label, opts);
    try {
        return await asyncFn();
    } finally {
        endUiTask(id);
    }
}

$("globalTaskPill")?.addEventListener("click", e => {
    e?.stopPropagation?.();
    if (state.uiTasks.size > 1) {
        const pop = $("taskListPopover");
        if (!pop) return;
        const opening = pop.classList.contains("hidden");
        pop.classList.toggle("hidden", !opening);
        $("globalTaskPill")?.setAttribute("aria-expanded", String(opening));
        if (opening) renderTaskListPopover();
        return;
    }
    toggleLogBarDrawer();
});
document.addEventListener("click", e => {
    const pop = $("taskListPopover");
    if (!pop || pop.classList.contains("hidden")) return;
    if (!e.target?.closest?.("#taskPillWrap")) closeTaskListPopover();
});
document.addEventListener("keydown", e => {
    if (e.key === "Escape") closeTaskListPopover();
});

const FRONTEND_DOMAIN_CONFLICTS = {
    cards_write: ["cards_write", "build_pkg", "eagle", "qq_docs", "fetch"],
    build_pkg: ["cards_write", "build_pkg"],
    eagle: ["cards_write", "eagle"],
    qq_docs: ["cards_write", "qq_docs"],
    fetch: ["cards_write", "fetch"],
};

function beginDomainBusy(domain) {
    if (!domain) return;
    state.busyDomains.set(domain, (state.busyDomains.get(domain) || 0) + 1);
}

function endDomainBusy(domain) {
    if (!domain) return;
    const next = (state.busyDomains.get(domain) || 0) - 1;
    if (next <= 0) state.busyDomains.delete(domain);
    else state.busyDomains.set(domain, next);
}

function downgradeJobDomain(jobId, nextDomain) {
    const entry = state.activeJobs.get(jobId);
    if (!entry || entry.domain === nextDomain) return;
    endDomainBusy(entry.domain);
    entry.domain = nextDomain;
    beginDomainBusy(nextDomain);
    if (typeof renderStage3 === "function") renderStage3();
}

function isDomainBusy(domain) {
    if (state.stage3Busy && (domain === "cards_write" || domain === "build_pkg")) return true;
    if (state.stage1Busy && (domain === "fetch" || domain === "cards_write")) return true;
    const conflicts = FRONTEND_DOMAIN_CONFLICTS[domain] || [domain];
    for (const c of conflicts) {
        if ((state.busyDomains.get(c) || 0) > 0) return true;
    }
    return false;
}

function isJobBusy() {
    return Boolean(state.activeJobs.size > 0 || state.activeJob || state.stage3Busy || state.stage1Busy || state.busyDomains.size > 0);
}

function startJobPolling(jobId, onDone, onError = null, opts = {}) {
    const domain = opts.domain || "cards_write";
    const taskKey = `job:${jobId}`;
    const prev = state.activeJobs.get(jobId);
    if (prev) {
        clearTimeout(prev.timer);
        endDomainBusy(prev.domain);
        endUiTask(prev.taskKey);
        state.activeJobs.delete(jobId);
    }
    const active = { id: jobId, domain, timer: null, taskKey };
    state.activeJobs.set(jobId, active);
    beginDomainBusy(domain);
    syncPrimaryActiveJob();
    beginUiTask(taskKey, opts.label || "后台任务执行中", {
        btnId: opts.btnId || "",
        busyText: opts.busyText || opts.label || "执行中...",
        pct: typeof opts.pct === "number" ? opts.pct : null,
        detail: opts.detail || "",
    });
    if (opts.openLog === true) openLogBar();
    const poll = async () => {
        if (state.activeJobs.get(jobId) !== active) return;
        const res = await api(`/api/jobs/${jobId}?include_logs=0`);
        if (!$("logBar")?.classList.contains("collapsed")) await refreshLogs();
        if (state.activeJobs.get(jobId) !== active) return;
        if (res.http_status === 404) { interruptActiveJob(jobId); return; }
        if (!res.ok) { active.timer = setTimeout(poll, 4000); return; }
        const job = res.job;
        const prog = job.progress || {};
        updateUiTask(taskKey, {
            label: opts.label || job.name || "执行中",
            detail: prog.detail || "",
            pct: typeof prog.pct === "number" ? prog.pct : null,
        });
        if (opts.onTick) opts.onTick(job);
        if (job.status === "running") {
            active.timer = setTimeout(poll, 500);
        } else if (job.status === "done") {
            state.activeJobs.delete(jobId);
            endDomainBusy(active.domain);
            syncPrimaryActiveJob();
            endUiTask(taskKey);
            toast(`执行完成: ${opts.label || job.name}`, "ok");
            if (onDone) await onDone(job);
            await refreshLogs();
        } else {
            state.activeJobs.delete(jobId);
            endDomainBusy(active.domain);
            syncPrimaryActiveJob();
            endUiTask(taskKey);
            openLogBar();
            toast(job.error || `执行失败: ${opts.label || job.name}`, "err");
            if (onError) await onError(job);
            await refreshLogs();
        }
    };
    poll();
}

$("btnOpenLogs").addEventListener("click", async e => {
    e.stopPropagation();
    const res = await api("/api/ops/open-logs", { method: "POST", body: "{}" });
    if (!res.ok) toast(res.error || "无法打开日志目录", "err");
});

// Guide Modal
$("btnOpenGuide").addEventListener("click", () => $("guideModal").classList.remove("hidden"));
$("btnCloseGuide").addEventListener("click", () => $("guideModal").classList.add("hidden"));
$("guideModal").addEventListener("click", (e) => { if (e.target === $("guideModal")) $("guideModal").classList.add("hidden"); });

// Init
function formatVerTag(raw) {
    const s = String(raw || "").trim();
    if (!s) return "未记录";
    return /^\d/.test(s) ? `v${s}` : s;
}

function formatCardVersionSummary(res) {
    const cardsVer = String(res?.cards_version || (res?.cards_metadata || {}).game_version || "").trim();
    const dbVer = String(res?.db_version || "").trim();
    if (cardsVer && dbVer && cardsVer !== dbVer) {
        const cTag = formatVerTag(cardsVer);
        const dTag = formatVerTag(dbVer);
        return {
            text: `卡库 ${cTag} ≠ 运行库 ${dTag}`,
            mismatch: true,
            title: `cards/metadata.json (${cTag}) 与运行时 assets/database/db.json (${dTag}) 版本不一致，在阶段 3 重建数据库后即可同步`,
        };
    }
    const tag = formatVerTag(cardsVer || dbVer);
    return { text: `卡牌数据版本 ${tag}`, mismatch: false, title: `卡牌数据版本: ${tag}` };
}

function updateStudioMeta(res) {
    state.meta = res;
    $("metaSub").textContent = res.worktree_name || "Card Studio";
    const cardVer = formatCardVersionSummary(res);
    const appVer = formatVerTag(res.props?.informational_version || res.props?.version_number || "");
    const verTone = cardVer.mismatch ? "warn" : "info";
    $("metaDbVer").textContent = cardVer.text;
    $("metaDbVer").className = `pill ${verTone}`;
    $("metaDbVer").title = cardVer.title;
    if ($("metaAppVerS1")) $("metaAppVerS1").textContent = `APP版本 ${appVer}`;
    if ($("metaVerS2")) {
        $("metaVerS2").textContent = `${cardVer.text} · APP版本 ${appVer}`;
        $("metaVerS2").className = `pill${cardVer.mismatch ? " warn" : ""}`;
        $("metaVerS2").title = cardVer.title;
    }
    if ($("s3DbVerPill")) {
        $("s3DbVerPill").textContent = cardVer.text;
        $("s3DbVerPill").className = `pill ${verTone}`;
        $("s3DbVerPill").title = cardVer.title;
    }
    renderCredentialsSettings();
    renderPropsPills();
    if (typeof syncPropsInputs === "function") syncPropsInputs();
    if (typeof renderStage3Release === "function") renderStage3Release();
}

async function boot() {
    await refreshLogs(true);
    const [metaRes, listRes] = await Promise.all([api("/api/state"), api("/api/batches")]);
    if (metaRes.ok) {
        updateStudioMeta(metaRes);
        state.serverIdentity = `${metaRes.pid}:${metaRes.started_at}`;
    }
    state.batches = (listRes.batches || []);
    renderBatchSelect();
    const initial = (state.meta && state.meta.initial_version) || (state.batches[0] && state.batches[0].version) || "";
    if (initial) {
        await loadBatchByVersion(initial, true);
    } else {
        renderAll();
    }
    await checkHeartbeat();
}

function renderBatchSelect() {
    const sel = $("batchSelect");
    sel.classList.remove("hidden");
    sel.innerHTML = (!state.version ? '<option value="" disabled selected>选择发布模式或批次...</option>' : "")
        + `<option value="${APP_ONLY_VERSION}">仅程序发布（无卡牌变更）</option>`
        + state.batches.map(b =>
        `<option value="${esc(b.version)}">${esc(b.version)}</option>`
    ).join("");
    sel.value = state.version || "";
}
async function refreshBatchList() {
    const res = await api("/api/batches");
    if (res.ok) { state.batches = res.batches || []; renderBatchSelect(); }
}

let batchLoadSeq = 0;
async function loadBatchByVersion(ver, autoJump = false, preserveDirty = false) {
    if (!ver) return;
    if (preserveDirty && state.pendingSave) return;
    if (!preserveDirty && !(await flushAutoSave())) return;
    const loadSeq = ++batchLoadSeq;
    const revision = state.editRevision;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}`);
    if (loadSeq !== batchLoadSeq || revision !== state.editRevision || state.pendingSave || (preserveDirty && state.dirty)) return;
    if (!res.ok) { toast(`批次 ${ver} 尚未拉取`, "info"); return; }
    if (ver === APP_ONLY_VERSION && state.batch?.app_props_key !== res.batch?.app_props_key) {
        resetUndo();
        state.pipelineProgress = null;
        state.s3ReleaseSummary = null;
    }
    if (state.version !== ver) {
        resetUndo();
        state.s2SeenSnapshots = new Set();
        state.pipelineProgress = null;
        state.s3Summary = null;
        state.testDecks = [];
        state.s3ReleaseSummary = null;
        state.qqRemoteDiff = null;
        state.qqRemoteResult = null;
        if ($("workbookVerifyResult")) $("workbookVerifyResult").innerHTML = "";
        if ($("eagleResultBox")) $("eagleResultBox").innerHTML = "";
        if ($("qqRemoteBox")) $("qqRemoteBox").innerHTML = "";
        if ($("qqCopyButtons")) $("qqCopyButtons").innerHTML = `<button id="btnLoadQqPaste" class="tonal sm" onclick="loadQqPaste()">生成粘贴块</button>`;
    }
    state.version = ver;
    state.batch = res.batch;
    state.testDecks = Array.isArray(res.batch?.test_decks) ? res.batch.test_decks : [];
    state.reviewHints = res.review_hints || null;
    state.qqPaste = res.qq_paste || null;
    state.rollbackInfo = res.rollback_info || { available: false };
    state.imgBust = Date.now();
    state.selected = null;
    setDirty(false);
    $("batchSelect").value = ver;
    if (ver === APP_ONLY_VERSION) await refreshMetaState();
    else $("fetchVersion").value = state.batch.game_version || normalizeVersion(ver).game_version;
    $("annPickerWrap").classList.add("hidden");
    state.shareDecodeErrors = [];
    $("changelogInput").value = state.batch.changelog_draft || "";
    if ($("patchNotesInput")) $("patchNotesInput").value = state.batch.patch_notes_draft || "";
    if (autoJump) autoPickStageAndSelection();
    else if (!state.selected) autoSelectFirstWorkItem();
    renderAll();
}

function renderAll() {
    updateTopStageBadges();
    renderStage1();
    renderStage2();
    renderStage3();
    maybeOpenAiOverview();
}

function countPendingReview() {
    const b = state.batch;
    if (!b) return 0;
    let n = 0;
    for (const c of (b.characters || [])) {
        if (!c.card_image_health?.ok || !c.avatar_image_health?.ok) n++;
    }
    for (const a of (b.actions || [])) {
        if (!a.card_image_health?.ok) n++;
    }
    for (const t of (b.token_candidates || [])) {
        if ((t.decision || "pending") === "pending") n++;
    }
    return n;
}

function updateTopStageBadges() {
    const wf = state.batch?.workflow_state || {};
    const b1 = document.querySelector('[data-stage="1"]');
    const b2 = document.querySelector('[data-stage="2"]');
    const b3 = document.querySelector('[data-stage="3"]');
    const checkSvg = svgIcon("check", 12);
    const appOnly = isAppOnlyMode();
    b2.disabled = appOnly;
    b2.title = appOnly ? "纯程序发布模式无卡牌可核对" : "";
    if (appOnly) {
        b1.classList.remove("done");
        b2.classList.remove("done");
        $("s1Badge").innerHTML = "1";
        $("s2Badge").innerHTML = "2";
        $("s2Label").textContent = "核对与微调";
        const done = !!(wf.built && wf.fast_verified && (wf.release_dry_run_ok || wf.release_published)) && !isAppOnlyQqBlocked();
        b3.classList.toggle("done", done);
        $("s3Badge").innerHTML = done ? checkSvg : "3";
        return;
    }
    b1.classList.toggle("done", !!wf.fetched);
    $("s1Badge").innerHTML = wf.fetched ? checkSvg : "1";
    const pending = countPendingReview();
    const s2ChecklistDone = !!state.batch && typeof getMissingStage2Checklist === "function"
        ? getMissingStage2Checklist().length === 0
        : false;
    const s2Done = !!wf.applied || s2ChecklistDone;
    b2.classList.toggle("done", s2Done);
    $("s2Badge").innerHTML = s2Done ? checkSvg : "2";
    $("s2Label").textContent = state.batch && !wf.applied && pending > 0 ? `核对与微调 (${pending})` : "核对与微调";
    const s3Done = !!wf.applied && !!wf.db_built && !!wf.built && !!wf.fast_verified && !!wf.workbook_verified && (!!wf.release_dry_run_ok || !!wf.release_published);
    b3.classList.toggle("done", s3Done);
    $("s3Badge").innerHTML = s3Done ? checkSvg : "3";
}

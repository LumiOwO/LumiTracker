// Studio-internal Chinese lookup labels (internal maintainer tool; no multi-locale layer)
const NO_BATCH_MSG = "请先选择或拉取一个更新批次";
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
    stage1Busy: "",
    stage3Busy: false,
    pipelineProgress: null,
    s3Summary: null,
    testDecks: [],
    s3ReleaseSummary: null,
    manualPatchOpen: false,
    manualPatchDraft: { kind: "action", query: "", cardId: "", mode: "cost_elem", field: "cost", newElement: "", newCost: "", newValue: "" },
    enrichingTokenIdx: null,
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
const DRAFT_WORKFLOW_KEYS = ["share_ids_reviewed", "snapshots_reviewed", "triage_reviewed"];
function draftWorkflow(workflow) {
    return Object.fromEntries(DRAFT_WORKFLOW_KEYS.filter(key => key in (workflow || {})).map(key => [key, workflow[key]]));
}
function renderSaveStatus() {
    const offline = state.pendingSave && !state.online;
    const status = $("saveStatus");
    status.className = offline ? "save-offline" : state.saveError ? "save-error" : state.pendingSave ? "save-busy" : "muted";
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
        status.innerHTML = `${svgIcon("check", 12)}已保存`;
        status.title = "已保存";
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
            } else if (!state.batch.workflow_state.applied) {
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
    setDirty(true, true);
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
                share_codes: state.batch.share_codes ?? { input_codes: [], analysis: null },
                changelog_draft: state.batch.changelog_draft ?? "",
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

function setOnline(online) {
    state.online = online;
    $("connectionStatus").className = `pill ${online ? "ok" : "warn offline"}`;
    $("connectionStatus").innerHTML = `<span class="dot-ind ${online ? "dot-ok" : "dot-err"}"></span>${online ? "服务在线" : "服务已断开"}`;
    $("disconnectBanner").classList.toggle("hidden", online);
    renderSaveStatus();
}

function openLogBar() {
    const bar = $("logBar");
    if (!bar) return;
    bar.classList.remove("collapsed");
    $("logBarHint").textContent = "点击收起";
    void refreshLogs();
}

function classifyLogLine(line) {
    const raw = String(line || "");
    const stripped = raw.replace(/\berror=\s*$/i, "");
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

function interruptActiveJob() {
    if (!state.activeJob) return;
    clearTimeout(state.activeJob.timer);
    state.activeJob = null;
    state.stage1Busy = "";
    state.stage3Busy = false;
    appendLogLines(["[系统] 后台服务已重启，原进行中的任务已中断"], false);
    $("jobStatusPill").textContent = "任务已中断";
    $("jobStatusPill").className = "pill warn";
    if (typeof renderFetchButton === "function") renderFetchButton();
    if (typeof renderStage3 === "function") renderStage3();
}

let heartbeatBusy = false;
async function checkHeartbeat() {
    if (heartbeatBusy) return;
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
        $("metaSub").textContent = `${ping.worktree_name} · 七圣召唤卡牌工作台`;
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
    } finally {
        clearTimeout(timeout);
        heartbeatBusy = false;
    }
}

$("btnReconnect").addEventListener("click", checkHeartbeat);
window.addEventListener("focus", checkHeartbeat);
document.addEventListener("visibilitychange", () => { if (!document.hidden) checkHeartbeat(); });
setInterval(checkHeartbeat, 4000);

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
});
document.addEventListener("click", e => {
    if (!$("settingsPopover").contains(e.target) && !$("btnSettings").contains(e.target)) closeSettings();
});
document.addEventListener("keydown", e => { if (e.key === "Escape") closeSettings(); });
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
    state.stage = n >= 3 ? 3 : (n <= 1 ? 1 : 2);
    maybeOpenAiOverview();
    document.querySelectorAll(".stage-btn").forEach(b => b.classList.toggle("active", Number(b.dataset.stage) === state.stage));
    document.querySelectorAll(".stage-view").forEach(v => v.classList.toggle("active", v.id === `stage-${state.stage}`));
}

function autoPickStageAndSelection() {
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
    $("logBarHint").textContent = bar.classList.contains("collapsed") ? "点击展开" : "点击收起";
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
function isJobBusy() {
    return Boolean(state.activeJob || state.stage3Busy || state.stage1Busy);
}
function startJobPolling(jobId, onDone, onError = null, opts = {}) {
    if (state.activeJob) clearTimeout(state.activeJob.timer);
    const active = { id: jobId, timer: null };
    state.activeJob = active;
    if (opts.openLog === true) openLogBar();
    $("jobStatusPill").textContent = "执行中...";
    $("jobStatusPill").className = "pill info";
    const poll = async () => {
        if (state.activeJob !== active) return;
        const res = await api(`/api/jobs/${jobId}`);
        await refreshLogs();
        if (state.activeJob !== active) return;
        if (res.http_status === 404) { interruptActiveJob(); return; }
        if (!res.ok) { active.timer = setTimeout(poll, 4000); return; }
        const job = res.job;
        if (opts.onTick) opts.onTick(job);
        if (job.status === "running") {
            active.timer = setTimeout(poll, 420);
        } else if (job.status === "done") {
            state.activeJob = null;
            $("jobStatusPill").textContent = `已完成: ${job.name}`;
            $("jobStatusPill").className = "pill ok";
            toast(`执行完成: ${job.name}`, "ok");
            if (onDone) await onDone(job);
            await refreshLogs();
        } else {
            state.activeJob = null;
            $("jobStatusPill").textContent = `失败: ${job.name}`;
            $("jobStatusPill").className = "pill err";
            openLogBar();
            toast(job.error || `执行失败: ${job.name}`, "err");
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
function updateStudioMeta(res) {
    state.meta = res;
    $("metaSub").textContent = `${res.worktree_name} · 七圣召唤卡牌工作台`;
    const gv = (res.cards_metadata || {}).game_version || "未记录";
    $("metaDbVer").textContent = `当前库: ${gv}`;
    const wbInput = $("workbookPathInput");
    if (wbInput && !wbInput.value && res.default_workbook_path) {
        wbInput.value = res.default_workbook_path;
    }
    renderPropsPills();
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
    sel.classList.toggle("hidden", !state.batches.length);
    sel.innerHTML = state.batches.map(b =>
        `<option value="${esc(b.version)}">${esc(b.version)}</option>`
    ).join("");
    if (state.version) sel.value = state.version;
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
    if (state.version !== ver) {
        resetUndo();
        state.pipelineProgress = null;
        state.s3Summary = null;
        state.testDecks = [];
        state.s3ReleaseSummary = null;
        if ($("workbookVerifyResult")) $("workbookVerifyResult").innerHTML = "";
        if ($("eagleResultBox")) $("eagleResultBox").innerHTML = "";
        if ($("qqCopyButtons")) $("qqCopyButtons").innerHTML = `<button id="btnLoadQqPaste" class="tonal sm" onclick="loadQqPaste()">生成粘贴块</button>`;
    }
    state.version = ver;
    state.batch = res.batch;
    state.reviewHints = res.review_hints || null;
    state.qqPaste = res.qq_paste || null;
    state.rollbackInfo = res.rollback_info || { available: false };
    state.imgBust = Date.now();
    state.selected = null;
    setDirty(false);
    $("batchSelect").value = ver;
    $("fetchVersion").value = state.batch.game_version || normalizeVersion(ver).game_version;
    $("annPickerWrap").classList.add("hidden");
    state.shareDecodeErrors = [];
    $("changelogInput").value = state.batch.changelog_draft || "";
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
    b1.classList.toggle("done", !!wf.fetched);
    $("s1Badge").innerHTML = wf.fetched ? checkSvg : "1";
    const pending = countPendingReview();
    const s2Done = !!wf.dry_run_ok || !!wf.applied;
    b2.classList.toggle("done", s2Done);
    $("s2Badge").innerHTML = s2Done ? checkSvg : "2";
    $("s2Label").textContent = state.batch && !wf.applied && pending > 0 ? `核对与微调 (${pending})` : "核对与微调";
    const s3Done = !!wf.applied && !!wf.db_built && !!wf.built && !!wf.fast_verified && !!wf.workbook_verified && !!wf.release_dry_run_ok;
    b3.classList.toggle("done", s3Done);
    $("s3Badge").innerHTML = s3Done ? checkSvg : "3";
}

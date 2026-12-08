// AI review status derivation, overview, and group actions
const visitedAiVersions = new Set();
function hintItems() {
    if (!state.batch || !state.reviewHints) return [];
    const hints = state.reviewHints;
    const tokens = hints.token_decisions || Object.entries(hints.recommended_token_decisions || {}).map(([name, decision]) => ({ name, decision, reason: "", group: decision === "defer_variant" ? "历史/重复变体" : (decision === "ignore_non_hand" ? "非手牌衍生" : "新卡衍生") }));
    const items = [];
    for (const hint of tokens) {
        const index = (state.batch.token_candidates || []).findIndex(row => row["zh-HANS"] === hint.name);
        if (index < 0 || !["include", "ignore_non_hand", "defer_variant"].includes(hint.decision)) continue;
        items.push({ ...hint, kind: "token", index, key: `token:${hint.name}:${hint.decision}` });
    }
    for (const hint of hints.patch_decisions || []) {
        const index = (state.batch.patches || []).findIndex(row => row.id === hint.id);
        if (index < 0 || typeof hint.accepted !== "boolean") continue;
        items.push({ ...hint, name: state.batch.patches[index]["zh-HANS"] || hint.id, kind: "patch", index, key: `patch:${hint.id}:${hint.accepted}` });
    }
    for (const [index, hint] of (hints.alerts || hints.notes || hints.hidden_token_hints || []).entries()) {
        const text = typeof hint === "string" ? hint : hint.text;
        if (!text) continue;
        items.push({ kind: "alert", text, key: `alert:${hint.id || text}`, index });
    }
    const seen = new Set();
    return items.filter(item => { if (seen.has(item.key)) return false; seen.add(item.key); return true; });
}
function reviewState() {
    const saved = state.batch?.hints_review || {};
    const review = { visited_ai_view: !!(saved.visited_ai_view || saved.auto_opened), dismissed: {}, confirmed_patches: {}, acked_alerts: {} };
    for (const [key, status] of Object.entries(saved.items || {})) {
        if (status === "rejected") review.dismissed[key] = true;
        if (key.startsWith("patch:") && status === "accepted") review.confirmed_patches[key] = true;
        if (status === "acknowledged") review.acked_alerts[key] = true;
    }
    for (const key of ["dismissed", "confirmed_patches", "acked_alerts"]) Object.assign(review[key], saved[key]);
    return review;
}
function hintStatus(item) {
    const review = reviewState();
    if (item.kind === "token") {
        const row = state.batch.token_candidates[item.index];
        const decision = row.decision || "pending";
        if (decision === item.decision) return "accepted";
        if (decision !== "pending" && !row.decision_auto) return "overridden";
        return review.dismissed[item.key] ? "rejected" : "pending";
    }
    if (item.kind === "patch") {
        const matches = state.batch.patches[item.index].accepted === item.accepted;
        if (matches && review.confirmed_patches[item.key]) return "accepted";
        if (!matches && review.dismissed[item.key]) return "overridden";
        return review.dismissed[item.key] ? "rejected" : "pending";
    }
    return review.acked_alerts[item.key] ? "acknowledged" : "pending";
}
function unresolvedHints() { return hintItems().filter(item => hintStatus(item) === "pending"); }
function renderAiEntry() {
    const visible = !!(state.batch && state.reviewHints);
    $("hintsBanner").classList.toggle("hidden", !visible);
    if (!visible) return;
    const count = unresolvedHints().length;
    const bullets = state.reviewHints.summary_items;
    $("hintsBanner").innerHTML = `<div class="subcard-title"><strong>✦ AI 核对要点</strong><span class="spacer"></span><span class="pill ${count ? "purple" : "ok"}">${count ? `待核对 ${count} 项` : `${svgIcon("check", 12)}已全部核对`}</span><button class="sm" onclick="switchStage(2);showAiOverview()">前往核对 →</button></div>`
        + (Array.isArray(bullets) && bullets.length ? bullets.map(item => `<div class="summary-line"><span class="dot-ind dot-${["ok", "info", "warn"].includes(item.level) ? item.level : "info"}"></span>${esc(typeof item === "string" ? item : item.text)}</div>`).join("") : `<p>${esc(state.reviewHints.summary || "")}</p>`);
}
function hintIcon(action, index, active = false, title = "") {
    const reject = action.startsWith("reject");
    title ||= reject ? "拒绝" : action === "ackAlert" ? "已知晓" : "采纳";
    return `<button class="icon-btn ${reject ? "reject" : "accept"} ${active ? "selected" : ""}" title="${title}" aria-label="${title}" aria-pressed="${active}" onclick="${action}(${index})">${svgIcon(reject ? "cross" : "check", 14)}</button>`;
}
function hintActions(item, index) {
    const status = hintStatus(item);
    const ack = `<button class="alert-ack-btn ${status === "acknowledged" ? "selected" : ""}" aria-pressed="${status === "acknowledged"}" onclick="ackAlert(${index})">${hintSmallIcon()}已知晓</button>`;
    return `<span class="hint-actions">${item.kind === "alert" ? ack : hintIcon("acceptHint", index, status === "accepted") + hintIcon("rejectHint", index, status === "rejected" || status === "overridden")}</span>`;
}
function hintSmallIcon(reject = false) {
    return svgIcon(reject ? "cross" : "check", 12);
}
function hintGroupButton(indices, reject, disabled) {
    return `<button class="group-action-btn ${reject ? "reject" : "accept"}" ${disabled ? "disabled" : ""} onclick="${reject ? "rejectHintGroup" : "acceptHintGroup"}([${indices}])">${hintSmallIcon(reject)}${reject ? "整组拒绝" : "整组采纳"}</button>`;
}
function hintRow(item, index, sharedReason = false) {
    const status = hintStatus(item);
    const jump = item.kind === "token" ? `selectItem('token_candidates',${item.index})` : "selectItem('patches',0)";
    const tokRow = item.kind === "token" ? state.batch.token_candidates[item.index] : null;
    const thumb = tokRow
        ? (tokRow.icon_name && (!tokRow.card_image_health || tokRow.card_image_health.ok !== false)
            ? `<img class="hint-thumb" src="${imgUrl(tokRow.icon_name)}" onerror="this.style.opacity=.15" />`
            : `<span class="hint-thumb nav-thumb-empty" aria-hidden="true">-</span>`)
        : "";
    return `<div class="hint-row ${status !== "pending" ? "resolved" : ""}">${thumb}${item.kind === "alert" ? `<span class="hint-name">${esc(item.text)}</span>` : `<button class="hint-name text-link" onclick="${jump}">${esc(item.name)}</button>`}
        ${!sharedReason && item.reason ? `<span class="hint-reason" title="${esc(item.reason)}">${esc(item.reason)}</span>` : ""}${item.kind === "alert" || (!sharedReason && item.reason) ? "" : '<span class="spacer"></span>'}${status === "overridden" ? '<span class="pill">已手动调整</span>' : ""}${hintActions(item, index)}</div>`;
}
function renderAiOverview() {
    const items = hintItems();
    const pending = unresolvedHints().length;
    $("s2CenterTitle").textContent = "✦ AI 核对建议";
    $("s2CenterActions").innerHTML = `<span class="pill ${pending ? "purple" : "ok"}">待核对 ${pending} / ${items.length}</span><button class="primary sm" onclick="acceptAllHints()" ${pending ? "" : "disabled"}>全部采纳</button>`;
    const alerts = items.map((item, i) => item.kind === "alert" ? hintRow(item, i) : "").join("");
    const groups = new Map();
    items.forEach((item, index) => {
        if (item.kind === "alert") return;
        const key = item.kind === "token" ? `token:${item.group || "衍生卡建议"}:${item.decision}` : `patch:${item.accepted}`;
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(index);
    });
    const blocks = [];
    const orderedGroups = [...groups].sort(([a], [b]) => a.startsWith("patch:") && b.startsWith("patch:") ? Number(b === "patch:true") - Number(a === "patch:true") : 0);
    const expandedGroups = [];
    for (const [key, indices] of orderedGroups) {
        const first = items[indices[0]];
        const sharedAll = indices.every(i => (items[i].reason || "") === (first.reason || ""));
        if (!sharedAll && first.kind === "token" && first.decision === "defer_variant" && indices.length >= 5) {
            const byReason = new Map();
            for (const i of indices) {
                const r = items[i].reason || "";
                if (!byReason.has(r)) byReason.set(r, []);
                byReason.get(r).push(i);
            }
            if ([...byReason.values()].some(cluster => cluster.length >= 5)) {
                let subIdx = 0;
                for (const cluster of byReason.values()) expandedGroups.push([`${key}#${subIdx++}`, cluster]);
                continue;
            }
        }
        expandedGroups.push([key, indices]);
    }
    for (const [key, indices] of expandedGroups) {
        const item = items[indices[0]];
        const shared = indices.every(i => (items[i].reason || "") === (item.reason || ""));
        const bulk = shared && (item.kind === "token" ? item.decision === "defer_variant" && indices.length >= 5 : !item.accepted && indices.length >= 4);
        const expanded = !!state.expandedAiGroups[key];
        const title = item.kind === "token" ? item.group || "衍生卡建议" : "旧卡属性变动";
        const decision = item.kind === "token" ? TOKEN_DECISION_LABELS[item.decision] : item.accepted ? "应用变动" : "保留原值";
        const groupPending = indices.filter(i => hintStatus(items[i]) === "pending").length;
        const groupActions = hintGroupButton(indices, false, !groupPending) + hintGroupButton(indices, true, !groupPending);
        const chips = item.kind === "token" ? `<div class="hint-chips">${indices.map(i => `<button class="sm" onclick="selectItem('token_candidates',${items[i].index})">${esc(items[i].name)}</button>`).join("")}</div>` : '<button class="sm text-link" onclick="selectItem(\'patches\',0)">前往旧卡变动表 ↗</button>';
        blocks.push(`<div class="subcard overview-card"><div class="subcard-title"><strong>${esc(title)}</strong><span class="count-badge">${indices.length}</span><span class="pill">→ ${esc(decision)}</span><span class="spacer"></span><span class="hint-actions">${groupActions}</span></div>
            ${bulk ? `<p class="hint-reason" title="${esc(item.reason || "")}">${esc(item.reason || "")}</p>${chips}<button class="sm" onclick="toggleAiGroup('${encodeURIComponent(key).replace(/'/g, "%27")}')">${expanded ? "收起 ▴" : `展开全部 ${indices.length} 项 ▾`}</button>` : ""}
            ${!bulk || expanded ? indices.map(i => hintRow(items[i], i, bulk)).join("") : ""}</div>`);
    }
    const alertCount = items.filter(item => item.kind === "alert").length;
    $("s2CenterBody").innerHTML = (alerts ? `<div class="subcard overview-card hint-alerts"><div class="subcard-title"><strong>⚠ 风险提醒</strong><span class="count-badge">${alertCount}</span></div>${alerts}</div>` : "") + blocks.join("") || '<div class="muted">暂无核对建议</div>';
}
window.toggleAiGroup = function(key) { key = decodeURIComponent(key); state.expandedAiGroups[key] = !state.expandedAiGroups[key]; renderAiOverview(); };
window.showAiOverview = function() {
    if (!state.batch || !state.reviewHints) return;
    if (!reviewState().visited_ai_view) {
        pushUndoSnapshot();
        state.batch.hints_review = { ...reviewState(), visited_ai_view: true };
        setDirty(true, true);
    }
    visitedAiVersions.add(state.version);
    state.s2Mode = "ai";
    renderStage2();
};
function maybeOpenAiOverview() {
    if (state.stage === 2 && unresolvedHints().length && !reviewState().visited_ai_view && !visitedAiVersions.has(state.version)) showAiOverview();
}
function changeHints(indices, action, pendingOnly = false) {
    const items = hintItems();
    indices = indices.filter(i => items[i] && (!pendingOnly || hintStatus(items[i]) === "pending"));
    if (!indices.length) return;
    pushUndoSnapshot();
    const review = state.batch.hints_review = reviewState();
    for (const index of indices) {
        const item = items[index], key = item.key, status = hintStatus(item);
        if (item.kind === "alert") {
            review.acked_alerts[key] = pendingOnly || status !== "acknowledged";
        } else if (action === "accept") {
            const undo = !pendingOnly && status === "accepted";
            delete review.dismissed[key];
            if (item.kind === "token") {
                const row = state.batch.token_candidates[item.index];
                row.decision = undo ? "pending" : item.decision;
                row.decision_auto = false;
            } else { state.batch.patches[item.index].accepted = item.accepted; review.confirmed_patches[key] = !undo; }
        } else {
            if (item.kind === "token") {
                const row = state.batch.token_candidates[item.index];
                if (status === "accepted") row.decision = "pending";
                row.decision_auto = false;
            }
            delete review.confirmed_patches[key];
            review.dismissed[key] = status !== "rejected";
        }
    }
    const cands = state.batch.token_candidates || [];
    if (cands.length) {
        state.batch.workflow_state ||= {};
        if (cands.some(c => (c.decision || "pending") === "pending")) {
            state.batch.workflow_state.triage_reviewed = false;
        } else if (cands.every(c => !c.decision_auto)) {
            state.batch.workflow_state.triage_reviewed = true;
        }
    }
    setDirty(true, true);
    renderAll();
    renderStage2();
}
window.acceptHint = index => changeHints([index], "accept");
window.rejectHint = index => changeHints([index], "reject");
window.ackAlert = index => changeHints([index], "ack");
window.acceptHintGroup = indices => changeHints(indices, "accept", true);
window.rejectHintGroup = indices => changeHints(indices, "reject", true);
window.acceptAllHints = () => changeHints(hintItems().map((_, i) => i), "accept", true);
function confirmPatchHints(index, checked) {
    const hints = hintItems().filter(item => item.kind === "patch" && item.index === index);
    if (!hints.length) return;
    const review = state.batch.hints_review = reviewState();
    for (const hint of hints) {
        review.confirmed_patches[hint.key] = checked === hint.accepted;
        review.dismissed[hint.key] = checked !== hint.accepted;
    }
}
function patchHintBadge(index) {
    const hint = hintItems().find(item => item.kind === "patch" && item.index === index);
    return hint ? `<span class="pill ${hintStatus(hint) === "pending" ? "purple" : ""}" title="${esc(hint.reason)}">✦ 建议${hint.accepted ? "应用" : "保留"}</span>` : "";
}

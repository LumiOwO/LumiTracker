// ==================== STAGE 2 ====================

function itemStatusDot(row, isChar = false) {
    if (isChar) {
        if (!row.card_image_health?.ok || !row.avatar_image_health?.ok) return "dot-err";
        if (row.card_image_health?.status === "warn" || row.avatar_image_health?.status === "warn") return "dot-warn";
        return "dot-ok";
    }
    if (!row.card_image_health?.ok) return "dot-err";
    if (row.card_image_health?.status === "warn") return "dot-warn";
    return "dot-ok";
}

window.showOverview = function() { state.s2Mode = "overview"; renderStage2(); };

function navThumbHtml(stem, health, round = false) {
    const cls = `nav-thumb${round ? " round" : ""}`;
    if (!stem || (health && health.ok === false)) {
        return `<span class="${cls} nav-thumb-empty" aria-hidden="true">-</span>`;
    }
    return `<img class="${cls}" decoding="async" src="${imgUrl(stem)}" onerror="this.style.opacity=.15" />`;
}

function normalizeTokenNameKey(name) {
    let text = String(name || "").replace(/<\/?color(?:=#[0-9A-Fa-f]{3,8})?>/g, "").trim();
    if (!text) return "";
    text = text.replace(/…|\.\.\.|···/g, "\u0000").replace(/·/g, "・").replace(/\u0000/g, "···");
    return text;
}

function computeTokenPreviewIds() {
    const b = state.batch;
    const cands = b?.token_candidates || [];
    const result = new Map();
    if (!b || !cands.length) return result;
    const existingTokens = state.meta?.existing_cards?.token || [];
    if (b.workflow_state?.applied) {
        const byName = new Map();
        for (const t of existingTokens) {
            const k = normalizeTokenNameKey(t["zh-HANS"]);
            if (k && t.id !== undefined && t.id !== null) byName.set(k, Number(t.id));
        }
        cands.forEach((c, i) => {
            if (c.decision !== "include") return;
            const k = normalizeTokenNameKey(c["zh-HANS"]);
            if (k && byName.has(k)) result.set(i, byName.get(k));
        });
        return result;
    }
    const baseNext = Number.isInteger(state.meta?.existing_token_next_id)
        ? state.meta.existing_token_next_id
        : (existingTokens.length ? Math.max(...existingTokens.map(t => Number(t.id) || 0)) + 1 : 0);
    const preTokens = b.tokens || [];
    const seen = new Set(preTokens.map(t => normalizeTokenNameKey(t["zh-HANS"])).filter(Boolean));
    let nextId = baseNext + preTokens.length;
    cands.forEach((c, i) => {
        if (c.decision !== "include") return;
        const k = normalizeTokenNameKey(c["zh-HANS"]);
        if (!k || seen.has(k)) return;
        seen.add(k);
        result.set(i, nextId++);
    });
    return result;
}

function parsePositiveShareId(raw) {
    const text = String(raw ?? "").trim();
    if (!/^\d+$/.test(text)) return null;
    const n = Number(text);
    return Number.isInteger(n) && n > 0 ? n : null;
}

function getSortedActionEntries(batch) {
    const actions = batch?.actions || [];
    return actions
        .map((r, i) => ({ r, i, sidNum: parsePositiveShareId(r.share_id) }))
        .sort((a, b) => {
            const aKey = a.sidNum ?? Number.MAX_SAFE_INTEGER;
            const bKey = b.sidNum ?? Number.MAX_SAFE_INTEGER;
            return aKey - bKey || a.i - b.i;
        });
}

function renderStage2Nav() {
    updateTopStageBadges();
    const b = state.batch;
    if (!b) {
        $("s2NavList").innerHTML = `<div class="muted" style="padding:8px;">暂无加载批次</div>`;
        return;
    }
    // Build left grouped nav
    const chars = b.characters || [];
    const allActions = getSortedActionEntries(b);
    const cands = b.token_candidates || [];
    const pendingTok = cands.filter(c => (c.decision || "pending") === "pending").length;
    const patches = b.patches || [];
    const acceptedPatches = patches.filter(p => p.accepted).length;
    const hasNewArt = b.artifacts_plan?.has_new_artifacts;

    const isSel = (kind, index) => state.s2Mode === "detail" && state.selected && state.selected.kind === kind && state.selected.index === index;

    const chevronSvg = `<span class="nav-chevron" aria-hidden="true">${svgIcon("chevron", 14)}</span>`;
    const pendingHints = unresolvedHints().length;
    let navHtml = state.reviewHints ? `<div class="nav-item nav-overview ai-nav ${pendingHints ? "pending" : "resolved"} ${state.s2Mode === "ai" ? "active" : ""}" onclick="showAiOverview()"><div class="nav-icon-tile">${pendingHints ? "✦" : svgIcon("check", 14)}</div><div class="nav-meta"><div class="nav-name">AI 核对建议</div></div>${pendingHints ? `<span class="count-badge">${pendingHints}</span>` : ""}${chevronSvg}</div>` : "";
    navHtml += `<div class="nav-item nav-overview ${state.s2Mode === "overview" ? "active" : ""}" onclick="showOverview()"><div class="nav-icon-tile">▦</div><div class="nav-meta"><div class="nav-name">牌表总览</div></div>${chevronSvg}</div>`;
    if (chars.length) {
        navHtml += `<div class="nav-group-hdr"><span>新角色牌</span><span class="count-badge">${chars.length}</span></div>`;
        navHtml += chars.map((c, i) => `
            <div class="nav-item ${isSel("characters", i) ? "active" : ""}" onclick="selectItem('characters',${i})">
                ${navThumbHtml(c.avatar_name, c.avatar_image_health, true)}
                <div class="nav-meta">
                    <div class="nav-name">${esc(c["zh-HANS"])}</div>
                    <div class="nav-sub">${esc(elementLabel(c.element))} · #${esc(c.share_id || "?")}</div>
                </div>
                <span class="dot-ind ${itemStatusDot(c, true)}"></span>
            </div>`).join("");
    }

    if (allActions.length) {
        const canReorderActions = !b.workflow_state?.applied && allActions.length > 1;
        navHtml += `<div class="nav-group-hdr"><span>新行动卡</span><span class="count-badge">${allActions.length}</span></div>`;
        navHtml += allActions.map(({ r, i }, pos) => {
            const dragAttrs = canReorderActions
                ? ` draggable="true" data-action-pos="${pos}" ondragstart="onActionDragStart(event,${pos})" ondragover="onActionDragOver(event)" ondragleave="onActionDragLeave(event)" ondrop="onActionDrop(event,${pos})" ondragend="onActionDragEnd(event)"`
                : "";
            return `
            <div class="nav-item${canReorderActions ? " action-draggable" : ""} ${isSel("actions", i) ? "active" : ""}" onclick="selectItem('actions',${i})"${dragAttrs}>
                ${navThumbHtml(r.icon_name, r.card_image_health, false)}
                <div class="nav-meta">
                    <div class="nav-name">${esc(r["zh-HANS"])}</div>
                    <div class="nav-sub">${esc(typeLabel(r.type))} · top=${esc(r.snapshot_top)} · #${esc(r.share_id || "?")}</div>
                </div>
                <span class="dot-ind ${itemStatusDot(r)}"></span>
            </div>`;
        }).join("");
    }

    if (cands.length) {
        const tokenIds = computeTokenPreviewIds();
        const includedTok = cands.filter(c => c.decision === "include").length;
        const canReorder = !b.workflow_state?.applied && cands.length > 1;
        const tokBadge = pendingTok > 0
            ? `<span class="count-badge" title="待核对 ${pendingTok} 张（已收录 ${includedTok}/${cands.length}）">待定 ${pendingTok}</span>`
            : `<span class="count-badge" title="已收录 ${includedTok} / 共 ${cands.length} 张">${includedTok}/${cands.length}</span>`;
        navHtml += `<div class="nav-group-hdr"><span>候选衍生卡</span>${tokBadge}</div>`;
        navHtml += cands.map((c, i) => {
            const dec = c.decision || "pending";
            const aiHint = hintItems().find(item => item.kind === "token" && item.index === i);
            const decPill = dec === "include" ? "ok" : (dec === "defer_variant" ? "warn" : (dec === "ignore_non_hand" ? "" : "purple"));
            const pid = tokenIds.has(i) ? tokenIds.get(i) : null;
            const srcLabel = c.source === "yatta_detail" ? "词典关联" : "OBC 增量";
            const subText = pid !== null ? `${srcLabel} · #${pid}` : srcLabel;
            const dragAttrs = canReorder
                ? ` draggable="true" data-token-idx="${i}" ondragstart="onTokenDragStart(event,${i})" ondragover="onTokenDragOver(event)" ondragleave="onTokenDragLeave(event)" ondrop="onTokenDrop(event,${i})" ondragend="onTokenDragEnd(event)"`
                : "";
            return `<div class="nav-item${canReorder ? " token-draggable" : ""} ${isSel("token_candidates", i) ? "active" : ""}" onclick="selectItem('token_candidates',${i})"${dragAttrs}>
                ${navThumbHtml(c.icon_name, c.card_image_health, false)}
                <div class="nav-meta">
                    <div class="nav-name">${esc(c["zh-HANS"])}${aiHint ? ` <span style="color:${hintStatus(aiHint) === "pending" ? "var(--indigo)" : "var(--muted)"};font-size: 0.8rem;">✦</span>` : ""}</div>
                    <div class="nav-sub">${esc(subText)}</div>
                </div>
                <span class="pill ${decPill}">${esc(TOKEN_DECISION_LABELS[dec] || dec)}</span>
            </div>`;
        }).join("");
    }

    const wf = b.workflow_state || {};
    const artDone = !hasNewArt || !!wf.artifacts_reviewed;
    const patchDone = !patches.length || !!wf.patches_reviewed;
    navHtml += `<div class="nav-group-hdr"><span>专项校验</span></div>`;
    navHtml += `<div class="nav-item ${isSel("artifacts", 0) ? "active" : ""}" onclick="selectItem('artifacts',0)">
        <div class="nav-meta"><div class="nav-name">圣遗物排序（锚点 104）</div><div class="nav-sub">${hasNewArt ? (wf.artifacts_reviewed ? "新圣遗物排序已确认" : "发现新圣遗物，已预插 104 前（待确认）") : "本批次无新增圣遗物"}</div></div>
        <span class="dot-ind ${artDone ? "dot-ok" : "dot-warn"}"></span>
    </div>`;
    navHtml += `<div class="nav-item ${isSel("patches", 0) ? "active" : ""}" onclick="selectItem('patches',0)">
        <div class="nav-meta"><div class="nav-name">旧卡属性变动 (${patches.length}) ${unresolvedHints().some(item => item.kind === "patch") ? '<span class="ai-marker">✦</span>' : ""}</div><div class="nav-sub">已勾选 ${acceptedPatches} 项应用${patches.length && wf.patches_reviewed ? " · 已确认" : ""}</div></div>
        <span class="dot-ind ${patchDone ? "dot-ok" : "dot-warn"}"></span>
    </div>`;

    $("s2NavList").innerHTML = navHtml;
}

function snapshotTargetKey(kind, row, idx) {
    const stable = String(row?.icon_name || row?.yatta_id || row?.["zh-HANS"] || "").trim();
    return `${kind}:${stable || idx}`;
}

function getSnapshotChecklistTargets(batch) {
    if (!batch) return [];
    const list = [];
    getSortedActionEntries(batch).forEach(({ r: row, i: index }) => {
        list.push({ kind: "actions", index, key: snapshotTargetKey("actions", row, index), name: row["zh-HANS"] || "" });
    });
    (batch.token_candidates || []).forEach((row, index) => {
        if (row.decision === "include") {
            list.push({ kind: "token_candidates", index, key: snapshotTargetKey("token_candidates", row, index), name: row["zh-HANS"] || "" });
        }
    });
    return list;
}

function markSnapshotSeen(kind, index, fromEdit = false) {
    const b = state.batch;
    if (!b || (kind !== "actions" && kind !== "token_candidates")) return;
    const row = b[kind]?.[index];
    if (!row) return;
    if (kind === "token_candidates" && row.decision !== "include") return;
    if (!(state.s2SeenSnapshots instanceof Set)) state.s2SeenSnapshots = new Set();
    state.s2SeenSnapshots.add(snapshotTargetKey(kind, row, index));
    const targets = getSnapshotChecklistTargets(b);
    if (targets.length && targets.every(t => state.s2SeenSnapshots.has(t.key))) {
        b.workflow_state ||= {};
        if (!b.workflow_state.snapshots_reviewed) {
            b.workflow_state.snapshots_reviewed = true;
            if (!fromEdit) setDirty(true, false);
        }
    }
}

function findFirstStage2DataIssue(batch) {
    if (!batch) return null;
    for (let i = 0; i < (batch.characters || []).length; i++) {
        const c = batch.characters[i];
        if (
            c.card_image_health?.ok === false ||
            c.avatar_image_health?.ok === false ||
            !String(c["zh-HANS"] || "").trim() ||
            !String(c["en-US"] || "").trim() ||
            !String(c.element || "").trim()
        ) {
            return { kind: "characters", index: i, name: c["zh-HANS"] || `角色 #${i + 1}` };
        }
    }
    for (let i = 0; i < (batch.actions || []).length; i++) {
        const a = batch.actions[i];
        if (
            a.card_image_health?.ok === false ||
            !String(a["zh-HANS"] || "").trim() ||
            !String(a["en-US"] || "").trim() ||
            !String(a.type || "").trim() ||
            String(a.cost ?? "").trim() === "" ||
            !String(a.element || "").trim()
        ) {
            return { kind: "actions", index: i, name: a["zh-HANS"] || `行动卡 #${i + 1}` };
        }
    }
    for (let i = 0; i < (batch.token_candidates || []).length; i++) {
        const t = batch.token_candidates[i];
        if (t.decision !== "include") continue;
        if (
            t.card_image_health?.ok === false ||
            !String(t["zh-HANS"] || "").trim() ||
            !String(t["en-US"] || "").trim() ||
            !String(t.type || "").trim() ||
            String(t.cost ?? "").trim() === "" ||
            !String(t.element || "").trim()
        ) {
            return { kind: "token_candidates", index: i, name: t["zh-HANS"] || `衍生卡 #${i + 1}` };
        }
    }
    return null;
}

function computeStage2ChecklistItems() {
    const b = state.batch;
    if (!b) return [];
    const wf = b.workflow_state || {};
    const chars = b.characters || [];
    const actions = b.actions || [];
    const cands = b.token_candidates || [];
    const patches = b.patches || [];
    const items = [];

    const firstIssue = findFirstStage2DataIssue(b);
    items.push({
        id: "images_fields",
        label: "图片与字段",
        done: !firstIssue,
        auto: true,
        hasError: !!firstIssue,
        title: firstIssue ? `存在异常或缺失字段：${firstIssue.name}（点击跳转）` : "全部新卡图片与必填字段正常",
        jumpTarget: firstIssue || null,
    });

    if (state.reviewHints) {
        const unresolved = unresolvedHints().length;
        items.push({
            id: "ai_hints",
            label: unresolved > 0 ? `AI 核对建议 (${unresolved})` : "AI 核对建议",
            done: unresolved === 0,
            auto: true,
            hasError: false,
            title: unresolved > 0 ? `尚有 ${unresolved} 项 AI 建议待核对（点击前往）` : "AI 核对建议已全部处理",
        });
    }

    if (chars.length + actions.length > 0) {
        const missingSid = [...chars, ...actions].some(r => !String(r.share_id || "").trim());
        items.push({
            id: "share_ids",
            wfKey: "share_ids_reviewed",
            label: "分享码排序",
            done: !missingSid && !!wf.share_ids_reviewed,
            auto: false,
            canToggle: !missingSid,
            hasError: missingSid,
            title: missingSid
                ? "存在空 share_id，请先前往牌表总览导入或补齐分享码"
                : (wf.share_ids_reviewed ? "已确认分享码顺序（点击文字可回总览核对）" : "请前往牌表总览导入分享码，或确认当前顺序后勾选"),
        });
    }

    if (cands.length > 0) {
        const pendingIdx = cands.findIndex(c => (c.decision || "pending") === "pending");
        const pendingCnt = cands.filter(c => (c.decision || "pending") === "pending").length;
        const tokDone = pendingCnt === 0 && !!wf.triage_reviewed;
        items.push({
            id: "tokens",
            wfKey: "triage_reviewed",
            label: pendingCnt > 0 ? `衍生卡待定 (${pendingCnt})` : "衍生卡收录与排序",
            done: tokDone,
            auto: false,
            canToggle: pendingCnt === 0,
            hasError: pendingCnt > 0,
            pendingIdx: pendingIdx >= 0 ? pendingIdx : 0,
            title: pendingCnt > 0
                ? `尚有 ${pendingCnt} 张衍生卡处于待定（pending），请先决策`
                : (tokDone ? "已确认衍生卡收录与入库顺序" : "候选衍生卡默认全部收录，请核对收录项与顺序后勾选确认"),
        });
    }

    const snapTargets = getSnapshotChecklistTargets(b);
    if (snapTargets.length > 0) {
        const seenSet = state.s2SeenSnapshots instanceof Set ? state.s2SeenSnapshots : new Set();
        const seenCount = snapTargets.filter(t => seenSet.has(t.key)).length;
        const snapDone = !!wf.snapshots_reviewed || seenCount >= snapTargets.length;
        const nextUnseen = snapTargets.find(t => !seenSet.has(t.key)) || snapTargets[0];
        items.push({
            id: "snapshots",
            wfKey: "snapshots_reviewed",
            label: snapDone ? "裁剪预览" : `裁剪预览 (${seenCount}/${snapTargets.length})`,
            done: snapDone,
            auto: false,
            canToggle: true,
            hasError: false,
            nextTarget: nextUnseen,
            title: snapDone
                ? "已确认卡牌裁剪预览（点击文字可重新浏览）"
                : `已查看 ${seenCount}/${snapTargets.length} 张卡的裁剪预览；点击文字跳下一张，或勾选确认全部无误`,
        });
    }

    if (b.artifacts_plan?.has_new_artifacts) {
        items.push({
            id: "artifacts",
            wfKey: "artifacts_reviewed",
            label: "圣遗物排序",
            done: !!wf.artifacts_reviewed,
            auto: false,
            canToggle: true,
            hasError: false,
            title: wf.artifacts_reviewed ? "已确认圣遗物锚点排序" : "发现新圣遗物，请核对锚点 104 排序后勾选确认",
        });
    }

    if (patches.length > 0) {
        items.push({
            id: "patches",
            wfKey: "patches_reviewed",
            label: "旧卡变动",
            done: !!wf.patches_reviewed,
            auto: false,
            canToggle: true,
            hasError: false,
            title: wf.patches_reviewed ? "已确认旧卡属性变动" : "请核对旧卡属性变动勾选列表后确认",
        });
    }

    return items;
}

function getMissingStage2Checklist() {
    const b = state.batch;
    if (!b || b.workflow_state?.applied) return [];
    return computeStage2ChecklistItems().filter(item => !item.done);
}

window.toggleStage2Check = function(id, checked) {
    const b = state.batch;
    if (!b || b.workflow_state?.applied) return;
    const item = computeStage2ChecklistItems().find(it => it.id === id);
    if (!item || item.auto || !item.wfKey || item.canToggle === false) return;
    pushUndoSnapshot();
    b.workflow_state ||= {};
    const val = !!checked;
    b.workflow_state[item.wfKey] = val;
    if (id === "snapshots" && !val && state.s2SeenSnapshots instanceof Set) {
        state.s2SeenSnapshots.clear();
    }
    setDirty(true, true);
    renderStage2();
    if (typeof renderStage3Local === "function") renderStage3Local();
};

window.jumpStage2Check = function(id) {
    const b = state.batch;
    if (!b) return;
    const item = computeStage2ChecklistItems().find(it => it.id === id);
    if (!item) return;
    if (id === "images_fields") {
        if (item.jumpTarget) selectItem(item.jumpTarget.kind, item.jumpTarget.index);
        else showOverview();
    } else if (id === "ai_hints") {
        showAiOverview();
    } else if (id === "share_ids") {
        showOverview();
    } else if (id === "tokens") {
        selectItem("token_candidates", item.pendingIdx ?? 0);
    } else if (id === "snapshots") {
        if (item.nextTarget) selectItem(item.nextTarget.kind, item.nextTarget.index);
    } else if (id === "artifacts") {
        selectItem("artifacts", 0);
    } else if (id === "patches") {
        selectItem("patches", 0);
    }
};

function renderStage2Checklist() {
    const card = $("s2ChecklistCard");
    const flow = $("s2ChecklistFlow");
    if (!card || !flow) return;
    const b = state.batch;
    if (!b) {
        card.classList.add("hidden");
        flow.innerHTML = "";
        return;
    }
    const wf = b.workflow_state || {};
    const applied = !!wf.applied;
    const items = computeStage2ChecklistItems();
    card.classList.toggle("hidden", !items.length);
    const arrowSvg = `<svg class="ui-icon" width="11" height="11" viewBox="0 0 11 11" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2.5 5.5H8.5M6.2 3L8.8 5.5L6.2 8"/></svg>`;
    flow.innerHTML = items.map((it, idx) => {
        const done = applied ? true : !!it.done;
        const canCheck = !applied && !it.auto && it.canToggle !== false;
        const cls = `s3-check-item s2-check-item${it.auto || applied ? " auto" : ""}${done ? " checked" : ""}${!applied && it.hasError ? " err" : ""}`;
        const arrow = idx < items.length - 1
            ? `<span class="s3-check-arrow${done ? " done" : ""}" aria-hidden="true">${arrowSvg}</span>`
            : "";
        return `<span class="s3-check-node"><span class="${cls}" title="${esc(it.title || "")}"><input type="checkbox" ${done ? "checked" : ""} ${canCheck ? `onchange="toggleStage2Check('${it.id}', this.checked)"` : "disabled"} aria-label="确认${esc(it.label)}" /><button type="button" class="s2-check-jump" onclick="jumpStage2Check('${it.id}')">${esc(it.label)}</button></span>${arrow}</span>`;
    }).join("");
    updateTopStageBadges();
}

function renderStage2() {
    if (state.s2Mode === "ai" && !state.reviewHints) state.s2Mode = "detail";
    renderStage2Nav();
    renderStage2Checklist();
    renderAiEntry();
    const previewPane = $("s2PreviewPane");
    previewPane.classList.toggle("hidden", state.s2Mode === "ai");
    previewPane.classList.toggle("overview-deck", state.s2Mode === "overview");

    const b = state.batch;
    if (!b) {
        $("s2CenterBody").innerHTML = `<div class="muted">请先前往「阶段 1」拉取更新数据。</div>`;
        previewPane.classList.add("hidden");
        previewPane.classList.remove("overview-deck");
        $("s2PreviewBody").innerHTML = "";
        return;
    }

    if (state.s2Mode === "ai" && state.reviewHints) {
        renderAiOverview();
    } else if (state.s2Mode === "overview") {
        renderCardListOverview();
    } else {
        renderSelectedDetail();
    }
}

function renderShareDiag(analysis, container) {
    if (!analysis) { container.innerHTML = ""; return; }
    let html = "";
    for (const e of (analysis.errors || [])) html += `<div class="alert err">${esc(e)}</div>`;
    for (const w of (analysis.warnings || [])) html += `<div class="alert warn">${esc(w)}</div>`;
    if ((analysis.gaps || []).length) {
        html += `<div class="alert warn"><strong>发现断号：</strong> `
            + analysis.gaps.map(sid => `<button class="xs warn" onclick="insertPlaceholder(${sid})">+ 补 Unknown${sid}</button>`).join(" ")
            + `</div>`;
    }
    if (!html) {
        html = `<div class="alert ok">解码通过：角色 [${(analysis.new_char_sids||[]).join(",")}] · 行动 [${(analysis.new_action_sids||[]).join(",")}]</div>`;
    }
    container.innerHTML = html;
}

window.selectItem = function(kind, index) {
    state.s2Mode = "detail";
    state.selected = { kind, index };
    markSnapshotSeen(kind, index, false);
    renderStage2();
};

function getFlatNavOrder() {
    const b = state.batch;
    if (!b) return [];
    const items = [];
    (b.characters || []).forEach((_, i) => items.push({ kind: "characters", index: i }));
    getSortedActionEntries(b).forEach(({ i }) => items.push({ kind: "actions", index: i }));
    (b.token_candidates || []).forEach((_, i) => items.push({ kind: "token_candidates", index: i }));
    items.push({ kind: "artifacts", index: 0 }, { kind: "patches", index: 0 });
    return items;
}
window.stepSelected = function(delta) {
    const list = getFlatNavOrder();
    if (!list.length) return;
    const cur = list.findIndex(x => state.selected && x.kind === state.selected.kind && x.index === state.selected.index);
    const next = (cur + delta + list.length) % list.length;
    selectItem(list[next].kind, list[next].index);
};

function yattaReference(row, kind, idx = -1) {
    if (kind === "token_candidates") {
        const isObc = row.source === "obc_ch234";
        const hasInfo = !!(row.description || row.parent_context || row.parent_name);
        if (!hasInfo && !isObc) return "";
        const busy = state.enrichingTokenIdx === idx;
        const srcBadge = row.enrichment_source || (row.source === "yatta_detail" ? "Yatta" : "");
        const enrichBtn = isObc && idx >= 0
            ? `<button class="xs tonal" ${busy ? "disabled" : ""} onclick="enrichTokenCandidate(${idx})">${busy ? `${svgIcon("spinner", 11)}查询中...` : (hasInfo ? "重新补查" : "补查词条描述")}</button>`
            : "";
        const unverifiedElemWarn = isObc && row.element === "Same" && !row.element_verified && String(row.cost ?? "") !== "0"
            ? `<div class="alert warn" style="margin-top:6px;margin-bottom:0;">元素色当前为 OBC 默认占位（同色），未能自动核实专属元素骰，收录前请核对游戏内费用颜色。</div>`
            : "";
        if (!hasInfo) {
            return `<div class="subcard yatta-reference"><div class="subcard-title"><span>母卡与词条效果参考</span>${enrichBtn}</div><p class="reference-text muted">尚未获取到该衍生卡的官方词条描述，点击「补查词条描述」可按卡名反查 Yatta / Fandom 效果与元素色。</p>${unverifiedElemWarn}</div>`;
        }
        return `<div class="subcard yatta-reference"><div class="subcard-title"><span>母卡与词条效果参考${srcBadge ? ` <span class="pill">${esc(srcBadge)}</span>` : ""}</span>${enrichBtn}</div><strong>母卡：${esc(row.parent_name || "未记录")}</strong>${row.description ? `<p class="reference-text">${esc(row.description)}</p>` : ""}${row.parent_context ? `<p class="reference-text muted">${esc(row.parent_context)}</p>` : ""}${unverifiedElemWarn}</div>`;
    }
    const detail = row.card_details;
    if (!detail && !row.effect_summary) return "";
    const pills = detail ? [detail.hp != null ? `HP ${detail.hp}` : "", detail.energy != null ? `充能 ${detail.energy}` : "", ...(detail.tags || [])].filter(Boolean) : [];
    return `<div class="subcard yatta-reference"><div class="subcard-title">卡牌描述参考（Yatta）</div>
        <div class="row">${pills.map(tag => `<span class="pill">${esc(tag)}</span>`).join("")}</div>
        ${detail?.story_title ? `<h4>${esc(detail.story_title)}</h4>` : ""}${detail?.story_detail ? `<p class="reference-text muted">${esc(detail.story_detail)}</p>` : ""}
        ${detail?.skills?.length ? detail.skills.map(skill => `<div class="reference-skill"><strong>${skill.tag ? `<span class="pill">${esc(skill.tag)}</span> ` : ""}${esc(skill.name)}</strong><p class="reference-text">${esc(skill.description)}</p></div>`).join("") : `<p class="reference-text">${esc(detail?.description || row.effect_summary || "")}</p>`}</div>`;
}

function renderCostCombo(row, group, index) {
    const presets = [["0", ""], ["1", ""], ["2", ""], ["3", ""], ["4", ""], ["5", ""], ["1,2", "1 元素 + 2 任意"], ["1,1", "1 元素 + 1 任意"], ["-1", "动态费用"]];
    return `<div class="cost-combo"><input id="costInput" value="${esc(row.cost)}" onchange="editField('${group}',${index},'cost',this.value,true)" onkeydown="handleFieldKeydown(event,this,'${group}',${index},'cost')" />
        <button id="btnCostOptions" type="button" aria-expanded="false" aria-controls="costPopover" aria-label="选择常用费用" title="选择常用费用" onclick="toggleCostPopover()">▾</button>
        <div id="costPopover" class="cost-popover hidden">${presets.map(([value, hint], i) => `${i === 6 ? "<hr />" : ""}<button type="button" data-cost="${value}" class="${String(row.cost) === value ? "active" : ""}" aria-pressed="${String(row.cost) === value}" onclick="chooseCost('${group}',${index},'${value}')"><span>${value}</span>${hint ? `<small>${hint}</small>` : ""}</button>`).join("")}</div></div>`;
}
function closeCostPopover() {
    $("costPopover")?.classList.add("hidden");
    $("btnCostOptions")?.setAttribute("aria-expanded", "false");
}
window.toggleCostPopover = function() {
    const menu = $("costPopover");
    if (!menu) return;
    const opening = menu.classList.contains("hidden");
    closeCostPopover();
    if (opening) {
        document.querySelectorAll("#costPopover [data-cost]").forEach(button => {
            const active = button.dataset.cost === $("costInput").value;
            button.classList.toggle("active", active);
            button.setAttribute("aria-pressed", String(active));
        });
        menu.classList.remove("hidden");
        $("btnCostOptions").setAttribute("aria-expanded", "true");
    }
};
window.chooseCost = function(group, index, value) {
    $("costInput").value = value;
    editField(group, index, "cost", value, true);
    closeCostPopover();
    $("costInput").focus();
};
document.addEventListener("click", event => {
    if (!event.target.closest(".cost-combo")) closeCostPopover();
});
document.addEventListener("keydown", event => { if (event.key === "Escape") closeCostPopover(); });

function renderSelectedDetail() {
    const b = state.batch;
    $("s2PreviewHeader").classList.remove("hidden");
    if (!state.selected) autoSelectFirstWorkItem();
    const sel = state.selected;
    if (!sel) return;

    $("s2CenterActions").innerHTML = `
        <button class="xs" onclick="stepSelected(-1)">← 上一项</button>
        <button class="xs" onclick="stepSelected(1)">下一项 →</button>
    `;

    const charElemOpts = state.meta?.character_element_options || CHARACTER_ELEMENTS;
    const elemOpts = state.meta?.element_options || Object.keys(ELEMENT_LABELS);
    const typeOpts = state.meta?.type_options || Object.keys(TYPE_LABELS);

    if (sel.kind === "characters") {
        const c = (b.characters || [])[sel.index];
        if (!c) return;
        $("s2CenterTitle").textContent = `角色校对 · ${c["zh-HANS"]}`;
        $("s2CenterBody").innerHTML = `
            <div class="subcard">
                <div class="subcard-title">基础属性与 share_id</div>
                <div class="col-grid-3">
                    <div class="field"><label>share_id</label><input value="${esc(c.share_id)}" onchange="editField('characters',${sel.index},'share_id',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'share_id')" /></div>
                    <div class="field"><label>元素类型</label><select onchange="editField('characters',${sel.index},'element',this.value,true)">${enumOptions(charElemOpts, c.element, elementLabel)}</select></div>
                    <div class="field"><label>魔物牌标记</label><select onchange="editField('characters',${sel.index},'is_monster',this.value,true)"><option value="0" ${String(c.is_monster)!=="1"?"selected":""}>否（普通角色）</option><option value="1" ${String(c.is_monster)==="1"?"selected":""}>是（魔物）</option></select></div>
                </div>
            </div>
            <div class="subcard">
                <div class="subcard-title">三语名称与简称</div>
                <div class="col-grid-2" style="margin-bottom:8px;">
                    <div class="field"><label>简体中文</label><input value="${esc(c["zh-HANS"])}" onchange="editField('characters',${sel.index},'zh-HANS',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'zh-HANS')" /></div>
                    <div class="field"><label>中文简称</label><input value="${esc(c["zh-HANS_short"])}" onchange="editField('characters',${sel.index},'zh-HANS_short',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'zh-HANS_short')" /></div>
                </div>
                <div class="col-grid-2" style="margin-bottom:8px;">
                    <div class="field"><label>日语</label><input value="${esc(c["ja-JP"])}" onchange="editField('characters',${sel.index},'ja-JP',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'ja-JP')" /></div>
                    <div class="field"><label>日语简称</label><input value="${esc(c["ja-JP_short"])}" onchange="editField('characters',${sel.index},'ja-JP_short',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'ja-JP_short')" /></div>
                </div>
                <div class="col-grid-2">
                    <div class="field"><label>英语</label><input value="${esc(c["en-US"])}" onchange="editField('characters',${sel.index},'en-US',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'en-US')" /></div>
                    <div class="field"><label>英语简称</label><input value="${esc(c["en-US_short"])}" onchange="editField('characters',${sel.index},'en-US_short',this.value,true)" onkeydown="handleFieldKeydown(event,this,'characters',${sel.index},'en-US_short')" /></div>
                </div>
            </div>
        `;
        $("s2CenterBody").innerHTML += yattaReference(c, sel.kind);
        renderCharacterPreview(c, sel.index);
        return;
    }

    if (sel.kind === "actions" || sel.kind === "token_candidates") {
        const row = (b[sel.kind] || [])[sel.index];
        if (!row) return;
        const isCand = sel.kind === "token_candidates";
        const dec = row.decision || "pending";
        const charOptions = [
            ...(b.characters || []).map(c => ({ sid: c.share_id, name: "[新] " + c["zh-HANS"] })),
            ...(state.meta?.existing_characters || []).map(c => ({ sid: c.share_id, name: c.name })),
        ];
        $("s2CenterTitle").textContent = `${isCand ? "候选衍生卡" : "行动卡校对"} · ${row["zh-HANS"]}`;

        let triageBar = "";
        if (isCand) {
            renderTokenCenterActions(sel.index);
            const hint = hintItems().find(item => item.kind === "token" && item.name === row["zh-HANS"]);
            const aiRec = hint?.decision;
            const aiBadge = aiRec ? `<div class="hint-row"><span class="pill purple">✦ AI 建议：${esc(TOKEN_DECISION_LABELS[aiRec] || aiRec)}</span><span class="hint-reason" title="${esc(hint.reason || "")}">${esc(hint.reason || "")}</span>${hintActions(hint, hintItems().findIndex(item => item.key === hint.key))}</div>` : "";
            triageBar = `<div class="subcard">
                <div class="subcard-title"><span>衍生卡决策</span><span class="muted" style="font-weight:400;">${esc((row.obc_tags||[]).join(" · ") || row.source || "")}</span></div>
                ${aiBadge}
                <div class="triage-grid">
                    <button class="sm ${dec==="include"?"success":""}" onclick="setTokenDecision(${sel.index},'include')">${svgIcon("check", 13)}收录</button>
                    <button class="sm ${dec==="ignore_non_hand"?"danger":""}" onclick="setTokenDecision(${sel.index},'ignore_non_hand')">${svgIcon("cross", 13)}忽略</button>
                    <button class="sm ${dec==="defer_variant"?"warn":""}" onclick="setTokenDecision(${sel.index},'defer_variant')">${svgIcon("pause", 13)}暂存</button>
                </div>
            </div>`;
        } else {
            renderActionCenterActions(sel.index);
        }

        $("s2CenterBody").innerHTML = `${triageBar}
            <div class="subcard">
                <div class="subcard-title">三语名称</div>
                <div class="col-grid-3">
                    <div class="field"><label>简体中文</label><input value="${esc(row["zh-HANS"])}" onchange="editField('${sel.kind}',${sel.index},'zh-HANS',this.value,true)" onkeydown="handleFieldKeydown(event,this,'${sel.kind}',${sel.index},'zh-HANS')" /></div>
                    <div class="field"><label>日语</label><input value="${esc(row["ja-JP"])}" onchange="editField('${sel.kind}',${sel.index},'ja-JP',this.value,true)" onkeydown="handleFieldKeydown(event,this,'${sel.kind}',${sel.index},'ja-JP')" /></div>
                    <div class="field"><label>英语</label><input value="${esc(row["en-US"])}" onchange="editField('${sel.kind}',${sel.index},'en-US',this.value,true)" onkeydown="handleFieldKeydown(event,this,'${sel.kind}',${sel.index},'en-US')" /></div>
                </div>
            </div>
            <div class="subcard">
                <div class="subcard-title">费用、类型与归属</div>
                <div class="col-grid-3" style="margin-bottom:8px;">
                    <div class="field"><label>卡牌类型</label><select onchange="editField('${sel.kind}',${sel.index},'type',this.value,true)">${enumOptions(typeOpts, row.type, typeLabel)}</select></div>
                    <div class="field"><label>元素类型</label><select onchange="editField('${sel.kind}',${sel.index},'element',this.value,true)">${enumOptions(elemOpts, row.element, elementLabel)}</select></div>
                    <div class="field"><label for="costInput">费用</label>${renderCostCombo(row, sel.kind, sel.index)}</div>
                </div>
                ${!isCand ? `<div class="col-grid-2">
                    <div class="field"><label>share_id</label><input value="${esc(row.share_id)}" onchange="editField('actions',${sel.index},'share_id',this.value,true)" onkeydown="handleFieldKeydown(event,this,'actions',${sel.index},'share_id')" /></div>
                    <div class="field"><label>天赋角色</label>
                        <select onchange="editField('actions',${sel.index},'character_share_id',this.value,true)" ${row.type!=="Talent"?"disabled":""}>
                            <option value="">请选择</option>
                            ${charOptions.map(co => `<option value="${esc(co.sid)}" ${String(co.sid)===String(row.character_share_id)?"selected":""}>#${esc(co.sid)} ${esc(co.name)}</option>`).join("")}
                        </select>
                    </div>
                </div>` : ""}
            </div>
        `;
        $("s2CenterBody").innerHTML += yattaReference(row, sel.kind, sel.index);
        renderCardCropPreview(row, sel.kind, sel.index);
        return;
    }

    if (sel.kind === "artifacts") {
        const plan = b.artifacts_plan || { anchor_internal_id: 104, ordered_entries: [] };
        const entries = plan.ordered_entries || [];
        const aIdx = entries.findIndex(e => e.internal_id === plan.anchor_internal_id);
        const start = state.expandArtifacts ? 0 : Math.max(0, aIdx - 7);
        const end = state.expandArtifacts ? entries.length : Math.min(entries.length, aIdx + 6);
        const artReviewed = !!b.workflow_state?.artifacts_reviewed;
        $("s2CenterTitle").textContent = "圣遗物排序";
        $("s2CenterActions").innerHTML = plan.has_new_artifacts
            ? `<button id="btnConfirmArtifacts" class="sm ${artReviewed ? "tonal is-done" : "primary"}" onclick="confirmArtifactsReviewed()">${artReviewed ? `${svgIcon("check", 13)}<span>已确认排序</span>` : "确认排序无误"}</button>`
            : "";
        $("s2CenterBody").innerHTML = `
            <div class="row" style="margin-bottom:8px;">
                <label><input type="checkbox" ${state.expandArtifacts?"checked":""} onchange="state.expandArtifacts=this.checked;renderSelectedDetail();" /> 展开全部 ${entries.length} 条</label>
                <span class="muted">支持拖拽或点击 ↑/↓ 调整特殊圣遗物位置</span>
            </div>
            ${entries.slice(start, end).map((e, ri) => {
                const idx = start + ri;
                const isAnchor = e.internal_id === plan.anchor_internal_id;
                return `<div class="art-row ${isAnchor?"anchor":""} ${e.is_new?"is-new":""}" draggable="true" ondragstart="onArtDragStart(event,${idx})" ondragover="event.preventDefault()" ondrop="onArtDrop(event,${idx})">
                    <span class="mono muted" style="width:32px;">#${idx+1}</span>
                    <span class="pill ${e.is_new?"ok":""}">${e.is_new?"新增":"id="+e.internal_id}</span>
                    <strong>${esc(e["zh-HANS"])}</strong>
                    ${isAnchor ? `<span class="pill info">锚点 104</span>` : ""}
                    <span class="spacer"></span>
                    <button class="xs" onclick="moveArtifact(${idx},-1)" ${idx===0?"disabled":""}>↑</button>
                    <button class="xs" onclick="moveArtifact(${idx},1)" ${idx===entries.length-1?"disabled":""}>↓</button>
                </div>`;
            }).join("")}
        `;
        $("s2PreviewTitle").textContent = "排序规则说明";
        $("s2PreviewHealth").innerHTML = "";
        $("s2PreviewBody").innerHTML = `<div class="alert info">默认将所有新增圣遗物自动插入到 <strong>104 · 破冰踏雪的回音</strong> 上方（通用圣遗物区末尾）。仅遇元素专属或特殊圣遗物时才需要上下拖动微调。</div>`;
        return;
    }

    if (sel.kind === "patches") {
        const patches = b.patches || [];
        const kindTag = k => (k === "character" ? "角色" : k === "token" ? "衍生" : "行动");
        const patchesReviewed = !!b.workflow_state?.patches_reviewed;
        $("s2CenterTitle").textContent = `旧卡属性变动核对 (${patches.length} 项)`;
        const confirmPatchBtn = patches.length
            ? `<button id="btnConfirmPatches" class="sm ${patchesReviewed ? "tonal is-done" : "primary"}" onclick="confirmPatchesReviewed()">${patchesReviewed ? `${svgIcon("check", 13)}<span>已确认变动</span>` : "确认变动无误"}</button>`
            : "";
        $("s2CenterActions").innerHTML = `${confirmPatchBtn}<button id="btnToggleManualPatch" class="sm ${state.manualPatchOpen ? "primary" : "tonal"}" onclick="toggleManualPatchForm()">${state.manualPatchOpen ? "收起手动添加" : "+ 手动添加变动"}</button>`;
        const manualFormHtml = state.manualPatchOpen ? renderManualPatchForm() : "";
        const tableHtml = patches.length ? `
            <div class="row" style="margin-bottom:8px;">
                <button class="xs" onclick="setAllPatches(true)">全选</button>
                <button class="xs" onclick="setAllPatches(false)">全不选</button>
                <span class="muted">费用/元素变动默认勾选；文本译名差异默认不勾，手动添加项支持删除</span>
            </div>
            <table>
                <thead><tr><th style="width:42px;">应用</th><th>卡牌</th><th>字段</th><th>原值 → 新值</th><th style="width:44px;"></th></tr></thead>
                <tbody>${patches.map((p, i) => `<tr>
                    <td><input type="checkbox" ${p.accepted?"checked":""} onchange="togglePatch(${i},this.checked)" /></td>
                    <td><span class="pill">${kindTag(p.card_kind)}#${esc(p.internal_id)}</span> ${esc(p["zh-HANS"])} ${p.manual ? '<span class="pill info">手动</span>' : ""} ${patchHintBadge(i)}</td>
                    <td class="mono">${esc(p.field)}</td>
                    <td><span class="muted">${esc(p.old_value)}</span> → <strong style="color:var(--green);">${esc(p.new_value)}</strong></td>
                    <td>${p.manual ? `<button class="patch-del-btn" title="删除手动变动" aria-label="删除手动变动" onclick="removeManualPatch(${i})">${svgIcon("cross", 12)}</button>` : ""}</td>
                </tr>`).join("")}</tbody>
            </table>` : `<div class="alert ok">全部现有卡牌属性与 Yatta 数据库完全一致（0 项变动）。</div>`;
        $("s2CenterBody").innerHTML = manualFormHtml + tableHtml;
        $("s2PreviewTitle").textContent = "旧卡变动";
        $("s2PreviewHealth").innerHTML = "";
        $("s2PreviewBody").innerHTML = `<div class="alert">勾选的条目将在「阶段 3 写入 cards/」时自动原地更新对应的 CSV 单元格（支持行动卡、衍生卡与角色卡），同时在 QQ 文档同步清单里单独列出修改行号。</div>`;
    }
}

function snapshotDefault(row) {
    const rules = state.meta?.snapshot_rules;
    if (!rules) return Number(row.snapshot_default ?? 250);
    if (row.type === "Resonance") {
        const name = String(row["zh-HANS"] || "").trim();
        const rule = rules.resonance.find(r => name.includes(r.contains) && !(r.not_startswith && name.startsWith(r.not_startswith)));
        if (rule) return rule.top;
    }
    return rules.defaults[String(row.type || "").trim()] ?? rules.fallback;
}
window.resetSnapshot = function(group, index) {
    const row = state.batch?.[group]?.[index];
    if (row) liveSnapChange(group, index, snapshotDefault(row), true);
};
function imageSources(row, group, index, kind, menu = false) {
    const urls = row.image_urls || {};
    const names = { cardsquare: "卡牌广场", obc: "OBC", yatta: "Yatta" };
    return ["cardsquare", "obc", "yatta"].filter(source => urls[`${source}_${kind}`] || (kind === "card" && source === "obc" && row.obc_icon_url))
        .map(source => `<button class="xs" onclick="event.stopPropagation();closeImageMenus();switchImg('${group}',${index},'${kind}','${source}')">${menu ? `从 ${names[source]} 获取` : names[source]}</button>`).join("");
}
function closeImageMenus() {
    document.querySelectorAll(".image-popover").forEach(menu => menu.classList.add("hidden"));
    document.querySelectorAll(".image-replace").forEach(button => button.setAttribute("aria-expanded", "false"));
}
window.toggleImageMenu = function(id, button) {
    const menu = $(id);
    const opening = menu.classList.contains("hidden");
    closeImageMenus();
    if (opening) {
        menu.classList.remove("hidden");
        button.setAttribute("aria-expanded", "true");
    }
};
document.addEventListener("click", event => {
    if (!event.target.closest(".image-popover, .image-replace")) closeImageMenus();
});
document.addEventListener("keydown", event => {
    if (event.key === "Escape") closeImageMenus();
});
function imageFrame(row, group, index, kind, crop = false) {
    const health = row[`${kind}_image_health`];
    const stem = kind === "avatar" ? row.avatar_name : row.icon_name;
    const frameClass = kind === "avatar" ? "avatar-frame" : "card-frame";
    const attrs = `data-group="${group}" data-idx="${index}" data-kind="${kind}" data-stem="${esc(stem || "")}"`;
    if (!health?.ok) {
        return `<div class="image-frame missing-image dropzone ${frameClass}" ${attrs}>
            <span title="缺图 · 拖入 PNG 或点击选择">${kind === "avatar" ? "缺图 · 选择 PNG" : "缺图 · 拖入 PNG 或点击选择"}</span><span class="image-error" title="${esc(health?.error || "图片不可用")}">${esc(health?.error || "图片不可用")}</span>
            <div class="row">${imageSources(row, group, index, kind)}</div></div>`;
    }
    const top = Number(row.snapshot_top ?? snapshotDefault(row));
    const frame = crop
        ? `<div class="crop-stage" id="cropStage"><img src="${imgUrl(stem)}" alt="" /><div class="crop-box" id="cropBox" style="top:${(top / 720 * 100).toFixed(4)}%;"><span class="crop-box-tag" id="cropBoxTag">top=${top}</span></div></div>`
        : `<img src="${imgUrl(stem)}" alt="" />`;
    const menuId = `imageMenu-${group}-${index}-${kind}`;
    const sources = imageSources(row, group, index, kind, true);
    const warning = health.status === "warn" || health.warnings?.length ? `<div class="alert warn image-warning">${esc((health.warnings || [health.status]).join("；"))}</div>` : "";
    const frameCls = !crop && kind === "card" ? "image-frame card-art" : "image-frame";
    return `<div class="${frameCls} ${frameClass}">${frame}
        <button class="image-replace" aria-expanded="false" aria-controls="${menuId}" onclick="toggleImageMenu('${menuId}',this)">换图</button>
        <div id="${menuId}" class="image-popover hidden">${sources}${sources ? "<hr />" : ""}
            <button class="image-upload" ${attrs}>上传本地 PNG...</button>
        </div></div>${warning}`;
}
function renderCharacterPreview(row, index) {
    $("s2PreviewHeader").classList.add("hidden");
    $("s2PreviewBody").innerHTML = `${imageFrame(row, "characters", index, "card")}<div class="character-showcase">${imageFrame(row, "characters", index, "avatar")}</div>`;
    wireDropzones();
}
function renderCardCropPreview(row, group, index) {
    const top = Math.max(0, Math.min(570, Number(row.snapshot_top ?? snapshotDefault(row))));
    $("s2PreviewHeader").classList.add("hidden");
    $("s2PreviewBody").innerHTML = `${imageFrame(row, group, index, "card", true)}
        <div class="crop-controls"><div class="input-group"><label for="previewSnapNum">top</label><input id="previewSnapNum" type="number" min="0" max="570" value="${top}" oninput="liveSnapChange('${group}',${index},this.value)" onkeydown="if(event.key==='Enter' && !event.isComposing){event.preventDefault();this.blur();scheduleAutoSave(true);}" /><span>px</span></div><button id="btnResetSnap" title="恢复默认" aria-label="恢复默认" ${top === snapshotDefault(row) ? "disabled" : ""} onclick="resetSnapshot('${group}',${index})">↺</button></div>
        <div class="preset-seg" aria-label="裁剪预设">${[70, 120, 165, 180, 200, 250].map(value => `<button data-top="${value}" class="${top === value ? "active" : ""}" aria-pressed="${top === value}" onclick="liveSnapChange('${group}',${index},${value},true)">${value}</button>`).join("")}</div>
        <div id="liveLumiRowWrap">${renderLumiRowHtml(row)}</div>`;
    if (row.card_image_health?.ok) wireCropDrag(group, index);
    wireDropzones();
}


let cropDragging = false;
function wireCropDrag(group, idx) {
    const stage = $("cropStage");
    const box = $("cropBox");
    if (!box) return;
    let dragging = false, startY = 0, startTop = 0, rafId = 0, pendingTop = null;
    const applyPending = () => {
        rafId = 0;
        if (pendingTop === null) return;
        const next = pendingTop;
        pendingTop = null;
        liveSnapChange(group, idx, next, false);
    };
    box.addEventListener("mousedown", (e) => {
        pushUndoSnapshot();
        cropDragging = true;
        dragging = true;
        startY = e.clientY;
        startTop = parseInt(state.batch[group][idx].snapshot_top ?? 250, 10);
        e.preventDefault();
        window.addEventListener("mousemove", onMove);
        window.addEventListener("mouseup", onUp);
    });
    const onMove = (e) => {
        if (!dragging) return;
        const scale = 720 / (stage.clientHeight || 360);
        pendingTop = Math.max(0, Math.min(570, Math.round(startTop + (e.clientY - startY) * scale)));
        if (typeof requestAnimationFrame === "function") {
            if (!rafId) rafId = requestAnimationFrame(applyPending);
        } else {
            applyPending();
        }
    };
    const onUp = () => {
        if (!dragging) return;
        if (rafId && typeof cancelAnimationFrame === "function") cancelAnimationFrame(rafId);
        applyPending();
        dragging = false;
        cropDragging = false;
        scheduleAutoSave(true);
        window.removeEventListener("mousemove", onMove);
        window.removeEventListener("mouseup", onUp);
        renderStage2();
    };
}

window.liveSnapChange = function(group, idx, rawVal, fullRedraw = false) {
    const row = state.batch?.[group]?.[idx];
    if (!row) return;
    const top = Math.max(0, Math.min(570, parseInt(rawVal, 10) || 0));
    if (!cropDragging) pushUndoSnapshot(fullRedraw ? "" : `${group}:${idx}:snapshot_top`);
    row.snapshot_top = top;
    markSnapshotSeen(group, idx, true);
    if (cropDragging) { state.dirty = true; state.pendingSave = true; state.editRevision++; renderSaveStatus(); }
    else setDirty(true, fullRedraw);
    const box = $("cropBox");
    if (box) box.style.top = (top / 720 * 100).toFixed(4) + "%";
    if ($("cropBoxTag")) $("cropBoxTag").textContent = "top=" + top;
    if ($("previewSnapNum")) $("previewSnapNum").value = top;
    if ($("btnResetSnap")) $("btnResetSnap").disabled = top === snapshotDefault(row);
    document.querySelectorAll(".preset-seg button").forEach(button => {
        const active = Number(button.dataset.top) === top;
        button.classList.toggle("active", active);
        button.setAttribute("aria-pressed", String(active));
    });
    const wrap = $("liveLumiRowWrap");
    if (wrap) {
        const bgEl = !fullRedraw && typeof wrap.querySelector === "function" ? wrap.querySelector(".lumi-row-bg") : null;
        if (bgEl) {
            const bgY = -Math.round(top * (196 / 420));
            bgEl.style.backgroundPosition = `0px ${bgY}px`;
        } else {
            wrap.innerHTML = renderLumiRowHtml(row);
        }
    }
    if (fullRedraw) renderStage2();
};

function syncArtifactsPlanFromActions(batch) {
    if (!batch) return;
    const plan = batch.artifacts_plan || (batch.artifacts_plan = { anchor_internal_id: 104, has_new_artifacts: false, ordered_entries: [] });
    const entries = Array.isArray(plan.ordered_entries) ? plan.ordered_entries : (plan.ordered_entries = []);
    const artifactActions = (batch.actions || []).filter(a => a.type === "Artifact");
    const byKey = new Map();
    const byName = new Map();
    for (const a of artifactActions) {
        if (a.icon_name) byKey.set(String(a.icon_name), a);
        if (a.share_id) byKey.set(String(a.share_id), a);
        if (a["zh-HANS"]) byName.set(String(a["zh-HANS"]), a);
    }
    const matched = new Set();
    const nextEntries = [];
    for (const e of entries) {
        if (!e.is_new) {
            nextEntries.push(e);
            continue;
        }
        const act = byKey.get(String(e.temp_key || "")) || byKey.get(String(e.share_id || "")) || byName.get(String(e["zh-HANS"] || ""));
        if (act && !matched.has(act)) {
            matched.add(act);
            nextEntries.push({
                ...e,
                temp_key: act.icon_name || e.temp_key || act["zh-HANS"],
                share_id: act.share_id || "",
                "zh-HANS": act["zh-HANS"] || "",
            });
        }
    }
    const toInsert = artifactActions.filter(a => !matched.has(a)).map(a => ({
        internal_id: null,
        temp_key: String(a.icon_name || a.share_id || a["zh-HANS"] || ""),
        share_id: a.share_id || "",
        "zh-HANS": a["zh-HANS"] || "",
        is_new: true,
    }));
    if (toInsert.length) {
        const anchorId = Number(plan.anchor_internal_id || 104);
        const anchorIdx = nextEntries.findIndex(e => !e.is_new && Number(e.internal_id) === anchorId);
        if (anchorIdx >= 0) nextEntries.splice(anchorIdx, 0, ...toInsert);
        else nextEntries.push(...toInsert);
    }
    plan.ordered_entries = nextEntries;
    plan.has_new_artifacts = artifactActions.length > 0;
}

window.editField = function(group, idx, field, val, immediate = false) {
    if (!state.batch?.[group]?.[idx]) return;
    if (state.batch[group][idx][field] === val) return;
    const oldCharSids = (group === "characters" && field === "share_id")
        ? (state.batch.characters || []).map(c => String(c.share_id || "").trim())
        : null;
    pushUndoSnapshot(immediate ? "" : `${group}:${idx}:${field}`);
    state.batch[group][idx][field] = val;
    if (oldCharSids && typeof syncTalentCharacterShareIds === "function") {
        syncTalentCharacterShareIds(state.batch, oldCharSids);
    }
    if (group === "actions" && field === "character_share_id") {
        const matchedChar = (state.batch.characters || []).find(c => String(c.share_id || "").trim() === String(val || "").trim());
        state.batch[group][idx].character_yatta_id = matchedChar?.yatta_id ? String(matchedChar.yatta_id) : "";
    }
    if (group === "actions" && (field === "type" || field === "zh-HANS")) {
        const prevArt = JSON.stringify(state.batch.artifacts_plan?.ordered_entries || []);
        syncArtifactsPlanFromActions(state.batch);
        const nextArt = JSON.stringify(state.batch.artifacts_plan?.ordered_entries || []);
        if (prevArt !== nextArt && state.batch.workflow_state) {
            state.batch.workflow_state.artifacts_reviewed = false;
        }
    }
    if (group === "token_candidates" && field === "element") {
        state.batch[group][idx].element_verified = true;
    }
    setDirty(true, immediate);
    renderStage2Nav();
    renderStage2Checklist();
    const row = state.batch[group][idx];
    if (state.s2Mode === "detail" && state.selected?.kind === group && state.selected.index === idx) {
        $("s2CenterTitle").textContent = `${group === "characters" ? "角色校对" : group === "token_candidates" ? "候选衍生卡" : "行动卡校对"} · ${row["zh-HANS"]}`;
        if (group === "token_candidates" && field === "zh-HANS") renderTokenCenterActions(idx);
        if (group === "actions" && field === "share_id") renderActionCenterActions(idx);
        if (field === "type" || (group === "token_candidates" && field === "element")) renderSelectedDetail();
    }
    if ($("liveLumiRowWrap")) $("liveLumiRowWrap").innerHTML = renderLumiRowHtml(row);
};

window.handleFieldKeydown = function(event, input, group, idx, field) {
    if (event.isComposing) return;
    if (event.key === "Escape") {
        event.preventDefault();
        input.value = String(state.batch?.[group]?.[idx]?.[field] ?? "");
        input.blur();
    } else if (event.key === "Enter") {
        event.preventDefault();
        input.blur();
    }
};

window.setTokenDecision = function(idx, dec) {
    pushUndoSnapshot();
    const row = state.batch.token_candidates[idx];
    const prevDec = row.decision;
    row.decision = dec;
    row.decision_auto = false;
    const cands = state.batch.token_candidates || [];
    const pendingCnt = cands.filter(c => (c.decision || "pending") === "pending").length;
    state.batch.workflow_state ||= {};
    if (pendingCnt > 0) {
        state.batch.workflow_state.triage_reviewed = false;
    } else if (cands.every(c => !c.decision_auto)) {
        state.batch.workflow_state.triage_reviewed = true;
    }
    if (dec === "include" && prevDec !== "include") {
        const key = snapshotTargetKey("token_candidates", row, idx);
        if (!(state.s2SeenSnapshots instanceof Set) || !state.s2SeenSnapshots.has(key)) {
            state.batch.workflow_state.snapshots_reviewed = false;
        }
    }
    setDirty(true, true);
    renderAll();
};

window.confirmArtifactsReviewed = function() {
    if (!state.batch) return;
    pushUndoSnapshot();
    state.batch.workflow_state ||= {};
    state.batch.workflow_state.artifacts_reviewed = true;
    setDirty(true, true);
    renderStage2();
    if (typeof renderStage3Local === "function") renderStage3Local();
    toast("已确认圣遗物排序", "ok");
};

window.confirmPatchesReviewed = function() {
    if (!state.batch) return;
    pushUndoSnapshot();
    state.batch.workflow_state ||= {};
    state.batch.workflow_state.patches_reviewed = true;
    setDirty(true, true);
    renderStage2();
    if (typeof renderStage3Local === "function") renderStage3Local();
    toast("已确认旧卡属性变动", "ok");
};

function renderActionCenterActions(actionIdx) {
    const b = state.batch;
    const sorted = getSortedActionEntries(b);
    const pos = sorted.findIndex(item => item.i === actionIdx);
    const canMoveAct = !b?.workflow_state?.applied && sorted.length > 1 && pos >= 0;
    $("s2CenterActions").innerHTML = `
        <button id="btnMoveActionUp" class="xs tonal" title="上移并交换 share_id" onclick="moveActionOrder(${actionIdx},-1)" ${!canMoveAct || pos <= 0 ? "disabled" : ""}>↑ 上移</button>
        <button id="btnMoveActionDown" class="xs tonal" title="下移并交换 share_id" onclick="moveActionOrder(${actionIdx},1)" ${!canMoveAct || pos >= sorted.length - 1 ? "disabled" : ""}>↓ 下移</button>
        <button class="xs" onclick="stepSelected(-1)">← 上一项</button>
        <button class="xs" onclick="stepSelected(1)">下一项 →</button>`;
}

let _actDrag = null;
window.reorderActionOrder = function(fromPos, toPos) {
    const b = state.batch;
    const list = b?.actions;
    if (!b || !Array.isArray(list) || b.workflow_state?.applied) return;
    const sorted = getSortedActionEntries(b);
    const from = Number(fromPos);
    const to = Number(toPos);
    if (!Number.isInteger(from) || !Number.isInteger(to) || from === to) return;
    if (from < 0 || from >= sorted.length || to < 0 || to >= sorted.length) return;
    const slotSids = sorted.map(item => String(item.r.share_id ?? "").trim());
    if (slotSids.some(s => !s) || new Set(slotSids).size !== slotSids.length) {
        toast("请先补齐或修正重复的 share_id，再调整顺序", "warn");
        return;
    }
    const order = sorted.map(item => item.i);
    const [movedIdx] = order.splice(from, 1);
    order.splice(to, 0, movedIdx);
    pushUndoSnapshot();
    order.forEach((cardIdx, pos) => {
        list[cardIdx].share_id = slotSids[pos];
    });
    setDirty(true, true);
    renderStage2();
    if (typeof renderStage3Local === "function") renderStage3Local();
};
window.moveActionOrder = function(actionIdx, delta) {
    const sorted = getSortedActionEntries(state.batch);
    const pos = sorted.findIndex(item => item.i === Number(actionIdx));
    if (pos < 0) return;
    window.reorderActionOrder(pos, pos + Number(delta));
};
window.onActionDragStart = (e, pos) => {
    if (state.batch?.workflow_state?.applied) { e.preventDefault(); return; }
    _actDrag = pos;
    if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", `action:${pos}`);
    }
    e.currentTarget?.classList?.add("action-dragging");
};
window.onActionDragOver = (e) => {
    if (_actDrag === null) return;
    e.preventDefault();
    e.currentTarget?.classList?.add("action-drag-over");
};
window.onActionDragLeave = (e) => {
    e.currentTarget?.classList?.remove("action-drag-over");
};
window.onActionDrop = (e, targetPos) => {
    if (_actDrag === null) return;
    e.preventDefault();
    e.currentTarget?.classList?.remove("action-drag-over");
    const fromPos = _actDrag;
    _actDrag = null;
    if (fromPos !== targetPos) window.reorderActionOrder(fromPos, targetPos);
};
window.onActionDragEnd = (e) => {
    _actDrag = null;
    e.currentTarget?.classList?.remove("action-dragging");
    document.querySelectorAll(".nav-item.action-drag-over").forEach(el => el.classList.remove("action-drag-over"));
};

function renderTokenCenterActions(idx) {
    const b = state.batch;
    const tokIds = computeTokenPreviewIds();
    const curId = tokIds.has(idx) ? tokIds.get(idx) : null;
    const candsLen = (b?.token_candidates || []).length;
    const canMoveTok = !b?.workflow_state?.applied && candsLen > 1 && state.enrichingTokenIdx === null;
    const idPill = curId !== null
        ? `<span class="pill ok" title="按当前收录顺序分配的 tokens.csv ID">${b?.workflow_state?.applied ? "已入库" : "预计"} #${curId}</span>`
        : "";
    $("s2CenterActions").innerHTML = `${idPill}
        <button id="btnMoveTokenUp" class="xs tonal" title="上移此衍生卡入库顺序" onclick="moveTokenCandidate(${idx},-1)" ${!canMoveTok || idx === 0 ? "disabled" : ""}>↑ 上移</button>
        <button id="btnMoveTokenDown" class="xs tonal" title="下移此衍生卡入库顺序" onclick="moveTokenCandidate(${idx},1)" ${!canMoveTok || idx >= candsLen - 1 ? "disabled" : ""}>↓ 下移</button>
        <button class="xs" onclick="stepSelected(-1)">← 上一项</button>
        <button class="xs" onclick="stepSelected(1)">下一项 →</button>`;
}

let _tokDrag = null;
window.reorderTokenCandidate = function(fromIdx, toIdx) {
    const b = state.batch;
    const list = b?.token_candidates;
    if (!b || !Array.isArray(list) || b.workflow_state?.applied || state.enrichingTokenIdx !== null) return;
    const from = Number(fromIdx);
    const to = Number(toIdx);
    if (!Number.isInteger(from) || !Number.isInteger(to) || from === to) return;
    if (from < 0 || from >= list.length || to < 0 || to >= list.length) return;
    pushUndoSnapshot();
    const [moved] = list.splice(from, 1);
    list.splice(to, 0, moved);
    if (state.selected?.kind === "token_candidates") {
        const cur = state.selected.index;
        if (cur === from) state.selected.index = to;
        else if (from < cur && cur <= to) state.selected.index = cur - 1;
        else if (to <= cur && cur < from) state.selected.index = cur + 1;
    }
    setDirty(true, true);
    renderStage2();
};
window.moveTokenCandidate = (idx, delta) => window.reorderTokenCandidate(idx, idx + delta);
window.onTokenDragStart = (e, idx) => {
    if (state.batch?.workflow_state?.applied || state.enrichingTokenIdx !== null) { e.preventDefault(); return; }
    _tokDrag = idx;
    if (e.dataTransfer) {
        e.dataTransfer.effectAllowed = "move";
        e.dataTransfer.setData("text/plain", String(idx));
    }
    e.currentTarget?.classList?.add("token-dragging");
};
window.onTokenDragOver = (e) => {
    if (_tokDrag === null) return;
    e.preventDefault();
    e.currentTarget?.classList?.add("token-drag-over");
};
window.onTokenDragLeave = (e) => {
    e.currentTarget?.classList?.remove("token-drag-over");
};
window.onTokenDrop = (e, targetIdx) => {
    e.preventDefault();
    e.currentTarget?.classList?.remove("token-drag-over");
    const fromIdx = _tokDrag;
    _tokDrag = null;
    if (fromIdx !== null && fromIdx !== targetIdx) window.reorderTokenCandidate(fromIdx, targetIdx);
};
window.onTokenDragEnd = (e) => {
    _tokDrag = null;
    e.currentTarget?.classList?.remove("token-dragging");
    document.querySelectorAll(".nav-item.token-drag-over").forEach(el => el.classList.remove("token-drag-over"));
};

let _artDrag = null;
window.onArtDragStart = (e, idx) => { _artDrag = idx; e.dataTransfer.effectAllowed = "move"; };
window.onArtDrop = (e, target) => {
    e.preventDefault();
    if (_artDrag === null || _artDrag === target) return;
    const arr = state.batch.artifacts_plan.ordered_entries;
    pushUndoSnapshot();
    const [m] = arr.splice(_artDrag, 1);
    arr.splice(target, 0, m);
    _artDrag = null;
    state.batch.workflow_state ||= {};
    state.batch.workflow_state.artifacts_reviewed = true;
    setDirty(true, true);
    renderStage2();
};
window.moveArtifact = (idx, delta) => {
    const arr = state.batch.artifacts_plan.ordered_entries;
    const t = idx + delta;
    if (t < 0 || t >= arr.length) return;
    pushUndoSnapshot();
    [arr[idx], arr[t]] = [arr[t], arr[idx]];
    state.batch.workflow_state ||= {};
    state.batch.workflow_state.artifacts_reviewed = true;
    setDirty(true, true);
    renderStage2();
};
window.togglePatch = (i, checked) => { pushUndoSnapshot(); state.batch.patches[i].accepted = checked; confirmPatchHints(i, checked); setDirty(true, true); renderStage2(); };
window.setAllPatches = (checked) => { pushUndoSnapshot(); (state.batch?.patches || []).forEach((p, i) => { p.accepted = checked; confirmPatchHints(i, checked); }); setDirty(true, true); renderStage2(); };

const MANUAL_PATCH_FIELDS = {
    action: [
        ["cost", "费用 (cost)"], ["element", "元素类型 (element)"], ["type", "卡牌类型 (type)"],
        ["ja-JP", "日文名 (ja-JP)"], ["en-US", "英文名 (en-US)"],
    ],
    token: [
        ["cost", "费用 (cost)"], ["element", "元素类型 (element)"], ["type", "卡牌类型 (type)"],
        ["ja-JP", "日文名 (ja-JP)"], ["en-US", "英文名 (en-US)"],
    ],
    character: [
        ["element", "元素类型 (element)"], ["ja-JP", "日文名 (ja-JP)"], ["en-US", "英文名 (en-US)"],
        ["zh-HANS_short", "中文简称 (zh-HANS_short)"], ["ja-JP_short", "日文简称 (ja-JP_short)"], ["en-US_short", "英文简称 (en-US_short)"],
    ],
};

function getExistingCardsForKind(kind) {
    return (state.meta?.existing_cards || {})[kind] || [];
}

function getFilteredExistingCards(kind, query) {
    const list = getExistingCardsForKind(kind);
    const q = String(query || "").trim().toLowerCase();
    if (!q) return list;
    return list.filter(c =>
        String(c.id) === q
        || String(c["zh-HANS"] || "").toLowerCase().includes(q)
        || String(c["en-US"] || "").toLowerCase().includes(q)
    );
}

function getSelectedManualCard() {
    const d = state.manualPatchDraft;
    const visible = getFilteredExistingCards(d.kind, d.query).slice(0, 120);
    if (!visible.length) return null;
    const exact = visible.find(c => String(c.id) === String(d.cardId));
    return exact || visible[0];
}

function renderManualPatchForm() {
    const d = state.manualPatchDraft;
    const filtered = getFilteredExistingCards(d.kind, d.query);
    const card = getSelectedManualCard();
    if (card && String(card.id) !== String(d.cardId)) {
        d.cardId = String(card.id);
        d.newElement = card.element || "";
        d.newCost = card.cost ?? "";
        d.newValue = String(card[d.field] ?? "");
    }
    const elemOpts = d.kind === "character"
        ? (state.meta?.character_element_options || DEFAULT_CHAR_ELEMENT_OPTIONS)
        : (state.meta?.element_options || DEFAULT_COST_ELEMENT_OPTIONS);
    const typeOpts = state.meta?.type_options || DEFAULT_ACTION_TYPE_OPTIONS;
    const fields = MANUAL_PATCH_FIELDS[d.kind] || MANUAL_PATCH_FIELDS.action;
    const useCostElem = d.kind !== "character" && d.mode === "cost_elem";

    let valueInputs = "";
    if (!card) {
        valueInputs = `<div class="muted">未匹配到现有卡牌，请调整关键词。</div>`;
    } else if (useCostElem) {
        const curElem = d.newElement || card.element || "Same";
        const curCost = d.newCost !== "" ? d.newCost : String(card.cost ?? "");
        valueInputs = `
            <div id="mpCurrentSummary" class="manual-patch-current">当前值：<strong>${esc(elementLabel(card.element))} (${esc(card.element)})</strong> · 费用 <strong>${esc(card.cost)}</strong></div>
            <div class="manual-patch-vals">
                <div class="field"><label>新元素类型</label><select id="mpNewElement" onchange="state.manualPatchDraft.newElement=this.value">${enumOptions(elemOpts, curElem, elementLabel)}</select></div>
                <div class="field"><label>新费用</label><input id="mpNewCost" value="${esc(curCost)}" placeholder="如 3 / 1,2 / -1" oninput="state.manualPatchDraft.newCost=this.value" /></div>
                <button id="btnSubmitManualPatch" class="primary sm" onclick="submitManualPatch()">添加变动</button>
            </div>`;
    } else {
        if (!fields.some(([f]) => f === d.field)) d.field = fields[0][0];
        const curVal = String(card[d.field] ?? "");
        const val = d.newValue !== "" ? d.newValue : curVal;
        let editor = `<input id="mpNewValue" value="${esc(val)}" oninput="state.manualPatchDraft.newValue=this.value" />`;
        if (d.field === "element") {
            editor = `<select id="mpNewValue" onchange="state.manualPatchDraft.newValue=this.value">${enumOptions(elemOpts, val, elementLabel)}</select>`;
        } else if (d.field === "type") {
            editor = `<select id="mpNewValue" onchange="state.manualPatchDraft.newValue=this.value">${enumOptions(typeOpts, val, typeLabel)}</select>`;
        }
        valueInputs = `
            <div id="mpCurrentSummary" class="manual-patch-current">当前 <span class="mono">${esc(d.field)}</span>：<strong>${esc(curVal || "(空)")}</strong></div>
            <div class="manual-patch-vals">
                <div class="field"><label>目标字段</label><select id="mpFieldSelect" onchange="changeManualPatchField(this.value)">${fields.map(([f, lbl]) => `<option value="${esc(f)}" ${f === d.field ? "selected" : ""}>${esc(lbl)}</option>`).join("")}</select></div>
                <div class="field"><label>新值</label>${editor}</div>
                <button id="btnSubmitManualPatch" class="primary sm" onclick="submitManualPatch()">添加变动</button>
            </div>`;
    }

    return `<div id="manualPatchForm" class="manual-patch-box">
        <div class="manual-patch-grid">
            <div class="field"><label>卡牌表</label>
                <select id="mpKindSelect" onchange="changeManualPatchKind(this.value)">
                    <option value="action" ${d.kind === "action" ? "selected" : ""}>行动卡</option>
                    <option value="token" ${d.kind === "token" ? "selected" : ""}>衍生卡</option>
                    <option value="character" ${d.kind === "character" ? "selected" : ""}>角色卡</option>
                </select>
            </div>
            <div class="field"><label>搜索旧卡（名 / ID）</label>
                <input id="mpSearch" value="${esc(d.query)}" placeholder="输入卡名或 ID" oninput="filterManualPatchCards(this.value)" />
            </div>
            <div class="field"><label>选择卡牌 (${filtered.length})</label>
                <select id="mpCardSelect" onchange="selectManualPatchCard(this.value)">
                    ${filtered.slice(0, 120).map(c => `<option value="${esc(c.id)}" ${card && String(c.id) === String(card.id) ? "selected" : ""}>#${esc(c.id)} ${esc(c["zh-HANS"])}${c.cost !== undefined ? ` (${esc(c.cost)} ${esc(elementLabel(c.element))})` : ""}</option>`).join("")}
                </select>
            </div>
        </div>
        ${d.kind !== "character" ? `<div class="row" style="margin-bottom:8px;">
            <button class="xs ${useCostElem ? "primary" : "tonal"}" onclick="changeManualPatchMode('cost_elem')">费用与元素类型</button>
            <button class="xs ${!useCostElem ? "primary" : "tonal"}" onclick="changeManualPatchMode('single')">单项字段</button>
        </div>` : ""}
        ${valueInputs}
    </div>`;
}

window.toggleManualPatchForm = function() {
    state.manualPatchOpen = !state.manualPatchOpen;
    renderSelectedDetail();
};
window.changeManualPatchKind = function(kind) {
    const d = state.manualPatchDraft;
    d.kind = kind;
    d.query = "";
    d.cardId = "";
    d.mode = kind === "character" ? "single" : "cost_elem";
    d.field = kind === "character" ? "element" : "cost";
    d.newElement = "";
    d.newCost = "";
    d.newValue = "";
    renderSelectedDetail();
};
window.changeManualPatchMode = function(mode) {
    const d = state.manualPatchDraft;
    d.mode = mode;
    const card = getSelectedManualCard();
    if (card) {
        d.newElement = card.element || "";
        d.newCost = card.cost ?? "";
        d.newValue = String(card[d.field] ?? "");
    }
    renderSelectedDetail();
};
window.changeManualPatchField = function(field) {
    const d = state.manualPatchDraft;
    d.field = field;
    const card = getSelectedManualCard();
    d.newValue = card ? String(card[field] ?? "") : "";
    renderSelectedDetail();
};
window.filterManualPatchCards = function(query) {
    const d = state.manualPatchDraft;
    d.query = query;
    const selEl = $("mpCardSelect");
    const visible = getFilteredExistingCards(d.kind, query).slice(0, 120);
    const nextCard = visible.find(c => String(c.id) === String(d.cardId)) || visible[0] || null;
    const prevId = String(d.cardId ?? "");
    const nextId = nextCard ? String(nextCard.id) : "";
    if (selEl) {
        selEl.innerHTML = visible.map(c =>
            `<option value="${esc(c.id)}" ${String(c.id) === nextId ? "selected" : ""}>#${esc(c.id)} ${esc(c["zh-HANS"])}${c.cost !== undefined ? ` (${esc(c.cost)} ${esc(elementLabel(c.element))})` : ""}</option>`
        ).join("");
        selEl.value = nextId;
    }
    if ($("btnSubmitManualPatch")) $("btnSubmitManualPatch").disabled = !nextCard;
    if (!nextCard) {
        d.cardId = "";
        if ($("mpCurrentSummary")) $("mpCurrentSummary").innerHTML = "未匹配到现有卡牌，请调整关键词。";
        return;
    }
    if (nextId !== prevId) {
        d.cardId = nextId;
        d.newElement = nextCard.element || "";
        d.newCost = nextCard.cost ?? "";
        d.newValue = String(nextCard[d.field] ?? "");
        if ($("mpNewElement")) $("mpNewElement").value = d.newElement;
        if ($("mpNewCost")) $("mpNewCost").value = d.newCost;
        if ($("mpNewValue")) $("mpNewValue").value = d.newValue;
        const curEl = $("mpCurrentSummary");
        if (curEl) {
            curEl.innerHTML = d.kind !== "character" && d.mode === "cost_elem"
                ? `当前值：<strong>${esc(elementLabel(nextCard.element))} (${esc(nextCard.element)})</strong> · 费用 <strong>${esc(nextCard.cost)}</strong>`
                : `当前 <span class="mono">${esc(d.field)}</span>：<strong>${esc(String(nextCard[d.field] ?? "") || "(空)")}</strong>`;
        }
    }
};
window.selectManualPatchCard = function(cardId) {
    const d = state.manualPatchDraft;
    d.cardId = String(cardId);
    const card = getSelectedManualCard();
    if (card) {
        d.newElement = card.element || "";
        d.newCost = card.cost ?? "";
        d.newValue = String(card[d.field] ?? "");
    }
    renderSelectedDetail();
};
window.submitManualPatch = function() {
    if (!state.batch) return;
    const d = state.manualPatchDraft;
    const card = getSelectedManualCard();
    if (!card) return toast("请先选择一张现有卡牌", "err");
    const additions = [];
    if (d.kind !== "character" && d.mode === "cost_elem") {
        const newElem = ($("mpNewElement")?.value ?? d.newElement ?? "").trim();
        const newCost = ($("mpNewCost")?.value ?? d.newCost ?? "").trim();
        if (newElem && newElem !== String(card.element ?? "")) {
            additions.push({ field: "element", old_value: String(card.element ?? ""), new_value: newElem });
        }
        if (newCost !== "" && newCost !== String(card.cost ?? "")) {
            additions.push({ field: "cost", old_value: String(card.cost ?? ""), new_value: newCost });
        }
    } else {
        const field = d.field;
        const newVal = ($("mpNewValue")?.value ?? d.newValue ?? "").trim();
        if (newVal !== String(card[field] ?? "")) {
            additions.push({ field, old_value: String(card[field] ?? ""), new_value: newVal });
        }
    }
    if (!additions.length) return toast("新值与当前值相同，未添加变动", "warn");

    pushUndoSnapshot();
    const list = state.batch.patches || (state.batch.patches = []);
    for (const item of additions) {
        const pid = `${d.kind}:${card.id}:${item.field}`;
        const existing = list.find(p => p.id === pid);
        if (existing) {
            existing.new_value = item.new_value;
            existing.accepted = true;
            existing.manual = true;
        } else {
            list.push({
                id: pid,
                card_kind: d.kind,
                internal_id: Number(card.id),
                "zh-HANS": card["zh-HANS"],
                field: item.field,
                old_value: item.old_value,
                new_value: item.new_value,
                accepted: true,
                manual: true,
            });
        }
    }
    state.batch.workflow_state ||= {};
    state.batch.workflow_state.patches_reviewed = false;
    setDirty(true, true);
    renderStage2();
    toast(`已添加 ${additions.length} 项旧卡变动`, "ok");
};
window.removeManualPatch = function(i) {
    const list = state.batch?.patches || [];
    if (!list[i]?.manual) return;
    pushUndoSnapshot();
    list.splice(i, 1);
    state.batch.workflow_state ||= {};
    state.batch.workflow_state.patches_reviewed = false;
    setDirty(true, true);
    renderStage2();
};

function tokenCandidateIdentity(row) {
    if (!row) return "";
    if (row.obc_content_id) return `cid:${row.obc_content_id}`;
    if (row.icon_name) return `icon:${row.icon_name}`;
    return `name:${row["zh-HANS"] || ""}`;
}

window.enrichTokenCandidate = async function(idx) {
    if (!state.version || state.enrichingTokenIdx !== null) return;
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const version = state.version;
    const origRow = batch?.token_candidates?.[idx];
    if (!origRow) return;
    const key = tokenCandidateIdentity(origRow);
    const revAtStart = state.editRevision;
    state.enrichingTokenIdx = idx;
    renderSelectedDetail();
    try {
        const res = await runTrackedTask(
            "enrich-token",
            `补查词条说明 (${origRow["zh-HANS"] || ""})`,
            () => api(`/api/batch/${encodeURIComponent(version)}/enrich-tokens`, {
                method: "POST", body: JSON.stringify({ index: idx, sync: true }),
            })
        );
        if (state.batch !== batch || state.version !== version) return;
        if (!res.ok) {
            openLogBar();
            toast(res.error || "补查失败", "err");
        } else {
            const respList = res.batch?.token_candidates || [];
            const updated = respList.find(r => tokenCandidateIdentity(r) === key) || respList[idx];
            const liveRow = (batch.token_candidates || []).find(r => tokenCandidateIdentity(r) === key);
            let mergedAny = false;
            if (updated && liveRow) {
                for (const field of ["parent_name", "parent_context", "enrichment_source"]) {
                    if (updated[field] && (field === "enrichment_source" || !String(liveRow[field] || "").trim())) {
                        if (liveRow[field] !== updated[field]) {
                            liveRow[field] = updated[field];
                            mergedAny = true;
                        }
                    }
                }
                const curDesc = String(liveRow.description || "").trim();
                const updDesc = String(updated.description || "").trim();
                if (updDesc && (!curDesc || (curDesc.startsWith("[") && curDesc.endsWith("]") && updDesc !== curDesc))) {
                    if (liveRow.description !== updDesc) {
                        liveRow.description = updDesc;
                        mergedAny = true;
                    }
                }
                for (const lang of ["en-US", "ja-JP"]) {
                    if (!String(liveRow[lang] || "").trim() && String(updated[lang] || "").trim()) {
                        liveRow[lang] = updated[lang];
                        mergedAny = true;
                    }
                }
                if (updated.element_verified && updated.element && !liveRow.element_verified && (liveRow.element || "Same") === "Same") {
                    liveRow.element = updated.element;
                    liveRow.element_verified = true;
                    mergedAny = true;
                    if (!String(liveRow.cost || "").trim() && String(updated.cost || "").trim()) {
                        liveRow.cost = updated.cost;
                    }
                }
            }
            // If user edits overlapped with enrichment, persist merged enrichment fields on top.
            if (mergedAny && (state.editRevision !== revAtStart || state.pendingSave)) {
                setDirty(true, true);
            }
            const count = res.result?.enriched || 0;
            toast(count ? "已补查并写入词条参考信息" : "未在 Yatta / Fandom 查到更多词条描述", count ? "ok" : "info");
        }
    } finally {
        state.enrichingTokenIdx = null;
        if (state.batch === batch) renderStage2();
    }
};

window.insertPlaceholder = async function(sid) {
    if (!state.version) return;
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const version = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(version)}/insert-placeholder`, {
        method: "POST", body: JSON.stringify({ share_id: sid }),
    });
    if (state.batch !== batch || state.version !== version) return;
    if (res.ok) {
        const added = res.row || (res.batch?.actions || []).find(a => String(a.share_id) === String(sid) || a["zh-HANS"] === `Unknown${sid}`);
        if (added) {
            const exists = (batch.actions || []).some(a => String(a.share_id) === String(sid) || a["zh-HANS"] === `Unknown${sid}`);
            if (!exists) {
                pushUndoSnapshot();
                (batch.actions ||= []).push(added);
                if (res.batch?.workflow_state) mergeWorkflowResult(res.batch);
                setDirty(true, true);
            }
        }
        state.imgBust = Date.now();
        renderAll();
        toast(`已插入 Unknown${sid} 占位行`, "ok");
    } else toast(res.error || "插入失败", "err");
};

function mergeImageResult(batch) {
    for (const group of ["characters", "actions", "tokens", "token_candidates"]) {
        for (const row of state.batch?.[group] || []) {
            const updated = (batch[group] || []).find(r => r.icon_name === row.icon_name);
            if (!updated) continue;
            for (const field of ["card_image_health", "avatar_image_health", "card_image_source", "avatar_image_source"]) {
                if (field in updated) row[field] = updated[field];
            }
        }
    }
}
function mergeWorkflowResult(batch) {
    if (!state.batch) return;
    state.batch.workflow_state = { ...state.batch.workflow_state, ...batch.workflow_state };
}
window.switchImg = async function(group, index, slot, source) {
    const batch = state.batch;
    const version = state.version;
    const res = await runTrackedTask(
        "switch-img",
        `切换图源 (${source})`,
        () => api(`/api/batch/${encodeURIComponent(version)}/switch-image-source`, {
            method: "POST", body: JSON.stringify({ row_group: group, row_index: index, slot, source }),
        })
    );
    if (state.batch !== batch || state.version !== version) return;
    if (res.ok) { mergeImageResult(res.batch); mergeWorkflowResult(res.batch); state.imgBust = Date.now(); renderAll(); toast(`已切换图源至 ${source}`, "ok"); }
    else toast(res.error || "切源失败", "err");
};

function wireDropzones() {
    document.querySelectorAll(".dropzone[data-stem], .image-upload[data-stem]").forEach(el => {
        if (el._wired) return;
        el._wired = true;
        const handleFile = (file) => {
            if (!file) return;
            const batch = state.batch;
            const version = state.version;
            const rd = new FileReader();
            rd.onload = async () => {
                const res = await runTrackedTask(
                    "upload-img",
                    "上传并校验 PNG",
                    () => api(`/api/batch/${encodeURIComponent(version)}/upload-image`, {
                        method: "POST",
                        body: JSON.stringify({
                            filename: el.dataset.stem + ".png",
                            data_base64: rd.result,
                            kind: el.dataset.kind,
                            row_group: el.dataset.group,
                            row_index: parseInt(el.dataset.idx, 10),
                        }),
                    })
                );
                if (state.batch !== batch || state.version !== version) return;
                if (res.ok) {
                    mergeImageResult(res.batch); mergeWorkflowResult(res.batch); state.imgBust = Date.now(); renderAll();
                    toast(res.health.ok ? "PNG 已替换并通过体检" : "图片体检异常: " + (res.health.error || res.health.status), res.health.ok ? "ok" : "err");
                } else toast(res.error || "上传失败", "err");
            };
            rd.readAsDataURL(file);
        };
        el.addEventListener("click", () => {
            closeImageMenus();
            const inp = document.createElement("input");
            inp.type = "file"; inp.accept = "image/png";
            inp.onchange = () => handleFile(inp.files[0]);
            inp.click();
        });
        el.addEventListener("dragover", e => { e.preventDefault(); el.classList.add("over"); });
        el.addEventListener("dragleave", () => el.classList.remove("over"));
        el.addEventListener("drop", e => { e.preventDefault(); el.classList.remove("over"); handleFile(e.dataTransfer.files[0]); });
    });
}

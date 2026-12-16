// Stage 2: 3-pane App-style card overview, append-mode share-code verification, conflict guard, Reset and Clear
function lumiRowBgPosition(top, compact = false) {
    // Inner row height is 44px (standard) or 38px (compact), matching real 396x150 crop with left=12.
    const scale = (compact ? 38 : 44) / 150;
    return `${(-12 * scale).toFixed(2)}px ${(-top * scale).toFixed(2)}px`;
}

function renderLumiRowHtml(card, onClickAttr = "", opts = {}) {
    const {
        showSid = true,
        count = 1,
        readOnly = false,
        snapshotUrl = "",
        dragHandle = false,
        compact = false,
    } = opts;
    let bgHtml = "";
    if (snapshotUrl) {
        bgHtml = `<div class="lumi-row-bg pre-cropped" style="background-image:url('${snapshotUrl}');"></div>`;
    } else if (card.icon_name && card.card_image_health?.ok !== false) {
        const top = Math.max(0, Math.min(570, parseInt(card.snapshot_top ?? 250, 10)));
        bgHtml = `<div class="lumi-row-bg${compact ? " compact" : ""}" style="background-image:url('${imgUrl(card.icon_name)}'); background-position: ${lumiRowBgPosition(top, compact)};"></div>`;
    }
    const showCost = !readOnly || (card.cost !== undefined && card.cost !== null && String(card.cost).trim() !== "");
    const costHtml = showCost
        ? `<div class="lumi-cost"><img draggable="false" src="${costIconUrl(card.element, card.cost)}" alt="" /><span>${esc(costDisplay(card.cost))}</span></div>`
        : `<div class="lumi-cost lumi-cost-empty"><span>·</span></div>`;
    const countHtml = count > 1 ? `<span class="lumi-count">×${count}</span>` : "";
    const sidHtml = showSid ? `<span class="lumi-sid">#${esc(card.share_id || "?")}</span>` : "";
    const handleHtml = dragHandle ? `<span class="share-drag" aria-hidden="true">⠿</span>` : "";
    const cls = `lumi-row${readOnly ? " readonly" : ""}${dragHandle ? " has-drag" : ""}${compact ? " compact" : ""}`;
    return `<div class="${cls}" ${onClickAttr}>
        ${bgHtml}
        ${handleHtml}
        ${costHtml}
        <div class="lumi-name" title="${esc(card["zh-HANS"])}">${esc(card["zh-HANS"])}</div>
        ${countHtml}
        ${sidHtml}
    </div>`;
}

function renderCharAvatarInner(avatarSrc, name) {
    if (!avatarSrc) {
        return `<span class="avatar-fallback">${esc((name || "?").slice(0, 2))}</span>`;
    }
    return `<img draggable="false" src="${avatarSrc}" alt="${esc(name || "")}" onerror="this.style.opacity=.15" />`;
}

function shareSlotSids(group) {
    if (!["characters", "actions"].includes(group)) return [];
    const analysis = state.batch?.share_codes?.analysis || {};
    const key = group === "characters" ? "char" : "action";
    const ids = analysis[`ordered_new_${key}_sids`] || (analysis.decoded_decks || [])
        .flatMap(deck => (deck[group] || []).filter(entry => entry.kind !== "known").map(entry => entry.share_id));
    return [...new Set(ids.map(Number).filter(sid => Number.isInteger(sid) && sid > 0))];
}

function shareSlotMapping(group, slotSids) {
    const cards = state.batch?.[group] || [];
    return slotSids.map(sid => {
        const matches = cards.map((card, index) => Number(card.share_id) === sid ? index : -1).filter(index => index >= 0);
        return matches.length === 1 ? matches[0] : -1;
    });
}

function computeDefaultShareIds(batch, analysis) {
    const chars = batch.characters || [];
    const actions = batch.actions || [];
    const serverIds = analysis?.default_ids;
    if (
        serverIds
        && Array.isArray(serverIds.characters) && serverIds.characters.length === chars.length
        && Array.isArray(serverIds.actions) && serverIds.actions.length === actions.length
    ) {
        return {
            characters: serverIds.characters.map(v => String(v || "")),
            actions: serverIds.actions.map(v => String(v || "")),
        };
    }
    const orderedCharSids = analysis.ordered_new_char_sids || analysis.new_char_sids || [];
    const orderedActionSids = analysis.ordered_new_action_sids || analysis.new_action_sids || [];
    const typeOptions = state.meta?.type_options || Object.keys(TYPE_LABELS);
    const typeRank = card => { const rank = typeOptions.indexOf(card.type); return rank < 0 ? typeOptions.length : rank; };
    const sortedActionIndices = actions.map((_, index) => index)
        .sort((a, b) => typeRank(actions[a]) - typeRank(actions[b]) || a - b);
    const assignedCharCount = Math.min(orderedCharSids.length, chars.length);
    const assignedActionPos = new Set(sortedActionIndices.slice(0, orderedActionSids.length));
    const usedSids = new Set([
        ...orderedCharSids.slice(0, assignedCharCount).map(String),
        ...orderedActionSids.slice(0, sortedActionIndices.length).map(String),
    ]);
    const charIds = chars.map(() => "");
    for (let i = 0; i < assignedCharCount; i++) charIds[i] = String(orderedCharSids[i]);
    for (let i = assignedCharCount; i < chars.length; i++) {
        const prev = String(chars[i].share_id || "").trim();
        if (prev && !usedSids.has(prev)) { charIds[i] = prev; usedSids.add(prev); }
    }
    const actionIds = actions.map(() => "");
    orderedActionSids.forEach((sid, index) => {
        if (index < sortedActionIndices.length) actionIds[sortedActionIndices[index]] = String(sid);
    });
    actions.forEach((card, idx) => {
        if (assignedActionPos.has(idx)) return;
        const prev = String(card.share_id || "").trim();
        if (prev && !usedSids.has(prev)) { actionIds[idx] = prev; usedSids.add(prev); }
    });
    return { characters: charIds, actions: actionIds };
}

function detectShareDecodeConflicts(batch, analysis) {
    if (Array.isArray(analysis?.blocked_conflicts)) {
        return [...analysis.blocked_conflicts];
    }
    const conflicts = [];
    for (const c of (analysis.order_conflicts || [])) {
        conflicts.push(c.message || `分享码 #${c.deck_a} 与 #${c.deck_b} 存在顺序冲突`);
    }
    const orderedCharSids = analysis.ordered_new_char_sids || analysis.new_char_sids || [];
    const orderedActionSids = analysis.ordered_new_action_sids || analysis.new_action_sids || [];
    const charCount = (batch.characters || []).length;
    const actionCount = (batch.actions || []).length;
    if (orderedCharSids.length > charCount) {
        conflicts.push(`解码出 ${orderedCharSids.length} 个新角色编号，超出本批次 ${charCount} 张新角色`);
    }
    if (orderedActionSids.length > actionCount) {
        conflicts.push(`解码出 ${orderedActionSids.length} 个新行动卡编号，超出本批次 ${actionCount} 张新行动卡`);
    }
    return conflicts;
}

function syncTalentCharacterShareIds(batch, oldCharSids) {
    const chars = batch?.characters || [];
    const actions = batch?.actions || [];
    const oldToNew = new Map();
    const ambiguous = new Set();
    const yattaToNew = new Map();
    chars.forEach((c, idx) => {
        const newSid = String(c.share_id || "").trim();
        const yid = String(c.yatta_id || "").trim();
        if (yid && newSid) yattaToNew.set(yid, newSid);
        const oldSid = String(oldCharSids[idx] || "").trim();
        if (oldSid) {
            if (oldToNew.has(oldSid) && oldToNew.get(oldSid) !== newSid) ambiguous.add(oldSid);
            else oldToNew.set(oldSid, newSid);
        }
    });
    for (const sid of ambiguous) oldToNew.delete(sid);
    for (const a of actions) {
        if (a.type !== "Talent") continue;
        const cur = String(a.character_share_id || "").trim();
        if (cur && oldToNew.has(cur)) {
            a.character_share_id = oldToNew.get(cur);
        } else if (!cur) {
            const yid = String(a.character_yatta_id || "").trim();
            if (yid && yattaToNew.has(yid)) a.character_share_id = yattaToNew.get(yid);
        }
    }
}

function isShareOrderModified(batch) {
    const sc = batch?.share_codes;
    if (!sc?.analysis || (sc.blocked_conflicts || []).length) return false;
    const target = sc.initial_ids || computeDefaultShareIds(batch, sc.analysis);
    const curChars = (batch.characters || []).map(c => String(c.share_id || ""));
    const curActions = (batch.actions || []).map(a => String(a.share_id || ""));
    return curChars.some((sid, i) => sid !== String(target.characters?.[i] || ""))
        || curActions.some((sid, i) => sid !== String(target.actions?.[i] || ""));
}

window.toggleOnlyNewCards = function() {
    state.onlyNewCards = !state.onlyNewCards;
    renderCardListOverview();
};

window.reorderShareSlots = function(group, fromPos, toPos) {
    const slotSids = shareSlotSids(group);
    if (![fromPos, toPos].every(pos => Number.isInteger(pos) && pos >= 0 && pos < slotSids.length) || fromPos === toPos) return;
    const mapped = shareSlotMapping(group, slotSids);
    if (mapped.includes(-1)) return toast("请先补齐或修正重复的 share_id，再调整顺序", "warn");
    const [moved] = mapped.splice(fromPos, 1);
    mapped.splice(toPos, 0, moved);
    const oldCharSids = group === "characters" ? (state.batch.characters || []).map(c => String(c.share_id || "").trim()) : [];
    pushUndoSnapshot();
    mapped.forEach((cardIdx, pos) => { state.batch[group][cardIdx].share_id = String(slotSids[pos]); });
    if (group === "characters") syncTalentCharacterShareIds(state.batch, oldCharSids);
    setDirty(true, true);
    renderAll();
};

window.resetShareOrder = function() {
    const b = state.batch;
    const sc = b?.share_codes;
    if (!sc?.analysis || (sc.blocked_conflicts || []).length) return;
    if (!isShareOrderModified(b)) return;
    const target = sc.initial_ids || computeDefaultShareIds(b, sc.analysis);
    const oldCharSids = (b.characters || []).map(c => String(c.share_id || "").trim());
    pushUndoSnapshot();
    (b.characters || []).forEach((c, i) => { c.share_id = String(target.characters?.[i] || ""); });
    (b.actions || []).forEach((a, i) => { a.share_id = String(target.actions?.[i] || ""); });
    syncTalentCharacterShareIds(b, oldCharSids);
    setDirty(true, true);
    renderAll();
    toast("已重置为解码初始排序", "ok");
};

window.clearShareCodes = function() {
    const b = state.batch;
    if (!b) return;
    const hasData = !!(b.share_codes?.input_codes?.length || b.share_codes?.analysis)
        || (b.characters || []).some(c => c.share_id)
        || (b.actions || []).some(a => a.share_id);
    if (!hasData) return;
    const oldCharSids = (b.characters || []).map(c => String(c.share_id || "").trim());
    pushUndoSnapshot();
    b.share_codes = { input_codes: [], analysis: null };
    (b.characters || []).forEach(c => { c.share_id = ""; });
    (b.actions || []).forEach(a => { a.share_id = ""; });
    syncTalentCharacterShareIds(b, oldCharSids);
    if (b.workflow_state) b.workflow_state.share_ids_reviewed = false;
    state.shareDecodeErrors = [];
    state.activeOverviewDeck = 0;
    if ($("shareCodesInput")) $("shareCodesInput").value = "";
    setDirty(true, true);
    renderAll();
    toast("已清空全部套牌与已填 share_id", "ok");
};

window.selectOverviewDeck = function(idx) {
    state.activeOverviewDeck = Math.max(0, Number(idx) || 0);
    renderCardListOverview();
};

window.copyShareCode = async function(deckIdx) {
    const sc = state.batch?.share_codes;
    if (!sc) return;
    const decks = sc.analysis?.decoded_decks || [];
    const inputCodes = sc.input_codes || decks.map(d => d.code).filter(Boolean);
    const code = inputCodes[deckIdx] || decks[deckIdx]?.code || "";
    if (!code) return;
    try {
        if (navigator?.clipboard?.writeText) await navigator.clipboard.writeText(code);
        toast(`已复制套牌 #${deckIdx + 1} 分享码`, "ok");
    } catch (err) {
        toast("复制失败，请手动复制", "err");
    }
};

window.removeShareCode = async function(deckIdx) {
    const b = state.batch;
    const sc = b?.share_codes;
    if (!sc) return;
    const decks = sc.analysis?.decoded_decks || [];
    const inputCodes = [...(sc.input_codes || decks.map(d => d.code).filter(Boolean))];
    if (deckIdx < 0 || deckIdx >= inputCodes.length) return;
    inputCodes.splice(deckIdx, 1);
    if (!inputCodes.length) {
        clearShareCodes();
        return;
    }
    const nextActive = Math.min(state.activeOverviewDeck, inputCodes.length - 1);
    await analyzeAndApplyShareCodes(inputCodes, nextActive);
};

let shareDrag = null;
window.startShareDrag = function(event, group, pos) {
    shareDrag = { group, pos, batch: state.batch };
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", `${group}:${pos}`);
    event.currentTarget?.classList?.add("dragging");
};
window.overShareSlot = function(event, group) {
    if (shareDrag?.group !== group || shareDrag.batch !== state.batch) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    event.currentTarget.classList.add("drag-over");
};
window.leaveShareSlot = function(event) {
    const slot = event.currentTarget;
    if (!slot || (event.relatedTarget && slot.contains?.(event.relatedTarget))) return;
    slot.classList.remove("drag-over");
};
window.endShareDrag = function() {
    shareDrag = null;
    document.querySelectorAll(".share-slot.drag-over").forEach(row => row.classList.remove("drag-over"));
    document.querySelectorAll(".share-card.dragging").forEach(card => card.classList.remove("dragging"));
};
window.dropShareSlot = function(event, group, pos) {
    event.preventDefault();
    const drag = shareDrag;
    endShareDrag();
    if (drag?.group === group && drag.batch === state.batch) reorderShareSlots(group, drag.pos, pos);
};

function renderEmptyCharSlot() {
    return `<div class="char-slot empty">
        <div class="char-avatar-card empty" draggable="false"><span class="avatar-fallback">—</span></div>
        <span class="pill share-slot-id">#-</span>
    </div>`;
}

function renderShareEntrySlot(group, entry, ctx) {
    const { cards, slotSids, mapped, canMove } = ctx;
    const sid = Number(entry.share_id);
    if (!(sid > 0)) return "";
    const isChar = group === "characters";
    if (entry.kind === "known") {
        // onlyNewCards filters action rows only; character area always retains 3 fixed slots.
        if (!isChar && state.onlyNewCards) return "";
        const name = entry.known_name || `#${sid}`;
        if (isChar) {
            const title = `${name}${entry.element ? ` · ${elementLabel(entry.element)}` : ""}（旧卡只读）`;
            return `<div class="share-slot char-slot readonly" data-known-sid="${sid}">
                <div class="share-card char-avatar-card readonly" draggable="false" title="${esc(title)}">
                    ${renderCharAvatarInner(oldAvatarUrl(entry.internal_id), name)}
                </div>
                <span class="pill share-slot-id">#${sid}</span>
            </div>`;
        }
        const knownCard = {
            "zh-HANS": name,
            element: entry.element || "Same",
            cost: entry.cost ?? "",
            share_id: String(sid),
        };
        return `<div class="share-slot action-slot readonly" data-known-sid="${sid}">
            <span class="pill share-slot-id">#${sid}</span>
            <div class="share-card readonly" draggable="false">
                ${renderLumiRowHtml(knownCard, "", {
                    showSid: false,
                    count: entry.count || 1,
                    readOnly: true,
                    snapshotUrl: oldSnapshotUrl(entry.internal_id),
                    compact: true,
                })}
            </div>
        </div>`;
    }
    const pos = slotSids.indexOf(sid);
    if (pos < 0) return "";
    const cardIdx = mapped[pos], card = cards[cardIdx];
    const count = entry.count || 1;
    // Fixed outer slot receives drop; only inner .share-card is draggable so #share_id stays anchored.
    const dropAttrs = canMove
        ? `ondragover="overShareSlot(event,'${group}')" ondragleave="leaveShareSlot(event)" ondrop="dropShareSlot(event,'${group}',${pos})"`
        : "";
    const dragAttrs = canMove
        ? `draggable="true" ondragstart="startShareDrag(event,'${group}',${pos})" ondragend="endShareDrag()"`
        : `draggable="false"`;
    if (isChar) {
        const inner = !card
            ? `<div class="share-card char-avatar-card missing" draggable="false" title="未匹配卡牌，请核对 share_id"><span class="avatar-fallback">?</span></div>`
            : `<div class="share-card char-avatar-card${canMove ? " movable" : ""}" ${dragAttrs} onclick="selectItem('characters',${cardIdx})" title="${esc(card["zh-HANS"])} · ${esc(elementLabel(card.element))}">
                ${renderCharAvatarInner(imgUrl(card.avatar_name), card["zh-HANS"])}
            </div>`;
        return `<div class="share-slot char-slot" data-share-group="characters" data-slot-sid="${sid}" ${dropAttrs}>
            ${inner}
            <span class="pill info share-slot-id">#${sid}</span>
        </div>`;
    }
    const inner = !card
        ? `<div class="share-card missing" draggable="false"><span class="muted">未匹配卡牌，请核对 share_id</span></div>`
        : `<div class="share-card${canMove ? " movable" : ""}" ${dragAttrs}>
            ${renderLumiRowHtml(card, `onclick="selectItem('actions',${cardIdx})"`, {
                showSid: false,
                count,
                dragHandle: canMove,
                compact: true,
            })}
        </div>`;
    return `<div class="share-slot action-slot" data-share-group="actions" data-slot-sid="${sid}" ${dropAttrs}>
        <span class="pill info share-slot-id">#${sid}</span>
        ${inner}
    </div>`;
}

function shortCodeLabel(code) {
    const s = String(code || "").trim();
    return s.length > 16 ? `${s.slice(0, 8)}…${s.slice(-6)}` : s;
}

function renderOverviewOpsCard(canReset, canClear) {
    return `<div class="subcard overview-ops-card">
        <div class="share-input-row">
            <input id="shareCodesInput" type="text" class="mono" placeholder="粘贴游戏内分享码..." onkeydown="if(event.key==='Enter'){event.preventDefault();submitShareCodeInput();}" />
            <button id="btnDecodeShare" type="button" class="tonal sm" onclick="submitShareCodeInput()">解码</button>
        </div>
        <div class="overview-ops-actions">
            <button id="btnOnlyNewCards" type="button" class="sm toggle-btn${state.onlyNewCards ? " active" : ""}" aria-pressed="${state.onlyNewCards}" onclick="toggleOnlyNewCards()">只显示新卡</button>
            <button id="btnResetShareOrder" type="button" class="sm" onclick="resetShareOrder()" ${canReset ? "" : "disabled"}>重置排序</button>
            <button id="btnClearShareCodes" type="button" class="sm danger" onclick="clearShareCodes()" ${canClear ? "" : "disabled"}>清空全部</button>
        </div>
    </div>`;
}

function renderRightDiagnostics(errors, conflicts, analysis, extras) {
    let html = "";
    if (errors?.length) {
        html += `<div class="alert err">${errors.map(e => `<div>${esc(e)}</div>`).join("")}</div>`;
    }
    if (conflicts?.length) {
        html += `<div class="alert err"><strong>检测到分享码冲突（未覆盖当前 share_id）：</strong>${conflicts.map(m => `<div>• ${esc(m)}</div>`).join("")}</div>`;
    }
    const conflictSet = new Set(conflicts || []);
    const warnings = (analysis?.warnings || []).filter(w => !conflictSet.has(w));
    if (warnings.length) {
        html += `<div class="alert warn">${warnings.map(w => `<div>• ${esc(w)}</div>`).join("")}</div>`;
    }
    if ((analysis?.gaps || []).length) {
        html += `<div class="alert warn"><strong>发现断号：</strong> ${analysis.gaps.map(sid => `<button class="xs warn" onclick="insertPlaceholder(${sid})">+ 补 Unknown${sid}</button>`).join(" ")}</div>`;
    }
    if (extras?.length) {
        html += `<div class="alert warn"><strong>未匹配槽位：</strong><div class="row" style="margin-top:5px;">${extras.map(({ card, index, group }) => `<button class="xs" onclick="selectItem('${group}',${index})">${esc(card["zh-HANS"])} · #${esc(card.share_id || "?")}</button>`).join("")}</div></div>`;
    }
    return html ? `<div class="overview-right-diag">${html}</div>` : "";
}

function renderOverviewTokensSection(batch) {
    if (!batch) return "";
    const preTokens = batch.tokens || [];
    const cands = batch.token_candidates || [];
    const tokenIds = typeof computeTokenPreviewIds === "function" ? computeTokenPreviewIds() : new Map();
    const existingTokens = state.meta?.existing_cards?.token || [];
    const applied = !!batch.workflow_state?.applied;
    const appliedByName = new Map();
    if (applied) {
        for (const t of existingTokens) {
            const k = normalizeTokenNameKey(t["zh-HANS"]);
            if (k && t.id !== undefined && t.id !== null) appliedByName.set(k, Number(t.id));
        }
    }
    const baseNext = Number.isInteger(state.meta?.existing_token_next_id)
        ? state.meta.existing_token_next_id
        : (existingTokens.length ? Math.max(...existingTokens.map(t => Number(t.id) || 0)) + 1 : 0);

    const seen = new Set();
    const rows = [];
    preTokens.forEach((tok, idx) => {
        const key = normalizeTokenNameKey(tok["zh-HANS"]);
        if (key) seen.add(key);
        const pid = applied
            ? (key && appliedByName.has(key) ? appliedByName.get(key) : null)
            : (baseNext + idx);
        rows.push({ card: tok, pid, onClickAttr: "", dataAttr: "" });
    });
    cands.forEach((cand, idx) => {
        if (cand.decision !== "include") return;
        const key = normalizeTokenNameKey(cand["zh-HANS"]);
        if (key && seen.has(key)) return;
        if (key) seen.add(key);
        const pid = tokenIds.has(idx) ? tokenIds.get(idx) : null;
        rows.push({
            card: cand,
            pid,
            onClickAttr: `onclick="selectItem('token_candidates',${idx})"`,
            dataAttr: ` data-token-idx="${idx}"`,
        });
    });
    if (!rows.length) return "";

    const idTitle = applied ? "已入库衍生牌 ID" : "预计衍生牌 ID";
    const itemsHtml = rows.map(({ card, pid, onClickAttr, dataAttr }) => `
        <div class="overview-action-tile overview-token-tile"${dataAttr}>
            <span class="pill ok share-slot-id" title="${idTitle}">#${pid !== null ? esc(String(pid)) : "?"}</span>
            <div class="share-card">${renderLumiRowHtml(card, onClickAttr, { showSid: false, compact: true })}</div>
        </div>`).join("");
    return `<div class="overview-token-divider" role="separator"><span>衍生牌</span></div>
        <div class="action-slots-list overview-tokens-list">${itemsHtml}</div>`;
}

function renderCardListOverview() {
    const b = state.batch;
    $("s2CenterTitle").textContent = "牌表总览";
    $("s2CenterActions").innerHTML = "";
    $("s2PreviewHeader").classList.add("hidden");
    $("s2PreviewHealth").innerHTML = "";

    const sc = b.share_codes;
    const analysis = sc?.analysis;
    const hasDecoded = !!(analysis && ((analysis.decoded_decks || []).length || analysis.ordered_new_char_sids?.length || analysis.ordered_new_action_sids?.length));

    if (!hasDecoded) {
        const chars = (b.characters || []).map((r, i) => ({ r, i })).sort((a, c) => (parseInt(a.r.share_id, 10) || 99999) - (parseInt(c.r.share_id, 10) || 99999));
        const actions = (b.actions || []).map((r, i) => ({ r, i })).sort((a, c) => (parseInt(a.r.share_id, 10) || 99999) - (parseInt(c.r.share_id, 10) || 99999));
        const hasAnySid = (b.characters || []).some(c => c.share_id) || (b.actions || []).some(a => a.share_id);

        const charTiles = chars.map(({ r, i }) => `
            <div class="overview-char-tile">
                <div class="char-avatar-card" onclick="selectItem('characters',${i})" title="${esc(r["zh-HANS"])} · ${esc(elementLabel(r.element))}">
                    ${renderCharAvatarInner(imgUrl(r.avatar_name), r["zh-HANS"])}
                </div>
                <span class="pill info share-slot-id">#${esc(r.share_id || "?")}</span>
            </div>`);
        while (charTiles.length < 3) charTiles.push(renderEmptyCharSlot());

        $("s2CenterBody").innerHTML = `
            <div class="overview-chars-stage">
                <div class="char-slots-row">${charTiles.join("")}</div>
            </div>
            ${renderOverviewOpsCard(false, hasAnySid)}
        `;
        const diagHtml = renderRightDiagnostics(state.shareDecodeErrors, [], null, []);
        const tokensHtml = renderOverviewTokensSection(b);
        $("s2PreviewBody").innerHTML = diagHtml + (actions.length
            ? `<div class="action-slots-list">${actions.map(({ r, i }) => `
                <div class="overview-action-tile">
                    <span class="pill info share-slot-id">#${esc(r.share_id || "?")}</span>
                    <div class="share-card">${renderLumiRowHtml(r, `onclick="selectItem('actions',${i})"`, { showSid: false, compact: true })}</div>
                </div>`).join("")}</div>`
            : `<span class="muted">本批次无新行动卡</span>`) + tokensHtml;
        return;
    }

    const charSids = shareSlotSids("characters");
    const actionSids = shareSlotSids("actions");
    const charMapped = shareSlotMapping("characters", charSids);
    const actionMapped = shareSlotMapping("actions", actionSids);
    const blocked = (sc.blocked_conflicts || []).length > 0;
    const charCtx = { cards: b.characters || [], slotSids: charSids, mapped: charMapped, canMove: !blocked && charSids.length >= 2 && !charMapped.includes(-1) };
    const actionCtx = { cards: b.actions || [], slotSids: actionSids, mapped: actionMapped, canMove: !blocked && actionSids.length >= 2 && !actionMapped.includes(-1) };

    let decks = analysis.decoded_decks || [];
    if (!decks.length) {
        decks = [{
            index: 0,
            code: (sc.input_codes || [])[0] || "",
            characters: charSids.map(share_id => ({ share_id, count: 1, kind: "new" })),
            actions: actionSids.map(share_id => ({ share_id, count: 1, kind: "new" })),
        }];
    }
    if (state.activeOverviewDeck >= decks.length) state.activeOverviewDeck = 0;
    const activeDeck = decks[state.activeOverviewDeck] || decks[0];

    const charSlots = (activeDeck.characters || [])
        .map(entry => renderShareEntrySlot("characters", entry, charCtx))
        .filter(Boolean);
    while (charSlots.length < 3) charSlots.push(renderEmptyCharSlot());

    const actionHtml = (activeDeck.actions || [])
        .map(entry => renderShareEntrySlot("actions", entry, actionCtx))
        .filter(Boolean)
        .join("");

    const inputCodes = sc.input_codes || decks.map(d => d.code).filter(Boolean);
    const deckListHtml = decks.length ? `<div class="subcard overview-decks-card"><div class="overview-deck-list">${decks.map((d, i) => `
        <div class="overview-deck-item${i === state.activeOverviewDeck ? " active" : ""}" onclick="selectOverviewDeck(${i})">
            <span class="overview-deck-name">套牌 #${i + 1}</span>
            <span class="mono muted overview-deck-code">${esc(shortCodeLabel(inputCodes[i] || d.code || ""))}</span>
            <button type="button" class="xs overview-deck-copy" title="复制原分享码" aria-label="复制套牌 #${i + 1} 分享码" onclick="event.stopPropagation();copyShareCode(${i})">复制</button>
            <button type="button" class="icon-btn reject overview-deck-remove" title="删除此套牌" aria-label="删除套牌 #${i + 1}" onclick="event.stopPropagation();removeShareCode(${i})">×</button>
        </div>`).join("")}</div></div>` : "";

    const extraChars = (b.characters || []).map((card, index) => ({ card, index, group: "characters" })).filter(({ index }) => !charMapped.includes(index));
    const extraActions = (b.actions || []).map((card, index) => ({ card, index, group: "actions" })).filter(({ index }) => !actionMapped.includes(index));
    const extras = [...extraChars, ...extraActions];
    const diagHtml = renderRightDiagnostics(state.shareDecodeErrors, sc.blocked_conflicts, analysis, extras);

    $("s2CenterBody").innerHTML = `
        <div class="overview-chars-stage">
            <div class="char-slots-row">${charSlots.join("")}</div>
        </div>
        ${renderOverviewOpsCard(isShareOrderModified(b), true)}
        ${deckListHtml}
    `;

    const tokensHtml = renderOverviewTokensSection(b);
    $("s2PreviewBody").innerHTML = diagHtml + (actionHtml
        ? `<div class="action-slots-list">${actionHtml}</div>`
        : `<span class="muted">当前套牌无可显示行动卡</span>`) + tokensHtml;
}

async function analyzeAndApplyShareCodes(codeList, targetDeckIdx = 0) {
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    const batch = state.batch;
    const cleanCodes = (codeList || []).map(s => String(s || "").trim()).filter(Boolean);
    if (!cleanCodes.length) {
        clearShareCodes();
        return;
    }
    const res = await runTrackedTask(
        "decode-share",
        "解码分享码",
        () => api(`/api/batch/${encodeURIComponent(state.version)}/decode-share-codes`, {
            method: "POST", body: JSON.stringify({ codes: cleanCodes.join("\n"), apply_to_batch: false, characters: batch.characters, actions: batch.actions }),
        }),
        { btnId: "btnDecodeShare", busyText: "解码中..." }
    );
    if (state.batch !== batch) return;
    if (!res.ok) {
        state.shareDecodeErrors = (res.analysis?.errors || []).length ? res.analysis.errors : [res.error || "解码失败，请检查分享码"];
        state.s2Mode = "overview";
        renderStage2();
        return toast(res.error || "解码失败，请检查分享码", "err");
    }
    state.shareDecodeErrors = [];
    const conflicts = detectShareDecodeConflicts(batch, res.analysis);
    const deckCount = (res.analysis.decoded_decks || []).length;
    const clampedIdx = deckCount ? Math.max(0, Math.min(targetDeckIdx, deckCount - 1)) : 0;
    pushUndoSnapshot();
    state.activeOverviewDeck = clampedIdx;
    state.s2Mode = "overview";
    if (conflicts.length) {
        // Plan 2: preserve existing share_ids when decks conflict or exceed batch size.
        batch.share_codes = { input_codes: cleanCodes, analysis: res.analysis, blocked_conflicts: conflicts };
        setDirty(true, true);
        renderAll();
        toast("检测到分享码冲突，未覆盖现有 share_id", "err");
        return;
    }
    const initialIds = computeDefaultShareIds(batch, res.analysis);
    const oldCharSids = (batch.characters || []).map(c => String(c.share_id || "").trim());
    (batch.characters || []).forEach((c, i) => { c.share_id = initialIds.characters[i]; });
    (batch.actions || []).forEach((a, i) => { a.share_id = initialIds.actions[i]; });
    syncTalentCharacterShareIds(batch, oldCharSids);
    batch.share_codes = { input_codes: cleanCodes, analysis: res.analysis, initial_ids: initialIds };
    const allAssigned = [
        ...(batch.characters || []).map(c => String(c.share_id || "").trim()),
        ...(batch.actions || []).map(a => String(a.share_id || "").trim()),
    ];
    batch.workflow_state.share_ids_reviewed = allAssigned.length > 0
        && allAssigned.every(Boolean)
        && new Set(allAssigned).size === allAssigned.length;
    setDirty(true, true);
    renderAll();
    toast("分享码已回填并自动保存", "ok");
}

window.submitShareCodeInput = async function() {
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    const input = $("shareCodesInput");
    const rawValue = String(input?.value || "");
    const pasted = rawValue.trim().split(/\s+/).filter(Boolean);
    if (!pasted.length) return toast("请先粘贴分享码", "warn");
    const existing = [...(state.batch?.share_codes?.input_codes || [])];
    const combined = [...existing];
    let added = 0;
    let firstDupIdx = -1;
    for (const code of pasted) {
        const dupIdx = combined.indexOf(code);
        if (dupIdx >= 0) {
            if (firstDupIdx < 0) firstDupIdx = dupIdx;
        } else {
            combined.push(code);
            added++;
        }
    }
    if (added === 0) {
        if (input) input.value = "";
        if (firstDupIdx >= 0) state.activeOverviewDeck = firstDupIdx;
        renderCardListOverview();
        return toast("该分享码已在列表中", "info");
    }
    await analyzeAndApplyShareCodes(combined, combined.length - 1);
    const nextInput = $("shareCodesInput");
    if (nextInput) nextInput.value = state.shareDecodeErrors.length ? rawValue : "";
};

// Stage 3 (Left Pane): local build/verify pipeline, standalone steps, full-sync rollback,
// compact acceptance & share codes, and local Eagle library sync
const S3_STEPS = [
    { id: "dry_run", label: "预检" },
    { id: "apply_db", label: "写入与建库" },
    { id: "build", label: "编译 Release" },
    { id: "verify", label: "冒烟与回归" },
    { id: "test_codes", label: "测试码" },
];

function getStage2ShareCodes() {
    const raw = state.batch?.share_codes?.input_codes;
    return Array.isArray(raw) ? raw.filter(c => typeof c === "string" && c.trim()) : [];
}

function deriveStage3StepStatus(stepId) {
    const live = Array.isArray(state.pipelineProgress)
        ? state.pipelineProgress.find(s => s.id === stepId)
        : null;
    if (live && live.status && live.status !== "pending") {
        return live.status === "skipped" ? "done" : live.status;
    }
    const wf = state.batch?.workflow_state || {};
    if (stepId === "dry_run") return wf.dry_run_ok || wf.applied ? "done" : "pending";
    if (stepId === "apply_db") return wf.applied && wf.db_built ? "done" : "pending";
    if (stepId === "build") return wf.built ? "done" : "pending";
    if (stepId === "verify") return wf.fast_verified ? "done" : "pending";
    if (stepId === "test_codes") {
        if ((state.testDecks || []).length > 0 || getStage2ShareCodes().length > 0) return "done";
        const hasNewDeckCards = (state.batch?.characters || []).some(c => String(c.share_id || "").trim())
            || (state.batch?.actions || []).some(a => String(a.share_id || "").trim());
        if (!hasNewDeckCards && wf.applied && wf.db_built && wf.built && wf.fast_verified) return "done";
        return "pending";
    }
    return "pending";
}

function renderTestCodes(decks) {
    if (decks !== undefined) {
        state.testDecks = Array.isArray(decks) ? decks : [];
    }
    const imported = getStage2ShareCodes();
    const generated = state.testDecks || [];
    const btn = $("btnGenTestCodes");
    if (btn && !isButtonTaskActive("btnGenTestCodes")) {
        btn.textContent = generated.length ? "重新生成测试码" : "生成测试码";
    }
    const box = $("testCodesBox");
    if (!box) return;
    if (!imported.length && !generated.length) {
        box.innerHTML = `<div class="s3-empty-hint">暂无测试码</div>`;
        return;
    }
    const rows = [];
    if (imported.length) {
        const firstCode = imported[0];
        rows.push(`
            <div class="test-deck-row imported">
                <span class="test-deck-label">阶段 2 分享码</span>
                <span class="test-deck-code-inline" title="${esc(firstCode)}">${esc(firstCode)}</span>
                <button class="xs tonal" onclick="navigator.clipboard.writeText('${esc(firstCode)}');toast('已复制阶段 2 分享码','ok')">复制</button>
            </div>`);
    }
    for (const d of generated) {
        const baseLabel = d.is_fallback ? "随机回归码" : "随机测试码";
        const label = generated.length > 1 ? `${baseLabel} #${d.deck_index}` : baseLabel;
        rows.push(`
            <div class="test-deck-row">
                <span class="test-deck-label">${label}</span>
                <span class="pill">Key=${d.key}</span>
                <span class="test-deck-code-inline" title="${esc(d.code)}">${esc(d.code)}</span>
                <button class="xs tonal" onclick="navigator.clipboard.writeText('${esc(d.code)}');toast('已复制${baseLabel}','ok')">复制</button>
            </div>`);
    }
    box.innerHTML = rows.join("");
}

function getPendingTokenCandidates() {
    const b = state.batch;
    if (!b || b.workflow_state?.applied) return [];
    return (b.token_candidates || []).filter(c => (c.decision || "pending") === "pending");
}

function formatPendingTokensBlockMessage(pendingList) {
    const names = pendingList.map(c => c["zh-HANS"] || "(未命名)");
    const preview = names.slice(0, 5).join("、") + (names.length > 5 ? ` 等共 ${names.length} 张` : "");
    return `存在 ${pendingList.length} 张待定状态的候选衍生卡（${preview}），请先在阶段 2 明确选择「收录」「忽略」或「暂存」后再写入。`;
}

function checkNoPendingTokens() {
    const pending = getPendingTokenCandidates();
    if (!pending.length) return true;
    const msg = formatPendingTokensBlockMessage(pending);
    state.s3Summary = { kind: "err", text: msg };
    renderStage3Local();
    toast(msg, "err");
    return false;
}

function parsePropsDraftFromInputs() {
    const p = state.meta?.props || {};
    const vEl = $("propVersionInput");
    const bEl = $("propBetaInput");
    const pEl = $("propPatchInput");
    const hasInputs = Boolean(vEl && bEl && pEl);
    if (!hasInputs || (!String(vEl.value || "").trim() && !p.version_number)) {
        return { empty: true, valid: true, dirty: false, error: "", field: "" };
    }
    const ver = String(vEl.value || "").trim();
    const rawBeta = String(bEl.value || "").trim();
    const rawPatch = String(pEl.value ?? "0").trim() || "0";

    const m = ver.match(/^(\d+)\.(\d+)\.(\d+)$/);
    if (!m) {
        return { empty: false, valid: false, dirty: true, field: "version", error: "版本号格式无效，应为 Major.Minor.Build（如 1.4.0）。" };
    }
    const major = Number(m[1]), minor = Number(m[2]), build = Number(m[3]);
    if (major > 7 || minor > 31 || build > 255) {
        return { empty: false, valid: false, dirty: true, field: "version", error: "版本号超出 AppVersion 位宽限制（Major 0..7, Minor 0..31, Build 0..255）。" };
    }
    let normBeta = "";
    if (rawBeta !== "") {
        if (!/^\d+$/.test(rawBeta)) {
            return { empty: false, valid: false, dirty: true, field: "beta", error: "Beta 须留空、填 0（正式版）或 1..255 的整数。" };
        }
        const bInt = Number(rawBeta);
        if (bInt > 255) {
            return { empty: false, valid: false, dirty: true, field: "beta", error: "Beta 须留空、填 0（正式版）或 1..255 的整数。" };
        }
        normBeta = bInt === 0 ? "" : String(bInt);
    }
    if (!/^\d+$/.test(rawPatch) || Number(rawPatch) > 255) {
        return { empty: false, valid: false, dirty: true, field: "patch", error: "Patch 须为 0..255 的整数。" };
    }
    const normPatch = String(Number(rawPatch));
    const diskVer = String(p.version_number || "").trim();
    const diskBeta = String(p.beta_number || "").trim();
    const diskPatch = String(Number.parseInt(p.patch_number || "0", 10) || 0);
    const dirty = ver !== diskVer || normBeta !== diskBeta || normPatch !== diskPatch;
    const infoVer = normBeta ? `${ver}-beta${normBeta}` : ver;
    const tag = `v${infoVer}`;
    const displayVer = Number(normPatch) > 0 ? `${tag}-Patch${normPatch}` : tag;
    return {
        empty: false,
        valid: true,
        dirty,
        error: "",
        field: "",
        version_number: ver,
        beta_number: normBeta,
        patch_number: normPatch,
        informational_version: infoVer,
        tag,
        displayVer,
        channel: normBeta ? "beta" : "stable",
    };
}

function renderPropsDraftStatus() {
    const statusEl = $("propsDraftStatus");
    const vEl = $("propVersionInput");
    const bEl = $("propBetaInput");
    const pEl = $("propPatchInput");
    if (!statusEl) return;
    const d = parsePropsDraftFromInputs();
    vEl?.classList?.toggle("invalid", !d.valid && d.field === "version");
    bEl?.classList?.toggle("invalid", !d.valid && d.field === "beta");
    pEl?.classList?.toggle("invalid", !d.valid && d.field === "patch");
    if (d.empty) {
        statusEl.className = "s3-props-meta";
        statusEl.innerHTML = "";
        return;
    }
    if (!d.valid) {
        statusEl.className = "s3-props-meta err";
        statusEl.innerHTML = `<span>${esc(d.error)}</span>`;
        return;
    }
    const chanLabel = d.channel === "beta" ? "内测版" : "正式版";
    const patchNum = Number(d.patch_number || "0");
    const wrap = $("patchNotesWrap");
    if (wrap) wrap.classList.toggle("hidden", patchNum <= 0);
    const lbl = $("patchNotesLabel");
    if (lbl && patchNum > 0) lbl.textContent = `热修补丁说明（Patch${patchNum}.md）`;
    if (d.dirty) {
        statusEl.className = "s3-props-meta pending";
        statusEl.innerHTML = `<span>待生效：目标 <strong class="mono">${esc(d.displayVer)}</strong> · ${chanLabel}（构建或打包时自动写入）</span><button type="button" class="xs ghost" onclick="resetPropsDraft()">↺ 还原</button>`;
    } else {
        statusEl.className = "s3-props-meta";
        statusEl.innerHTML = `<span>目标 <strong class="mono">${esc(d.displayVer)}</strong> · ${chanLabel}</span>`;
    }
}

window.resetPropsDraft = function() {
    if (typeof syncPropsInputs === "function") syncPropsInputs(true);
    renderPropsDraftStatus();
};

async function ensurePropsReadyBeforeAction(opts = {}) {
    const checkRemote = !!opts.checkRemote;
    const d = parsePropsDraftFromInputs();
    if (d.empty) return true;
    if (!d.valid) {
        renderPropsDraftStatus();
        toast(d.error, "err");
        if (d.field === "version") $("propVersionInput")?.focus();
        else if (d.field === "beta") $("propBetaInput")?.focus();
        else if (d.field === "patch") $("propPatchInput")?.focus();
        return false;
    }
    if (checkRemote) {
        const remoteRes = await api("/api/props/check-remote", {
            method: "POST",
            body: JSON.stringify({
                version_number: d.version_number,
                beta_number: d.beta_number,
                patch_number: d.patch_number,
            }),
        });
        if (remoteRes.ok && remoteRes.remote_ok === false && remoteRes.error) {
            const proceed = window.confirm(`${remoteRes.error}\n\n是否仍要继续编译当前版本 ${d.displayVer}？`);
            if (!proceed) return false;
        }
    }
    if (d.dirty) {
        const res = await runTrackedTask(
            "save-props",
            "更新记牌器版本号",
            () => api("/api/props", {
                method: "POST",
                body: JSON.stringify({
                    version_number: d.version_number,
                    beta_number: d.beta_number,
                    patch_number: d.patch_number,
                    version: state.version,
                }),
            })
        );
        if (!res.ok) {
            openLogBar();
            toast(res.error || "写入记牌器版本号失败", "err");
            return false;
        }
        state.meta = { ...(state.meta || {}), props: res.props };
        if (res.batch) mergeWorkflowResult(res.batch);
        if (res.changed && res.batch && isAppOnlyMode()) {
            mergeAppOnlyWorkflow(res.batch);
            state.batch.manual_checklist = res.batch.manual_checklist || {};
            state.batch.app_props_key = res.batch.app_props_key || "";
            resetUndo();
        }
        if (res.changed) state.s3ReleaseSummary = null;
        updateStudioMeta(state.meta);
        if (typeof syncPropsInputs === "function") syncPropsInputs(true);
        updateTopStageBadges();
        renderStage3();
        if (res.changed) {
            toast(`已自动更新版本号为 v${res.props.informational_version}`, "info");
        }
    }
    return true;
}

["propVersionInput", "propBetaInput", "propPatchInput"].forEach(id => {
    $(id)?.addEventListener("input", renderPropsDraftStatus);
});

function renderStage3Local() {
    const wf = state.batch?.workflow_state || {};
    const appOnly = isAppOnlyMode();
    for (const id of ["btnDryRun", "btnApplyBuild", "btnGenTestCodes", "testCodesBox", "s3EagleCard"]) {
        $(id).classList.toggle("hidden", appOnly);
    }
    $("s3LocalAcceptRow").style.gridTemplateColumns = appOnly ? "1fr" : "";
    const cardsBusy = isDomainBusy("cards_write");
    const buildBusy = isDomainBusy("build_pkg");
    const eagleBusy = isDomainBusy("eagle");
    const pendingTokens = getPendingTokenCandidates();
    const blockedByPending = !appOnly && !wf.applied && pendingTokens.length > 0;
    const pendingMsg = blockedByPending ? formatPendingTokensBlockMessage(pendingTokens) : "";
    const s2Missing = !appOnly && !wf.applied && typeof getMissingStage2Checklist === "function"
        ? getMissingStage2Checklist()
        : [];
    const blockedByS2 = !blockedByPending && s2Missing.length > 0;
    const s2GateMsg = blockedByS2
        ? `需先在阶段 2 顶部核对清单完成确认：${s2Missing.map(i => i.label).join("、")}`
        : "";
    const localDone = (appOnly || (!!wf.applied && !!wf.db_built)) && !!wf.built && !!wf.fast_verified;
    const partial = (appOnly ? !!wf.built : !!wf.applied) && !localDone;
    const pipelineDomainBusy = appOnly || (wf.applied && wf.db_built) ? buildBusy : cardsBusy;

    for (const id of ["propVersionInput", "propBetaInput", "propPatchInput"]) {
        const inp = $(id);
        if (inp) inp.disabled = buildBusy;
    }
    renderPropsDraftStatus();

    const hero = $("btnRunAllPipeline");
    if (hero) {
        hero.disabled = pipelineDomainBusy || !state.version || blockedByPending || blockedByS2;
        hero.classList.toggle("is-done", localDone && !pipelineDomainBusy);
        const runningStep = Array.isArray(state.pipelineProgress)
            ? state.pipelineProgress.find(s => s.status === "running")
            : null;
        if (pipelineDomainBusy && state.pipelineProgress) {
            hero.innerHTML = `${svgIcon("spinner", 15)}<span>${runningStep ? `正在执行：${esc(runningStep.label)}...` : "流水线执行中..."}</span>`;
            hero.title = "";
        } else if (blockedByPending) {
            hero.innerHTML = `${svgIcon("play", 15)}<span>一键执行全部流程</span>`;
            hero.title = pendingMsg;
        } else if (blockedByS2) {
            hero.innerHTML = `${svgIcon("play", 15)}<span>一键执行全部流程</span>`;
            hero.title = s2GateMsg;
        } else if (localDone) {
            hero.innerHTML = `${svgIcon("check", 15)}<span>本地构建已通过</span>`;
            hero.title = appOnly ? "本地构建已全部通过" : "本地构建已全部通过，点击可刷新测试码";
        } else if (partial) {
            hero.innerHTML = `${svgIcon("play", 15)}<span>继续执行剩余流程</span>`;
            hero.title = "";
        } else {
            hero.innerHTML = `${svgIcon("play", 15)}<span>${appOnly ? "一键编译与回归" : "一键执行全部流程"}</span>`;
            hero.title = "";
        }
    }

    const summaryEl = $("s3LastSummary");
    if (summaryEl) {
        if (blockedByPending && (!state.s3Summary || state.s3Summary.kind !== "err")) {
            summaryEl.className = "s3-summary err";
            summaryEl.innerHTML = `${svgIcon("cross", 13)}<span>${esc(pendingMsg)}</span>`;
        } else if (state.s3Summary && state.s3Summary.text) {
            const kind = state.s3Summary.kind || "ok";
            summaryEl.className = `s3-summary ${kind}`;
            const ico = kind === "err" ? svgIcon("cross", 13) : svgIcon("check", 13);
            summaryEl.innerHTML = `${ico}<span>${esc(state.s3Summary.text)}</span>`;
        } else {
            summaryEl.className = "s3-summary hidden";
            summaryEl.innerHTML = "";
        }
    }

    const stepButtonStates = [
        ["btnDryRun", "dry_run", "预检 Dry-Run", !!wf.dry_run_ok || !!wf.applied, "cards_write", blockedByPending ? pendingMsg : ""],
        ["btnApplyBuild", "apply_db", "写入并重建 DB", !!wf.applied && !!wf.db_built, "cards_write", blockedByPending ? pendingMsg : s2GateMsg],
        ["btnOpsBuild", "build", "编译 Release x64", !!wf.built, "build_pkg", ""],
        ["btnOpsVerifyFast", "verify", appOnly ? "冒烟与单测回归" : "冒烟与快速回归", !!wf.fast_verified, "build_pkg", ""],
    ];
    for (const [id, stepId, label, done, domain, blockReason] of stepButtonStates) {
        const el = $(id);
        if (!el || isButtonTaskActive(id)) continue;
        const liveSt = Array.isArray(state.pipelineProgress)
            ? (state.pipelineProgress.find(s => s.id === stepId)?.status || "")
            : "";
        const isRunning = liveSt === "running";
        const isError = liveSt === "error";
        const isDone = !isRunning && !isError && (done || liveSt === "done" || liveSt === "skipped");
        const domBusy = domain === "cards_write" ? cardsBusy : buildBusy;
        el.disabled = domBusy || !!blockReason || (!state.version && id !== "btnOpsBuild" && id !== "btnOpsVerifyFast");
        if (appOnly && id === "btnOpsVerifyFast" && !wf.built && !state.meta?.release_ready) el.disabled = true;
        el.title = blockReason || "";
        el.classList.toggle("is-done", isDone);
        el.classList.toggle("is-running", isRunning);
        el.classList.toggle("is-error", isError);
        if (isRunning) {
            el.innerHTML = `${svgIcon("spinner", 12)}<span>${label}</span>`;
        } else if (isError) {
            el.innerHTML = `${svgIcon("cross", 13)}<span>${label}</span>`;
        } else if (isDone) {
            el.innerHTML = `${svgIcon("check", 13)}<span>${label}</span>`;
        } else {
            el.innerHTML = `<span>${label}</span>`;
        }
    }

    const eagleCheckBtn = $("btnEagleCheck");
    if (eagleCheckBtn && !isButtonTaskActive("btnEagleCheck")) {
        eagleCheckBtn.disabled = eagleBusy;
    }
    const eagleSyncBtn = $("btnEagleSync");
    if (eagleSyncBtn && !isButtonTaskActive("btnEagleSync")) {
        const eagleDone = !!wf.eagle_synced;
        eagleSyncBtn.disabled = eagleBusy;
        eagleSyncBtn.classList.toggle("is-done", eagleDone);
        eagleSyncBtn.innerHTML = eagleDone ? `${svgIcon("check", 13)}<span>同步缺失 PNG</span>` : `<span>同步缺失 PNG</span>`;
    }
    renderEagleOnlineStatus();

    const canRollback = !!state.rollbackInfo?.available;
    const rbBtn = $("btnRollback");
    if (rbBtn) {
        rbBtn.classList.toggle("hidden", appOnly || !canRollback);
        if (!isButtonTaskActive("btnRollback")) {
            rbBtn.disabled = !canRollback || cardsBusy;
            rbBtn.innerHTML = `${svgIcon("rollback", 12)}<span>撤销写入</span>`;
        }
    }

    renderTestCodes();
}

function renderStage3() {
    renderStage3Local();
    if (typeof renderStage3Release === "function") renderStage3Release();
}

async function refreshMetaState() {
    const res = await api("/api/state");
    if (res.ok) updateStudioMeta(res);
}

async function runEncodeTest() {
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const res = await runTrackedTask(
        "encode-test",
        "生成测试码",
        () => api(`/api/batch/${encodeURIComponent(ver)}/encode-test-codes`, {
            method: "POST", body: JSON.stringify({ key: null }),
        }),
        { btnId: "btnGenTestCodes", busyText: "生成中..." }
    );
    if (state.batch !== batch || state.version !== ver) return;
    if (!res.ok) {
        openLogBar();
        return toast(res.error || "生成失败", "err");
    }
    const decks = res.decks || [];
    renderTestCodes(decks);
    renderStage3();
    if (decks.length) {
        toast(decks[0].is_fallback ? "当前批次无新卡，已生成 1 组随机回归码" : `已生成 ${decks.length} 组测试码`, "ok");
    } else {
        toast("未生成测试码，请检查卡库 share_code.csv", "warn");
    }
}
$("btnGenTestCodes").addEventListener("click", runEncodeTest);

$("btnRunAllPipeline").addEventListener("click", async () => {
    const wf = state.batch?.workflow_state || {};
    const appOnly = isAppOnlyMode();
    const initialDomain = appOnly || (wf.applied && wf.db_built) ? "build_pkg" : "cards_write";
    if (isDomainBusy(initialDomain)) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!appOnly && !checkNoPendingTokens()) return;
    if (!appOnly && !wf.applied && typeof getMissingStage2Checklist === "function") {
        const missing = getMissingStage2Checklist();
        if (missing.length) {
            return toast(`需先在阶段 2 顶部核对清单完成确认：${missing.map(i => i.label).join("、")}`, "err");
        }
    }
    if (!(await flushAutoSave())) return;
    const needBuild = !wf.built || parsePropsDraftFromInputs().dirty;
    if (!(await ensurePropsReadyBeforeAction({ checkRemote: needBuild }))) return;
    beginDomainBusy(initialDomain);
    state.pipelineProgress = (appOnly ? S3_STEPS.filter(s => ["build", "verify"].includes(s.id)) : S3_STEPS)
        .map(s => ({ id: s.id, label: appOnly && s.id === "verify" ? "冒烟与单测回归" : s.label, status: "pending" }));
    state.s3Summary = null;
    renderStage3();
    const ver = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/run-stage3-pipeline`, {
        method: "POST", body: "{}",
    });
    endDomainBusy(initialDomain);
    if (res.ok && res.job_id) {
        let lastStepsSig = "";
        let downgraded = initialDomain === "build_pkg";
        startJobPolling(
            res.job_id,
            async job => {
                if (job.progress?.steps) state.pipelineProgress = job.progress.steps;
                if (job.result?.decks) state.testDecks = job.result.decks;
                state.s3Summary = { kind: "ok", text: "本地流水线全部通过，可启动 App 验收或同步右侧外部发布。" };
                await refreshMetaState();
                if (state.version === ver) await loadBatchByVersion(ver, false, true);
                renderStage3();
            },
            async job => {
                if (job.progress?.steps) state.pipelineProgress = job.progress.steps;
                state.s3Summary = { kind: "err", text: `流水线中断：${job.error || "执行失败，详见下方日志"}` };
                await refreshMetaState();
                if (state.version === ver) await loadBatchByVersion(ver, false, true);
                renderStage3();
            },
            {
                domain: initialDomain,
                label: "本地构建流水线",
                pct: 0,
                onTick: job => {
                    if (job.progress?.steps) {
                        const applyStep = job.progress.steps.find(s => s.id === "apply_db");
                        if (!downgraded && applyStep && (applyStep.status === "done" || applyStep.status === "skipped")) {
                            downgraded = true;
                            downgradeJobDomain(res.job_id, "build_pkg");
                        }
                        const sig = JSON.stringify(job.progress.steps);
                        if (sig !== lastStepsSig) {
                            lastStepsSig = sig;
                            state.pipelineProgress = job.progress.steps;
                            renderStage3Local();
                        }
                    }
                },
            }
        );
        renderStage3();
    } else {
        state.s3Summary = { kind: "err", text: res.error || "流水线启动失败" };
        openLogBar();
        renderStage3();
        toast(res.error || "流水线启动失败", "err");
    }
});

$("btnDryRun").addEventListener("click", async () => {
    if (isDomainBusy("cards_write")) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!checkNoPendingTokens()) return;
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    beginDomainBusy("cards_write");
    renderStage3();
    let res;
    try {
        res = await runTrackedTask(
            "local-dry-run",
            "预检 Dry-Run",
            () => api(`/api/batch/${encodeURIComponent(ver)}/dry-run`, { method: "POST", body: "{}" }),
            { btnId: "btnDryRun", busyText: "预检中..." }
        );
    } finally {
        endDomainBusy("cards_write");
    }
    if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
    if (res.ok) {
        state.rollbackInfo = res.rollback_info || { available: false };
        if (res.batch) mergeWorkflowResult(res.batch);
        if (res.qq_paste) { state.qqPaste = res.qq_paste; renderQqPaste(res.qq_paste); }
        const s = res.summary || {};
        state.pipelineProgress = null;
        state.s3Summary = {
            kind: "info",
            text: `预检 Dry-Run 通过：预计写入 ${s.csv_and_meta_writes ?? 0} 份数据与 ${s.image_writes ?? 0} 张 PNG`,
        };
        updateTopStageBadges();
        renderStage3();
        toast("预检 Dry-Run 通过", "info");
    } else {
        if (state.batch?.workflow_state && !state.batch.workflow_state.applied) {
            state.batch.workflow_state.dry_run_ok = false;
            updateTopStageBadges();
        }
        state.s3Summary = { kind: "err", text: `预检失败：${res.error || "详见下方日志"}` };
        openLogBar();
        renderStage3();
        toast(res.error || "预检失败", "err");
    }
});

$("btnApplyBuild").addEventListener("click", async () => {
    if (isDomainBusy("cards_write")) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!checkNoPendingTokens()) return;
    if (!state.batch?.workflow_state?.applied && typeof getMissingStage2Checklist === "function") {
        const missing = getMissingStage2Checklist();
        if (missing.length) {
            return toast(`需先在阶段 2 顶部核对清单完成确认：${missing.map(i => i.label).join("、")}`, "err");
        }
    }
    if (!(await flushAutoSave())) return;
    beginDomainBusy("cards_write");
    state.pipelineProgress = null;
    state.s3Summary = null;
    renderStage3();
    const res = await api(`/api/batch/${encodeURIComponent(state.version)}/apply-and-build`, {
        method: "POST",
        body: JSON.stringify({ build_db: true, build_images: true, run_fast_verify: false }),
    });
    endDomainBusy("cards_write");
    if (res.ok && res.job_id) {
        const ver = state.version;
        const finish = ok => async job => {
            state.s3Summary = ok
                ? { kind: "ok", text: "cards/ 写入与数据库重建完成。" }
                : { kind: "err", text: `写入/建库失败：${job.error || "详见下方日志"}` };
            await refreshMetaState();
            if (state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
        };
        startJobPolling(res.job_id, finish(true), finish(false), {
            domain: "cards_write",
            label: "写入并重建 DB",
            btnId: "btnApplyBuild",
            busyText: "写入建库中...",
            pct: 10,
        });
        renderStage3();
    } else {
        openLogBar();
        renderStage3();
        toast(res.error || "写入失败", "err");
    }
});

$("btnOpsBuild").addEventListener("click", async () => {
    if (isDomainBusy("build_pkg")) return;
    if (!(await flushAutoSave())) return;
    if (!(await ensurePropsReadyBeforeAction({ checkRemote: true }))) return;
    beginDomainBusy("build_pkg");
    state.pipelineProgress = null;
    state.s3Summary = null;
    renderStage3();
    const ver = state.version;
    const res = await api("/api/ops/build", { method: "POST", body: JSON.stringify({ configuration: "Release", version: ver }) });
    endDomainBusy("build_pkg");
    if (res.ok && res.job_id) {
        const finish = ok => async job => {
            state.s3Summary = ok
                ? { kind: "ok", text: "Release x64 编译成功。" }
                : { kind: "err", text: `编译失败：${job.error || "详见下方日志"}` };
            await refreshMetaState();
            if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
        };
        startJobPolling(res.job_id, finish(true), finish(false), {
            domain: "build_pkg",
            label: "编译 Release x64",
            btnId: "btnOpsBuild",
            busyText: "编译中...",
            pct: 5,
        });
        renderStage3();
    } else {
        openLogBar();
        renderStage3();
        toast(res.error || "编译启动失败", "err");
    }
});

$("btnOpsVerifyFast").addEventListener("click", async () => {
    if (isDomainBusy("build_pkg")) return;
    if (!(await flushAutoSave())) return;
    beginDomainBusy("build_pkg");
    state.pipelineProgress = null;
    state.s3Summary = null;
    renderStage3();
    const ver = state.version;
    const res = await api("/api/ops/verify-fast", { method: "POST", body: JSON.stringify({ version: ver }) });
    endDomainBusy("build_pkg");
    if (res.ok && res.job_id) {
        const finish = ok => async job => {
            state.s3Summary = ok
                ? { kind: "ok", text: ver === APP_ONLY_VERSION
                    ? `冒烟与 C# 单测通过（${job.result?.passed_tests ?? "未知"} 项）`
                    : `冒烟与快速回归通过（${job.result?.fast_cases ?? 0} 项回归用例全部达标）。` }
                : { kind: "err", text: `冒烟/快速回归失败：${job.error || "详见下方日志"}` };
            if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
        };
        startJobPolling(res.job_id, finish(true), finish(false), {
            domain: "build_pkg",
            label: ver === APP_ONLY_VERSION ? "冒烟与单测回归" : "冒烟与快速回归",
            btnId: "btnOpsVerifyFast",
            busyText: "验证中...",
            pct: 10,
        });
        renderStage3();
    } else {
        openLogBar();
        renderStage3();
        toast(res.error || "验证启动失败", "err");
    }
});

$("btnRollback").addEventListener("click", async () => {
    if (isDomainBusy("cards_write") || !state.version || !state.rollbackInfo?.available) return;
    if (!window.confirm("撤销本次写入？将还原 cards/ 文件快照、自动重建旧版运行时数据库（保持 cards/ 与 assets/ 同步），并清除全部下游阶段状态；第二阶段在 batch.json 中的全部编辑将保留，完成后返回阶段 2。")) return;
    if (!(await flushAutoSave())) return;
    if (state.dirty) return;
    beginDomainBusy("cards_write");
    state.pipelineProgress = null;
    state.s3Summary = { kind: "warn", text: "正在还原 cards/ 快照并同步重建旧版数据库..." };
    renderStage3();
    try {
        const ver = state.version;
        const res = await api(`/api/batch/${encodeURIComponent(ver)}/rollback`, {
            method: "POST", body: JSON.stringify({ rebuild_db: true }),
        });
        if (state.version !== ver) {
            endDomainBusy("cards_write");
            renderStage3();
            return;
        }
        if (!res.ok) {
            endDomainBusy("cards_write");
            state.s3Summary = { kind: "err", text: res.error || "撤销失败" };
            openLogBar();
            renderStage3();
            return toast(res.error || "撤销失败", "err");
        }
        mergeWorkflowResult(res.batch);
        state.rollbackInfo = res.rollback_info || { available: false };
        state.qqPaste = null;
        state.testDecks = [];
        state.s3ReleaseSummary = null;
        $("qqCopyButtons").innerHTML = `<button id="btnLoadQqPaste" class="tonal sm" onclick="loadQqPaste()">生成粘贴块</button>`;
        if ($("qqModHints")) { $("qqModHints").className = "s3-mod-hints hidden"; $("qqModHints").innerHTML = ""; }
        const finalizeReturn = async () => {
            state.s3Summary = null;
            await refreshMetaState();
            if (state.version === ver) await loadBatchByVersion(ver, false, true);
            await refreshBatchList();
            autoSelectFirstWorkItem();
            switchStage(2);
            renderAll();
            toast("已撤销写入并同步还原旧版数据库，第二阶段编辑已保留", "ok");
        };
        if (res.job_id) {
            endDomainBusy("cards_write");
            updateTopStageBadges();
            startJobPolling(
                res.job_id,
                finalizeReturn,
                async job => {
                    state.s3Summary = { kind: "err", text: `cards/ 已还原，但旧版数据库重建失败：${job.error || "详见下方日志"}` };
                    await refreshBatchList();
                    renderStage3();
                },
                { domain: "cards_write", label: "撤销写入并重建旧库", btnId: "btnRollback", busyText: "撤销中...", pct: 20 }
            );
            renderStage3();
        } else {
            endDomainBusy("cards_write");
            await finalizeReturn();
        }
    } catch (err) {
        endDomainBusy("cards_write");
        state.s3Summary = { kind: "err", text: "撤销失败：" + err.message };
        openLogBar();
        renderStage3();
        toast("撤销失败：" + err.message, "err");
    }
});

$("btnOpsLaunch").addEventListener("click", async () => {
    const res = await api("/api/ops/launch-app", { method: "POST", body: "{}" });
    if (!res.ok) openLogBar();
    toast(res.ok ? "已启动 LumiTrackerApp.exe" : (res.stderr || "启动失败"), res.ok ? "ok" : "err");
});

let eaglePollInFlight = false;
let lastEaglePollAt = 0;
let lastEagleUiKey = "";

function renderEagleOnlineStatus() {
    const pill = $("s3EagleOnlinePill");
    if (!pill) return;
    const st = state.eagleStatus;
    if (!st) {
        if (lastEagleUiKey === "none") return;
        lastEagleUiKey = "none";
        pill.className = "pill";
        pill.innerHTML = `<span class="dot-ind dot-muted"></span>Eagle 未检测`;
        pill.title = "进入阶段 3 时将自动检测本地 Eagle App 状态";
        return;
    }
    const online = st.reachable !== undefined ? !!st.reachable : !st.skipped;
    const key = online
        ? `on|${st.eagle_version || ""}|${st.lightweight ? "lw" : Number(st.total_to_add || 0)}`
        : `off|${st.reason || ""}`;
    if (key === lastEagleUiKey) return;
    lastEagleUiKey = key;
    if (online) {
        pill.className = "pill ok";
        pill.innerHTML = `<span class="dot-ind dot-ok"></span>Eagle 在线`;
        pill.title = st.lightweight
            ? `Eagle ${st.eagle_version || ""} 已运行，点击「只读检查缺失」查看待补充明细`
            : `Eagle ${st.eagle_version || ""} 已运行，当前待补充 ${Number(st.total_to_add || 0)} 张`;
    } else {
        pill.className = "pill warn";
        pill.innerHTML = `<span class="dot-ind dot-warn"></span>Eagle 未启动`;
        pill.title = st.reason || "请先打开本地 Eagle App，打开后将自动刷新为在线";
    }
}

async function refreshEagleOnlineStatus(quiet = true, force = false) {
    if (isAppOnlyMode() || !state.online || eaglePollInFlight) return null;
    const now = Date.now();
    if (quiet && !force && now - lastEaglePollAt < 15000) return state.eagleStatus;
    eaglePollInFlight = true;
    lastEaglePollAt = now;
    try {
        const verParam = !quiet && state.version ? `?version=${encodeURIComponent(state.version)}` : "";
        const url = quiet ? "/api/eagle/status?quiet=1" : `/api/eagle/status${verParam}`;
        const res = await api(url);
        if (res && !res.network_error) {
            state.eagleStatus = res;
            renderEagleOnlineStatus();
            if (res.batch) {
                mergeWorkflowResult(res.batch);
                updateTopStageBadges();
                renderStage3();
            }
        }
        return res;
    } finally {
        eaglePollInFlight = false;
    }
}

function renderCollapsibleResult(kind, titleHtml, bodyHtml) {
    if (!bodyHtml) {
        return `<div class="alert ${kind}" style="margin-bottom:0;">${titleHtml}</div>`;
    }
    return `<details class="s3-result-details" open>
        <summary class="s3-result-summary alert ${kind}">
            <div class="s3-result-summary-main">${titleHtml}</div>
            <span class="s3-result-toggle"><span class="s3-result-chevron">${svgIcon("chevron", 11)}</span>收起/展开</span>
        </summary>
        <div class="s3-result-body">${bodyHtml}</div>
    </details>`;
}

function renderEagleResult(res) {
    if (res.skipped) {
        $("eagleResultBox").innerHTML = renderCollapsibleResult("warn", `已跳过：${esc(res.reason || "Eagle 未运行")}`, "");
        return;
    }
    const rows = Object.entries(res.planned || {}).map(([k, v]) =>
        `<tr><td>${esc(k)}</td><td>${v.local_count}</td><td>${v.eagle_count}</td><td>${(v.to_add || []).length}</td></tr>`
    ).join("");
    const title = `Eagle ${esc(res.eagle_version || "")}（${res.dry_run === false ? "已写入" : "只读预览"}）：待补充 ${res.total_to_add || 0} 张，本次写入 ${res.added || 0} 张`;
    const table = rows ? `<table><thead><tr><th>目录</th><th>本地</th><th>Eagle</th><th>缺失</th></tr></thead><tbody>${rows}</tbody></table>` : "";
    const kind = !res.ok ? "err" : (res.dry_run === false ? "ok" : "info");
    $("eagleResultBox").innerHTML = renderCollapsibleResult(kind, title, table);
}
$("btnEagleCheck").addEventListener("click", async () => {
    if (isDomainBusy("eagle")) return;
    beginDomainBusy("eagle");
    renderStage3();
    try {
        const res = await runTrackedTask(
            "eagle-check",
            "检查 Eagle 缺失",
            () => refreshEagleOnlineStatus(false, true),
            { btnId: "btnEagleCheck", busyText: "检查中..." }
        );
        if (res) renderEagleResult(res);
    } finally {
        endDomainBusy("eagle");
        renderStage3();
    }
});
$("btnEagleSync").addEventListener("click", async () => {
    if (isDomainBusy("eagle")) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    beginDomainBusy("eagle");
    renderStage3();
    let res;
    try {
        res = await runTrackedTask(
            "eagle-sync",
            "同步 Eagle 图库",
            () => api(`/api/batch/${encodeURIComponent(ver)}/eagle-sync`, {
                method: "POST", body: JSON.stringify({ execute: true, confirm: true }),
            }),
            { btnId: "btnEagleSync", busyText: "同步中..." }
        );
    } finally {
        endDomainBusy("eagle");
    }
    if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
    if (!res.ok) {
        openLogBar();
        renderStage3();
        return toast(res.error || "Eagle 同步失败", "err");
    }
    state.eagleStatus = { ...res, reachable: !res.skipped };
    renderEagleOnlineStatus();
    renderEagleResult(res);
    if (res.batch) { mergeWorkflowResult(res.batch); updateTopStageBadges(); }
    renderStage3();
});

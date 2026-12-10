// Stage 3 (Right Pane): unified ordered top release checklist, app version props, packaging,
// trilingual changelog, live GitHub/Gitee release, and streamlined QQ Docs sync
const CHECKLIST_ITEMS = [
    { key: "local_pipeline", label: "本地构建与回归", kind: "auto", prereq: true, check: wf => !!(wf.applied && wf.db_built && wf.built && wf.fast_verified) },
    { key: "packaged", label: "Release 打包", kind: "auto", prereq: true, check: wf => !!wf.packaged },
    { key: "eagle_sync", label: "Eagle 图库同步", kind: "auto", prereq: true, check: wf => !!wf.eagle_synced },
    { key: "qq_workbook", label: "QQ 文档 & 六表校验", kind: "auto", prereq: true, check: wf => !!wf.workbook_verified },
    { key: "git_review_commit", label: "核对并提交 Git", kind: "manual", prereq: true },
    { key: "published", label: "GitHub & Gitee 发布", kind: "auto", prereq: false, check: wf => !!wf.release_published },
    { key: "baidu_pan", label: "百度网盘全量包", kind: "manual", prereq: false },
    { key: "bilibili_post", label: "B 站更新动态", kind: "manual", prereq: false },
];

function getResxDriftSummary() {
    const d = state.meta?.language_resx_drift;
    const available = Boolean(d?.available);
    const hasError = Boolean(available && d?.error);
    const added = Array.isArray(d?.missing_in_csv) ? d.missing_in_csv.length : 0;
    const updated = Array.isArray(d?.value_diffs) ? d.value_diffs.length : 0;
    const hasDrift = available && (added > 0 || updated > 0);
    const pending = Boolean(state.batch?.workflow_state?.qq_sync_pending);
    const needsSync = hasError || hasDrift || (pending && !state.batch?.workflow_state?.workbook_verified);
    return { available, hasError, added, updated, hasDrift, pending, needsSync };
}

function shouldShowQqDocsInAppOnly() {
    return getResxDriftSummary().needsSync || Boolean(state.batch?.workflow_state?.workbook_verified);
}

function isAppOnlyQqBlocked() {
    return isAppOnlyMode() && getResxDriftSummary().needsSync;
}

function getActiveChecklistItems() {
    if (!isAppOnlyMode()) return CHECKLIST_ITEMS;
    return [
        { key: "local_pipeline", label: "编译与单测", kind: "auto", prereq: true, check: wf => !!(wf.built && wf.fast_verified) },
        CHECKLIST_ITEMS[1],
        ...(shouldShowQqDocsInAppOnly() ? [{
            key: "qq_workbook", label: "QQ 文档 & 六表校验", kind: "auto", prereq: true,
            check: wf => !!wf.workbook_verified && !getResxDriftSummary().needsSync,
        }] : []),
        ...CHECKLIST_ITEMS.slice(4),
    ];
}

async function refreshQqWorkflow(ver) {
    await refreshMetaState();
    if (ver !== APP_ONLY_VERSION || state.version !== ver) return;
    const res = await api(`/api/batch/${APP_ONLY_VERSION}`);
    if (res.ok && state.version === ver) {
        mergeAppOnlyWorkflow(res.batch);
        updateTopStageBadges();
    }
}

function isChecklistItemChecked(item, wf, checks) {
    return item.kind === "auto" ? !!item.check(wf) : !!checks[item.key];
}

function getMissingPreReleaseChecklist() {
    const wf = state.batch?.workflow_state || {};
    const checks = state.batch?.manual_checklist || {};
    const missing = [];
    for (const item of getActiveChecklistItems()) {
        if (item.prereq && !isChecklistItemChecked(item, wf, checks)) {
            missing.push(item.label);
        }
    }
    return missing;
}

function getMissingReleasePrereqs() {
    const wf = state.batch?.workflow_state || {};
    const creds = state.meta?.credentials || {};
    const missing = getMissingPreReleaseChecklist();
    if (!wf.release_dry_run_ok) missing.push("发布预演 Dry-Run");
    if (!creds.release_configured) missing.push("GitHub / Gitee 凭证");
    return missing;
}

function derivedReleaseChannel() {
    return String(state.meta?.props?.beta_number || "").trim() ? "beta" : "stable";
}

function renderPropsPills() {
    const p = state.meta?.props || {};
    const pills = $("propsPills");
    if (!pills) return;
    const patchNum = Number.parseInt(p.patch_number || "0", 10) || 0;
    const baseVer = formatVerTag(p.informational_version || p.version_number || "");
    const appVer = patchNum > 0 && baseVer !== "未记录" ? `${baseVer}-Patch${patchNum}` : baseVer;
    pills.innerHTML = `<span class="pill info">APP版本 ${esc(appVer)}</span>`;
}

function syncPropsInputs(force = false) {
    const p = state.meta?.props || {};
    const active = document.activeElement;
    const vInp = $("propVersionInput");
    const bInp = $("propBetaInput");
    const pInp = $("propPatchInput");
    if (vInp && (force || active !== vInp)) vInp.value = p.version_number || "";
    if (bInp && (force || active !== bInp)) bInp.value = p.beta_number || "";
    if (pInp && (force || active !== pInp)) pInp.value = String(p.patch_number || "0");
    const patchNum = Number.parseInt(p.patch_number || "0", 10) || 0;
    const wrap = $("patchNotesWrap");
    if (wrap) wrap.classList.toggle("hidden", patchNum <= 0);
    const lbl = $("patchNotesLabel");
    if (lbl && patchNum > 0) lbl.textContent = `热修补丁说明（Patch${patchNum}.md）`;
    if (typeof renderPropsDraftStatus === "function") renderPropsDraftStatus();
}

function renderQqRemoteBox() {
    const box = $("qqRemoteBox");
    if (!box) return;
    const res = state.qqRemoteResult || state.qqRemoteDiff;
    if (!res) {
        box.innerHTML = "";
        return;
    }
    if (!res.configured && res.error) {
        box.innerHTML = renderCollapsibleResult("warn", esc(res.error), "");
        return;
    }
    const info = res.file_info || {};
    const sheets = res.sheets || {};
    const langSheet = sheets.language || {};
    const resxKeys = [...(langSheet.resx_added_keys || []), ...(langSheet.resx_updated_keys || [])];
    const rows = ["language", "characters", "actions", "tokens", "artifacts"].map(name => {
        const s = sheets[name];
        if (!s) return "";
        const cCount = (s.conflicts || []).length;
        let statusPill;
        if (cCount) {
            statusPill = `<span class="pill err">冲突 ${cCount}</span>`;
        } else if (name === "language" && s.resx_sync_needed) {
            const tip = resxKeys.length ? `已合并 Lang*.resx 待同步项：${resxKeys.join("、")}` : "已合并 Lang*.resx 改动";
            statusPill = `<span class="pill info" title="${esc(tip)}">含 resx</span>`;
        } else {
            statusPill = `<span class="pill ok">正常</span>`;
        }
        return `<tr>
            <td class="mono">${esc(name)}</td>
            <td>+${(s.appends || []).length}</td>
            <td>~${(s.cell_updates || []).length}</td>
            <td>↳${(s.row_insertions || []).length}</td>
            <td>${statusPill}</td>
        </tr>`;
    }).join("");
    const conflictMsgs = Object.values(sheets)
        .flatMap(s => (s.conflicts || []).map(c => `${s.sheet}: ${c.message || c.type}`));
    const isSyncResult = res.dry_run === false;
    const headClass = !res.ok || res.has_conflicts ? "err" : (isSyncResult ? "ok" : "info");
    const titleText = isSyncResult
        ? (res.ok
            ? `在线同步与 6 表零差异校验通过${res.saved_local_copy ? "（已更新本地 .xlsx 副本）" : ""}`
            : `同步未通过：${res.error || "请检查下方详情与日志"}`)
        : (!res.ok
            ? `远程预检失败：${res.error || "请检查下方实时日志"}`
            : res.has_conflicts
                ? `远程预检发现 ${res.total_conflicts} 处协作冲突，已阻止自动写入`
                : res.has_changes
                    ? `远程 Diff 预检通过：新增 ${res.total_appends || 0} 行 / 更新 ${res.total_cell_updates || 0} 格 / 插入 ${res.total_insertions || 0} 行`
                    : "远程在线文档已与本地 5 张 CSV（含 Lang*.resx）完全一致");
    const metaParts = [];
    if (info.title) metaParts.push(`文档：${info.title}`);
    if (info.last_modify_name) metaParts.push(`最近修改：${info.last_modify_name}`);
    if (!isSyncResult && langSheet.resx_sync_needed && resxKeys.length) {
        metaParts.push(`含 Lang*.resx: ${resxKeys.slice(0, 4).join("、")}${resxKeys.length > 4 ? "…" : ""}`);
    }
    const metaLine = metaParts.length
        ? `<div class="muted" style="font-size:0.78rem;margin-top:3px;">${esc(metaParts.join(" · "))}</div>`
        : "";
    const conflictsHtml = conflictMsgs.length
        ? `<div class="s3-mod-hints">${conflictMsgs.slice(0, 6).map(m => `<div class="s3-mod-line">${esc(m)}</div>`).join("")}</div>`
        : "";
    const titleHtml = `<strong>${esc(titleText)}</strong>${metaLine}`;
    const bodyHtml = `${conflictsHtml}${rows ? `<table><thead><tr><th>工作表</th><th>追加</th><th>改格</th><th>插入</th><th>状态</th></tr></thead><tbody>${rows}</tbody></table>` : ""}`;
    box.innerHTML = renderCollapsibleResult(headClass, titleHtml, bodyHtml);
}

function renderManualChecklist() {
    const box = $("s3ManualChecklist");
    if (!box) return;
    const wf = state.batch?.workflow_state || {};
    const checks = state.batch?.manual_checklist || {};
    const items = getActiveChecklistItems();
    box.innerHTML = items.map((item, idx) => {
        const checked = isChecklistItemChecked(item, wf, checks);
        const isLast = idx === items.length - 1;
        const arrow = isLast
            ? ""
            : `<svg class="s3-check-arrow ${checked ? "done" : ""}" width="14" height="10" viewBox="0 0 14 10" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="1" y1="5" x2="9" y2="5" stroke-dasharray="2.5 2"/><path d="M8.5 2L12 5L8.5 8"/></svg>`;
        const labelHtml = item.kind === "auto"
            ? `<label class="s3-check-item auto ${checked ? "checked" : ""}" title="完成对应步骤后自动勾选">
                <input type="checkbox" ${checked ? "checked" : ""} disabled />
                <span class="s3-check-text">${esc(item.label)}</span>
            </label>`
            : `<label class="s3-check-item ${checked ? "checked" : ""}">
                <input type="checkbox" ${checked ? "checked" : ""} ${state.batch ? "" : "disabled"} onchange="toggleManualCheck('${item.key}', this.checked)" />
                <span class="s3-check-text">${esc(item.label)}</span>
            </label>`;
        return `<span class="s3-check-node">${labelHtml}${arrow}</span>`;
    }).join("");
}

window.toggleManualCheck = function(key, checked) {
    if (!state.batch) return;
    if (!state.batch.manual_checklist || typeof state.batch.manual_checklist !== "object") {
        state.batch.manual_checklist = {};
    }
    state.batch.manual_checklist[key] = !!checked;
    setDirty(true, false, "checklist");
    renderStage3Release();
};

function renderStage3Release() {
    renderPropsPills();
    syncPropsInputs();
    renderManualChecklist();

    const wf = state.batch?.workflow_state || {};
    const creds = state.meta?.credentials || {};
    const buildBusy = isDomainBusy("build_pkg");
    const qqBusy = isDomainBusy("qq_docs");
    const appOnly = isAppOnlyMode();
    const drift = getResxDriftSummary();
    $("s3QqDocsCard").classList.toggle("hidden", appOnly && !shouldShowQqDocsInAppOnly());
    $("btnLoadQqPaste")?.classList.toggle("hidden", appOnly);
    const driftPill = $("s3ResxDriftPill");
    driftPill.classList.toggle("hidden", !appOnly || !(drift.hasDrift || drift.hasError || (drift.pending && !wf.workbook_verified)));
    driftPill.textContent = drift.hasError ? "Lang*.resx 检查失败"
        : drift.hasDrift ? `Lang*.resx +${drift.added}/~${drift.updated}` : "待完成 QQ 同步";

    const pkgPatchBtn = $("btnOpsPkgPatch");
    const pkgFullBtn = $("btnOpsPkgFull");
    const pkgMode = wf.packaged_mode || (wf.packaged ? "full" : "");
    if (pkgPatchBtn && !isButtonTaskActive("btnOpsPkgPatch")) {
        const done = !!wf.packaged && pkgMode === "patch";
        pkgPatchBtn.disabled = buildBusy;
        pkgPatchBtn.classList.toggle("is-done", done);
        pkgPatchBtn.innerHTML = done ? `${svgIcon("check", 13)}<span>打包补丁包</span>` : `<span>打包补丁包</span>`;
    }
    if (pkgFullBtn && !isButtonTaskActive("btnOpsPkgFull")) {
        const done = !!wf.packaged && pkgMode === "full";
        pkgFullBtn.disabled = buildBusy;
        pkgFullBtn.classList.toggle("is-done", done);
        pkgFullBtn.innerHTML = done ? `${svgIcon("check", 13)}<span>打包完整安装包</span>` : `<span>打包完整安装包</span>`;
    }

    const qqDiffBtn = $("btnQqRemoteDiff");
    const qqSyncBtn = $("btnQqRemoteSync");
    const qqReady = !!creds.qq_docs_configured;
    if (qqDiffBtn && !isButtonTaskActive("btnQqRemoteDiff")) {
        qqDiffBtn.disabled = qqBusy;
        qqDiffBtn.title = qqReady
            ? "只读拉取在线 5 表（含 Lang*.resx）并比对本地 CSV"
            : "点击提示前往右上角 ⚙ 设置配置 QQ 文档凭证";
    }
    if (qqSyncBtn && !isButtonTaskActive("btnQqRemoteSync")) {
        const blockedByConflict = !!state.qqRemoteDiff?.has_conflicts;
        const qqDone = !!wf.workbook_verified;
        qqSyncBtn.disabled = qqBusy || blockedByConflict;
        qqSyncBtn.classList.toggle("is-done", qqDone);
        qqSyncBtn.innerHTML = qqDone
            ? `${svgIcon("check", 13)}<span>同步到在线文档并校验</span>`
            : `<span>同步到在线文档并校验</span>`;
        qqSyncBtn.title = !qqReady
            ? "点击提示前往右上角 ⚙ 设置配置 QQ 文档凭证"
            : blockedByConflict
                ? "远程预检存在协作冲突，请人工处理后重新预检"
                : "自动合流 Lang*.resx、写入在线 5 表、云端校验、导出 .xlsx 并执行 6 表零差异核对";
    }
    const wbVerifyBtn = $("btnVerifyWorkbook");
    if (wbVerifyBtn && !isButtonTaskActive("btnVerifyWorkbook")) {
        wbVerifyBtn.disabled = qqBusy || !state.version;
    }

    const dryRunBtn = $("btnReleaseDryRun");
    if (dryRunBtn && !isButtonTaskActive("btnReleaseDryRun")) {
        const missingChecklist = getMissingPreReleaseChecklist();
        const canDryRun = !buildBusy && missingChecklist.length === 0;
        dryRunBtn.disabled = !canDryRun;
        dryRunBtn.title = canDryRun
            ? "只读校验发布产物、三语更新日志与远端最新版本号"
            : buildBusy
                ? "当前有构建或打包任务正在运行，请等待完成"
                : `发布预演前需先完成：${missingChecklist.join("、")}`;
    }

    const execBtn = $("btnReleaseExecute");
    if (execBtn && !isButtonTaskActive("btnReleaseExecute")) {
        const missingPrereqs = getMissingReleasePrereqs();
        const published = !!wf.release_published;
        const canRelease = !buildBusy && missingPrereqs.length === 0;
        execBtn.disabled = !canRelease;
        execBtn.classList.toggle("is-done", published);
        execBtn.innerHTML = published
            ? `${svgIcon("check", 13)}<span>已完成发布</span>`
            : `<span>正式上传发布</span>`;
        execBtn.title = published
            ? "当前版本已完成线上发布，如需断点续传可再次点击"
            : canRelease
                ? "前置检查全部通过，点击输入 Tag 二次确认后正式推送到 GitHub 与 Gitee"
                : `发布前需先完成：${missingPrereqs.join("、")}`;
    }

    const summaryEl = $("releaseDryRunSummary");
    if (summaryEl) {
        if (state.s3ReleaseSummary && state.s3ReleaseSummary.text) {
            const s = state.s3ReleaseSummary;
            const kind = s.kind || "info";
            const errs = Array.isArray(s.errors) ? s.errors : [];
            const warns = Array.isArray(s.warnings) ? s.warnings : [];
            const showErrList = errs.length > 1 || (errs.length === 1 && warns.length > 0);
            const listHtml = [
                showErrList ? `<ul class="s3-result-err-list">${errs.map(e => `<li>${esc(e)}</li>`).join("")}</ul>` : "",
                warns.length ? `<ul class="s3-result-warn-list">${warns.map(w => `<li>${esc(w)}</li>`).join("")}</ul>` : "",
            ].join("");
            summaryEl.className = "s3-result-wrap";
            summaryEl.innerHTML = renderCollapsibleResult(
                kind,
                `<div class="row">${svgIcon(kind === "err" ? "cross" : "check", 13)}<strong>${esc(s.text)}</strong></div>`,
                listHtml
            );
        } else if (wf.release_published) {
            summaryEl.className = "s3-result-wrap";
            summaryEl.innerHTML = `<div class="s3-summary ok">${svgIcon("check", 13)}<span>已完成线上发布（${esc(state.meta?.props?.tag || "")}）</span></div>`;
        } else if (wf.release_dry_run_ok) {
            summaryEl.className = "s3-result-wrap";
            summaryEl.innerHTML = `<div class="s3-summary info">${svgIcon("check", 13)}<span>发布预演 Dry-Run 已通过</span></div>`;
        } else {
            summaryEl.className = "s3-result-wrap hidden";
            summaryEl.innerHTML = "";
        }
    }
    renderQqRemoteBox();
    if (state.qqPaste) renderQqPaste(state.qqPaste);
    else if ($("qqModHints")) {
        $("qqModHints").className = "s3-mod-hints hidden";
        $("qqModHints").innerHTML = "";
    }
}

window.syncResxLanguage = async function() {
    if (isDomainBusy("cards_write")) return;
    const res = await api("/api/language/sync-resx", { method: "POST", body: "{}" });
    await refreshQqWorkflow(state.version);
    if (!res.ok) {
        openLogBar();
        return toast(res.error || "同步 language.csv 失败", "err");
    }
    state.meta = { ...(state.meta || {}), language_resx_drift: res.language_resx_drift };
    if (state.qqRemoteDiff) state.qqRemoteDiff.language_resx_drift = res.language_resx_drift;
    renderStage3Release();
    const r = res.result || {};
    toast(`已同步 Lang*.resx 到 language.csv（新增 ${r.added || 0} / 更新 ${r.updated || 0}），建议重跑一次远程 Diff`, "ok");
};

$("btnQqRemoteDiff")?.addEventListener("click", async () => {
    if (isDomainBusy("qq_docs")) return;
    if (!state.meta?.credentials?.qq_docs_configured) {
        toast("请先在右上角 ⚙ 设置中配置 QQ 文档 Token 与文档链接", "err");
        return;
    }
    if (!(await flushAutoSave())) return;
    beginDomainBusy("qq_docs");
    state.qqRemoteResult = null;
    renderStage3();
    const ver = state.version;
    const res = await api("/api/qq-docs/diff", {
        method: "POST",
        body: JSON.stringify({ version: ver }),
    });
    endDomainBusy("qq_docs");
    if (res.ok && res.job_id) {
        startJobPolling(
            res.job_id,
            async job => {
                state.qqRemoteDiff = job.result || null;
                await refreshQqWorkflow(ver);
                if (ver && state.version === ver && job.result?.ok && !job.result?.has_conflicts && !job.result?.has_changes) {
                    await loadBatchByVersion(ver, false, true);
                }
                renderStage3();
            },
            async job => {
                state.qqRemoteDiff = { ok: false, configured: true, error: job.error || "远程预检失败", sheets: {} };
                await refreshQqWorkflow(ver);
                renderStage3();
            },
            { domain: "qq_docs", label: "QQ 远程 Diff 预检", btnId: "btnQqRemoteDiff", busyText: "预检中...", pct: 5 }
        );
        renderStage3();
    } else {
        await refreshQqWorkflow(ver);
        openLogBar();
        renderStage3();
        toast(res.error || "远程 Diff 启动失败", "err");
    }
});

$("btnQqRemoteSync")?.addEventListener("click", async () => {
    if (isDomainBusy("qq_docs")) return;
    if (!state.meta?.credentials?.qq_docs_configured) {
        toast("请先在右上角 ⚙ 设置中配置 QQ 文档 Token 与文档链接", "err");
        return;
    }
    if (!window.confirm("确认将本地 5 张 CSV 同步到在线 QQ 文档？完成后将自动执行云端校验、导出 .xlsx 并执行 6 表零差异核对（通过后覆盖本地 .xlsx 副本）。")) return;
    if (!(await flushAutoSave())) return;
    beginDomainBusy("qq_docs");
    renderStage3();
    const ver = state.version;
    const expectedMod = state.qqRemoteDiff?.file_info?.last_modify_time ?? null;
    const res = await api("/api/qq-docs/sync", {
        method: "POST",
        body: JSON.stringify({
            confirm: true,
            version: ver,
            update_local_xlsx: true,
            expected_modify_time: expectedMod,
        }),
    });
    endDomainBusy("qq_docs");
    if (res.ok && res.job_id) {
        startJobPolling(
            res.job_id,
            async job => {
                state.qqRemoteResult = job.result || null;
                state.qqRemoteDiff = null;
                await refreshQqWorkflow(ver);
                if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
                renderStage3();
            },
            async job => {
                state.qqRemoteResult = { ok: false, configured: true, dry_run: false, error: job.error || "在线同步失败", sheets: {} };
                await refreshQqWorkflow(ver);
                renderStage3();
            },
            { domain: "qq_docs", label: "QQ 文档同步与校验", btnId: "btnQqRemoteSync", busyText: "同步中...", pct: 5 }
        );
        renderStage3();
    } else {
        await refreshQqWorkflow(ver);
        openLogBar();
        renderStage3();
        toast(res.error || "在线同步启动失败", "err");
    }
});

function formatArtifactInsertion(ins) {
    const p = ins.prev;
    const n = ins.next;
    const target = `${esc(ins.id)}「${esc(ins["zh-HANS"])}」`;
    if (p && n) return `artifacts 插入：在 ${esc(p.id)}「${esc(p["zh-HANS"])}」与 ${esc(n.id)}「${esc(n["zh-HANS"])}」之间插入 → ${target}`;
    if (n) return `artifacts 插入：在 ${esc(n.id)}「${esc(n["zh-HANS"])}」之前插入 → ${target}`;
    if (p) return `artifacts 插入：在 ${esc(p.id)}「${esc(p["zh-HANS"])}」之后插入 → ${target}`;
    return `artifacts 插入：${target}`;
}

function renderQqPaste(qq) {
    const blocks = [
        ["characters_append_tsv", "复制 characters"],
        ["actions_append_tsv", "复制 actions"],
        ["tokens_append_tsv", "复制 tokens"],
    ];
    const btns = blocks.filter(([k]) => qq[k]).map(([k, lbl]) => {
        const rows = qq[k].split("\n").filter(Boolean).length;
        return `<button class="sm primary" onclick="copyQqTable('${k}')">${lbl} (${rows})</button>`;
    }).join("");
    $("qqCopyButtons").innerHTML = btns + `<button class="sm tonal" onclick="loadQqPaste()">刷新</button>`;

    const charMods = (qq.characters_modified || []).map(m =>
        `<div class="s3-mod-line">characters #${esc(m.id)} ${esc(m["zh-HANS"])}: ${esc(m.changes)}</div>`
    );
    const actMods = (qq.actions_modified || []).map(m =>
        `<div class="s3-mod-line">actions #${esc(m.id)} ${esc(m["zh-HANS"])}: ${esc(m.changes)}</div>`
    );
    const tokMods = (qq.tokens_modified || []).map(m =>
        `<div class="s3-mod-line">tokens #${esc(m.id)} ${esc(m["zh-HANS"])}: ${esc(m.changes)}</div>`
    );
    const artIns = (qq.artifacts_insertions || []).map(ins =>
        `<div class="s3-mod-line">${formatArtifactInsertion(ins)}</div>`
    );
    const allLines = [...charMods, ...actMods, ...tokMods, ...artIns];
    const hintsEl = $("qqModHints");
    if (hintsEl) {
        if (allLines.length) {
            hintsEl.className = "s3-mod-hints";
            hintsEl.innerHTML = `<div class="alert warn"><strong>需手动修改 / 插入 (${allLines.length})</strong>${allLines.join("")}</div>`;
        } else {
            hintsEl.className = "s3-mod-hints hidden";
            hintsEl.innerHTML = "";
        }
    }
}
window.loadQqPaste = async function() {
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/qq-paste`);
    if (state.batch !== batch || state.version !== ver) return;
    if (res.ok) { state.qqPaste = res.qq_paste; renderQqPaste(res.qq_paste); toast("QQ 粘贴块已刷新", "ok"); }
    else { openLogBar(); toast(res.error || "生成失败", "err"); }
};
window.copyQqTable = async function(key) {
    await navigator.clipboard.writeText((state.qqPaste || {})[key] || "");
    toast("已复制到剪贴板，可直接 Ctrl+V 粘贴到 QQ 文档", "ok");
};

const WORKBOOK_STATUS_LABELS = {
    ok: "一致",
    match: "一致",
    diff: "有差异",
    missing_export: "导出缺失",
    missing_baseline: "基准缺失",
};

async function submitWorkbookVerify(payload) {
    if (isDomainBusy("qq_docs")) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    beginDomainBusy("qq_docs");
    renderStage3();
    let res;
    try {
        res = await runTrackedTask(
            "verify-workbook",
            "校验本地 .xlsx",
            () => api(`/api/batch/${encodeURIComponent(ver)}/verify-workbook`, {
                method: "POST", body: JSON.stringify(payload),
            }),
            { btnId: "btnVerifyWorkbook", busyText: "校验中..." }
        );
    } finally {
        endDomainBusy("qq_docs");
        await refreshQqWorkflow(ver);
    }
    if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
    const r = res.result || {};
    const tables = (r.tables || []).length
        ? `<div class="s3-table-grid">${r.tables.map(t => `<div class="s3-table-item"><span>${esc(t.table)}</span><span class="pill ${t.status === "ok" || t.status === "match" ? "ok" : "err"}">${esc(WORKBOOK_STATUS_LABELS[t.status] || t.status)}</span></div>`).join("")}</div>`
        : "";
    const savedNote = r.saved_local_copy ? "（已自动覆盖本地 clean .xlsx 副本）" : "";
    const errLine = res.error ? `<div class="mono" style="margin-top:5px;">${esc(res.error)}</div>` : "";
    $("workbookVerifyResult").innerHTML = renderCollapsibleResult(
        res.ok ? "ok" : "err",
        `<div class="row">${svgIcon(res.ok ? "check" : "cross", 14)}<strong>${res.ok ? `校验通过：全部 6 张 CSV 逐字节零差异${savedNote}` : "发现差异，请检查下方表项与实时日志"}</strong></div>`,
        `${tables}${errLine}`
    );
    if (!res.ok) openLogBar();
    if (res.batch && !isAppOnlyMode()) { mergeWorkflowResult(res.batch); updateTopStageBadges(); }
    renderStage3();
}
$("btnVerifyWorkbook").addEventListener("click", () => submitWorkbookVerify({}));
$("xlsxDropzone").addEventListener("click", () => $("xlsxFileInput").click());
$("xlsxFileInput").addEventListener("change", () => {
    const f = $("xlsxFileInput").files[0]; if (!f) return;
    const batch = state.batch;
    const ver = state.version;
    const rd = new FileReader();
    rd.onload = () => {
        if (state.batch !== batch || state.version !== ver) return;
        submitWorkbookVerify({ filename: f.name, data_base64: rd.result });
    };
    rd.readAsDataURL(f);
});
$("xlsxDropzone").addEventListener("dragover", e => { e.preventDefault(); $("xlsxDropzone").classList.add("over"); });
$("xlsxDropzone").addEventListener("dragleave", () => $("xlsxDropzone").classList.remove("over"));
$("xlsxDropzone").addEventListener("drop", e => {
    e.preventDefault(); $("xlsxDropzone").classList.remove("over");
    const f = e.dataTransfer.files[0]; if (!f) return;
    const batch = state.batch;
    const ver = state.version;
    const rd = new FileReader();
    rd.onload = () => {
        if (state.batch !== batch || state.version !== ver) return;
        submitWorkbookVerify({ filename: f.name, data_base64: rd.result });
    };
    rd.readAsDataURL(f);
});

async function runPackageJob(mode) {
    if (isDomainBusy("build_pkg")) return;
    if (!(await flushAutoSave())) return;
    if (typeof ensurePropsReadyBeforeAction === "function" && !(await ensurePropsReadyBeforeAction({ checkRemote: false }))) return;
    beginDomainBusy("build_pkg");
    renderStage3();
    if (typeof renderFetchButton === "function") renderFetchButton();
    const ver = state.version;
    const res = await api("/api/ops/package", { method: "POST", body: JSON.stringify({ mode, version: ver }) });
    endDomainBusy("build_pkg");
    if (res.ok && res.job_id) {
        const finish = async () => {
            if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
            await refreshMetaState();
            renderStage3();
            if (typeof renderFetchButton === "function") renderFetchButton();
        };
        startJobPolling(res.job_id, finish, finish, {
            domain: "build_pkg",
            label: mode === "full" ? "打包完整安装包" : "打包补丁包",
            btnId: mode === "full" ? "btnOpsPkgFull" : "btnOpsPkgPatch",
            busyText: mode === "full" ? "打包完整包中..." : "打包补丁中...",
            pct: 5,
        });
        renderStage3();
    } else {
        renderStage3();
        if (typeof renderFetchButton === "function") renderFetchButton();
        openLogBar();
        toast(res.error || "打包启动失败", "err");
    }
}
$("btnOpsPkgPatch").addEventListener("click", () => runPackageJob("patch"));
$("btnOpsPkgFull").addEventListener("click", () => runPackageJob("full"));

$("changelogInput").addEventListener("input", e => {
    if (!state.batch) return;
    pushUndoSnapshot("changelog");
    state.batch.changelog_draft = e.target.value;
    state.s3ReleaseSummary = null;
    setDirty(true, false, "changelog");
});
$("patchNotesInput")?.addEventListener("input", e => {
    if (!state.batch) return;
    pushUndoSnapshot("patch_notes");
    state.batch.patch_notes_draft = e.target.value;
    state.s3ReleaseSummary = null;
    setDirty(true, false, "changelog");
});
$("btnReleaseDryRun").addEventListener("click", async () => {
    if (isDomainBusy("build_pkg")) return;
    const missingChecklist = getMissingPreReleaseChecklist();
    if (missingChecklist.length > 0) {
        toast(`发布预演前需先完成：${missingChecklist.join("、")}`, "err");
        return;
    }
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const channel = derivedReleaseChannel();
    beginDomainBusy("build_pkg");
    renderStage3();
    let res;
    try {
        res = await runTrackedTask(
            "release-dry-run",
            "发布预演 Dry-Run",
            () => api("/api/ops/release-dry-run", {
                method: "POST",
                body: JSON.stringify({
                    channel,
                    changelog: $("changelogInput").value,
                    patch_notes: $("patchNotesInput")?.value || "",
                    version: ver,
                }),
            }),
            { btnId: "btnReleaseDryRun", busyText: "预演中..." }
        );
    } finally {
        endDomainBusy("build_pkg");
    }
    if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
    const warns = Array.isArray(res.warnings) ? res.warnings : [];
    if (res.ok) {
        const remoteLatest = res.remote_version_check?.remote_latest;
        const remoteNote = remoteLatest ? `（远端最新 ${remoteLatest}）` : "";
        const gp = res.ghproxy_plan;
        const mirrorNote = gp
            ? `，镜像 ${gp.healthy_count || 0}/${gp.scanned_count || 0} 可用${gp.changed ? "（发布时将刷新 ghproxy.txt）" : ""}`
            : "";
        const warnNote = warns.length ? `，含 ${warns.length} 条提醒` : "";
        state.s3ReleaseSummary = {
            kind: "info",
            text: `发布预演 Dry-Run 通过（${channel === "beta" ? "内测版" : "正式版"}）${remoteNote}${mirrorNote}${warnNote}`,
            warnings: warns,
        };
        if (ver) await loadBatchByVersion(ver, false, true);
        toast("发布预演 Dry-Run 通过", "info");
    } else {
        if (ver === APP_ONLY_VERSION) {
            await refreshQqWorkflow(ver);
            if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
        }
        if (state.batch?.workflow_state) {
            state.batch.workflow_state.release_dry_run_ok = false;
            updateTopStageBadges();
        }
        const errs = Array.isArray(res.errors) && res.errors.length
            ? res.errors
            : [res.error || "发布预演失败"];
        state.s3ReleaseSummary = {
            kind: "err",
            text: errs.length > 1 ? `发布预演未通过（共 ${errs.length} 项）` : `发布预演未通过：${errs[0]}`,
            errors: errs,
            warnings: warns,
        };
        if (res.network_error || res.http_status >= 500) openLogBar();
        toast(errs.length > 1 ? `${errs[0]}（共 ${errs.length} 项错误）` : errs[0], "err");
    }
    renderStage3();
});

function closeReleaseConfirmModal() {
    $("releaseConfirmModal")?.classList.add("hidden");
    if ($("releaseConfirmTagInput")) $("releaseConfirmTagInput").value = "";
    if ($("btnConfirmReleaseExecute")) $("btnConfirmReleaseExecute").disabled = true;
}

$("btnReleaseExecute")?.addEventListener("click", () => {
    if (isDomainBusy("build_pkg")) return;
    const p = state.meta?.props || {};
    const expectedTag = p.tag || (p.informational_version ? `v${p.informational_version}` : "");
    const channel = derivedReleaseChannel();
    const chanLabel = channel === "beta" ? "内测版（Beta）" : "正式版（Stable）";
    const desc = $("releaseConfirmDesc");
    if (desc) {
        desc.innerHTML = `即将推送 <strong>${esc(chanLabel)}</strong>，目标 Tag：<code class="mono">${esc(expectedTag || "-")}</code>（Patch ${esc(p.patch_number || "0")}）。<br/>上传路由：GitHub 优先系统代理，Gitee 强制直连；中断后重跑自动跳过已上传资产。`;
    }
    const inp = $("releaseConfirmTagInput");
    if (inp) {
        inp.value = "";
        inp.placeholder = expectedTag || "v1.4.0";
    }
    if ($("btnConfirmReleaseExecute")) $("btnConfirmReleaseExecute").disabled = true;
    $("releaseConfirmModal")?.classList.remove("hidden");
    inp?.focus();
});

$("releaseConfirmTagInput")?.addEventListener("input", e => {
    const expectedTag = state.meta?.props?.tag || "";
    const btn = $("btnConfirmReleaseExecute");
    if (btn) btn.disabled = !expectedTag || String(e.target.value || "").trim() !== expectedTag;
});
$("btnCloseReleaseConfirm")?.addEventListener("click", closeReleaseConfirmModal);
$("btnCancelReleaseConfirm")?.addEventListener("click", closeReleaseConfirmModal);
$("releaseConfirmModal")?.addEventListener("click", e => {
    if (e.target === $("releaseConfirmModal")) closeReleaseConfirmModal();
});

$("btnConfirmReleaseExecute")?.addEventListener("click", async () => {
    if (isDomainBusy("build_pkg")) return;
    if (!(await flushAutoSave())) return;
    const confirmTag = String($("releaseConfirmTagInput")?.value || "").trim();
    const channel = derivedReleaseChannel();
    const changelog = $("changelogInput").value;
    const patchNotes = $("patchNotesInput")?.value || "";
    const batch = state.batch;
    const ver = state.version;
    closeReleaseConfirmModal();
    beginDomainBusy("build_pkg");
    renderStage3();
    const res = await api("/api/ops/release-execute", {
        method: "POST",
        body: JSON.stringify({
            channel,
            changelog,
            patch_notes: patchNotes,
            version: ver,
            confirm_tag: confirmTag,
        }),
    });
    endDomainBusy("build_pkg");
    if (res.ok && res.job_id) {
        startJobPolling(
            res.job_id,
            async job => {
                state.s3ReleaseSummary = {
                    kind: "ok",
                    text: `正式发布完成：${job.result?.tag || confirmTag} (${job.result?.channel || channel})`,
                };
                if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
                renderStage3();
            },
            async job => {
                if (ver === APP_ONLY_VERSION && state.version === ver) {
                    await refreshQqWorkflow(ver);
                }
                if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
                state.s3ReleaseSummary = {
                    kind: "err",
                    text: `正式发布中断：${job.error || "详见日志，修复后可重跑断点续传"}`,
                };
                renderStage3();
            },
            { domain: "build_pkg", openLog: true, label: `正式发布 ${confirmTag}`, btnId: "btnReleaseExecute", busyText: "发布中...", pct: 5 }
        );
        renderStage3();
    } else {
        if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
        if (ver === APP_ONLY_VERSION) {
            await refreshQqWorkflow(ver);
            if (state.batch !== batch || state.version !== ver) { renderStage3(); return; }
        }
        state.s3ReleaseSummary = { kind: "err", text: res.error || "启动正式发布失败" };
        openLogBar();
        renderStage3();
        toast(res.error || "启动正式发布失败", "err");
    }
});

// Stage 3 (Right Pane): packaging, trilingual changelog, release dry-run, and QQ workbook sync/verification
function renderPropsPills() {
    const p = state.meta?.props || {};
    $("propsPills").innerHTML = `
        <span class="pill info">App v${esc(p.informational_version || p.version_number || "-")}</span>
        <span class="pill">Patch ${esc(p.patch_number || "0")}</span>
    `;
}

function renderStage3Release() {
    renderPropsPills();
    const wbInput = $("workbookPathInput");
    if (wbInput && !wbInput.value && state.meta?.default_workbook_path) {
        wbInput.value = state.meta.default_workbook_path;
    }
    const wf = state.batch?.workflow_state || {};
    const wbPill = $("s3WorkbookPill");
    if (wbPill) {
        wbPill.className = `pill ${wf.workbook_verified ? "ok" : ""}`;
        wbPill.innerHTML = wf.workbook_verified ? `${svgIcon("check", 12)}六表零差异` : "未校验";
    }
    const pkgPill = $("s3PkgPill");
    if (pkgPill) {
        pkgPill.className = `pill ${wf.packaged ? "ok" : ""}`;
        pkgPill.innerHTML = wf.packaged ? `${svgIcon("check", 12)}已打包` : "未打包";
    }
    const busy = isJobBusy();
    for (const id of ["btnOpsPkgPatch", "btnOpsPkgFull"]) {
        const el = $(id);
        if (el) el.disabled = busy;
    }
    const summaryEl = $("releaseDryRunSummary");
    if (summaryEl) {
        if (state.s3ReleaseSummary && state.s3ReleaseSummary.text) {
            const kind = state.s3ReleaseSummary.kind || "ok";
            summaryEl.className = `s3-summary ${kind}`;
            summaryEl.innerHTML = `${svgIcon(kind === "err" ? "cross" : "check", 13)}<span>${esc(state.s3ReleaseSummary.text)}</span>`;
        } else if (wf.release_dry_run_ok) {
            summaryEl.className = "s3-summary ok";
            summaryEl.innerHTML = `${svgIcon("check", 13)}<span>发布预演 Dry-Run 已通过</span>`;
        } else {
            summaryEl.className = "s3-summary hidden";
            summaryEl.innerHTML = "";
        }
    }
    if (state.qqPaste) renderQqPaste(state.qqPaste);
    else if ($("qqModHints")) {
        $("qqModHints").className = "s3-mod-hints hidden";
        $("qqModHints").innerHTML = "";
    }
}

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

async function submitWorkbookVerify(payload) {
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/verify-workbook`, {
        method: "POST", body: JSON.stringify(payload),
    });
    if (state.batch !== batch || state.version !== ver) return;
    const r = res.result || {};
    const tables = (r.tables || []).length
        ? `<div class="s3-table-grid">${r.tables.map(t => `<div class="s3-table-item"><span>${esc(t.table)}</span><span class="pill ${t.status === "ok" || t.status === "match" ? "ok" : "err"}">${esc(t.status)}</span></div>`).join("")}</div>`
        : "";
    $("workbookVerifyResult").innerHTML = `<div class="alert ${res.ok ? "ok" : "err"}">
        <div class="row">${svgIcon(res.ok ? "check" : "cross", 14)}<strong>${res.ok ? "校验通过：全部 6 张 CSV 逐字节零差异" : "发现差异，请检查下方表项与实时日志"}</strong></div>
        ${tables}
        ${res.error ? `<div class="mono" style="margin-top:5px;">${esc(res.error)}</div>` : ""}
    </div>`;
    if (!res.ok) openLogBar();
    if (res.batch) { mergeWorkflowResult(res.batch); updateTopStageBadges(); renderStage3(); }
}
$("btnVerifyWorkbook").addEventListener("click", () => submitWorkbookVerify({ workbook_path: $("workbookPathInput").value.trim() }));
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
    if (isJobBusy()) return;
    if (!(await flushAutoSave())) return;
    state.stage3Busy = true;
    renderStage3();
    if (typeof renderFetchButton === "function") renderFetchButton();
    const ver = state.version;
    const res = await api("/api/ops/package", { method: "POST", body: JSON.stringify({ mode, version: ver }) });
    if (res.ok && res.job_id) {
        const finish = async () => {
            state.stage3Busy = false;
            if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
            if (typeof renderFetchButton === "function") renderFetchButton();
        };
        startJobPolling(res.job_id, finish, finish);
    } else {
        state.stage3Busy = false;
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
$("btnValidateChangelog").addEventListener("click", async () => {
    const res = await api("/api/changelog/validate", { method: "POST", body: JSON.stringify({ text: $("changelogInput").value }) });
    $("changelogBadge").innerHTML = res.ok ? `${svgIcon("check", 12)}格式通过 (3语)` : `${svgIcon("cross", 12)}分隔符异常`;
    $("changelogBadge").className = "pill " + (res.ok ? "ok" : "err");
    if (!res.ok) toast((res.errors || []).join("；"), "err");
});
$("btnReleaseDryRun").addEventListener("click", async () => {
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const res = await api("/api/ops/release-dry-run", {
        method: "POST",
        body: JSON.stringify({ channel: $("releaseChannel").value, changelog: $("changelogInput").value, version: ver }),
    });
    if (state.batch !== batch || state.version !== ver) return;
    if (res.ok) {
        const warnNote = (res.warnings || []).length ? `（含 ${res.warnings.length} 条提醒，详见日志）` : "。";
        state.s3ReleaseSummary = { kind: "ok", text: `发布预演 Dry-Run 通过${warnNote}` };
        if (ver) await loadBatchByVersion(ver, false, true);
        toast("发布预演 Dry-Run 通过", "ok");
    } else {
        if (state.batch?.workflow_state) {
            state.batch.workflow_state.release_dry_run_ok = false;
            updateTopStageBadges();
        }
        state.s3ReleaseSummary = { kind: "err", text: `发布预演失败：${res.error || "详见下方实时日志"}` };
        openLogBar();
        toast(res.error || "发布预演失败", "err");
    }
    renderStage3();
});

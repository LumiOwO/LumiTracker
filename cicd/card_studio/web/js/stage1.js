// Stage 1: version input, fetch controls, announcements, and draft reset
function normalizeVersion(raw) {
    const value = String(raw || "").trim();
    const numeric = value.match(/^[vV]?(\d+(?:\.\d+)*)$/);
    return numeric ? { version: `v${numeric[1]}`, game_version: numeric[1] } : { version: value, game_version: value };
}
function renderFetchButton() {
    const ver = normalizeVersion($("fetchVersion").value).version;
    const exists = state.batches.some(batch => batch.version === ver);
    const btn = $("btnFetchAll");
    const rescanBtn = $("btnRescanObc");
    const jobBusy = isDomainBusy("fetch");
    if (state.stage1Busy === "fetch") {
        btn.disabled = true;
        $("fetchVersion").disabled = true;
        btn.innerHTML = `${svgIcon("spinner", 14)}<span>正在拉取数据...</span>`;
    } else {
        btn.disabled = jobBusy;
        $("fetchVersion").disabled = jobBusy;
        btn.textContent = !ver ? "拉取数据" : exists ? "重新拉取" : `拉取新版本 ${ver}`;
    }
    if (rescanBtn) {
        if (state.stage1Busy === "rescan") {
            rescanBtn.disabled = true;
            rescanBtn.innerHTML = `${svgIcon("spinner", 13)}<span>正在增量补图...</span>`;
        } else {
            rescanBtn.disabled = jobBusy;
            rescanBtn.textContent = "增量补图";
        }
    }
    $("draftActions").classList.toggle("hidden", isAppOnlyMode() || !state.batch || ver !== state.version);
}

window.jumpStage2Group = function(kind) {
    const b = state.batch;
    if (!b) return;
    if (kind === "characters" && (b.characters || []).length) selectItem("characters", 0);
    else if (kind === "actions" && (b.actions || []).length) selectItem("actions", 0);
    else if (kind === "token_candidates" && (b.token_candidates || []).length) selectItem("token_candidates", 0);
    else if (kind === "patches") selectItem("patches", 0);
    else autoSelectFirstWorkItem();
    switchStage(2);
};

function renderStage1() {
    const b = isAppOnlyMode() ? null : state.batch;
    $("draftActions").classList.toggle("hidden", !b);
    $("btnResetDraft").classList.toggle("hidden", !b || !!b.workflow_state?.applied);
    $("btnResetDraft").disabled = !b || !!b.workflow_state?.applied || state.stage1Busy !== "";
    $("btnToggleAnn").disabled = !b;
    renderFetchButton();
    renderAiEntry();
    const pendingTok = (b?.token_candidates || []).filter(c => (c.decision || "pending") === "pending").length;
    const kpis = [
        { label: "新角色牌", tone: "cyan", kind: "characters", value: b ? (b.characters || []).length : "-", sub: "" },
        { label: "新行动卡", tone: "indigo", kind: "actions", value: b ? (b.actions || []).length : "-", sub: "" },
        { label: "衍生卡", tone: "green", kind: "token_candidates", value: b ? getIncludedTokens().length : "-", sub: pendingTok > 0 ? `待分诊 ${pendingTok}` : "" },
        { label: "旧卡变动", tone: "amber", kind: "patches", value: b ? (b.patches || []).length : "-", sub: "" },
    ];
    $("s1KpiStrip").innerHTML = kpis.map(item => {
        const hasData = b && (Number(item.value) > 0 || Boolean(item.sub));
        const clickable = Boolean(b);
        return `<div class="kpi-box kpi-${item.tone} ${hasData ? "has-data" : "is-zero"} ${clickable ? "clickable" : ""}" ${clickable ? `onclick="jumpStage2Group('${item.kind}')"` : ""}>
            <div class="kpi-top"><div class="kpi-num">${item.value}</div>${item.sub ? `<span class="kpi-sub">${esc(item.sub)}</span>` : ""}</div>
            <div class="kpi-lbl"><span>${item.label}</span>${clickable ? `<span class="kpi-jump">${svgIcon("chevron", 12)}</span>` : ""}</div>
        </div>`;
    }).join("");
    $("sourcesGrid").innerHTML = Object.entries(b?.sources_status || {}).map(([key, info]) => `<div class="source-item" title="${esc(info.error || "")}"><span class="dot-ind ${info.ok ? "dot-ok" : "dot-warn"}"></span>${esc(SOURCE_NAMES[key] || key)}<span class="spacer"></span>${info.ok ? "正常" : (info.skipped ? "已跳过" : "失败")}</div>`).join("") || '<span class="muted">尚未拉取数据</span>';
    const ann = b?.announcement || {};
    $("annDirectLink").innerHTML = ann.url ? `<a href="${esc(ann.url)}" target="_blank" rel="noopener">米游社 ↗</a>` : "";
    $("announcementSelect").innerHTML = '<option value="">选择近期公告</option>' + (ann.recent_posts || []).map(post => `<option value="${esc(post.post_id)}">${esc(post.title || post.subject)}</option>`).join("");
    const excerpts = ann.tcg_excerpts || [];
    $("announcementNotice").className = ann.post_id && !excerpts.length ? "alert warn" : "hidden";
    $("announcementNotice").textContent = ann.post_id && !excerpts.length ? `已切换至「${ann.title || ""}」，但该帖未包含「七圣召唤」更新段落。` : "";
    $("announcementExcerpts").innerHTML = excerpts.map(ex => `<div class="excerpt-card">${ex.heading ? `<h4>${esc(ex.heading)}</h4>` : ""}<pre>${esc(typeof ex === "string" ? ex : ex.text || "")}</pre></div>`).join("") || (!b ? '<span class="muted">拉取后显示公告</span>' : "");
}

function getIncludedTokens() {
    const b = state.batch;
    if (!b) return [];
    const list = [...(b.tokens || [])];
    const seen = new Set(list.map(x => x["zh-HANS"]));
    for (const c of (b.token_candidates || [])) {
        if (c.decision === "include" && !seen.has(c["zh-HANS"])) { seen.add(c["zh-HANS"]); list.push(c); }
    }
    return list;
}

$("fetchVersion").addEventListener("input", renderFetchButton);
$("btnFetchAll").addEventListener("click", async () => {
    if (isDomainBusy("fetch")) return;
    const { version: ver } = normalizeVersion($("fetchVersion").value);
    if (!ver) return toast("请输入原神版本号", "err");
    if (state.batch && state.version === ver && state.batch.workflow_state?.applied) {
        return toast("该批次已写入 cards/，重新拉取前请先到阶段 3 撤销写入", "err");
    }
    if (!(await flushAutoSave())) return;
    if (state.batch && state.version === ver && !window.confirm("重新拉取会重建此版本草稿，是否继续？")) return;
    state.stage1Busy = "fetch";
    renderFetchButton();
    if (typeof renderStage3 === "function") renderStage3();
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/fetch`, {
        method: "POST", body: JSON.stringify({ use_cardsquare: $("optCardSquare").checked, use_obc: $("optObc").checked, use_announcement: $("optAnnouncement").checked }),
    });
    if (res.ok && res.job_id) {
        const done = async () => {
            state.stage1Busy = "";
            visitedAiVersions.delete(ver);
            await refreshBatchList();
            await loadBatchByVersion(ver, true);
            renderFetchButton();
            if (typeof renderStage3 === "function") renderStage3();
        };
        const fail = () => { state.stage1Busy = ""; renderFetchButton(); if (typeof renderStage3 === "function") renderStage3(); };
        startJobPolling(res.job_id, done, fail, { openLog: false, domain: "fetch", label: `拉取 ${ver} 数据`, pct: 0 });
    } else {
        state.stage1Busy = "";
        renderFetchButton();
        if (typeof renderStage3 === "function") renderStage3();
        toast(res.error || "拉取启动失败", "err");
    }
});
$("btnToggleAnn").addEventListener("click", () => $("annPickerWrap").classList.toggle("hidden"));
$("announcementSelect").addEventListener("change", e => $("announcementInput").value = e.target.value);
$("btnRefetchAnn").addEventListener("click", async () => {
    if (!state.batch) return;
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const res = await runTrackedTask(
        "refetch-ann",
        "切换米游社公告",
        () => api(`/api/batch/${encodeURIComponent(state.version)}/announcement`, {
            method: "POST", body: JSON.stringify({ announcement: $("announcementInput").value.trim() || $("announcementSelect").value }),
        }),
        { btnId: "btnRefetchAnn", busyText: "切换中..." }
    );
    if (!res.ok) return toast(res.error || "公告切换失败", "err");
    if (state.batch !== batch) return;
    batch.announcement = res.batch.announcement;
    batch.sources_status ||= {};
    batch.sources_status.miyoushe = res.batch.sources_status.miyoushe;
    renderStage1();
    $("annPickerWrap").classList.add("hidden");
    toast(res.warning || "公告已更新", res.warning ? "warn" : "ok");
});
$("btnRescanObc").addEventListener("click", async () => {
    if (isDomainBusy("fetch")) return;
    const ver = state.version || $("fetchVersion").value.trim();
    if (!ver) return toast("请输入批次版本号", "err");
    if (!(await flushAutoSave())) return;
    state.stage1Busy = "rescan";
    renderFetchButton();
    if (typeof renderStage3 === "function") renderStage3();
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/rescan-obc`, { method: "POST", body: "{}" });
    if (res.ok && res.job_id) {
        const done = async () => {
            state.stage1Busy = "";
            await refreshBatchList();
            await loadBatchByVersion(ver, false, true);
            renderFetchButton();
            if (typeof renderStage3 === "function") renderStage3();
        };
        const fail = () => { state.stage1Busy = ""; renderFetchButton(); if (typeof renderStage3 === "function") renderStage3(); };
        startJobPolling(res.job_id, done, fail, { openLog: false, domain: "fetch", label: "OBC 增量补图", pct: 5 });
    } else {
        state.stage1Busy = "";
        renderFetchButton();
        if (typeof renderStage3 === "function") renderStage3();
        toast(res.error || "补扫失败", "err");
    }
});
$("btnResetDraft").addEventListener("click", async () => {
    if (!state.batch || state.batch.workflow_state?.applied) return;
    if (!window.confirm("清空当前批次草稿？将删除该批次的 batch.json、暂存图片和全部编辑，需要重新拉取；不会修改 cards/ 或执行 Git 命令。")) return;
    if (!(await flushAutoSave())) return;
    try {
        const res = await runTrackedTask(
            "reset-draft",
            "清空草稿",
            () => api(`/api/batch/${encodeURIComponent(state.version)}/reset-draft`, { method: "POST", body: "{}" }),
            { btnId: "btnResetDraft", busyText: "清空中..." }
        );
        if (!res.ok) return toast(res.error || "清空失败", "err");
        visitedAiVersions.delete(state.version);
        $("annPickerWrap").classList.add("hidden");
        resetUndo();
        batchLoadSeq++;
        state.version = "";
        state.batch = null;
        state.selected = null;
        state.reviewHints = null;
        state.qqPaste = null;
        state.rollbackInfo = { available: false };
        state.pipelineProgress = null;
        state.s3Summary = null;
        state.testDecks = [];
        state.s3ReleaseSummary = null;
        state.s2Mode = "detail";
        setDirty(false);
        ["fetchVersion", "announcementInput", "changelogInput"].forEach(id => $(id).value = "");
        if ($("shareCodesInput")) $("shareCodesInput").value = "";
        switchStage(1);
        renderAll();
        await refreshBatchList();
        toast("草稿已清空", "ok");
    } catch (err) {
        toast("清空失败：" + err.message, "err");
    } finally {
        renderStage1();
    }
});

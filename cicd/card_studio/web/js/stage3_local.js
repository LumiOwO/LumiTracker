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
    if (stepId === "test_codes") return (state.testDecks || []).length > 0 || getStage2ShareCodes().length > 0 ? "done" : "pending";
    return "pending";
}

function renderTestCodes(decks) {
    if (decks !== undefined) {
        state.testDecks = Array.isArray(decks) ? decks : [];
    }
    const imported = getStage2ShareCodes();
    const generated = state.testDecks || [];
    const btn = $("btnGenTestCodes");
    if (btn) btn.textContent = generated.length ? "重新生成" : "生成测试码";
    const box = $("testCodesBox");
    if (!box) return;
    if (!imported.length && !generated.length) {
        box.innerHTML = `<div class="s3-empty-hint">阶段 2 导入的首个分享码会自动显示于此，也可点击「生成测试码」生成随机 Key 卡组。</div>`;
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
        const label = generated.length > 1 ? `随机测试码 #${d.deck_index}` : "随机测试码";
        rows.push(`
            <div class="test-deck-row">
                <span class="test-deck-label">${label}</span>
                <span class="pill">Key=${d.key}</span>
                <span class="test-deck-code-inline" title="${esc(d.code)}">${esc(d.code)}</span>
                <button class="xs tonal" onclick="navigator.clipboard.writeText('${esc(d.code)}');toast('已复制随机测试码','ok')">复制</button>
            </div>`);
    }
    box.innerHTML = rows.join("");
}

function renderStage3Local() {
    const wf = state.batch?.workflow_state || {};
    const busy = isJobBusy();
    const localDone = !!wf.applied && !!wf.db_built && !!wf.built && !!wf.fast_verified;
    const partial = !!wf.applied && !localDone;

    const pill = $("s3PipelinePill");
    if (pill) {
        if (busy) {
            pill.className = "pill info";
            pill.innerHTML = `${svgIcon("spinner", 11)}执行中`;
        } else if (localDone) {
            pill.className = "pill ok";
            pill.innerHTML = `${svgIcon("check", 12)}本地流程通过`;
        } else if (wf.applied) {
            pill.className = "pill info";
            pill.textContent = "已写入 cards/";
        } else if (wf.dry_run_ok) {
            pill.className = "pill ok";
            pill.innerHTML = `${svgIcon("check", 12)}预检通过`;
        } else {
            pill.className = "pill";
            pill.textContent = "待执行";
        }
    }

    const hero = $("btnRunAllPipeline");
    if (hero) {
        hero.disabled = busy || !state.version;
        hero.classList.toggle("is-done", localDone && !busy);
        const runningStep = Array.isArray(state.pipelineProgress)
            ? state.pipelineProgress.find(s => s.status === "running")
            : null;
        if (busy) {
            hero.innerHTML = `${svgIcon("spinner", 15)}<span>${runningStep ? `正在执行：${esc(runningStep.label)}...` : "流水线执行中..."}</span>`;
        } else if (localDone) {
            hero.innerHTML = `${svgIcon("check", 15)}<span>本地流程已全部通过（点击刷新测试码）</span>`;
        } else if (partial) {
            hero.innerHTML = `${svgIcon("play", 15)}<span>继续执行剩余流程</span>`;
        } else {
            hero.innerHTML = `${svgIcon("play", 15)}<span>一键执行全部流程</span>`;
        }
    }

    const stepper = $("s3Stepper");
    if (stepper) {
        stepper.innerHTML = S3_STEPS.map((step, i) => {
            const st = deriveStage3StepStatus(step.id);
            const ico = st === "done"
                ? svgIcon("check", 11)
                : st === "running"
                    ? svgIcon("spinner", 11)
                    : st === "error"
                        ? svgIcon("cross", 11)
                        : String(i + 1);
            return `<div class="s3-step-chip ${st}" data-step="${step.id}">
                <span class="s3-step-ico">${ico}</span>
                <span class="s3-step-label">${step.label}</span>
            </div>`;
        }).join("");
    }

    const summaryEl = $("s3LastSummary");
    if (summaryEl) {
        if (state.s3Summary && state.s3Summary.text) {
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
        ["btnDryRun", "预检 Dry-Run", !!wf.dry_run_ok || !!wf.applied],
        ["btnApplyBuild", "写入并重建 DB", !!wf.applied && !!wf.db_built],
        ["btnOpsBuild", "编译 Release x64", !!wf.built],
        ["btnOpsVerifyFast", "冒烟与快速回归", !!wf.fast_verified],
    ];
    for (const [id, label, done] of stepButtonStates) {
        const el = $(id);
        if (!el) continue;
        el.disabled = busy || (!state.version && id !== "btnOpsBuild" && id !== "btnOpsVerifyFast");
        el.innerHTML = done ? `${svgIcon("check", 13)}<span>${label}</span>` : `<span>${label}</span>`;
    }

    const buildPill = $("s3BuildReadyPill");
    const releaseReady = !!state.meta?.release_ready || !!wf.built;
    if (buildPill) {
        buildPill.className = `pill ${releaseReady ? "ok" : ""}`;
        buildPill.innerHTML = releaseReady ? `${svgIcon("check", 12)}Release x64 已就绪` : "尚未编译";
    }

    const eaglePill = $("s3EaglePill");
    if (eaglePill) {
        eaglePill.className = `pill ${wf.eagle_synced ? "ok" : ""}`;
        eaglePill.innerHTML = wf.eagle_synced ? `${svgIcon("check", 12)}已同步` : "未同步";
    }

    const canRollback = !!state.rollbackInfo?.available;
    $("rollbackRow").classList.toggle("hidden", !canRollback);
    const rbBtn = $("btnRollback");
    if (rbBtn) {
        rbBtn.disabled = !canRollback || busy;
        rbBtn.innerHTML = `${svgIcon("rollback", 13)}<span>撤销本次写入</span>`;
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
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/encode-test-codes`, {
        method: "POST", body: JSON.stringify({ key: null }),
    });
    if (state.batch !== batch || state.version !== ver) return;
    if (!res.ok) {
        openLogBar();
        return toast(res.error || "生成失败", "err");
    }
    renderTestCodes(res.decks || []);
    renderStage3();
}
$("btnGenTestCodes").addEventListener("click", runEncodeTest);

$("btnRunAllPipeline").addEventListener("click", async () => {
    if (isJobBusy()) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    state.stage3Busy = true;
    state.pipelineProgress = S3_STEPS.map(s => ({ id: s.id, label: s.label, status: "pending" }));
    state.s3Summary = null;
    renderStage3();
    const ver = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/run-stage3-pipeline`, {
        method: "POST", body: "{}",
    });
    if (res.ok && res.job_id) {
        startJobPolling(
            res.job_id,
            async job => {
                state.stage3Busy = false;
                if (job.progress?.steps) state.pipelineProgress = job.progress.steps;
                if (job.result?.decks) state.testDecks = job.result.decks;
                state.s3Summary = { kind: "ok", text: "本地流水线全部通过，可启动 App 验收或同步右侧外部发布。" };
                await refreshMetaState();
                if (state.version === ver) await loadBatchByVersion(ver, false, true);
                renderStage3();
            },
            async job => {
                state.stage3Busy = false;
                if (job.progress?.steps) state.pipelineProgress = job.progress.steps;
                state.s3Summary = { kind: "err", text: `流水线中断：${job.error || "执行失败，详见下方日志"}` };
                await refreshMetaState();
                if (state.version === ver) await loadBatchByVersion(ver, false, true);
                renderStage3();
            },
            {
                onTick: job => {
                    if (job.progress?.steps) {
                        state.pipelineProgress = job.progress.steps;
                        renderStage3();
                    }
                },
            }
        );
    } else {
        state.stage3Busy = false;
        state.s3Summary = { kind: "err", text: res.error || "流水线启动失败" };
        openLogBar();
        renderStage3();
        toast(res.error || "流水线启动失败", "err");
    }
});

$("btnDryRun").addEventListener("click", async () => {
    if (isJobBusy()) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/dry-run`, { method: "POST", body: "{}" });
    if (state.batch !== batch || state.version !== ver) return;
    if (res.ok) {
        state.rollbackInfo = res.rollback_info || { available: false };
        if (res.batch) mergeWorkflowResult(res.batch);
        if (res.qq_paste) { state.qqPaste = res.qq_paste; renderQqPaste(res.qq_paste); }
        const s = res.summary || {};
        state.pipelineProgress = null;
        state.s3Summary = {
            kind: "ok",
            text: `预检 Dry-Run 通过：预计写入 ${s.csv_and_meta_writes ?? 0} 份数据与 ${s.image_writes ?? 0} 张 PNG`,
        };
        updateTopStageBadges();
        renderStage3();
        toast("预检 Dry-Run 通过", "ok");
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
    if (isJobBusy()) return;
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    state.stage3Busy = true;
    state.pipelineProgress = null;
    state.s3Summary = null;
    renderStage3();
    const res = await api(`/api/batch/${encodeURIComponent(state.version)}/apply-and-build`, {
        method: "POST",
        body: JSON.stringify({ build_db: true, build_images: true, run_fast_verify: false }),
    });
    if (res.ok && res.job_id) {
        const ver = state.version;
        const finish = ok => async job => {
            state.stage3Busy = false;
            state.s3Summary = ok
                ? { kind: "ok", text: "cards/ 写入与数据库重建完成。" }
                : { kind: "err", text: `写入/建库失败：${job.error || "详见下方日志"}` };
            if (state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
        };
        startJobPolling(res.job_id, finish(true), finish(false));
    } else {
        state.stage3Busy = false;
        openLogBar();
        renderStage3();
        toast(res.error || "写入失败", "err");
    }
});

$("btnOpsBuild").addEventListener("click", async () => {
    if (isJobBusy()) return;
    if (!(await flushAutoSave())) return;
    state.stage3Busy = true;
    state.pipelineProgress = null;
    state.s3Summary = null;
    renderStage3();
    const ver = state.version;
    const res = await api("/api/ops/build", { method: "POST", body: JSON.stringify({ configuration: "Release", version: ver }) });
    if (res.ok && res.job_id) {
        const finish = ok => async job => {
            state.stage3Busy = false;
            state.s3Summary = ok
                ? { kind: "ok", text: "Release x64 编译成功。" }
                : { kind: "err", text: `编译失败：${job.error || "详见下方日志"}` };
            await refreshMetaState();
            if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
        };
        startJobPolling(res.job_id, finish(true), finish(false));
    } else {
        state.stage3Busy = false;
        openLogBar();
        renderStage3();
        toast(res.error || "编译启动失败", "err");
    }
});

$("btnOpsVerifyFast").addEventListener("click", async () => {
    if (isJobBusy()) return;
    if (!(await flushAutoSave())) return;
    state.stage3Busy = true;
    state.pipelineProgress = null;
    state.s3Summary = null;
    renderStage3();
    const ver = state.version;
    const res = await api("/api/ops/verify-fast", { method: "POST", body: JSON.stringify({ version: ver }) });
    if (res.ok && res.job_id) {
        const finish = ok => async job => {
            state.stage3Busy = false;
            state.s3Summary = ok
                ? { kind: "ok", text: `冒烟与快速回归通过（${job.result?.fast_cases ?? 0} 项回归用例全部达标）。` }
                : { kind: "err", text: `冒烟/快速回归失败：${job.error || "详见下方日志"}` };
            if (ver && state.version === ver) await loadBatchByVersion(ver, false, true);
            renderStage3();
        };
        startJobPolling(res.job_id, finish(true), finish(false));
    } else {
        state.stage3Busy = false;
        openLogBar();
        renderStage3();
        toast(res.error || "验证启动失败", "err");
    }
});

$("btnRollback").addEventListener("click", async () => {
    if (isJobBusy() || !state.version || !state.rollbackInfo?.available) return;
    if (!window.confirm("撤销本次写入？将还原 cards/ 文件快照、自动重建旧版运行时数据库（保持 cards/ 与 assets/ 同步），并清除全部下游阶段状态；第二阶段在 batch.json 中的全部编辑将保留，完成后返回阶段 2。")) return;
    if (!(await flushAutoSave())) return;
    if (state.dirty) return;
    state.stage3Busy = true;
    state.pipelineProgress = null;
    state.s3Summary = { kind: "warn", text: "正在还原 cards/ 快照并同步重建旧版数据库..." };
    renderStage3();
    try {
        const ver = state.version;
        const res = await api(`/api/batch/${encodeURIComponent(ver)}/rollback`, {
            method: "POST", body: JSON.stringify({ rebuild_db: true }),
        });
        if (state.version !== ver) {
            state.stage3Busy = false;
            renderStage3();
            return;
        }
        if (!res.ok) {
            state.stage3Busy = false;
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
            state.stage3Busy = false;
            state.s3Summary = null;
            if (state.version === ver) await loadBatchByVersion(ver, false, true);
            await refreshBatchList();
            autoSelectFirstWorkItem();
            switchStage(2);
            renderAll();
            toast("已撤销写入并同步还原旧版数据库，第二阶段编辑已保留", "ok");
        };
        if (res.job_id) {
            updateTopStageBadges();
            renderStage3();
            startJobPolling(
                res.job_id,
                finalizeReturn,
                async job => {
                    state.stage3Busy = false;
                    state.s3Summary = { kind: "err", text: `cards/ 已还原，但旧版数据库重建失败：${job.error || "详见下方日志"}` };
                    await refreshBatchList();
                    renderStage3();
                }
            );
        } else {
            await finalizeReturn();
        }
    } catch (err) {
        state.stage3Busy = false;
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

function renderEagleResult(res) {
    if (res.skipped) { $("eagleResultBox").innerHTML = `<div class="alert warn">已跳过：${esc(res.reason || "Eagle 未运行")}</div>`; return; }
    const rows = Object.entries(res.planned || {}).map(([k, v]) =>
        `<tr><td>${esc(k)}</td><td>${v.local_count}</td><td>${v.eagle_count}</td><td>${(v.to_add || []).length}</td></tr>`
    ).join("");
    $("eagleResultBox").innerHTML = `<div class="alert ${res.ok ? "ok" : "err"}">Eagle ${esc(res.eagle_version || "")}（${res.dry_run ? "只读预览" : "已写入"}）：待补充 ${res.total_to_add || 0} 张，本次写入 ${res.added || 0} 张</div>
        <table><thead><tr><th>目录</th><th>本地</th><th>Eagle</th><th>缺失</th></tr></thead><tbody>${rows}</tbody></table>`;
}
$("btnEagleCheck").addEventListener("click", async () => renderEagleResult(await api("/api/eagle/status")));
$("btnEagleSync").addEventListener("click", async () => {
    if (!state.version) return toast(NO_BATCH_MSG, "err");
    if (!(await flushAutoSave())) return;
    const batch = state.batch;
    const ver = state.version;
    const res = await api(`/api/batch/${encodeURIComponent(ver)}/eagle-sync`, {
        method: "POST", body: JSON.stringify({ execute: true, confirm: true }),
    });
    if (state.batch !== batch || state.version !== ver) return;
    if (!res.ok) {
        openLogBar();
        return toast(res.error || "Eagle 同步失败", "err");
    }
    renderEagleResult(res);
    if (res.batch) { mergeWorkflowResult(res.batch); updateTopStageBadges(); renderStage3(); }
});

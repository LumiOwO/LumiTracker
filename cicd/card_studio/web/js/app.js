// Global topbar events, keyboard shortcuts, and application boot
$("batchSelect").addEventListener("change", async e => {
    const version = e.target.value;
    if (!(await flushAutoSave())) { e.target.value = state.version; return; }
    await loadBatchByVersion(version, true);
});
$("btnRetrySave").addEventListener("click", () => scheduleAutoSave(true));
$("btnUndoDraft").addEventListener("click", undoDraftEdit);

window.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") {
        e.preventDefault(); void flushAutoSave(); return;
    }
    if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key.toLowerCase() === "z"
        && !["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) {
        e.preventDefault(); undoDraftEdit(); return;
    }
    if (state.stage !== 2 || state.s2Mode !== "detail") return;
    if (["INPUT", "TEXTAREA", "SELECT"].includes(document.activeElement?.tagName)) return;
    if (e.key === "[") { e.preventDefault(); stepSelected(-1); return; }
    if (e.key === "]") { e.preventDefault(); stepSelected(1); return; }
    if ((e.key === "ArrowUp" || e.key === "ArrowDown") && state.selected && (state.selected.kind === "actions" || state.selected.kind === "token_candidates")) {
        e.preventDefault();
        const row = state.batch?.[state.selected.kind]?.[state.selected.index];
        if (!row) return;
        liveSnapChange(state.selected.kind, state.selected.index, (parseInt(row.snapshot_top ?? 250, 10)) + (e.key === "ArrowUp" ? -5 : 5), true);
    }
});

boot();

"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const htmlPath = process.argv[2];
const webDir = path.dirname(htmlPath);
const html = fs.readFileSync(htmlPath, "utf8");
const scriptSrcs = [...html.matchAll(/<script\b[^>]*\bsrc="\/static\/([^"]+)"[^>]*><\/script>/g)].map(m => m[1]);
assert.ok(scriptSrcs.length >= 6, `Expected modular static scripts in index.html, got ${scriptSrcs.length}`);
const script = scriptSrcs
    .map(rel => fs.readFileSync(path.join(webDir, rel), "utf8"))
    .join("\n")
    .replace(/\r?\nboot\(\);\s*$/, "");
const elements = new Map();
const documentEvents = {};
const queryResults = new Map();
const windowEvents = {};
const timers = new Map();
let timerId = 0;
function element(id) {
    if (!elements.has(id)) {
        const classes = new Set();
        elements.set(id, {
            value: "", textContent: "", innerHTML: "", style: {}, dataset: {}, events: {}, attributes: {},
            classList: {
                add: name => classes.add(name), remove: name => classes.delete(name),
                contains: name => classes.has(name),
                toggle: (name, value) => {
                    const enabled = value === undefined ? !classes.has(name) : value;
                    if (enabled) classes.add(name); else classes.delete(name);
                    return enabled;
                },
            },
            addEventListener(name, fn) { this.events[name] = fn; },
            setAttribute(name, value) { this.attributes[name] = value; }, contains() { return false; }, focus() {},
            querySelectorAll() { return []; },
        });
    }
    return elements.get(id);
}
const storage = new Map();
const sandbox = {
    console, AbortController, URLSearchParams,
    document: {
        getElementById: element, querySelector: element, querySelectorAll: selector => queryResults.get(selector) || [],
        addEventListener(name, fn) { (documentEvents[name] ||= []).push(fn); },
        documentElement: element("html"), hidden: false,
    },
    localStorage: { getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value) },
    location: { search: "" },
    setTimeout: (fn, ms) => { timers.set(++timerId, { fn, ms }); return timerId; },
    clearTimeout: id => timers.delete(id), setInterval() {},
    addEventListener(name, fn) { (windowEvents[name] ||= []).push(fn); },
    removeEventListener(name, fn) { windowEvents[name] = (windowEvents[name] || []).filter(f => f !== fn); }, confirm: () => true,
};
sandbox.window = sandbox;
const fontScript = script.slice(script.indexOf("const DEFAULT_FONT_SIZE"), script.indexOf("function closeSettings"));
for (const [stored, expected] of [[undefined, 16], ["", 16], ["bad", 16], ["NaN", 16],
    ["Infinity", 16], ["15oops", 16], ["15", 15], ["15.5", 15.5], ["16.2", 16.2],
    ["15.25", 15.3], ["2", 12], ["99", 20]]) {
    vm.runInNewContext(fontScript, { ...sandbox, $: element,
        localStorage: { getItem: () => stored, setItem() {} },
    });
    assert.equal(element("html").style.fontSize, `${expected}px`);
    assert.equal(element("fontSizeRange").value, String(expected));
    assert.equal(element("fontSizeInput").value, String(expected));
}
vm.runInNewContext(fontScript, { ...sandbox, $: element,
    localStorage: { getItem() { throw new Error("blocked"); }, setItem() { throw new Error("blocked"); } },
});
assert.equal(element("html").style.fontSize, "16px");
vm.createContext(sandbox);
vm.runInContext(script, sandbox);
const run = code => vm.runInContext(code, sandbox);
run("const realRenderAll = renderAll; const realUpdateStudioMeta = updateStudioMeta; renderAll = () => {}; updateStudioMeta = () => {};");
run("const realScheduleAutoSave = scheduleAutoSave; const realFlushAutoSave = flushAutoSave; scheduleAutoSave = () => {}; flushAutoSave = async () => true;");
assert.equal(run("DEFAULT_FONT_SIZE"), 16);
assert.equal(element("html").style.fontSize, "16px");

async function checks() {
    for (const [value, version, gameVersion] of [["7.2", "v7.2", "7.2"], ["v7.2", "v7.2", "7.2"], [" 月之八 ", "月之八", "月之八"]]) {
        assert.equal(run(`normalizeVersion(${JSON.stringify(value)}).version`), version);
        assert.equal(run(`normalizeVersion(${JSON.stringify(value)}).game_version`), gameVersion);
    }
    run(`state.version = 'v7.2'; state.batch = { workflow_state: {}, characters: [], actions: [], patches: [{ id: 'action:1:cost', accepted: false }],
        token_candidates: ['a','b','c','d','e'].map(name => ({ 'zh-HANS': name, decision: 'pending' })) };
        state.reviewHints = null; renderAiEntry();`);
    assert.equal(element("hintsBanner").classList.contains("hidden"), true);
    run(`state.reviewHints = { summary_items: [{level:'ok',text:'Verified'}, {level:'warn',text:'Review risk'}], token_decisions: [
        { name: 'a', decision: 'include', reason: 'Hand' }, { name: 'b', decision: 'ignore_non_hand', reason: 'Board' },
        ...['c','d','e'].map(name => ({ name, decision: 'defer_variant', group: 'Variants', reason: 'Duplicate' }))
    ], patch_decisions: [{ id: 'action:1:cost', accepted: true, reason: 'Balance' }], alerts: [{ id: 'risk', text: 'Check crop' }] };
    switchStage(2); renderAiEntry();`);
    assert.equal(run("state.s2Mode"), "ai");
    assert.equal(run("state.batch.hints_review.visited_ai_view"), true);
    assert.match(element("hintsBanner").innerHTML, /AI 核对要点[\s\S]*前往核对[\s\S]*dot-ok[\s\S]*dot-warn/);
    assert.match(element("s2NavList").innerHTML, /ai-nav pending/);
    assert.match(element("s2CenterBody").innerHTML, /整组采纳/);
    assert.match(element("s2CenterBody").innerHTML, /⚠ 风险提醒<\/strong><span class="count-badge">1/);
    assert.doesNotMatch(run("hintRow(hintItems()[6], 6)"), /class="spacer"/);
    assert.match(run("hintRow(hintItems()[6], 6)"), /alert-ack-btn[\s\S]*width="12" height="12"[\s\S]*已知晓/);
    assert.doesNotMatch(run("hintRow(hintItems()[0], 0)"), /class="spacer"/);
    assert.match(run("hintRow(hintItems()[0], 0, true)"), /class="spacer"/);
    assert.match(run("hintRow({...hintItems()[0], reason:''}, 0)"), /class="spacer"/);
    assert.match(element("s2CenterBody").innerHTML, /group-action-btn accept"\s+onclick="acceptHintGroup/);
    assert.match(element("s2CenterBody").innerHTML, /group-action-btn reject"\s+onclick="rejectHintGroup/);
    assert.match(element("s2CenterBody").innerHTML, /viewBox="0 0 16 16"/);
    assert.match(element("s2CenterBody").innerHTML, /icon-btn reject/);
    assert.doesNotMatch(element("s2CenterBody").innerHTML, /<details/);
    run("showOverview(); switchStage(1); switchStage(2)");
    assert.equal(run("state.s2Mode"), "overview");
    run("acceptHint(0); rejectHint(1); acceptHintGroup([2,3,4])");
    assert.equal(run("state.batch.token_candidates[0].decision"), "include");
    assert.equal(run("hintStatus(hintItems()[0])"), "accepted");
    assert.equal(run("state.batch.token_candidates[1].decision"), "pending");
    assert.equal(run("hintStatus(hintItems()[1])"), "rejected");
    assert.equal(run("state.batch.token_candidates[4].decision"), "defer_variant");
    run("undoDraftEdit()");
    assert.equal(run("state.batch.token_candidates[4].decision"), "pending");
    assert.equal(run("hintStatus(hintItems()[4])"), "pending");
    run("acceptHintGroup([2,3,4])");
    assert.equal(run("unresolvedHints().length"), 2);
    run("acceptAllHints()");
    assert.equal(run("unresolvedHints().length"), 0);
    assert.equal(run("state.batch.patches[0].accepted"), true);
    assert.equal(run("state.batch.hints_review.acked_alerts['alert:risk']"), true);
    assert.equal(run("state.batch.hints_review.items"), undefined);
    run("renderAiOverview()");
    const resolvedGroups = element("s2CenterBody").innerHTML.match(/<button class="group-action-btn[^>]*>/g);
    assert.ok(resolvedGroups.length > 0);
    assert.ok(resolvedGroups.every(button => button.includes("disabled")));
    assert.match(run("hintRow(hintItems()[6], 6)"), /alert-ack-btn selected" aria-pressed="true"/);
    assert.match(element("s2NavList").innerHTML, /ai-nav resolved/);
    run("rejectHint(1); acceptHint(0)");
    assert.equal(run("hintStatus(hintItems()[1])"), "pending");
    assert.equal(run("hintStatus(hintItems()[0])"), "pending");
    run("setTokenDecision(0, 'defer_variant'); acceptAllHints()");
    assert.equal(run("hintStatus(hintItems()[0])"), "overridden");
    assert.equal(run("state.batch.token_candidates[0].decision"), "defer_variant");
    run("setTokenDecision(0, 'include')");
    assert.equal(run("hintStatus(hintItems()[0])"), "accepted");
    run("togglePatch(0, false)");
    assert.equal(run("hintStatus(hintItems()[5])"), "overridden");
    run("acceptAllHints()");
    assert.equal(run("state.batch.patches[0].accepted"), false);
    run("setAllPatches(true)");
    assert.equal(run("hintStatus(hintItems()[5])"), "accepted");
    run("ackAlert(6)");
    assert.equal(run("hintStatus(hintItems()[6])"), "pending");
    run("undoDraftEdit()");
    assert.equal(run("hintStatus(hintItems()[6])"), "acknowledged");
    run("selectItem('patches', 0)");
    assert.match(element("s2CenterBody").innerHTML, /建议应用/);
    run("selectItem('token_candidates', 0)");
    assert.match(element("s2CenterBody").innerHTML, /AI 建议[\s\S]*icon-btn accept[\s\S]*icon-btn reject/);
    run(`state.batch.hints_review = {items:{'patch:action:1:cost:true':'accepted','alert:risk':'acknowledged'}, auto_opened:true};
        state.batch = JSON.parse(JSON.stringify(state.batch)); visitedAiVersions.clear(); switchStage(2)`);
    assert.equal(run("state.s2Mode"), "detail");
    assert.equal(run("hintStatus(hintItems()[5])"), "accepted");
    run("rejectHint(5); acceptHint(5); undoDraftEdit()");
    assert.equal(run("hintStatus(hintItems()[5])"), "rejected");
    run("acceptHint(5); acceptHint(5)");
    assert.equal(run("hintStatus(hintItems()[5])"), "pending");
    run("state.reviewHints.patch_decisions[0].accepted = false; state.batch.patches[0].accepted = false");
    assert.equal(run("hintStatus(hintItems()[5])"), "pending");
    run("togglePatch(0, false)");
    assert.equal(run("hintStatus(hintItems()[5])"), "accepted");
    run("showOverview()");
    assert.match(element("s2NavList").innerHTML, /^<div[^>]+nav-overview[^>]*>[\s\S]*AI 核对建议[\s\S]*牌表总览/);
    assert.equal(element("s2PreviewPane").classList.contains("hidden"), false);
    assert.equal(element("s2PreviewPane").classList.contains("overview-deck"), true);
    run("showAiOverview()");
    assert.equal(element("s2PreviewPane").classList.contains("hidden"), true);
    run("selectItem('token_candidates', 0)");
    assert.equal(element("s2PreviewPane").classList.contains("hidden"), false);
    assert.equal(element("s2PreviewPane").classList.contains("overview-deck"), false);
    run(`state.reviewHints = { summary: 'Legacy', recommended_token_decisions: { a: 'defer_variant', missing: 'include' }, notes: ['Real risk'] };`);
    assert.equal(run("hintItems().length"), 2);
    run("rejectHint(0); ackAlert(1)");
    assert.equal(run("unresolvedHints().length"), 0);
    assert.equal(run("state.batch.token_candidates[0].decision"), "include");
    run(`state.reviewHints = {summary:'Bulk', token_decisions: ['a','b','c','d','e'].map(name => ({name,decision:'defer_variant',group:'Bulk',reason:'Same'}))};
        state.batch.token_candidates.forEach(row => row.decision = 'pending'); state.batch.hints_review = {}; showAiOverview()`);
    assert.match(element("s2CenterBody").innerHTML, /展开全部 5 项/);
    assert.match(element("s2CenterBody").innerHTML, /class="group-action-btn reject"[^>]*onclick="rejectHintGroup[^>]*><svg[^>]*><path d="M4 4l8 8M12 4l-8 8"\/><\/svg>整组拒绝/);
    assert.equal((element("s2CenterBody").innerHTML.match(/class="hint-row/g) || []).length, 0);
    run("toggleAiGroup('token%3ABulk%3Adefer_variant'); acceptHint(0)");
    assert.match(element("s2CenterBody").innerHTML, /收起/);
    assert.equal((element("s2CenterBody").innerHTML.match(/class="hint-row/g) || []).length, 5);
    run("rejectHintGroup([1,2,3,4]); acceptAllHints()");
    assert.equal(run("state.batch.token_candidates[1].decision"), "pending");
    run(`state.reviewHints.token_decisions[1].reason = 'Different'; state.expandedAiGroups = {}; renderAiOverview()`);
    assert.doesNotMatch(element("s2CenterBody").innerHTML, /展开全部/);
    run(`const savedHints = state.reviewHints, savedPatches = state.batch.patches;
        state.batch.patches = Array.from({length:4}, (_,i) => ({id:'p'+i,accepted:false}));
        state.reviewHints = {summary:'Patch review',patch_decisions:state.batch.patches.map(row => ({id:row.id,accepted:false,reason:'Same'}))};
        renderAiOverview()`);
    assert.match(element("s2CenterBody").innerHTML, /前往旧卡变动表[\s\S]*展开全部 4 项/);
    run("toggleAiGroup('patch%3Afalse'); acceptHintGroup([0,1,2,3])");
    assert.match(element("s2CenterBody").innerHTML, /收起/);
    assert.equal(run("unresolvedHints().length"), 0);
    run("setAllPatches(true); acceptAllHints()");
    assert.equal(run("state.batch.patches.every(row => row.accepted)"), true);
    assert.equal(run("hintStatus(hintItems()[0])"), "overridden");
    run("state.reviewHints = savedHints; state.batch.patches = savedPatches");
    run(`state.batch.characters = [{'zh-HANS':'Character',card_details:{hp:10,energy:2,tags:['Wind'],story_title:'Story',story_detail:'Lore',skills:[{tag:'Normal',name:'Hit',description:'Deal 2 damage.\\nThen draw.'}]}}];
        state.batch.actions = [{type:'Event',snapshot_tier:1,effect_summary:'Legacy effect'}];
        state.batch.token_candidates[0].description = 'Token effect'; selectItem('characters',0)`);
    assert.match(element("s2CenterBody").innerHTML, /卡牌描述参考（Yatta）[\s\S]*HP 10[\s\S]*Hit[\s\S]*Deal 2 damage/);
    assert.match(element("s2NavList").innerHTML, /新行动卡/);
    assert.doesNotMatch(element("s2NavList").innerHTML, /规则卡|待裁剪视觉卡|<details/);
    run("selectItem('actions',0)");
    assert.match(element("s2CenterBody").innerHTML, /费用、类型与归属[\s\S]*卡牌描述参考（Yatta）[\s\S]*Legacy effect/);
    run("selectItem('token_candidates',0)");
    assert.match(element("s2CenterBody").innerHTML, /费用、类型与归属[\s\S]*母卡与词条效果参考[\s\S]*Token effect/);

    run(`state.meta = { snapshot_rules: ${process.argv[3]} };`);
    for (const [type, top] of Object.entries(JSON.parse(process.argv[3]).defaults)) {
        run(`state.batch.actions = [{ type: ${JSON.stringify(type)}, snapshot_top: 333, card_image_health: { ok: true } }]; resetSnapshot('actions', 0)`);
        assert.equal(run("state.batch.actions[0].snapshot_top"), top);
    }
    assert.equal(run("snapshotDefault({type:'Resonance', 'zh-HANS':'风与自由'})"), 70);
    assert.equal(run("snapshotDefault({type:'Resonance', 'zh-HANS':'元素共鸣：交织之风'})"), 250);
    assert.equal(run("snapshotDefault({type:'Resonance', 'zh-HANS':'元素共鸣：迅捷之风'})"), 165);
    run("renderCardCropPreview(state.batch.actions[0], 'actions', 0)");
    assert.equal(run("lumiRowBgPosition(150, false)"), "-3.52px -44.00px");
    assert.equal(run("lumiRowBgPosition(150, true)"), "-3.04px -38.00px");
    assert.match(element("s2PreviewBody").innerHTML, /btnResetSnap[^>]+title="恢复默认"[^>]+aria-label="恢复默认"[^>]+disabled[^>]*>↺<\/button>/);
    assert.match(element("s2PreviewBody").innerHTML, /class="input-group"[\s\S]*id="previewSnapNum"/);
    assert.match(element("s2PreviewBody").innerHTML, /class="preset-seg"/);
    assert.equal((element("s2PreviewBody").innerHTML.match(/data-top=/g) || []).length, 6);
    const presetButtons = [70, 120, 165, 180, 200, 250].map(top => {
        const button = element(`preset-${top}`);
        button.dataset.top = String(top);
        return button;
    });
    queryResults.set(".preset-seg button", presetButtons);
    run("liveSnapChange('actions', 0, 200)");
    assert.equal(element("previewSnapNum").value, 200);
    assert.equal(presetButtons[4].classList.contains("active"), true);
    assert.equal(presetButtons[4].attributes["aria-pressed"], "true");
    run("liveSnapChange('actions', 0, 201)");
    assert.equal(presetButtons.some(button => button.classList.contains("active")), false);
    queryResults.delete(".preset-seg button");
    const healthy = run("imageFrame({ icon_name: 'a', card_image_health: { ok:true, width:420, height:720 }, image_urls: { obc_card:'url' } }, 'actions', 0, 'card', true)");
    assert.match(healthy, /crop-stage/);
    assert.match(healthy, /换图/);
    assert.doesNotMatch(healthy, /420×720|pill ok|missing-image|<details|<summary|class="dropzone"/);
    assert.match(healthy, /image-replace[^>]+aria-expanded="false"/);
    assert.match(healthy, /image-popover hidden/);
    assert.match(healthy, /从 OBC 获取/);
    assert.match(healthy, /class="image-upload"[^>]+data-stem="a"[^>]*>上传本地 PNG/);
    assert.doesNotMatch(healthy, /从 Yatta 获取/);
    run("renderCharacterPreview({ card_image_health:{ok:true}, avatar_image_health:{ok:true} }, 0)");
    assert.match(element("s2PreviewBody").innerHTML, /character-showcase/);
    assert.equal((element("s2PreviewBody").innerHTML.match(/class="image-replace"/g) || []).length, 2);
    const menu = element("test-image-menu");
    const menu2 = element("other-image-menu");
    const trigger = element("test-image-trigger");
    queryResults.set(".image-popover", [menu, menu2]);
    queryResults.set(".image-replace", [trigger]);
    menu.classList.add("hidden");
    menu2.classList.add("hidden");
    run("toggleImageMenu('test-image-menu', $('test-image-trigger'))");
    assert.equal(menu.classList.contains("hidden"), false);
    assert.equal(trigger.attributes["aria-expanded"], "true");
    for (const fn of documentEvents.click) fn({ target:{ closest: () => menu } });
    assert.equal(menu.classList.contains("hidden"), false);
    for (const fn of documentEvents.click) fn({ target:{ closest: () => null } });
    assert.equal(menu.classList.contains("hidden"), true);
    assert.equal(trigger.attributes["aria-expanded"], "false");
    run("toggleImageMenu('test-image-menu', $('test-image-trigger'))");
    for (const fn of documentEvents.keydown) fn({ key:"Escape" });
    assert.equal(menu.classList.contains("hidden"), true);
    run("toggleImageMenu('test-image-menu', $('test-image-trigger')); toggleImageMenu('test-image-menu', $('test-image-trigger'))");
    assert.equal(menu.classList.contains("hidden"), true);
    run("toggleImageMenu('test-image-menu', $('test-image-trigger')); toggleImageMenu('other-image-menu', $('test-image-trigger'))");
    assert.equal(menu.classList.contains("hidden"), true);
    assert.equal(menu2.classList.contains("hidden"), false);
    const upload = element("image-upload");
    queryResults.set(".dropzone[data-stem], .image-upload[data-stem]", [upload]);
    let picker;
    let pickerOpened = false;
    sandbox.document.createElement = tag => {
        assert.equal(tag, "input");
        picker = { click() { pickerOpened = true; } };
        return picker;
    };
    run("wireDropzones()");
    upload.events.click();
    assert.equal(pickerOpened, true);
    assert.equal(picker.type, "file");
    assert.equal(picker.accept, "image/png");
    assert.equal(menu2.classList.contains("hidden"), true);
    queryResults.clear();
    assert.match(run("imageFrame({ card_image_health: { ok:false, error:'Bad PNG' } }, 'actions', 0, 'card', true)"), /missing-image dropzone[\s\S]*Bad PNG/);
    assert.match(run("imageFrame({}, 'characters', 0, 'avatar')"), /avatar-frame/);
    assert.match(run("imageFrame({}, 'characters', 0, 'card')"), /card-frame/);
    assert.match(run("imageFrame({ card_image_health:{ok:true,status:'warn',warnings:['Alpha']} }, 'actions', 0, 'card', true)"), /alert warn[\s\S]*Alpha/);
    run("state.reviewHints = null; renderAiEntry()");
    assert.equal(element("hintsBanner").classList.contains("hidden"), true);
    run("state.s2Mode = 'ai'; renderStage2()");
    assert.doesNotMatch(element("s2NavList").innerHTML, /ai-nav|AI/);
    assert.equal(run("state.s2Mode"), "detail");
    assert.equal(element("s2PreviewPane").classList.contains("hidden"), false);
    run("state.reviewHints = null; state.batch.actions[0].snapshot_top = 333; state.batch.announcement = { title:'old' }; state.batch.sources_status = {}; state.dirty = true");
    const editedBatch = run("state.batch");
    sandbox.fetch = async url => ({ ok:true, status:200, json: async () => ({ ok:true,
        batch:{ announcement:{ title:'new', post_id:'123456', tcg_excerpts:[] }, sources_status:{ miyoushe:{ok:true} }, actions:[{snapshot_top:0}] }, warning:'No TCG' }) });
    element("announcementInput").value = "123456";
    await element("btnRefetchAnn").events.click();
    assert.equal(run("state.batch"), editedBatch);
    assert.equal(run("state.batch.actions[0].snapshot_top"), 333);
    assert.equal(run("state.batch.announcement.title"), "new");
    assert.equal(run("state.dirty"), true);
    assert.match(element("announcementNotice").className, /warn/);
    const beforeDecode = run("JSON.stringify(state.batch)");
    element("shareCodesInput").value = "bad-code";
    sandbox.fetch = async () => ({ ok:true, status:200, json: async () => ({ ok:false, analysis:{ errors:['invalid'] } }) });
    await run("submitShareCodeInput()");
    assert.equal(run("JSON.stringify(state.batch)"), beforeDecode);
    assert.match(element("s2PreviewBody").innerHTML, /overview-right-diag[\s\S]*invalid/);
    element("shareCodesInput").value = "good-code";
    sandbox.fetch = async () => ({ ok:true, status:200, json: async () => ({ ok:true, analysis:{ errors:[], new_char_sids:[], new_action_sids:[99] } }) });
    await run("submitShareCodeInput()");
    assert.equal(run("state.batch.actions[0].share_id"), "99");
    assert.equal(run("state.batch.actions[0].snapshot_top"), 333);
    run("mergeImageResult({ actions:[{ icon_name: state.batch.actions[0].icon_name, snapshot_top:0, card_image_health:{ok:false} }] })");
    assert.equal(run("state.batch.actions[0].snapshot_top"), 333);
    function assertFont(size) {
        assert.equal(element("html").style.fontSize, `${size}px`);
        assert.equal(element("fontSizeRange").value, String(size));
        assert.equal(element("fontSizeInput").value, String(size));
        assert.equal(storage.get("lumitracker.card_studio.fontSize"), String(size));
    }
    for (const [value, expected] of [[15, 15], [15.5, 15.5], [16.2, 16.2], [15.25, 15.3],
        [12, 12], [20, 20], [-3, 12], [99, 20], ["", 16], ["invalid", 16], [null, 16]]) {
        run(`applyFontSize(${JSON.stringify(value)})`);
        assertFont(expected);
    }
    run("applyFontSize(NaN)");
    assertFont(16);
    const range = element("fontSizeRange");
    for (let size = 12; size <= 20; size += 0.5) {
        range.value = String(size);
        range.events.input({ target: range });
        assertFont(size);
    }
    const number = element("fontSizeInput");
    for (const value of ["1", "15", "15.2", "15.25"]) {
        number.value = value;
        number.events.input({ target: number });
        assert.equal(number.value, value);
    }
    assert.equal(element("html").style.fontSize, "15.3px");
    assert.equal(range.value, "15.3");
    assert.equal(range.step, "0.1");
    number.events.change({ target: number });
    assertFont(15.3);
    range.value = "15.4";
    range.events.input({ target: range });
    assertFont(15.5);
    assert.equal(range.step, "0.5");
    for (const [value, expected] of [["99", 20], ["1", 12], ["", 16], ["bad", 16]]) {
        number.value = value;
        number.events.change({ target: number });
        assertFont(expected);
    }
    run("applyFontSize(19.5)");
    element("btnResetFontSize").events.click();
    assertFont(16);

    const calls = [];
    sandbox.fetch = async url => {
        calls.push(url);
        return { ok: true, status: 200, json: async () => ({
            ok: true, app: "lumitracker-card-studio", pid: 2, started_at: "new", worktree_name: "fixture",
            batches: [], batch: { fromDisk: true },
        }) };
    };
    run("state.online = false; state.serverIdentity = '1:old'; state.activeJob = { timer: 1 }; state.version = 'v7.9';");
    const dirtyBatch = run("state.batch");
    await run("checkHeartbeat()");
    assert.equal(run("state.batch"), dirtyBatch);
    assert.ok(calls.includes("/api/ping"));
    assert.ok(calls.includes("/api/logs?since=0"));
    assert.equal(calls.includes("/api/state"), false);
    assert.equal(run("state.activeJob"), null);
    assert.match(element("logBarBody").innerHTML, /log-warn[\s\S]*后台服务已重启/);
    assert.match(element("toast").textContent, /自动保存/);
    calls.length = 0;
    run("state.dirty = false; state.pendingSave = false; state.online = false;");
    await run("checkHeartbeat()");
    assert.ok(calls.includes("/api/state"));
    assert.ok(calls.includes("/api/batch/v7.9"));
    assert.equal(run("state.batch.fromDisk"), true);

    sandbox.fetch = async () => { throw new Error("offline"); };
    await run("api('/api/state')");
    assert.equal(run("state.online"), false);
    assert.equal(element("disconnectBanner").classList.contains("hidden"), false);
    sandbox.fetch = async () => ({ ok: false, status: 404, json: async () => ({ ok: false }) });
    run("startJobPolling('missing')");
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(run("state.activeJob"), null);

    let resolveFetch;
    sandbox.fetch = () => new Promise(resolve => { resolveFetch = resolve; });
    run("state.dirty = false;");
    const loading = run("loadBatchByVersion('v7.9', false, true)");
    run("state.dirty = true; state.batch = { unsaved: true };");
    resolveFetch({ ok: true, status: 200, json: async () => ({ ok: true, batch: { fromDisk: true } }) });
    await loading;
    assert.equal(run("state.batch.unsaved"), true);
    detailFieldChecks();
    costAndLabelChecks();
    await shareOrderChecks();
    await architectureChecks();
    tokenOrderChecks();
    await rehearsalPolishChecks();
    await appOnlyChecks();
    console.log("Frontend state checks passed: logs, autosave, undo, fluid crop, four stages, recommendations and reconnect.");
}

function detailFieldChecks() {
    run(`state.reviewHints = null; state.s2Mode = 'detail'; state.batch = {
        workflow_state:{}, characters:[{'zh-HANS':'Character',share_id:'638',element:'Anemo'}],
        actions:[{'zh-HANS':'Action',share_id:'637',type:'Event',snapshot_top:250,cost:'1'}],
        token_candidates:[{'zh-HANS':'Token',decision:'pending'}]};
        selectItem('actions',0); resetUndo();
        const fieldSaves = []; scheduleAutoSave = immediate => fieldSaves.push(immediate);`);
    const center = element("s2CenterBody"), preview = element("s2PreviewBody");
    const form = center.innerHTML, originalPreview = preview.innerHTML;
    let centerWrites = 0, previewWrites = 0;
    Object.defineProperty(center, "innerHTML", { configurable:true, get:() => form, set:() => centerWrites++ });
    Object.defineProperty(preview, "innerHTML", { configurable:true, get:() => originalPreview, set:() => previewWrites++ });
    run("editField('actions',0,'share_id','636',true)");
    assert.match(element("s2NavList").innerHTML, /#636/);
    assert.match(element("liveLumiRowWrap").innerHTML, /#636/);
    run("editField('actions',0,'zh-HANS','New name',true); editField('actions',0,'element','Pyro',true)");
    assert.match(element("s2NavList").innerHTML, /New name/);
    assert.match(element("s2CenterTitle").textContent, /New name/);
    assert.match(element("liveLumiRowWrap").innerHTML, /New name/);
    assert.equal(centerWrites, 0);
    assert.equal(previewWrites, 0);
    assert.equal(run("fieldSaves.length"), 3);
    assert.equal(run("fieldSaves.every(Boolean)"), true);
    assert.equal(run("state.undoStack.length"), 3);
    Object.defineProperty(center, "innerHTML", { configurable:true, writable:true, value:form });
    Object.defineProperty(preview, "innerHTML", { configurable:true, writable:true, value:originalPreview });
    run("editField('actions',0,'type','Talent',true)");
    assert.match(element("s2NavList").innerHTML, /天赋/);
    assert.match(center.innerHTML, /character_share_id[^>]*"\s*>/);
    assert.doesNotMatch(center.innerHTML, /character_share_id[^>]*disabled/);
    for (const group of ["characters", "actions", "token_candidates"]) {
        run(`selectItem('${group}',0)`);
        const fields = [...center.innerHTML.matchAll(/<input[^>]+>/g)];
        assert.equal(fields.length, group === "characters" ? 7 : group === "actions" ? 5 : 4);
        for (const [input] of fields) {
            assert.match(input, /onchange="editField\([^"\n]+this.value,true\)"/);
            assert.match(input, /onkeydown="handleFieldKeydown\(event,this,/);
            assert.doesNotMatch(input, /oninput=/);
        }
        assert.doesNotMatch(center.innerHTML, /分享编号|分享 ID/);
        if (group !== "token_candidates") assert.match(center.innerHTML, /<label>share_id<\/label>/);
    }
    run("selectItem('actions',0)");
    const input = { value:"", blur() { this.blurs = (this.blurs || 0) + 1; run(`editField('actions',0,'share_id',${JSON.stringify(this.value)},true)`); } };
    let prevented = 0;
    const key = (name, composing = false) => sandbox.handleFieldKeydown({key:name,isComposing:composing,preventDefault:() => prevented++}, input, "actions", 0, "share_id");
    const savesBefore = run("fieldSaves.length");
    key("Escape");
    assert.equal(input.value, "636");
    assert.equal(run("fieldSaves.length"), savesBefore);
    input.value = "635";
    key("Enter", true);
    assert.equal(input.blurs, 1);
    assert.equal(run("state.batch.actions[0].share_id"), "636");
    key("Enter");
    assert.equal(input.blurs, 2);
    assert.equal(prevented, 2);
    assert.equal(run("state.batch.actions[0].share_id"), "635");
    assert.equal(run("fieldSaves.length"), savesBefore + 1);
    const cropInput = preview.innerHTML.match(/<input id="previewSnapNum"[^>]*>/)[0];
    assert.match(cropInput, /oninput="liveSnapChange/);
    const cropKeydown = cropInput.match(/onkeydown="([^"]+)"/)[1];
    vm.runInContext(`(function(event){${cropKeydown}}).call({blur(){}},{key:'Enter',preventDefault(){}})`, sandbox);
    assert.equal(run("fieldSaves.at(-1)"), true);
    element("changelogInput").events.input({target:{value:"Line one\nLine two"}});
    assert.equal(run("state.batch.changelog_draft"), "Line one\nLine two");
    assert.equal(run("fieldSaves.at(-1)"), false);
    run("scheduleAutoSave = () => {};");
}

function costAndLabelChecks() {
    const metadata = JSON.parse(process.argv[4]);
    run("state.meta = null");
    for (const [key, label] of Object.entries(metadata.element_labels)) {
        assert.equal(run(`elementLabel('${key}')`), label);
        assert.equal(run(`elementLabel('${key}', true)`), `${label} (${key})`);
    }
    for (const [key, label] of Object.entries(metadata.type_labels)) {
        assert.equal(run(`typeLabel('${key}')`), label);
        assert.equal(run(`typeLabel('${key}', true)`), `${label} (${key})`);
    }
    assert.equal(run("typeLabel('Legacy', true)"), "Legacy");
    assert.equal(run("elementLabel('Legacy')"), "Legacy");
    assert.equal(run("typeLabel('constructor')"), "constructor");
    assert.equal(run("elementLabel('__proto__', true)"), "__proto__");
    run("state.meta = {element_labels:{Anemo:'Override'},type_labels:{Talent:'Override'}}");
    assert.equal(run("elementLabel('Anemo', true)"), "Override (Anemo)");
    assert.equal(run("typeLabel('Talent')"), "Override");
    run(`state.meta = ${JSON.stringify(metadata)}; state.reviewHints = null;
        state.batch = {workflow_state:{},characters:[{'zh-HANS':'Character',element:'Anemo',share_id:'630'}],
        actions:[{'zh-HANS':'Action',element:'Pyro',cost:'2',type:'Talent',share_id:'631',snapshot_top:250},
                 {'zh-HANS':'Variant',element:'Any',cost:'-1',type:'Transfiguration',share_id:'637',snapshot_top:180}],
        token_candidates:[{'zh-HANS':'Token',element:'Same',type:'Token',cost:'0',decision:'pending'}]};
        selectItem('characters',0); resetUndo();`);
    const nav = element("s2NavList").innerHTML;
    assert.match(nav, /风 · #630/);
    assert.match(nav, /天赋 · top=250 · #631/);
    assert.match(nav, /元素幻变 · top=180 · #637/);
    assert.doesNotMatch(nav, /Anemo|Talent|Transfiguration/);
    const select = field => element("s2CenterBody").innerHTML.match(new RegExp(`<select[^>]*'${field}'[^>]*>([\\s\\S]*?)<\\/select>`))[1];
    const values = options => [...options.matchAll(/<option value="([^"]*)"/g)].map(match => match[1]);
    assert.deepEqual(values(select("element")), metadata.character_element_options);
    assert.match(select("element"), /value="Anemo" selected>风 \(Anemo\)/);
    assert.doesNotMatch(select("element"), /Same|Any/);
    run("state.batch.characters[0].element = 'Legacy'; renderSelectedDetail()");
    assert.match(select("element"), /value="Legacy" selected>Legacy/);
    run("state.batch.characters[0].element = 'Anemo'; showOverview()");
    assert.match(element("s2CenterBody").innerHTML, /title="Character · 风"/);
    for (const group of ["actions", "token_candidates"]) {
        run(`selectItem('${group}',0)`);
        assert.deepEqual(values(select("element")), metadata.element_options);
        assert.deepEqual(values(select("type")), metadata.type_options);
        for (const [key, label] of Object.entries(metadata.type_labels)) assert.ok(select("type").includes(`${label} (${key})`));
        for (const [key, label] of Object.entries(metadata.element_labels)) assert.ok(select("element").includes(`${label} (${key})`));
    }
    run("selectItem('actions',0)");
    const combo = element("s2CenterBody").innerHTML;
    assert.match(combo, /class="cost-combo"/);
    assert.match(combo, /aria-expanded="false"[^>]*aria-label="选择常用费用"/);
    assert.deepEqual([...combo.matchAll(/data-cost="([^"]+)"/g)].map(match => match[1]), ['0','1','2','3','4','5','1,2','1,1','-1']);
    assert.match(combo, /data-cost="2" class="active"/);
    assert.match(combo, /<hr \/>[\s\S]*1 元素 \+ 2 任意[\s\S]*1 元素 \+ 1 任意[\s\S]*动态费用/);
    const menu = element("costPopover"), input = element("costInput");
    input.value = "2";
    const buttons = ['0','1','2','3','4','5','1,2','1,1','-1'].map(cost => {
        const button = element(`cost-${cost}`); button.dataset.cost = cost; return button;
    });
    queryResults.set("#costPopover [data-cost]", buttons);
    menu.classList.add("hidden");
    run("toggleCostPopover()");
    assert.equal(menu.classList.contains("hidden"), false);
    assert.equal(element("btnCostOptions").attributes["aria-expanded"], "true");
    assert.equal(buttons.filter(button => button.classList.contains("active")).length, 1);
    assert.equal(buttons[2].classList.contains("active"), true);
    for (const fn of documentEvents.click) fn({target:{closest: selector => selector === ".cost-combo" ? menu : null}});
    assert.equal(menu.classList.contains("hidden"), false);
    for (const fn of documentEvents.click) fn({target:{closest: () => null}});
    assert.equal(menu.classList.contains("hidden"), true);
    run("toggleCostPopover(); toggleCostPopover()");
    assert.equal(menu.classList.contains("hidden"), true);
    run("toggleCostPopover()");
    for (const fn of documentEvents.keydown) fn({key:"Escape"});
    assert.equal(menu.classList.contains("hidden"), true);
    assert.equal(element("btnCostOptions").attributes["aria-expanded"], "false");
    run("const costSaves = []; scheduleAutoSave = immediate => costSaves.push(immediate); toggleCostPopover(); chooseCost('actions',0,'1,2')");
    assert.equal(input.value, "1,2");
    assert.equal(run("state.batch.actions[0].cost"), "1,2");
    assert.equal(run("costSaves.length"), 1);
    assert.equal(run("costSaves[0]"), true);
    assert.equal(run("state.undoStack.length"), 1);
    assert.match(element("liveLumiRowWrap").innerHTML, /PyroAttack.png[\s\S]*<span>3<\/span>/);
    assert.equal(menu.classList.contains("hidden"), true);
    run("toggleCostPopover()");
    assert.equal(buttons[6].attributes["aria-pressed"], "true");
    run("closeCostPopover()");
    const originalForm = element("s2CenterBody").innerHTML;
    input.blur = () => run(`editField('actions',0,'cost',${JSON.stringify(input.value)},true)`);
    input.value = '2,1';
    assert.equal(run("state.batch.actions[0].cost"), "1,2");
    sandbox.handleFieldKeydown({key:'Enter',preventDefault(){}}, input, 'actions', 0, 'cost');
    assert.equal(run("state.batch.actions[0].cost"), "2,1");
    assert.equal(element("s2CenterBody").innerHTML, originalForm);
    input.value = '123';
    sandbox.handleFieldKeydown({key:'Escape',preventDefault(){}}, input, 'actions', 0, 'cost');
    assert.equal(input.value, '2,1');
    assert.equal(run("costSaves.length"), 2);
    run("undoDraftEdit()");
    assert.equal(run("state.batch.actions[0].cost"), "1,2");
    for (const element of metadata.character_element_options) {
        assert.equal(run(`costIconUrl('${element}', '1,2')`), `/assets/costs/${element}Attack.png`);
        assert.equal(run(`costIconUrl('${element}', '2')`), `/assets/costs/${element}.png`);
    }
    for (const element of ['Same','Any','Legacy']) assert.equal(run(`costIconUrl('${element}', '1,2')`), `/assets/costs/${element}.png`);
    run("scheduleAutoSave = () => {};");
    queryResults.delete("#costPopover [data-cost]");
}

async function shareOrderChecks() {
    const deckOneOnly = {
        ordered_new_char_sids:[639,638], ordered_new_action_sids:[637,636],
        new_char_sids:[638,639], new_action_sids:[636,637], errors:[], warnings:[], order_conflicts:[],
        decoded_decks:[
            {index:0, code:'code-one', characters:[{share_id:639,kind:'new'}, {share_id:608,kind:'known',known_name:'杜林',internal_id:142,element:'Pyro'}, {share_id:638,kind:'new'}],
                actions:[{share_id:637,kind:'new'}, {share_id:61,kind:'known',known_name:'派蒙',count:2,internal_id:10,element:'Same',cost:'3',type:'Companion'}, {share_id:636,kind:'placeholder'}]},
        ],
    };
    const analysis = {
        ordered_new_char_sids:[639,638,640], ordered_new_action_sids:[637,636,635,641],
        new_char_sids:[638,639,640], new_action_sids:[635,636,637,641], errors:[], warnings:[], order_conflicts:[],
        decoded_decks:[
            {index:0, code:'code-one', characters:[{share_id:639,kind:'new'}, {share_id:608,kind:'known',known_name:'杜林',internal_id:142,element:'Pyro'}, {share_id:638,kind:'new'}],
                actions:[{share_id:637,kind:'new'}, {share_id:61,kind:'known',known_name:'派蒙',count:2,internal_id:10,element:'Same',cost:'3',type:'Companion'}, {share_id:636,kind:'placeholder'}]},
            {index:1, code:'code-two', characters:[{share_id:638,kind:'new'}, {share_id:640,kind:'new'}],
                actions:[{share_id:637,kind:'new'}, {share_id:635,kind:'new'}, {share_id:641,kind:'new'}]},
        ],
    };
    const copied = [];
    sandbox.navigator = { clipboard: { writeText: async text => { copied.push(text); } } };
    let nextDecodeAnalysis = deckOneOnly;
    const saves = [];
    const decodePayloads = [];
    sandbox.fetch = async (url, options = {}) => {
        if (url.endsWith('/save')) saves.push(JSON.parse(options.body));
        if (url.endsWith('/decode-share-codes')) decodePayloads.push(JSON.parse(options.body).codes);
        return {ok:true,status:200,json:async () => url.endsWith('/decode-share-codes') ? {ok:true,analysis:nextDecodeAnalysis} : {ok:true,lines:[],next_seq:0}};
    };
    run(`const shareOldRender = renderAll; renderAll = realRenderAll;
        scheduleAutoSave = realScheduleAutoSave; flushAutoSave = realFlushAutoSave;
        state.online = true; state.pendingSave = false; state.version = 'v7.9'; state.stage = 2;
        state.reviewHints = null; state.s2Mode = 'detail'; state.batch = {
            workflow_state:{}, characters:['Char A','Char B','Char C'].map(name => ({'zh-HANS':name,element:'Anemo',avatar_name:name})),
            actions:[{type:'Food','zh-HANS':'Food',element:'Same',cost:'1',icon_name:'Food'}, {type:'Talent','zh-HANS':'Talent A',element:'Pyro',cost:'3',icon_name:'TalentA'},
                     {type:'Talent','zh-HANS':'Talent B',element:'Cryo',cost:'2',icon_name:'TalentB'}, {type:'Transfiguration','zh-HANS':'Variant',element:'Any',cost:'0',icon_name:'Variant'}],
        }; resetUndo();`);
    // Append mode: submit code-one first, then append code-two as 套牌 #2 without overwriting code-one.
    element('shareCodesInput').value = 'code-one';
    await run('submitShareCodeInput()');
    await run('flushAutoSave()');
    assert.equal(element('shareCodesInput').value, '');
    nextDecodeAnalysis = analysis;
    element('shareCodesInput').value = 'code-two';
    await run('submitShareCodeInput()');
    await run('flushAutoSave()');
    assert.equal(decodePayloads.at(-1), 'code-one\ncode-two');
    assert.equal(run('state.activeOverviewDeck'), 1);
    run('selectOverviewDeck(0)');
    const ids = group => JSON.parse(run(`JSON.stringify(state.batch.${group}.map(card => card.share_id))`));
    const body = () => element('s2CenterBody').innerHTML;
    const preview = () => element('s2PreviewBody').innerHTML;
    assert.deepEqual(ids('characters'), ['639','638','640']);
    assert.deepEqual(ids('actions'), ['641','637','636','635']);
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.batch.actions.map(card => card['zh-HANS']))")), ['Food','Talent A','Talent B','Variant']);
    assert.equal(run('state.s2Mode'), 'overview');
    assert.equal(run('state.onlyNewCards'), false);
    assert.equal(element('s2PreviewPane').classList.contains('hidden'), false);
    assert.equal(element('s2PreviewPane').classList.contains('overview-deck'), true);
    assert.equal(element('s2PreviewHeader').classList.contains('hidden'), true);
    assert.equal(run('state.batch.workflow_state.share_ids_reviewed'), true);
    assert.deepEqual(saves.at(-1).share_codes.input_codes, ['code-one','code-two']);
    // Center order: open 3-slot characters (no 角色牌 title) -> Operation Panel (single-line input + 3 buttons) -> Deck List below.
    assert.doesNotMatch(body(), /<span>角色牌<\/span>|<span>操作面板<\/span>/);
    assert.match(body(), /overview-chars-stage[\s\S]*overview-ops-card[\s\S]*overview-decks-card/);
    assert.match(body(), /套牌 #1[\s\S]*套牌 #2/);
    assert.match(body(), /class="char-slots-row"/);
    assert.match(preview(), /class="action-slots-list"/);
    assert.doesNotMatch(body() + preview(), /拖动卡牌调整槽位|新卡 \d+ · 旧卡/);
    // Plan A: drag-only (no up/down arrow buttons), outer .share-slot is NOT draggable, #sid stays outside draggable .share-card.
    assert.doesNotMatch(body() + preview(), /share-slot-controls|向前移动|向后移动/);
    assert.doesNotMatch(body() + preview(), /<div class="share-slot[^>]*draggable="true"/);
    assert.match(preview(), /data-slot-sid="637"[^>]*>\s*<span class="pill info share-slot-id">#637<\/span>\s*<div class="share-card movable" draggable="true"/);
    assert.match(body(), /data-slot-sid="639"[^>]*>\s*<div class="share-card char-avatar-card movable" draggable="true"[\s\S]*?<span class="pill info share-slot-id">#639<\/span>/);
    // Operation Panel holds highlight toggle button btnOnlyNewCards, disabled Reset, enabled Clear All, and verbatim copy button per deck.
    assert.match(body(), /id="btnOnlyNewCards"[^>]*aria-pressed="false"[^>]*>只显示新卡/);
    assert.match(body(), /id="btnResetShareOrder"[^>]*disabled/);
    assert.match(body(), /id="btnClearShareCodes"[^>]*>清空全部/);
    assert.match(body(), /onclick="event\.stopPropagation\(\);copyShareCode\(0\)"[^>]*>复制/);
    await run('copyShareCode(0)');
    await run('copyShareCode(1)');
    assert.deepEqual(copied, ['code-one', 'code-two']);
    assert.equal(element('s2CenterActions').innerHTML, '');
    // Default shows old cards in matching visual format (read-only) with real art URLs.
    assert.match(body(), /data-known-sid="608"[\s\S]*\/assets\/avatars\/142\.png[\s\S]*draggable="false"/);
    assert.match(preview(), /data-known-sid="61"[\s\S]*\/assets\/snapshots\/10\.jpg[\s\S]*派蒙[\s\S]*×2/);
    // Switching deck switches both center characters (padded to 3 fixed slots!) and right actions.
    run('selectOverviewDeck(1)');
    assert.match(body(), /data-slot-sid="640"/);
    assert.match(body(), /class="char-slot empty"/);
    assert.match(preview(), /data-slot-sid="635"[\s\S]*data-slot-sid="641"/);
    run('selectOverviewDeck(0)');
    // Toggling "只显示新卡" button highlights it and hides old ACTION cards ONLY (character 3 slots stay untouched!).
    run('toggleOnlyNewCards()');
    assert.match(body(), /id="btnOnlyNewCards"[^>]*toggle-btn active" aria-pressed="true"/);
    assert.match(body(), /data-known-sid="608"/);
    assert.doesNotMatch(preview(), /data-known-sid="61"|派蒙/);
    assert.match(preview(), /data-slot-sid="637"/);
    run('toggleOnlyNewCards()');
    assert.match(body(), /onclick="selectItem\('characters',0\)"/);
    assert.match(preview(), /onclick="selectItem\('actions',1\)"/);
    for (const group of ['characters','actions']) {
        const before = ids(group);
        const slots = JSON.parse(run(`JSON.stringify(shareSlotSids('${group}'))`));
        const initialMap = JSON.parse(run(`JSON.stringify(shareSlotMapping('${group}',shareSlotSids('${group}')))`));
        for (const target of [1, slots.length - 1]) {
            const expectedMap = [...initialMap]; expectedMap.splice(target, 0, expectedMap.shift());
            const expected = [...before]; expectedMap.forEach((index, pos) => { expected[index] = String(slots[pos]); });
            const count = saves.length;
            run(`reorderShareSlots('${group}',0,${target})`);
            await run('flushAutoSave()');
            assert.deepEqual(ids(group), expected);
            assert.equal(new Set(ids(group)).size, ids(group).length);
            assert.equal(saves.length, count + 1);
            assert.deepEqual(saves.at(-1)[group].map(card => card.share_id), expected);
            assert.doesNotMatch(body(), /id="btnResetShareOrder"[^>]*disabled/);
            expected.forEach((sid, index) => {
                const navItem = element('s2NavList').innerHTML.split(`onclick="selectItem('${group}',${index})"`)[1].split('class="nav-item')[0];
                assert.ok(navItem.includes(`#${sid}`));
            });
            run('undoDraftEdit()'); await run('flushAutoSave()');
            assert.deepEqual(ids(group), before);
            assert.deepEqual(saves.at(-1)[group].map(card => card.share_id), before);
        }
    }
    // Reset button reverts manual drags back to initial decoded state (and is undoable).
    run("reorderShareSlots('actions',0,1)");
    await run('flushAutoSave()');
    assert.deepEqual(ids('actions'), ['641','636','637','635']);
    run('resetShareOrder()');
    await run('flushAutoSave()');
    assert.deepEqual(ids('actions'), ['641','637','636','635']);
    assert.match(body(), /id="btnResetShareOrder"[^>]*disabled/);
    run('undoDraftEdit()'); await run('flushAutoSave()');
    assert.deepEqual(ids('actions'), ['641','636','637','635']);
    run('resetShareOrder()'); await run('flushAutoSave()');
    const row = element('share-drag-target');
    const cardEl = element('share-drag-card');
    queryResults.set('.share-slot.drag-over', [row]);
    queryResults.set('.share-card.dragging', [cardEl]);
    let prevented = 0;
    const startEvent = {currentTarget:cardEl, dataTransfer:{setData(type, value) { this[type] = value; }}, preventDefault() { prevented++; }};
    const slotEvent = {currentTarget:row, dataTransfer:{}, preventDefault() { prevented++; }};
    sandbox.startShareDrag(startEvent, 'actions', 0);
    assert.equal(startEvent.dataTransfer['text/plain'], 'actions:0');
    assert.equal(cardEl.classList.contains('dragging'), true);
    sandbox.overShareSlot(slotEvent, 'characters');
    assert.equal(prevented, 0);
    sandbox.overShareSlot(slotEvent, 'actions');
    assert.equal(row.classList.contains('drag-over'), true);
    sandbox.dropShareSlot(slotEvent, 'actions', 3);
    await run('flushAutoSave()');
    assert.equal(row.classList.contains('drag-over'), false);
    assert.equal(cardEl.classList.contains('dragging'), false);
    assert.deepEqual(ids('actions'), ['635','641','637','636']);
    run('undoDraftEdit()'); await run('flushAutoSave()');
    sandbox.startShareDrag(startEvent, 'characters', 0);
    sandbox.dropShareSlot(slotEvent, 'actions', 1);
    assert.deepEqual(ids('actions'), ['641','637','636','635']);
    queryResults.delete('.share-slot.drag-over');
    queryResults.delete('.share-card.dragging');
    const count = saves.length;
    run("reorderShareSlots('actions',-1,1); reorderShareSlots('actions',0,99); reorderShareSlots('tokens',0,1)");
    assert.equal(saves.length, count);
    run("state.batch.actions.push({'zh-HANS':'Extra',share_id:'900'}); reorderShareSlots('actions',0,1)");
    await run('flushAutoSave()');
    assert.equal(ids('actions').at(-1), '900');
    assert.match(preview(), /overview-right-diag[\s\S]*未匹配槽位[\s\S]*Extra[\s\S]*action-slots-list/);
    run('undoDraftEdit()'); await run('flushAutoSave()');
    const beforeMismatch = ids('actions');
    run("state.batch.actions[0].share_id = ''; selectOverviewDeck(1); resetUndo(); reorderShareSlots('actions',0,1)");
    assert.deepEqual(ids('actions'), ['', ...beforeMismatch.slice(1)]);
    assert.equal(run('state.undoStack.length'), 0);
    assert.match(preview(), /未匹配卡牌/);
    run("state.batch.actions[0].share_id = '637'; reorderShareSlots('actions',0,1)");
    assert.deepEqual(ids('actions'), ['637', ...beforeMismatch.slice(1)]);
    assert.equal(run('state.undoStack.length'), 0);
    // Plan 2 conflict guard: appending a conflicting deck preserves existing share_ids and shows alert above right action list.
    run("state.batch.actions.pop(); state.batch.actions[0].share_id = '641';");
    const savedBeforeConflict = ids('actions');
    nextDecodeAnalysis = {
        ordered_new_char_sids:[639,638,640], ordered_new_action_sids:[636,637,635,641],
        new_char_sids:[638,639,640], new_action_sids:[635,636,637,641], errors:[], warnings:['冲突'],
        order_conflicts:[{group:'actions',deck_a:1,deck_b:3,share_ids:[636,637],message:'分享码 #1 与 #3 中 #636 / #637 顺序相反'}],
        decoded_decks:[
            ...analysis.decoded_decks,
            {index:2, code:'bad-code', characters:[{share_id:639,kind:'new'}], actions:[{share_id:636,kind:'new'},{share_id:637,kind:'new'}]},
        ],
    };
    element('shareCodesInput').value = 'bad-code';
    await run('submitShareCodeInput()');
    await run('flushAutoSave()');
    assert.deepEqual(ids('actions'), savedBeforeConflict);
    assert.match(preview(), /overview-right-diag[\s\S]*检测到分享码冲突[\s\S]*action-slots-list/);
    nextDecodeAnalysis = analysis;
    await run('removeShareCode(2)');
    await run('flushAutoSave()');
    assert.doesNotMatch(preview(), /检测到分享码冲突/);
    // Clear button removes all decks AND clears all new-card share_ids (persisting canonical empty share_codes; undoable).
    run('clearShareCodes()');
    await run('flushAutoSave()');
    assert.deepEqual(JSON.parse(run('JSON.stringify(state.batch.share_codes)')), { input_codes: [], analysis: null });
    assert.deepEqual(ids('characters'), ['','','']);
    assert.deepEqual(ids('actions'), ['','','','']);
    assert.equal(run('state.batch.workflow_state.share_ids_reviewed'), false);
    // Swapping character share_ids atomically updates Talent character_share_id (and restores on undo).
    run('undoDraftEdit()'); await run('flushAutoSave()');
    assert.deepEqual(ids('actions'), ['641','637','636','635']);
    run("state.batch.characters[0].yatta_id = '101'; state.batch.characters[1].yatta_id = '102'; state.batch.actions[1].character_share_id = state.batch.characters[0].share_id; state.batch.actions[1].character_yatta_id = '101';");
    const char0Before = run("state.batch.characters[0].share_id");
    const char1Before = run("state.batch.characters[1].share_id");
    run("reorderShareSlots('characters', 0, 1)");
    assert.equal(run("state.batch.characters[0].share_id"), char1Before);
    assert.equal(run("state.batch.actions[1].character_share_id"), char1Before);
    run("undoDraftEdit()");
    assert.equal(run("state.batch.characters[0].share_id"), char0Before);
    assert.equal(run("state.batch.actions[1].character_share_id"), char0Before);
    // Manual character share_id edit also syncs Talent character_share_id.
    run("editField('characters', 0, 'share_id', '777', true)");
    assert.equal(run("state.batch.actions[1].character_share_id"), '777');
    run("undoDraftEdit()");
    assert.equal(run("state.batch.actions[1].character_share_id"), char0Before);
    run("state.reviewHints = {summary:'Check',alerts:['Risk']}; renderStage2Nav()");
    const topNav = element('s2NavList').innerHTML.split('nav-group-hdr')[0];
    assert.match(topNav, /AI 核对建议[\s\S]*牌表总览/);
    assert.doesNotMatch(topNav, /nav-sub/);
    run("state.reviewHints = null; delete state.batch.share_codes.analysis.decoded_decks; renderCardListOverview()");
    assert.match(preview(), /data-slot-sid="637"[\s\S]*data-slot-sid="636"/);
    run('delete state.batch.share_codes; renderCardListOverview()');
    assert.doesNotMatch(body() + preview(), /data-slot-sid|draggable="true"/);
    assert.ok(preview().indexOf('Talent B') < preview().indexOf('Talent A'));
    assert.equal(element('s2CenterActions').innerHTML, '');
    run('renderAll = shareOldRender; scheduleAutoSave = () => {}; flushAutoSave = async () => true;');
}

async function architectureChecks() {
    const response = data => ({ ok: data.ok !== false, status: data.ok === false ? 400 : 200, json: async () => data });
    const tick = () => new Promise(resolve => setImmediate(resolve));
    await tick();
    const logPages = [
        { lines:["session one", "first job"], next_seq:2 },
        { lines:["second job"], next_seq:3 },
        { lines:[], next_seq:3 },
        { lines:["new server"], next_seq:1 },
    ];
    const logUrls = [];
    sandbox.fetch = async url => { logUrls.push(url); return response({ ok:true, ...logPages.shift() }); };
    run("state.logSeq = 0");
    Object.assign(element("logBarBody"), { scrollHeight:1000, clientHeight:100, scrollTop:100 });
    await run("refreshLogs(true)");
    element("logBarBody").scrollTop = 100;
    await run("refreshLogs()");
    assert.match(element("logBarBody").innerHTML, /session one[\s\S]*first job[\s\S]*second job/);
    assert.equal(element("logBarBody").scrollTop, 100);
    await run("refreshLogs()");
    assert.equal((element("logBarBody").innerHTML.match(/second job/g) || []).length, 1);
    await run("refreshLogs(true)");
    assert.match(element("logBarBody").innerHTML, /new server/);
    assert.doesNotMatch(element("logBarBody").innerHTML, /session one/);
    assert.equal(run("state.logSeq"), 1);
    assert.deepEqual(logUrls, ["/api/logs?since=0", "/api/logs?since=2", "/api/logs?since=3", "/api/logs?since=0"]);
    // Log line severity highlighting: benign trailing "error=" is NOT red; real error/fatal/4xx/5xx is red; warning is amber.
    assert.equal(run("classifyLogLine('2026-12-05 HTTP POST /api/batch/v7.2/encode-test-codes status=200 elapsed_ms=3.0 error=')"), "");
    assert.equal(run("classifyLogLine('2026-12-05 HTTP POST /api/ops/release-dry-run status=400 error=Publish dir missing')"), "log-err");
    assert.equal(run("classifyLogLine('RuntimeError: missing pack.json')"), "log-err");
    assert.equal(run("classifyLogLine('FATAL crash in worker')"), "log-err");
    assert.equal(run("classifyLogLine('[exit 1]')"), "log-err");
    assert.equal(run("classifyLogLine('WARNING: Artifact card(s) detected')"), "log-warn");
    assert.equal(run("classifyLogLine('Release LumiTrackerApp.exe --smoke-resources: PASS')"), "log-ok");
    // Log bar stays collapsed during normal job start/completion and auto-expands ONLY on job error.
    element("logBar").classList.add("collapsed");
    sandbox.fetch = async url => response(url.startsWith('/api/jobs/')
        ? { ok:true, job:{status:'done',name:'second job',logs:['must not overwrite']} }
        : { ok:true, lines:['completed job'], next_seq:2 });
    run("startJobPolling('complete')");
    await tick();
    assert.equal(element("logBar").classList.contains("collapsed"), true);
    assert.match(element("logBarBody").innerHTML, /new server[\s\S]*completed job/);
    assert.doesNotMatch(element("logBarBody").innerHTML, /must not overwrite/);
    sandbox.fetch = async url => response(url.startsWith('/api/jobs/')
        ? { ok:true, job:{status:'error',name:'failed job',error:'boom'} }
        : { ok:true, lines:['ERROR: boom'], next_seq:3 });
    run("startJobPolling('broken')");
    await tick();
    assert.equal(element("logBar").classList.contains("collapsed"), false);
    assert.match(element("logBarBody").innerHTML, /log-line log-err[\s\S]*ERROR: boom/);

    run(`scheduleAutoSave = realScheduleAutoSave; flushAutoSave = realFlushAutoSave;
        state.version = 'v7.2'; state.online = true; state.reviewHints = null; state.pendingSave = false;
        state.dirty = false; state.batch = { version:'v7.2', workflow_state:{fetched:true},
        actions:[{'en-US':'initial', type:'Event', snapshot_top:250}], characters:[], token_candidates:[], patches:[{accepted:false}] };
        resetUndo();`);
    const saves = [];
    const resolvers = [];
    sandbox.fetch = (url, opts) => {
        if (url.endsWith("/save")) {
            saves.push(JSON.parse(opts.body));
            return new Promise(resolve => resolvers.push(resolve));
        }
        return Promise.resolve(response({ ok:true, lines:[], next_seq:run("state.logSeq") }));
    };
    run("editField('actions', 0, 'en-US', 'typed one'); editField('actions', 0, 'en-US', 'typed two')");
    assert.equal(saves.length, 0);
    assert.equal(run("state.undoStack.length"), 1);
    assert.equal([...timers.values()].filter(timer => timer.ms === 400).length, 1);
    const debounced = [...timers.values()].find(timer => timer.ms === 400).fn();
    assert.equal(saves.length, 1);
    assert.equal(saves[0].actions[0]["en-US"], "typed two");
    run("editField('actions', 0, 'en-US', 'newer'); togglePatch(0, true)");
    assert.equal(saves.length, 1);
    resolvers.shift()(response({ ok:true, batch:{ stale:true } }));
    await tick();
    assert.equal(run("state.batch.actions[0]['en-US']"), "newer");
    assert.equal(saves.length, 2);
    assert.equal(saves[1].patches[0].accepted, true);
    resolvers.shift()(response({ ok:true, batch:{ stale:true } }));
    await debounced;
    assert.equal(run("state.pendingSave"), false);
    assert.equal(run("state.dirty"), false);
    // Exception-only topbar chrome: idle saved state and healthy online connection stay hidden.
    assert.equal(element("saveStateWrap").classList.contains("hidden"), true);
    assert.equal(element("saveStatus").classList.contains("hidden"), true);

    run("togglePatch(0, false)");
    assert.equal(saves.length, 3);
    resolvers.shift()(response({ ok:false, error:'write failed' }));
    await tick();
    assert.equal(run("state.pendingSave"), true);
    assert.equal(element("saveStateWrap").classList.contains("hidden"), false);
    assert.equal(element("saveStatus").textContent, "保存失败");
    assert.equal(element("btnRetrySave").classList.contains("hidden"), false);
    const retry = element("btnRetrySave").events.click();
    assert.equal(saves.length, 4);
    resolvers.shift()(response({ ok:true }));
    await retry;
    assert.equal(run("state.pendingSave"), false);
    assert.equal(element("saveStateWrap").classList.contains("hidden"), true);

    run("setOnline(false); editField('actions', 0, 'en-US', 'offline draft'); state.serverIdentity = '1:old'");
    assert.equal(element("connectionStatus").classList.contains("hidden"), false);
    assert.match(element("connectionStatus").innerHTML, /服务已断开/);
    assert.equal(element("saveStateWrap").classList.contains("hidden"), false);
    assert.match(element("saveStatus").textContent, /断线暂存/);
    const offlineDraft = run("state.batch");
    const reconnectCalls = [];
    sandbox.fetch = async (url, opts) => {
        reconnectCalls.push(url);
        if (url === "/api/ping") return response({ ok:true, app:'lumitracker-card-studio', pid:2, started_at:'new', worktree_name:'fixture' });
        if (url.endsWith("/save")) { saves.push(JSON.parse(opts.body)); return response({ ok:true, batch:{ stale:true } }); }
        return response({ ok:true, lines:[], next_seq:0 });
    };
    await run("checkHeartbeat()");
    assert.equal(run("state.batch"), offlineDraft);
    assert.equal(saves.at(-1).actions[0]["en-US"], "offline draft");
    assert.equal(run("state.pendingSave"), false);
    assert.equal(element("connectionStatus").classList.contains("hidden"), true);
    assert.equal(element("saveStateWrap").classList.contains("hidden"), true);
    assert.equal(element("metaSub").textContent, "fixture");
    assert.equal(reconnectCalls.includes("/api/state"), false);
    assert.equal('applied' in saves.at(-1).workflow_state, false);
    assert.equal('announcement' in saves.at(-1), false);

    run("setOnline(false); resetUndo()");
    for (let i = 0; i < 35; i++) run(`pushUndoSnapshot(); state.batch.actions[0].cost = ${i}; setDirty(true)`);
    assert.equal(run("state.undoStack.length"), 30);
    run("undoDraftEdit()");
    assert.equal(run("state.batch.actions[0].cost"), 33);
    assert.equal(run("state.pendingSave"), true);
    run("state.batch.workflow_state.applied = true; undoDraftEdit()");
    assert.equal(run("state.batch.workflow_state.applied"), true);
    let prevented = 0;
    sandbox.document.activeElement = { tagName:"INPUT" };
    for (const fn of windowEvents.keydown) fn({ ctrlKey:true, key:'z', preventDefault() { prevented++; } });
    assert.equal(run("state.undoStack.length"), 28);
    assert.equal(prevented, 0);
    sandbox.document.activeElement = { tagName:"DIV" };
    for (const fn of windowEvents.keydown) fn({ ctrlKey:true, key:'z', preventDefault() { prevented++; } });
    assert.equal(run("state.undoStack.length"), 27);
    assert.equal(prevented, 1);
    element("btnUndoDraft").events.click();
    assert.equal(run("state.undoStack.length"), 26);
    run("resetUndo(); editField('actions', 0, 'en-US', 'a'); undoCoalesce.at -= 801; editField('actions', 0, 'en-US', 'b')");
    assert.equal(run("state.undoStack.length"), 2);

    run("resetUndo(); state.batch.actions[0].snapshot_top = 250; state.selected = {kind:'actions',index:0}");
    element("cropStage").clientHeight = 514.285714;
    run("wireCropDrag('actions', 0)");
    element("cropBox").events.mousedown({ clientY:100, preventDefault() {} });
    for (const fn of windowEvents.mousemove) fn({ clientY:150 });
    assert.equal(run("state.batch.actions[0].snapshot_top"), 320);
    assert.equal(element("cropBox").style.top, "44.4444%");
    for (const fn of [...windowEvents.mouseup]) fn({});
    assert.equal(run("state.undoStack.length"), 1);
    assert.equal(run("cropDragging"), false);
    for (const height of [360, 379, 417, 514]) {
        element("cropStage").clientHeight = height;
        run("state.batch.actions[0].snapshot_top = 250; wireCropDrag('actions', 0)");
        element("cropBox").events.mousedown({ clientY:0, preventDefault() {} });
        for (const fn of windowEvents.mousemove) fn({ clientY:height / 720 * 100 });
        assert.equal(run("state.batch.actions[0].snapshot_top"), 350);
        for (const fn of [...windowEvents.mouseup]) fn({});
    }

    run("state.batches = [{version:'v7.2', characters:1, actions:7}]; renderBatchSelect()");
    assert.equal(element("batchSelect").innerHTML, '<option value="_app_release">仅程序发布（无卡牌变更）</option><option value="v7.2">v7.2</option>');
    for (const [value, label, hidden] of [["7.2", "重新拉取", false], ["7.3", "拉取新版本 v7.3", true], ["", "拉取数据", true]]) {
        element("fetchVersion").value = value;
        run("renderFetchButton()");
        assert.equal(element("btnFetchAll").textContent, label);
        assert.equal(element("draftActions").classList.contains("hidden"), hidden);
    }
    run("state.batches = []; renderBatchSelect()");
    assert.equal(element("batchSelect").classList.contains("hidden"), false);
    for (const [wf, stage] of [[{}, 1], [{fetched:true}, 2], [{fetched:true,applied:true}, 3],
        [{fetched:true,applied:true,db_built:true,built:true,fast_verified:true}, 3],
        [{fetched:true,applied:true,workbook_verified:true,release_dry_run_ok:true}, 3]]) {
        run(`state.batch.workflow_state = ${JSON.stringify(wf)}; autoPickStageAndSelection()`);
        assert.equal(run("state.stage"), stage);
    }
    // Bottom log bar stays collapsed across all 3 stages by default; clear view empties innerHTML.
    element("logBar").classList.add("collapsed");
    run("switchStage(3)");
    assert.equal(element("logBar").classList.contains("collapsed"), true);
    element("logBarBody").innerHTML = '<div class="log-line">some log</div>';
    element("btnClearLogs").events.click({ stopPropagation() {} });
    assert.equal(element("logBarBody").innerHTML, "");
    run("switchStage(1)");
    assert.equal(element("logBar").classList.contains("collapsed"), true);

    // Stage 3 badge represents full end-to-end closure across local build/verify and workbook/release dry-run.
    run("state.batch.workflow_state = {fetched:true,dry_run_ok:true,applied:true,db_built:true,built:true,fast_verified:true,workbook_verified:true,release_dry_run_ok:false}; updateTopStageBadges()");
    assert.equal(element("s3Badge").innerHTML, "3");
    run("state.batch.workflow_state.release_dry_run_ok = true; updateTopStageBadges()");
    for (const n of [1,2,3]) assert.match(element(`s${n}Badge`).innerHTML, /<svg[^>]+width="12" height="12"/);

    // Live workflow invalidation on unapplied draft edit and changelog edit;
    // Stage 2 topbar badge tracks Stage 2 checklist completion (Scheme A).
    run("state.batch.characters = [{'zh-HANS':'Char','en-US':'Char','element':'Pyro','share_id':'101','card_image_health':{ok:true},'avatar_image_health':{ok:true}}]; state.batch.actions = []; state.batch.token_candidates = []; state.batch.patches = []; state.batch.workflow_state = {fetched:true,dry_run_ok:true,applied:false,share_ids_reviewed:true,release_dry_run_ok:true}; updateTopStageBadges()");
    assert.match(element("s2Badge").innerHTML, /<svg/);
    run("state.batch.workflow_state.share_ids_reviewed = false; updateTopStageBadges()");
    assert.equal(element("s2Badge").innerHTML, "2");
    run("setDirty(true, false, 'draft')");
    assert.equal(run("state.batch.workflow_state.dry_run_ok"), false);
    run("setDirty(true, false, 'changelog')");
    assert.equal(run("state.batch.workflow_state.release_dry_run_ok"), false);
    run("setDirty(false)");

    // Stage 1 KPI semantic cards & jump-to-stage2.
    run("state.batch = { version:'v7.2', workflow_state:{fetched:true}, characters:[{'zh-HANS':'Char'}], actions:[], tokens:[], token_candidates:[{'zh-HANS':'Tok',source:'obc_ch234',decision:'pending',parent_name:'母卡名',description:'进入手牌效果',parent_context:'母卡技能触发',enrichment_source:'Yatta + Fandom'}], patches:[], share_codes:{input_codes:['STAGE2_CODE_1','STAGE2_CODE_2']} }; renderStage1()");
    assert.match(element("s1KpiStrip").innerHTML, /kpi-cyan has-data clickable[\s\S]*kpi-indigo is-zero clickable[\s\S]*kpi-green has-data clickable[\s\S]*待分诊 1/);
    run("jumpStage2Group('characters')");
    assert.equal(run("state.stage"), 2);
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.selected)")), { kind: "characters", index: 0 });

    // Enriched OBC token candidate renders bottom reference card with source badge, parent, and full effect,
    // and warns when nonzero-cost OBC candidate remains on unverified placeholder element Same.
    run("state.batch.token_candidates[0].element = 'Same'; state.batch.token_candidates[0].cost = '2'; state.batch.token_candidates[0].element_verified = false; selectItem('token_candidates', 0)");
    assert.match(element("s2CenterBody").innerHTML, /母卡与词条效果参考[\s\S]*Yatta \+ Fandom[\s\S]*母卡：母卡名[\s\S]*进入手牌效果[\s\S]*母卡技能触发[\s\S]*OBC 默认占位/);
    run("editField('token_candidates', 0, 'element', 'Geo', true)");
    assert.equal(run("state.batch.token_candidates[0].element_verified"), true);
    assert.doesNotMatch(element("s2CenterBody").innerHTML, /OBC 默认占位/);

    // Stage 2 manual old-card patch creation (4 Any -> 3 Same), manual-only delete, no zh-HANS field, and undo roundtrip.
    assert.equal(run("MANUAL_PATCH_FIELDS.action.some(([f]) => f === 'zh-HANS')"), false);
    assert.equal(run("MANUAL_PATCH_FIELDS.token.some(([f]) => f === 'zh-HANS')"), false);
    assert.equal(run("MANUAL_PATCH_FIELDS.character.some(([f]) => f === 'zh-HANS')"), false);
    run("state.meta = { ...(state.meta||{}), existing_cards: { action: [{id:10,'zh-HANS':'老行动卡',element:'Any',cost:'4',type:'Event'}], token: [{id:13,'zh-HANS':'美露莘的声援',element:'Same',cost:'-1',type:'Token'}], character: [{id:1,'zh-HANS':'甘雨',element:'Cryo'}] } }; state.batch.patches = [{id:'action:35:ja-JP',card_kind:'action',internal_id:35,'zh-HANS':'混元熵增论',field:'ja-JP',old_value:'A',new_value:'B',accepted:false}]; selectItem('patches', 0)");
    assert.match(element("s2CenterActions").innerHTML, /id="btnToggleManualPatch"/);
    assert.doesNotMatch(element("s2CenterBody").innerHTML, /removeManualPatch/);
    run("toggleManualPatchForm()");
    assert.match(element("s2CenterBody").innerHTML, /id="manualPatchForm"/);
    element("mpNewElement").value = "Same";
    element("mpNewCost").value = "3";
    run("submitManualPatch()");
    assert.equal(run("state.batch.patches.length"), 3);
    assert.equal(run("state.batch.patches[1].id"), "action:10:element");
    assert.equal(run("state.batch.patches[1].new_value"), "Same");
    assert.equal(run("state.batch.patches[1].manual"), true);
    assert.equal(run("state.batch.patches[2].id"), "action:10:cost");
    assert.equal(run("state.batch.patches[2].new_value"), "3");
    assert.match(element("s2CenterBody").innerHTML, /removeManualPatch\(1\)[\s\S]*removeManualPatch\(2\)/);
    // Auto-detected patch (index 0) cannot be deleted via removeManualPatch.
    run("removeManualPatch(0)");
    assert.equal(run("state.batch.patches.length"), 3);
    // Manual patch (index 2) is removable and undoable.
    run("removeManualPatch(2)");
    assert.equal(run("state.batch.patches.length"), 2);
    run("undoDraftEdit()");
    assert.equal(run("state.batch.patches.length"), 3);

    // Compact single-line share codes: Stage 2 shows ONLY first code without #1; single random test code omits #1; multiple keep #1/#2.
    run("renderTestCodes([])");
    assert.equal(element("btnGenTestCodes").textContent, "生成测试码");
    assert.match(element("testCodesBox").innerHTML, /test-deck-row imported[\s\S]*阶段 2 分享码[\s\S]*STAGE2_CODE_1/);
    assert.doesNotMatch(element("testCodesBox").innerHTML, /阶段 2 套牌 #1|STAGE2_CODE_2/);
    run("renderTestCodes([{deck_index:1, key:42, code:'ABCD'}])");
    assert.equal(element("btnGenTestCodes").textContent, "重新生成测试码");
    assert.match(element("testCodesBox").innerHTML, /阶段 2 分享码[\s\S]*STAGE2_CODE_1[\s\S]*随机测试码<\/span>[\s\S]*Key=42[\s\S]*ABCD/);
    assert.doesNotMatch(element("testCodesBox").innerHTML, /随机测试码 #1/);
    run("renderTestCodes([{deck_index:1, key:42, code:'ABCD'},{deck_index:2, key:99, code:'EFGH'}])");
    assert.match(element("testCodesBox").innerHTML, /随机测试码 #1[\s\S]*随机测试码 #2/);

    // Streamlined QQ sync: copy buttons with counts inside manual fallback <details>, fixed local .xlsx (no path input), tokens_modified & artifact insertion hints.
    run("state.meta = { ...(state.meta||{}), props: {} }; state.qqPaste = { characters_append_tsv: 'row1', actions_append_tsv: 'a1\\na2', tokens_append_tsv: '', artifacts_full_tsv: '478\\t旧\\n485\\t昔时之歌\\n104\\t赌徒', characters_modified: [{id:142,'zh-HANS':'杜林',changes:'talent_id'}], actions_modified: [], tokens_modified: [{id:13,'zh-HANS':'美露莘的声援',changes:'cost: -1 -> 1'}], artifacts_insertions: [{id:485,'zh-HANS':'昔时之歌',prev:{id:478,'zh-HANS':'旧圣遗物'},next:{id:104,'zh-HANS':'赌徒的耳环'}}] }; renderStage3()");
    assert.match(element("qqCopyButtons").innerHTML, /复制 characters \(1\)[\s\S]*复制 actions \(2\)/);
    assert.doesNotMatch(element("qqCopyButtons").innerHTML, /artifacts/);
    assert.match(element("qqModHints").innerHTML, /characters #142 杜林[\s\S]*tokens #13 美露莘的声援: cost: -1 -&gt; 1[\s\S]*artifacts 插入：在 478「旧圣遗物」与 104「赌徒的耳环」之间插入 → 485「昔时之歌」/);
    assert.equal(element("qqModHints").classList.contains("hidden"), false);

    // Eagle sync directly executes idempotent import without chkEagleConfirm.
    const eaglePayloads = [];
    const prevFetchEagle = sandbox.fetch;
    sandbox.fetch = async (url, opts) => {
        if (url.endsWith("/eagle-sync")) {
            eaglePayloads.push(JSON.parse(opts.body));
            return response({ ok: true, dry_run: false, eagle_version: "4.0", total_to_add: 1, added: 1, planned: {}, batch: { workflow_state: { eagle_synced: true } } });
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    run("state.version = 'v7.2'; setDirty(false)");
    await element("btnEagleSync").events.click();
    assert.deepEqual(eaglePayloads, [{ execute: true, confirm: true }]);
    sandbox.fetch = prevFetchEagle;

    // Stage 3 2x2 step buttons show live pipeline states directly (done SVG + .is-done, running spinner, error cross).
    run("state.pipelineProgress = [{id:'dry_run',status:'done'},{id:'apply_db',status:'running'},{id:'build',status:'error'}]; renderStage3()");
    assert.equal(element("btnDryRun").classList.contains("is-done"), true);
    assert.match(element("btnDryRun").innerHTML, /<svg/);
    assert.equal(element("btnApplyBuild").classList.contains("is-running"), true);
    assert.match(element("btnApplyBuild").innerHTML, /btn-spinner/);
    assert.equal(element("btnOpsBuild").classList.contains("is-error"), true);
    assert.match(element("btnOpsBuild").innerHTML, /M4 4l8 8/);
    run("state.pipelineProgress = null");

    assert.doesNotMatch(html, /id="btnSaveBatch"|id="dirtyPill"|\+ 新建版本|id="dryRunReport"|id="releaseDryRunBox"|id="btnRerollTestCodes"|id="chkRunFastVerify"|id="chkRollbackDb"|id="chkEagleConfirm"|id="stage-4"|id="s4Badge"|id="qqPreviewBox"|id="workbookPathInput"|id="rollbackRow"|id="btnRefreshCredentials"|id="s3ChecklistPill"|id="releaseChannel"|id="btnValidateChangelog"|id="langDriftBanner"|id="jobStatusPill"|id="s3Stepper"|id="s3PipelinePill"|id="s3BuildReadyPill"|id="s3EaglePill"|id="s3PkgPill"|id="changelogBadge"|id="s3CredPills"|id="btnOpenCredSettings"|id="s3QqCredPill"|id="s3WorkbookPill"|id="logBarHint"/);
    assert.ok(html.includes('id="globalTaskPill"'));
    assert.ok(html.includes('id="logBarChevron"'));
    // Topbar globalTaskPill sits immediately to the left of connectionStatus.
    assert.ok(html.indexOf('id="globalTaskPill"') < html.indexOf('id="connectionStatus"'));
    const stage3 = html.split('id="stage-3"')[1].split('</main>')[0];
    for (const id of ['btnRunAllPipeline','btnDryRun','btnApplyBuild','btnOpsBuild','btnOpsVerifyFast','btnGenTestCodes','btnOpsLaunch','s3ManualChecklist','qqManualFallback','qqModHints','btnEagleCheck','btnEagleSync','btnOpsPkgPatch','btnOpsPkgFull','btnReleaseDryRun','btnReleaseExecute','releaseDryRunSummary','btnQqRemoteDiff','btnQqRemoteSync']) assert.ok(stage3.includes(`id="${id}"`));
    // 4-tier button color semantics: tonal previews, primary local execution, crimson external sync, emerald final release.
    assert.match(stage3, /id="btnOpsLaunch" class="primary"/);
    assert.match(stage3, /id="btnOpsPkgPatch" class="tonal"/);
    assert.match(stage3, /id="btnOpsPkgFull" class="primary"/);
    assert.match(stage3, /id="btnEagleSync" class="danger-solid"/);
    assert.match(stage3, /id="btnQqRemoteSync" class="danger-solid"/);
    assert.match(stage3, /id="btnReleaseDryRun" class="tonal"/);
    assert.match(stage3, /id="btnReleaseExecute" class="publish-solid"/);
    // Primary execution buttons are right-aligned across all cards.
    assert.ok(stage3.indexOf('id="btnGenTestCodes"') < stage3.indexOf('id="btnOpsLaunch"'));
    assert.ok(stage3.indexOf('id="btnOpsPkgPatch"') < stage3.indexOf('id="btnOpsPkgFull"'));
    // Release Checklist card is positioned above Packaging/Release card.
    assert.ok(stage3.indexOf('id="s3ManualChecklist"') < stage3.indexOf('id="btnOpsPkgPatch"'));
    // btnVerifyWorkbook lives inside the collapsed qqManualFallback drawer.
    assert.ok(stage3.indexOf('id="qqManualFallback"') < stage3.indexOf('id="btnVerifyWorkbook"'));
    const requests = [];
    sandbox.fetch = async (url, opts) => {
        requests.push(url);
        if (url.startsWith('/api/logs')) return response({ok:true,lines:[],next_seq:2});
        if (url === '/api/batches') return response({ok:true,batches:[{version:'v7.3'}]});
        if (url.endsWith('/fetch')) return response({ok:true,job_id:'fetch-new'});
        if (url.startsWith('/api/jobs')) return response({ok:true,job:{status:'done',name:'fetch'}});
        if (url.endsWith('/save')) return response({ok:true});
        return response({ok:true,batch:{version:'v7.3',game_version:'7.3',workflow_state:{fetched:true},characters:[],actions:[]}});
    };
    run("setOnline(false); setDirty(true)");
    await run("loadBatchByVersion('v7.3')");
    assert.equal(requests.length, 0);
    await element("btnDryRun").events.click();
    await element("btnApplyBuild").events.click();
    await run("loadQqPaste(); runEncodeTest()");
    assert.equal(requests.length, 0);
    run("setOnline(true)");
    for (const fn of windowEvents.keydown) fn({ctrlKey:true,key:'s',preventDefault() { prevented++; }});
    await run("flushAutoSave()");
    assert.ok(requests.some(url => url.endsWith('/save')));
    // Stage 1 fetch shows spinner "正在拉取数据..." and keeps logBar collapsed (openLog: false).
    run("switchStage(1)");
    element("logBar").classList.add("collapsed");
    element("fetchVersion").value = '7.3';
    let releaseJob;
    const origFetch = sandbox.fetch;
    sandbox.fetch = async (url, opts) => {
        if (url.startsWith('/api/jobs')) {
            await new Promise(resolve => { releaseJob = resolve; });
        }
        return origFetch(url, opts);
    };
    await element("btnFetchAll").events.click();
    assert.match(element("btnFetchAll").innerHTML, /btn-spinner[\s\S]*正在拉取数据\.\.\./);
    assert.doesNotMatch(element("btnFetchAll").innerHTML, /v7\.3/);
    assert.equal(element("logBar").classList.contains("collapsed"), true);
    releaseJob();
    await tick();
    await tick();
    sandbox.fetch = origFetch;
    assert.equal(element("logBar").classList.contains("collapsed"), true);
    assert.equal(run("state.stage1Busy"), "");
    assert.equal(run("state.version"), 'v7.3');
    assert.equal(run("state.undoStack.length"), 0);
    assert.equal(run("state.stage"), 2);
    assert.ok(requests.includes('/api/batch/v7.3/fetch'));
    const pendingLoads = new Map();
    sandbox.fetch = url => new Promise(resolve => pendingLoads.set(url, resolve));
    const olderLoad = run("loadBatchByVersion('v8.0')");
    const newerLoad = run("loadBatchByVersion('v8.1')");
    await tick();
    pendingLoads.get('/api/batch/v8.1')(response({ok:true,batch:{workflow_state:{fetched:true},actions:[],characters:[]}}));
    await newerLoad;
    pendingLoads.get('/api/batch/v8.0')(response({ok:true,batch:{stale:true}}));
    await olderLoad;
    assert.equal(run("state.version"), 'v8.1');
    assert.equal(run("state.batch.stale"), undefined);

    // [B-08] Stale enrichTokenCandidate response after batch switch does NOT clobber the new batch,
    // and in-flight manual decision edit survives same-batch enrichment merge.
    let resolveEnrich;
    sandbox.fetch = (url, opts) => {
        if (url.endsWith("/enrich-tokens")) return new Promise(resolve => { resolveEnrich = resolve; });
        return Promise.resolve(response({ ok: true, lines: [], next_seq: 0 }));
    };
    run("state.version = 'vA'; state.batch = { version:'vA', workflow_state:{fetched:true}, characters:[], actions:[], patches:[], token_candidates:[{obc_content_id:'10', 'zh-HANS':'卡A', decision:'pending', element:'Same', cost:'2', description:''}] }; state.pendingSave = false; state.dirty = false;");
    const enrichPromise = run("enrichTokenCandidate(0)");
    await tick();
    // Switch to batch B while vA enrich is in flight.
    run("state.version = 'vB'; state.batch = { version:'vB', workflow_state:{fetched:true}, characters:[], actions:[], patches:[], token_candidates:[{obc_content_id:'20', 'zh-HANS':'卡B', decision:'include', element:'Pyro', cost:'1', description:'B说明'}] };");
    resolveEnrich(response({ ok: true, result: { enriched: 1 }, batch: { token_candidates: [{ obc_content_id: '10', 'zh-HANS': '卡A', decision: 'ignore_non_hand', description: 'A说明' }] } }));
    await enrichPromise;
    assert.equal(run("state.batch.token_candidates[0]['zh-HANS']"), "卡B");
    assert.equal(run("state.batch.token_candidates[0].decision"), "include");

    // Same-batch enrichment preserves user's in-flight decision change.
    run("state.version = 'vA'; state.batch = { version:'vA', workflow_state:{fetched:true}, characters:[], actions:[], patches:[], token_candidates:[{obc_content_id:'10', 'zh-HANS':'卡A', decision:'pending', element:'Same', cost:'2', description:''}] };");
    const enrichSame = run("enrichTokenCandidate(0)");
    await tick();
    run("state.batch.token_candidates[0].decision = 'include';");
    resolveEnrich(response({ ok: true, result: { enriched: 1 }, batch: { token_candidates: [{ obc_content_id: '10', 'zh-HANS': '卡A', decision: 'pending', description: '补查说明', element: 'Geo', element_verified: true }] } }));
    await enrichSame;
    assert.equal(run("state.batch.token_candidates[0].decision"), "include");
    assert.equal(run("state.batch.token_candidates[0].description"), "补查说明");
    assert.equal(run("state.batch.token_candidates[0].element"), "Geo");

    // [B-09] Mutual exclusion: package button is disabled and ignored while stage3Busy is true, never overwriting activeJob.
    const pkgCalls = [];
    sandbox.fetch = async url => { pkgCalls.push(url); return response({ ok: true, job_id: "pkg-1" }); };
    run("state.stage3Busy = true; state.activeJob = { id: 'pipe-1', timer: null }; renderStage3();");
    assert.equal(element("btnOpsPkgPatch").disabled, true);
    assert.equal(element("btnOpsPkgFull").disabled, true);
    await element("btnOpsPkgPatch").events.click();
    assert.equal(pkgCalls.length, 0);
    assert.equal(run("state.activeJob.id"), "pipe-1");
    run("state.stage3Busy = false; state.activeJob = null; renderStage3();");

    // Round-2 [D-03]: editing action type/zh-HANS keeps artifacts_plan.ordered_entries synced before anchor 104.
    run(`state.batch = {
        version: 'vR2', workflow_state: { fetched: true }, characters: [], tokens: [], token_candidates: [], patches: [],
        actions: [{ 'zh-HANS': '原名卡', type: 'Event', icon_name: 'act_art', share_id: '700' }],
        artifacts_plan: { anchor_internal_id: 104, has_new_artifacts: false, ordered_entries: [{ internal_id: 104, 'zh-HANS': '锚点圣遗物', is_new: false }] },
    }; state.version = 'vR2';`);
    run("editField('actions', 0, 'type', 'Artifact', true)");
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.batch.artifacts_plan.ordered_entries.map(e => e['zh-HANS']))")), ['原名卡', '锚点圣遗物']);
    run("editField('actions', 0, 'zh-HANS', '改名圣遗物', true)");
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.batch.artifacts_plan.ordered_entries.map(e => e['zh-HANS']))")), ['改名圣遗物', '锚点圣遗物']);
    run("editField('actions', 0, 'type', 'Event', true)");
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.batch.artifacts_plan.ordered_entries.map(e => e['zh-HANS']))")), ['锚点圣遗物']);

    // Round-2 [B-04]: fallback computeDefaultShareIds clears colliding residual provisional share_id.
    const partialRes = JSON.parse(run(`JSON.stringify(computeDefaultShareIds(
        { characters: [], actions: [{ type: 'Event', share_id: '24' }, { type: 'Event', share_id: '25' }] },
        { ordered_new_char_sids: [], ordered_new_action_sids: [25] }
    ))`));
    assert.deepEqual(partialRes.actions, ['25', '']);

    // Round-2 [B-05]: filterManualPatchCards keeps mpCardSelect.value synced even when cardId is unchanged,
    // restricts selection to the 120-item slice, and handles empty matches cleanly.
    const manyCards = Array.from({ length: 130 }, (_, i) => ({
        id: i + 1, "zh-HANS": `旧卡${i + 1}`, "en-US": `Card ${i + 1}`, element: "Same", cost: "2", type: "Event",
    }));
    run(`state.meta.existing_cards = { action: ${JSON.stringify(manyCards)}, character: [], token: [] };
        state.manualPatchDraft = { kind: 'action', query: '', cardId: '5', mode: 'cost_elem', field: 'cost', newElement: 'Same', newCost: '2', newValue: '' };`);
    element("mpCardSelect").value = "1";
    run("filterManualPatchCards('旧卡')");
    assert.equal(element("mpCardSelect").value, "5");
    assert.equal(element("btnSubmitManualPatch").disabled, false);
    run("state.manualPatchDraft.cardId = '128'; filterManualPatchCards('旧卡')");
    assert.equal(run("state.manualPatchDraft.cardId"), "1");
    assert.equal(element("mpCardSelect").value, "1");
    run("filterManualPatchCards('不存在的关键词')");
    assert.equal(run("state.manualPatchDraft.cardId"), "");
    assert.equal(element("btnSubmitManualPatch").disabled, true);

    // Round-2 [B-06]: overlapping edit during enrichTokenCandidate marks dirty/autosave so enriched fields persist.
    let resolveEnrichR2;
    sandbox.fetch = (url, opts) => {
        if (url.endsWith("/enrich-tokens")) return new Promise(resolve => { resolveEnrichR2 = resolve; });
        return Promise.resolve(response({ ok: true }));
    };
    run(`state.version = 'vR2'; state.batch = {
        version: 'vR2', workflow_state: { fetched: true }, characters: [], actions: [], patches: [],
        token_candidates: [{ obc_content_id: '99', 'zh-HANS': '卡R2', decision: 'pending', element: 'Same', cost: '1', description: '' }],
    }; state.dirty = false; state.pendingSave = false;`);
    const enrichR2P = run("enrichTokenCandidate(0)");
    await tick();
    // Simulate concurrent user edit incrementing editRevision while enrich is in flight.
    run("state.editRevision += 1; state.dirty = false;");
    resolveEnrichR2(response({
        ok: true, result: { enriched: 1 },
        batch: { token_candidates: [{ obc_content_id: '99', 'zh-HANS': '卡R2', description: '补查新说明', element: 'Geo', element_verified: true }] },
    }));
    await enrichR2P;
    assert.equal(run("state.dirty"), true);
    assert.equal(run("state.batch.token_candidates[0].element"), "Geo");

    // Round-2 [B-09]: stale loadQqPaste / submitWorkbookVerify responses after batch switch are discarded,
    // and switching batch clears workbookVerifyResult & eagleResultBox.
    let resolveQq;
    sandbox.fetch = url => {
        if (url.endsWith("/qq-paste")) return new Promise(resolve => { resolveQq = resolve; });
        return Promise.resolve(response({ ok: true, batch: { version: 'vNew', workflow_state: {}, characters: [], actions: [] } }));
    };
    run("state.version = 'vOld'; state.batch = { version: 'vOld', workflow_state: {} }; state.qqPaste = null; state.dirty = false; state.pendingSave = false;");
    element("workbookVerifyResult").innerHTML = "OLD_WB";
    element("eagleResultBox").innerHTML = "OLD_EAGLE";
    const qqP = run("loadQqPaste()");
    await tick();
    await run("loadBatchByVersion('vNew')");
    assert.equal(element("workbookVerifyResult").innerHTML, "");
    assert.equal(element("eagleResultBox").innerHTML, "");
    resolveQq(response({ ok: true, qq_paste: { characters_append_tsv: "STALE_TSV" } }));
    await qqP;
    assert.equal(run("state.qqPaste"), null);

    // Stage 3 hardening: version visibility across Stages 1-3, Settings local credentials (no Eagle token field),
    // live Eagle status pill, App Version editor, PatchN.md toggle, live release modal tag gate, and manual checklist.
    const settingsHtml = html.split('id="settingsPopover"')[1].split('</header>')[0];
    assert.ok(settingsHtml.includes('id="credGithubToken"'));
    assert.ok(settingsHtml.includes('id="credGiteeToken"'));
    assert.ok(settingsHtml.includes('id="credQqToken"'));
    assert.ok(settingsHtml.includes('id="credQqFileId"'));
    assert.doesNotMatch(settingsHtml, /eagle/i);

    run("updateStudioMeta = realUpdateStudioMeta;");
    run(`updateStudioMeta({
        worktree_name: "develop",
        cards_version: "7.2",
        db_version: "7.1",
        props: { version_number: "1.4.0", beta_number: "1", patch_number: "1", informational_version: "1.4.0-beta1", tag: "v1.4.0-beta1" },
        credentials: {
            keys: {
                GITHUB_TOKEN: { configured: true, source: "git_gcm", has_override: false, default_configured: true, default_source: "git_gcm" },
                GITEE_TOKEN: { configured: true, source: "override", has_override: true, default_configured: false, default_source: "none" },
                TENCENT_DOCS_TOKEN: { configured: false, source: "none", has_override: false, default_configured: false, default_source: "none" },
                TENCENT_DOCS_FILE_ID: { configured: false, source: "none", has_override: false, default_configured: false, default_source: "none" },
            },
            github_configured: true, gitee_configured: true, release_configured: true, qq_docs_configured: false,
        },
        language_resx_drift: { available: true, in_sync: false, missing_in_csv: [{ Key: "GameVersion" }], value_diffs: [], csv_only: [] },
    });`);
    assert.equal(element("metaSub").textContent, "develop");
    assert.equal(element("metaDbVer").textContent, "卡库 v7.2 ≠ 运行库 v7.1");
    assert.equal(element("metaDbVer").className, "pill warn");
    assert.equal(element("metaAppVerS1").textContent, "APP版本 v1.4.0-beta1");
    assert.equal(element("metaVerS2").textContent, "卡库 v7.2 ≠ 运行库 v7.1 · APP版本 v1.4.0-beta1");
    assert.equal(element("metaVerS2").className, "pill warn");
    assert.equal(element("s3DbVerPill").textContent, "卡库 v7.2 ≠ 运行库 v7.1");
    assert.equal(element("s3DbVerPill").className, "pill warn");
    // When cards_version === db_version, version badge shows clean synced text with .info pill.
    run("state.meta.db_version = '7.2'; updateStudioMeta(state.meta);");
    assert.equal(element("metaDbVer").textContent, "卡牌数据版本 v7.2");
    assert.equal(element("metaDbVer").className, "pill info");
    assert.equal(element("s3DbVerPill").textContent, "卡牌数据版本 v7.2");
    assert.equal(element("s3DbVerPill").className, "pill info");
    run("state.meta.db_version = '7.1'; updateStudioMeta(state.meta);");
    // Release card header keeps ONLY 2 version pills (patch folded into APP版本 pill).
    assert.equal(element("propsPills").innerHTML.trim(), '<span class="pill info">APP版本 v1.4.0-beta1-Patch1</span>');
    assert.equal(run("derivedReleaseChannel()"), "beta");
    // Stable channel auto-derives when beta_number is empty.
    run("state.meta.props.beta_number = '';");
    assert.equal(run("derivedReleaseChannel()"), "stable");
    run("state.meta.props.beta_number = '1';");
    assert.equal(element("credSourceGithub").textContent, "Git 凭证");
    assert.equal(element("btnClearGithubToken").disabled, true);
    assert.equal(element("credSourceGitee").textContent, "已设置");
    assert.equal(element("btnClearGiteeToken").disabled, false);
    assert.equal(element("credSourceQq").textContent, "未配置");
    assert.equal(element("credSourceQq").className, "pill warn");
    assert.ok(settingsHtml.includes('id="btnVerifyCredentials"'));
    // QQ Docs single badge turns green ("pill ok") ONLY when BOTH token and file_id are configured.
    run("state.meta.credentials.keys.TENCENT_DOCS_TOKEN = { configured: true, source: 'override', has_override: true }; renderCredentialsSettings();");
    assert.equal(element("credSourceQq").textContent, "缺文档链接");
    assert.equal(element("credSourceQq").className, "pill warn");
    run("state.meta.credentials.keys.TENCENT_DOCS_FILE_ID = { configured: true, source: 'override', has_override: true }; renderCredentialsSettings();");
    assert.equal(element("credSourceQq").textContent, "已设置");
    assert.equal(element("credSourceQq").className, "pill ok");
    run("state.meta.credentials.keys.TENCENT_DOCS_TOKEN = { configured: false, source: 'none', has_override: false }; state.meta.credentials.keys.TENCENT_DOCS_FILE_ID = { configured: false, source: 'none', has_override: false }; renderCredentialsSettings();");

    assert.equal(element("patchNotesWrap").classList.contains("hidden"), false);
    // Lang*.resx is merged directly inside the language row; remote diff preview uses blue .alert.info, while actual sync uses green .alert.ok.
    run("state.qqRemoteDiff = { ok: true, configured: true, dry_run: true, has_changes: true, total_appends: 1, total_cell_updates: 0, total_insertions: 0, has_conflicts: false, sheets: { language: { sheet: 'language', appends: [{key:'GameVersion'}], cell_updates: [], row_insertions: [], conflicts: [], resx_sync_needed: true, resx_added_keys: ['GameVersion'], resx_updated_keys: [] } } }; renderQqRemoteBox();");
    assert.match(element("qqRemoteBox").innerHTML, /<details class="s3-result-details" open>[\s\S]*alert info[\s\S]*GameVersion[\s\S]*含 resx/);
    assert.doesNotMatch(element("qqRemoteBox").innerHTML, /btnSyncResxLang/);
    run("state.qqRemoteResult = { ok: true, configured: true, dry_run: false, has_changes: false, has_conflicts: false, sheets: {} }; renderQqRemoteBox();");
    assert.match(element("qqRemoteBox").innerHTML, /alert ok[\s\S]*在线同步与 6 表零差异校验通过/);
    run("state.qqRemoteResult = null; state.qqRemoteDiff = { ok: false, configured: true, error: 'MCP timeout', sheets: {} }; renderQqRemoteBox();");
    assert.match(element("qqRemoteBox").innerHTML, /远程预检失败：MCP timeout/);
    run("state.qqRemoteDiff = null; renderQqRemoteBox();");
    // Unconfigured QQ Docs buttons stay clickable and pop clear setup toast without network calls.
    assert.equal(element("btnQqRemoteDiff").disabled, false);
    assert.equal(element("btnQqRemoteSync").disabled, false);
    let qqCallsUnconf = 0;
    sandbox.fetch = async () => { qqCallsUnconf++; return response({ ok: true }); };
    await element("btnQqRemoteDiff").events.click();
    assert.equal(qqCallsUnconf, 0);
    assert.match(element("toast").textContent, /配置 QQ 文档/);
    assert.equal(element("btnReleaseExecute").disabled, true);

    // Strict Dry-Run & Publish Gate + .is-done button convergence (packaged_mode precision; btnOpsLaunch stays bright primary).
    run("state.batch = { version: 'v7.2', characters: [], actions: [], token_candidates: [], workflow_state: { applied: true, db_built: true, built: true, fast_verified: true, packaged: true, packaged_mode: 'full', eagle_synced: false, workbook_verified: false, release_dry_run_ok: true }, manual_checklist: {} }; state.testDecks = []; state.stage3Busy = false; state.activeJob = null; state.activeJobs.clear(); state.busyDomains.clear(); renderStage3();");
    assert.equal(element("btnReleaseDryRun").disabled, true);
    assert.match(element("btnReleaseDryRun").title, /Eagle 图库同步[\s\S]*QQ 文档 & 六表校验[\s\S]*核对并提交 Git/);
    assert.equal(element("btnReleaseExecute").disabled, true);
    assert.match(element("btnReleaseExecute").title, /Eagle 图库同步[\s\S]*QQ 文档 & 六表校验[\s\S]*核对并提交 Git/);
    assert.equal(element("btnOpsPkgFull").classList.contains("is-done"), true);
    assert.equal(element("btnOpsPkgPatch").classList.contains("is-done"), false);
    assert.equal(element("btnOpsLaunch").classList.contains("is-done"), false);
    assert.equal(element("btnEagleSync").classList.contains("is-done"), false);
    assert.equal(element("btnQqRemoteSync").classList.contains("is-done"), false);
    assert.match(element("releaseDryRunSummary").innerHTML, /s3-summary info[\s\S]*发布预演 Dry-Run 已通过/);
    run("state.batch.workflow_state.packaged_mode = 'patch'; state.batch.workflow_state.eagle_synced = true; state.batch.workflow_state.workbook_verified = true; toggleManualCheck('git_review_commit', true); renderStage3();");
    assert.equal(element("btnOpsPkgFull").classList.contains("is-done"), false);
    assert.equal(element("btnOpsPkgPatch").classList.contains("is-done"), true);
    assert.equal(element("btnEagleSync").classList.contains("is-done"), true);
    assert.equal(element("btnQqRemoteSync").classList.contains("is-done"), true);
    assert.equal(element("btnOpsLaunch").classList.contains("is-done"), false);
    assert.equal(element("btnReleaseDryRun").disabled, false);
    assert.equal(element("btnReleaseExecute").disabled, false);
    assert.equal(element("btnReleaseExecute").classList.contains("is-done"), false);

    // Ordered 8-item Flow Checklist with dashed arrows: Local -> Packaging -> Eagle -> QQ -> Git -> Publish -> Baidu -> Bilibili.
    const chkHtml = element("s3ManualChecklist").innerHTML;
    assert.equal((chkHtml.match(/class="s3-check-item/g) || []).length, 8);
    assert.equal((chkHtml.match(/class="s3-check-arrow/g) || []).length, 7);
    assert.doesNotMatch(chkHtml, /真机验收更新/);
    assert.match(chkHtml, /本地构建与回归[\s\S]*Release 打包[\s\S]*Eagle 图库同步[\s\S]*QQ 文档 &amp; 六表校验[\s\S]*核对并提交 Git[\s\S]*GitHub &amp; Gitee 发布[\s\S]*百度网盘全量包[\s\S]*B 站更新动态/);
    assert.equal((chkHtml.match(/class="s3-check-item[^"]*checked"/g) || []).length, 5);
    run("toggleManualCheck('baidu_pan', true); toggleManualCheck('bilibili_post', true);");
    assert.equal((element("s3ManualChecklist").innerHTML.match(/class="s3-check-item[^"]*checked"/g) || []).length, 7);
    assert.equal(run("state.batch.workflow_state.release_dry_run_ok"), true);

    // Step 5 (test_codes) marks done automatically on a no-new-card batch once steps 1-4 pass.
    assert.equal(run("deriveStage3StepStatus('test_codes')"), "done");
    run("renderTestCodes([{deck_index:1, key:7, code:'FALLBACK1', is_fallback:true}])");
    assert.match(element("testCodesBox").innerHTML, /随机回归码[\s\S]*Key=7[\s\S]*FALLBACK1/);
    assert.equal(element("btnGenTestCodes").textContent, "重新生成测试码");
    element("btnReleaseExecute").events.click();
    assert.equal(element("releaseConfirmModal").classList.contains("hidden"), false);
    assert.equal(element("btnConfirmReleaseExecute").disabled, true);
    element("releaseConfirmTagInput").events.input({ target: { value: "v1.3.14" } });
    assert.equal(element("btnConfirmReleaseExecute").disabled, true);
    element("releaseConfirmTagInput").events.input({ target: { value: "v1.4.0-beta1" } });
    assert.equal(element("btnConfirmReleaseExecute").disabled, false);
    element("btnCancelReleaseConfirm").events.click();
    assert.equal(element("releaseConfirmModal").classList.contains("hidden"), true);

    // Release dry-run failure pops clear toast + collapsible red error list WITHOUT forcing bottom log bar open.
    element("logBar").classList.add("collapsed");
    sandbox.fetch = async url => {
        if (url === "/api/ops/release-dry-run") {
            return { ok: false, status: 400, json: async () => ({ ok: false, errors: ["当前版本 v1.3.14 不大于线上最新版本 v1.3.14", "更新日志为空"], error: "当前版本 v1.3.14 不大于线上最新版本 v1.3.14；更新日志为空" }) };
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    await element("btnReleaseDryRun").events.click();
    assert.equal(element("logBar").classList.contains("collapsed"), true);
    assert.match(element("toast").textContent, /不大于线上最新版本/);
    assert.match(element("releaseDryRunSummary").innerHTML, /<details class="s3-result-details" open>[\s\S]*更新日志为空/);
    // Topbar globalTaskPill hides cleanly once tracked task finishes.
    assert.equal(element("globalTaskPill").classList.contains("hidden"), true);

    // TaskCenter updates persistent topbar pill nodes in-place: trackable task shows full text + progress bar + %,
    // while untrackable task shows full text + progress ring only (meter hidden).
    run("beginUiTask('demo', '打包完整安装包', { btnId: 'btnOpsPkgFull', busyText: '打包中...', pct: 55, detail: '压缩更新包 (Python/Assets/Patch)' });");
    assert.equal(element("globalTaskPill").classList.contains("hidden"), false);
    assert.equal(element("globalTaskText").textContent, "打包完整安装包 · 压缩更新包 (Python/Assets/Patch)");
    assert.equal(element("globalTaskMeter").classList.contains("hidden"), false);
    assert.equal(element("globalTaskBar").style.width, "55%");
    assert.equal(element("globalTaskPct").textContent, "55%");
    assert.equal(element("btnOpsPkgFull").disabled, true);
    assert.match(element("btnOpsPkgFull").innerHTML, /btn-spinner[\s\S]*打包中/);
    run("endUiTask('demo');");
    assert.equal(element("globalTaskPill").classList.contains("hidden"), true);

    run("beginUiTask('indet', '检查 Eagle 缺失', { btnId: 'btnEagleCheck', busyText: '检查中...' });");
    assert.equal(element("globalTaskPill").classList.contains("hidden"), false);
    assert.equal(element("globalTaskText").textContent, "检查 Eagle 缺失");
    assert.equal(element("globalTaskMeter").classList.contains("hidden"), true);
    assert.equal(element("globalTaskPct").textContent, "");
    run("endUiTask('indet');");
    assert.equal(element("globalTaskPill").classList.contains("hidden"), true);

    // Stage 2 nav and overview card row both skip /batch-images/ for missing images (eliminating 404 spam).
    run("state.batch.token_candidates = [{ 'zh-HANS': '无图衍生', icon_name: 'obc_missing', card_image_health: { ok: false }, decision: 'ignore_non_hand' }]; renderStage2Nav();");
    assert.match(element("s2NavList").innerHTML, /nav-thumb-empty/);
    assert.doesNotMatch(element("s2NavList").innerHTML, /obc_missing/);
    assert.doesNotMatch(run("renderLumiRowHtml({ 'zh-HANS': '无图衍生', icon_name: 'obc_missing', card_image_health: { ok: false } })"), /obc_missing/);

    // Local dry-run pass renders blue .s3-summary.info; Eagle read-only renders blue .alert.info vs live sync green .alert.ok.
    sandbox.fetch = async url => {
        if (url.endsWith("/dry-run")) {
            return response({ ok: true, summary: { csv_and_meta_writes: 3, image_writes: 2 }, rollback_info: { available: false } });
        }
        if (url === "/api/ops/release-dry-run") {
            return response({ ok: true, remote_version_check: { remote_latest: "v1.3.14" }, warnings: [] });
        }
        if (url.startsWith("/api/batch/")) {
            return response({ ok: true, batch: JSON.parse(run("JSON.stringify(state.batch)")) });
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    run("state.version = 'v7.2'; state.online = true; setDirty(false);");
    await element("btnDryRun").events.click();
    assert.equal(element("s3LastSummary").className, "s3-summary info");
    await element("btnReleaseDryRun").events.click();
    assert.match(element("releaseDryRunSummary").innerHTML, /alert info[\s\S]*发布预演 Dry-Run 通过/);
    run("state.s3ReleaseSummary = null; state.batch.workflow_state.release_published = true; renderStage3();");
    assert.equal(element("btnReleaseExecute").classList.contains("is-done"), true);
    assert.match(element("btnReleaseExecute").innerHTML, /已完成发布/);
    assert.match(element("releaseDryRunSummary").innerHTML, /s3-summary ok[\s\S]*已完成线上发布/);
    run("state.batch.workflow_state.release_published = false;");

    // Eagle result renders blue .alert.info on read-only preview and green .alert.ok on actual sync.
    run("renderEagleResult({ ok: true, dry_run: true, eagle_version: '4.0', total_to_add: 0, added: 0, planned: { tokens: { local_count: 65, eagle_count: 65, to_add: [] } } });");
    assert.match(element("eagleResultBox").innerHTML, /<details class="s3-result-details" open>[\s\S]*alert info[\s\S]*tokens/);
    run("renderEagleResult({ ok: true, dry_run: false, eagle_version: '4.0', total_to_add: 1, added: 1, planned: { tokens: { local_count: 65, eagle_count: 65, to_add: [] } } });");
    assert.match(element("eagleResultBox").innerHTML, /alert ok[\s\S]*已写入/);

    // Manual on-demand credential validity probe refreshes local status + verifies online ONLY on explicit button click.
    let statusCalls = 0;
    let verifyCalls = 0;
    sandbox.fetch = async (url, opts) => {
        if (url === "/api/credentials") {
            statusCalls++;
            return response({ ok: true, keys: run("state.meta.credentials.keys"), github_configured: true, gitee_configured: true, release_configured: true, qq_docs_configured: false });
        }
        if (url === "/api/credentials/verify") {
            verifyCalls++;
            return response({
                ok: true,
                results: {
                    GITHUB_TOKEN: { configured: true, ok: true, status: "valid", message: "有效（可发布）" },
                    GITEE_TOKEN: { configured: true, ok: false, status: "invalid", message: "令牌无效 (401)" },
                    QQ_DOCS: { configured: false, ok: false, status: "missing", message: "未配置" },
                },
            });
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    assert.equal(verifyCalls, 0);
    await element("btnVerifyCredentials").events.click();
    assert.equal(statusCalls, 1);
    assert.equal(verifyCalls, 1);
    assert.match(element("credVerifyGithub").innerHTML, /有效/);
    assert.match(element("credVerifyGitee").innerHTML, /令牌无效/);
    assert.equal(element("credVerifyGitee").className, "cred-verify err");

    // Fixed local .xlsx button posts empty payload (backend defaults to cards/【七圣】多语言文本&卡牌数据.xlsx).
    const wbPayloads = [];
    sandbox.fetch = async (url, opts) => {
        if (url.endsWith("/verify-workbook")) {
            wbPayloads.push(JSON.parse(opts.body));
            return response({ ok: true, result: { ok: true, tables: [] } });
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    run("state.version = 'v7.2'; setDirty(false)");
    await element("btnVerifyWorkbook").events.click();
    assert.deepEqual(wbPayloads, [{}]);

    // Eagle auto-refresh flips pill from offline to online quietly.
    let eagleOnline = false;
    sandbox.fetch = async url => {
        if (url.startsWith("/api/eagle/status")) {
            return response(eagleOnline
                ? { ok: true, skipped: false, reachable: true, eagle_version: "4.0", total_to_add: 2 }
                : { ok: true, skipped: true, reachable: false, reason: "offline" });
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    run("state.online = true;");
    await run("refreshEagleOnlineStatus(true, true)");
    assert.match(element("s3EagleOnlinePill").innerHTML, /Eagle 未启动/);
    eagleOnline = true;
    await run("refreshEagleOnlineStatus(true, true)");
    assert.match(element("s3EagleOnlinePill").innerHTML, /Eagle 在线/);
}

function tokenOrderChecks() {
    run(`const tokSaves = []; scheduleAutoSave = immediate => tokSaves.push(immediate);
        state.reviewHints = null; state.s2Mode = 'detail'; state.enrichingTokenIdx = null;
        state.meta = {
            ...(state.meta || {}),
            existing_token_next_id: 58,
            existing_cards: {
                token: [
                    { id: 58, 'zh-HANS': '月笼协奏' },
                    { id: 59, 'zh-HANS': '烈风终坠' },
                    { id: 60, 'zh-HANS': '愚人众・冰萤' },
                ],
            },
        };
        state.batch = {
            version: 'v7.2', workflow_state: { fetched: true, applied: false },
            characters: [], actions: [], tokens: [],
            token_candidates: [
                { 'zh-HANS': '烈风终坠', source: 'yatta_detail', decision: 'include', type: 'Token', element: 'Anemo', cost: '1', snapshot_top: 250 },
                { 'zh-HANS': '藏品・膨膨兽', source: 'obc_ch234', decision: 'pending', type: 'Token', element: 'Same', cost: '0', snapshot_top: 250 },
                { 'zh-HANS': '月笼协奏', source: 'obc_ch234', decision: 'include', type: 'Token', element: 'Hydro', cost: '1', snapshot_top: 250 },
                { 'zh-HANS': '愚人众·冰萤', source: 'obc_ch234', decision: 'include', type: 'Token', element: 'Cryo', cost: '1', snapshot_top: 250 },
                { 'zh-HANS': '愚人众・冰萤', source: 'obc_ch234', decision: 'include', type: 'Token', element: 'Cryo', cost: '1', snapshot_top: 250 },
                { 'zh-HANS': '忽略测试', source: 'obc_ch234', decision: 'ignore_non_hand', type: 'Token', element: 'Same', cost: '0', snapshot_top: 250 },
            ],
        };
        resetUndo(); selectItem('token_candidates', 0);`);

    const previewIds = () => JSON.parse(run("JSON.stringify([...computeTokenPreviewIds().entries()])"));
    // Projected IDs skip pending/ignored and deduplicate middle-dot variants just like apply.py.
    assert.deepEqual(previewIds(), [[0, 58], [2, 59], [3, 60]]);
    assert.match(element("s2NavList").innerHTML, /词典关联 · #58/);
    assert.match(element("s2NavList").innerHTML, /OBC 增量 · #59/);
    assert.match(element("s2NavList").innerHTML, /OBC 增量 · #60/);
    assert.match(element("s2NavList").innerHTML, /token-draggable/);
    assert.match(element("s2CenterActions").innerHTML, /预计 #58/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveTokenUp"[^>]*disabled/);
    assert.doesNotMatch(element("s2CenterActions").innerHTML, /id="btnMoveTokenDown"[^>]*disabled/);

    // Moving selected token down updates order, selection index, preview IDs, undo stack, and saves immediately.
    run("moveTokenCandidate(0, 1)");
    assert.equal(run("state.selected.index"), 1);
    assert.equal(run("state.batch.token_candidates[1]['zh-HANS']"), "烈风终坠");
    assert.deepEqual(previewIds(), [[1, 58], [2, 59], [3, 60]]);
    assert.equal(run("tokSaves.length"), 1);
    assert.equal(run("tokSaves[0]"), true);

    // Drag-reordering another token above the selected item shifts selected.index and updates projected IDs.
    run("reorderTokenCandidate(2, 0)");
    assert.equal(run("state.batch.token_candidates[0]['zh-HANS']"), "月笼协奏");
    assert.equal(run("state.selected.index"), 2);
    assert.equal(run("state.batch.token_candidates[2]['zh-HANS']"), "烈风终坠");
    assert.deepEqual(previewIds(), [[0, 58], [2, 59], [3, 60]]);
    assert.match(element("s2CenterActions").innerHTML, /预计 #59/);

    // Undo restores previous order and preview IDs cleanly.
    run("undoDraftEdit()");
    assert.equal(run("state.batch.token_candidates[1]['zh-HANS']"), "烈风终坠");
    assert.deepEqual(previewIds(), [[1, 58], [2, 59], [3, 60]]);

    // Editing zh-HANS updates the top-bar preview ID pill when deduplication changes.
    run("selectItem('token_candidates', 4)");
    assert.doesNotMatch(element("s2CenterActions").innerHTML, /预计 #/);
    run("editField('token_candidates', 4, 'zh-HANS', '独立新衍生', true)");
    assert.match(element("s2CenterActions").innerHTML, /预计 #61/);

    // Enriching guard blocks reordering and disables Up/Down buttons.
    run("state.enrichingTokenIdx = 2; renderSelectedDetail(); reorderTokenCandidate(0, 1);");
    assert.equal(run("state.batch.token_candidates[1]['zh-HANS']"), "烈风终坠");
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveTokenUp"[^>]*disabled/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveTokenDown"[^>]*disabled/);

    // Applied state pins IDs from existing_cards.token, shows 已入库 #N, disables drag & reorder.
    run("state.enrichingTokenIdx = null; state.batch.workflow_state.applied = true; selectItem('token_candidates', 3); reorderTokenCandidate(3, 0);");
    assert.equal(run("state.batch.token_candidates[3]['zh-HANS']"), "愚人众·冰萤");
    assert.deepEqual(previewIds(), [[1, 59], [2, 58], [3, 60]]);
    assert.match(element("s2CenterActions").innerHTML, /已入库 #60/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveTokenUp"[^>]*disabled/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveTokenDown"[^>]*disabled/);
    assert.doesNotMatch(element("s2NavList").innerHTML, /token-draggable/);

    // Overview renders included tokens below a divider in both undecoded and decoded modes (unified row style, deduped).
    run(`state.batch.workflow_state.applied = false;
        state.batch.actions = [{ 'zh-HANS': '行动甲', type: 'Event', element: 'Same', cost: '1', share_id: '639', snapshot_top: 250 }];
        showOverview();`);
    let ovPreview = element("s2PreviewBody").innerHTML;
    assert.match(ovPreview, /action-slots-list[\s\S]*行动甲[\s\S]*overview-token-divider[\s\S]*衍生牌[\s\S]*overview-tokens-list/);
    assert.match(ovPreview, /overview-action-tile overview-token-tile" data-token-idx="1"[\s\S]*#58[\s\S]*onclick="selectItem\('token_candidates',1\)"[\s\S]*烈风终坠/);
    assert.match(ovPreview, /data-token-idx="2"[\s\S]*#59[\s\S]*月笼协奏[\s\S]*data-token-idx="3"[\s\S]*#60[\s\S]*愚人众·冰萤[\s\S]*data-token-idx="4"[\s\S]*#61[\s\S]*独立新衍生/);
    assert.doesNotMatch(ovPreview, /藏品・膨膨兽|忽略测试/);
    // Decoded deck + onlyNewCards still keeps included tokens visible below the divider.
    run(`state.batch.share_codes = {
            input_codes: ['code-tok'],
            analysis: {
                ordered_new_char_sids: [], ordered_new_action_sids: [639],
                decoded_decks: [{
                    index: 0, code: 'code-tok', characters: [],
                    actions: [{ share_id: 639, kind: 'new' }, { share_id: 61, kind: 'known', known_name: '派蒙', count: 2, internal_id: 10, element: 'Same', cost: '3' }],
                }],
            },
        };
        state.onlyNewCards = true;
        renderCardListOverview();`);
    ovPreview = element("s2PreviewBody").innerHTML;
    assert.doesNotMatch(ovPreview, /派蒙/);
    assert.match(ovPreview, /data-slot-sid="639"[\s\S]*overview-token-divider[\s\S]*overview-tokens-list[\s\S]*烈风终坠/);
    // When no tokens are included, no divider is rendered.
    run("state.onlyNewCards = false; state.batch.token_candidates.forEach(c => { c.decision = 'ignore_non_hand'; }); renderCardListOverview();");
    assert.doesNotMatch(element("s2PreviewBody").innerHTML, /overview-token-divider|overview-tokens-list/);
    run("scheduleAutoSave = () => {};");
}

async function rehearsalPolishChecks() {
    const response = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
    run("state.meta.credentials ||= {};");

    // 1. AI review compatibility with default-included (decision_auto=true) tokens.
    run(`state.batch = {
        version: 'v7.2', workflow_state: { fetched: true }, characters: [], actions: [], patches: [],
        token_candidates: [
            { 'zh-HANS': '自动默认衍生', decision: 'include', decision_auto: true, type: 'Token', element: 'Same', cost: '0' },
            { 'zh-HANS': '手动确认衍生', decision: 'include', decision_auto: false, type: 'Token', element: 'Same', cost: '0' },
        ],
    }; state.reviewHints = {
        token_decisions: [
            { name: '自动默认衍生', decision: 'ignore_non_hand', reason: '非手牌' },
            { name: '手动确认衍生', decision: 'ignore_non_hand', reason: '非手牌' },
        ],
    };`);
    assert.equal(run("hintStatus(hintItems()[0])"), "pending");
    assert.equal(run("hintStatus(hintItems()[1])"), "overridden");
    run("setTokenDecision(0, 'include');");
    assert.equal(run("state.batch.token_candidates[0].decision_auto"), false);
    assert.equal(run("hintStatus(hintItems()[0])"), "overridden");

    // 2. Stage 2 artifacts_reviewed & patches_reviewed confirmation flips left-rail dots from warn -> ok.
    run(`state.reviewHints = null; state.s2Mode = 'detail'; state.batch = {
        version: 'v7.2', workflow_state: { fetched: true, artifacts_reviewed: false, patches_reviewed: false },
        characters: [], actions: [], token_candidates: [],
        artifacts_plan: { anchor_internal_id: 104, has_new_artifacts: true, ordered_entries: [
            { internal_id: 500, 'zh-HANS': '新圣遗物', is_new: true },
            { internal_id: 104, 'zh-HANS': '破冰踏雪的回音', is_new: false },
        ] },
        patches: [{ card_kind: 'action', card_id: 1, card_name: '测试改费', field: 'cost', old_value: '2', new_value: '1', accepted: true }],
    }; renderStage2Nav();`);
    assert.match(element("s2NavList").innerHTML, /圣遗物排序（锚点 104）[\s\S]*dot-warn/);
    assert.match(element("s2NavList").innerHTML, /旧卡属性变动[\s\S]*dot-warn/);
    run("confirmArtifactsReviewed(); confirmPatchesReviewed();");
    assert.equal(run("state.batch.workflow_state.artifacts_reviewed"), true);
    assert.equal(run("state.batch.workflow_state.patches_reviewed"), true);
    assert.doesNotMatch(element("s2NavList").innerHTML, /圣遗物排序（锚点 104）[\s\S]*?dot-warn/);
    assert.match(element("s2NavList").innerHTML, /圣遗物排序（锚点 104）[\s\S]*dot-ok/);
    assert.match(element("s2NavList").innerHTML, /旧卡属性变动[\s\S]*dot-ok/);

    // 3. Stage 3 pending token hard-block disables Dry-Run / Apply / One-Click Pipeline and explains why;
    // once resolved, Dry-Run unlocks immediately while Apply / Pipeline wait for Stage 2 checklist confirmation.
    run(`state.batch = {
        version: 'v7.2', workflow_state: { fetched: true, applied: false },
        characters: [], actions: [], patches: [],
        token_candidates: [{ 'zh-HANS': '待定衍生卡', 'en-US': 'Pending Tok', decision: 'pending', decision_auto: true, type: 'Token', element: 'Same', cost: '0', card_image_health: { ok: true } }],
    }; state.reviewHints = null; state.s2SeenSnapshots.clear(); state.s3Summary = null; state.online = true; state.stage3Busy = false; state.activeJobs.clear(); state.busyDomains.clear(); renderStage3();`);
    assert.equal(element("btnDryRun").disabled, true);
    assert.equal(element("btnApplyBuild").disabled, true);
    assert.equal(element("btnRunAllPipeline").disabled, true);
    assert.match(element("s3LastSummary").innerHTML, /待定衍生卡/);
    run("state.batch.token_candidates[0].decision = 'include'; renderStage3();");
    assert.equal(element("btnDryRun").disabled, false);
    assert.equal(element("btnApplyBuild").disabled, true);
    assert.equal(element("btnRunAllPipeline").disabled, true);
    assert.match(element("btnApplyBuild").title, /需先在阶段 2 顶部核对清单完成确认/);
    assert.match(element("btnRunAllPipeline").title, /需先在阶段 2 顶部核对清单完成确认/);
    assert.equal(element("s3LastSummary").className, "s3-summary hidden");
    assert.equal(element("s3LastSummary").innerHTML, "");
    run("state.batch.workflow_state.triage_reviewed = true; state.batch.workflow_state.snapshots_reviewed = true; renderStage3();");
    assert.equal(element("btnDryRun").disabled, false);
    assert.equal(element("btnApplyBuild").disabled, false);
    assert.equal(element("btnRunAllPipeline").disabled, false);
    assert.equal(element("btnApplyBuild").title, "");
    assert.equal(element("btnRunAllPipeline").title, "");

    // 4. Relocated inline props validation, Beta=0 stable normalization, auto-save, and Option A remote confirm.
    run(`state.meta.props = { version_number: '1.3.14', beta_number: '', patch_number: '0', informational_version: '1.3.14', tag: 'v1.3.14' };
        syncPropsInputs(true);`);
    element("propVersionInput").value = "1.4.0";
    element("propBetaInput").value = "0";
    element("propPatchInput").value = "0";
    run("renderPropsDraftStatus();");
    assert.equal(element("propVersionInput").classList.contains("invalid"), false);
    assert.match(element("propsDraftStatus").innerHTML, /待生效[\s\S]*v1\.4\.0[\s\S]*正式版/);

    element("propVersionInput").value = "bad-ver";
    run("renderPropsDraftStatus();");
    assert.equal(element("propVersionInput").classList.contains("invalid"), true);
    assert.equal(await run("ensurePropsReadyBeforeAction({ checkRemote: true })"), false);

    element("propVersionInput").value = "1.4.0";
    element("propBetaInput").value = "0";
    element("propPatchInput").value = "0";
    const propCalls = [];
    sandbox.fetch = async (url, opts) => {
        if (!url.startsWith("/api/logs")) propCalls.push(url);
        if (url === "/api/props/check-remote") {
            return response({ ok: true, remote_ok: false, local: "v1.4.0", remote_latest: "v1.4.0", error: "当前版本 v1.4.0 不大于线上最新版本 v1.4.0", warnings: [] });
        }
        if (url === "/api/props") {
            return response({ ok: true, props: { version_number: "1.4.0", beta_number: "", patch_number: "0", informational_version: "1.4.0", tag: "v1.4.0" } });
        }
        return response({ ok: true });
    };
    let confirmPrompt = "";
    sandbox.confirm = msg => { confirmPrompt = msg; return false; };
    assert.equal(await run("ensurePropsReadyBeforeAction({ checkRemote: true })"), false);
    assert.match(confirmPrompt, /不大于线上最新版本/);
    assert.deepEqual(propCalls, ["/api/props/check-remote"]);

    sandbox.confirm = () => true;
    assert.equal(await run("ensurePropsReadyBeforeAction({ checkRemote: true })"), true);
    assert.deepEqual(propCalls, ["/api/props/check-remote", "/api/props/check-remote", "/api/props"]);
    assert.equal(run("state.meta.props.tag"), "v1.4.0");

    // 5. Scoped domain concurrency: build_pkg leaves eagle & qq_docs enabled; cards_write blocks all; downgrade unlocks them.
    run("state.batch.workflow_state = { fetched: true, applied: true, db_built: true, built: true, fast_verified: true, packaged: true, eagle_synced: true, workbook_verified: true }; state.batch.manual_checklist = { git_review_commit: true }; state.meta.credentials.qq_docs_configured = true;");
    run("beginDomainBusy('build_pkg'); renderStage3();");
    assert.equal(element("btnOpsBuild").disabled, true);
    assert.equal(element("btnOpsPkgPatch").disabled, true);
    assert.equal(element("btnReleaseDryRun").disabled, true);
    assert.equal(element("btnEagleSync").disabled, false);
    assert.equal(element("btnQqRemoteDiff").disabled, false);
    run("endDomainBusy('build_pkg'); state.activeJobs.set('job-cw1', { id: 'job-cw1', domain: 'cards_write', timer: null, taskKey: 'job:job-cw1' }); beginDomainBusy('cards_write'); renderStage3();");
    assert.equal(element("btnEagleSync").disabled, true);
    assert.equal(element("btnQqRemoteDiff").disabled, true);
    run("downgradeJobDomain('job-cw1', 'build_pkg');");
    assert.equal(element("btnOpsBuild").disabled, true);
    assert.equal(element("btnEagleSync").disabled, false);
    assert.equal(element("btnQqRemoteDiff").disabled, false);
    run("state.activeJobs.delete('job-cw1'); endDomainBusy('build_pkg'); renderStage3();");

    // 6. Collapsible multi-task topbar pill: >=2 concurrent tasks display tasks[0] + '+1 ▾' and expand popover with all tasks.
    run("state.uiTasks.clear(); beginUiTask('t1', '打包完整安装包', { pct: 40, detail: '压缩中' }); beginUiTask('t2', '同步 Eagle 图库', {});");
    assert.equal(element("globalTaskPill").classList.contains("hidden"), false);
    assert.equal(element("globalTaskText").textContent, "打包完整安装包 · 压缩中");
    assert.equal(element("globalTaskMore").classList.contains("hidden"), false);
    assert.equal(element("globalTaskMore").textContent, "+1 ▾");
    assert.equal(element("taskListPopover").classList.contains("hidden"), true);
    element("globalTaskPill").events.click({ stopPropagation() {} });
    assert.equal(element("taskListPopover").classList.contains("hidden"), false);
    assert.match(element("taskListPopover").innerHTML, /并发任务进度 \(2\)/);
    assert.match(element("taskListPopover").innerHTML, /打包完整安装包[\s\S]*40%[\s\S]*同步 Eagle 图库/);
    run("endUiTask('t1');");
    assert.equal(element("globalTaskText").textContent, "同步 Eagle 图库");
    assert.equal(element("globalTaskMore").classList.contains("hidden"), true);
    assert.equal(element("taskListPopover").classList.contains("hidden"), true);
    run("endUiTask('t2');");
    assert.equal(element("globalTaskPill").classList.contains("hidden"), true);

    // 7. classifyLogLine does not flag expected --smoke-resources self-test or exit-3 PASS lines as red errors.
    assert.notEqual(run("classifyLogLine('[12:12:41.584] [Error] Failed to dispose a retired game watcher cleanly')"), "log-err");
    assert.notEqual(run("classifyLogLine('[exit 3]（含预期 OBSERVED/XFAIL 已知缺陷，核心回归全部通过）')"), "log-err");
    assert.equal(run("classifyLogLine('[exit 1]')"), "log-err");
    assert.equal(run("classifyLogLine('ERROR: build failed')"), "log-err");

    // 8. Stage 2 top global checklist: dynamic items, per-card snapshot seen M/N, two-part jump/check,
    // Strategy A Stage 3 gate (no redundant Stage 3 banner, unlock after applied), and simplified PatchN.md label.
    run(`state.version = 'v7.2'; state.reviewHints = null; state.s2SeenSnapshots.clear(); state.s3Summary = null;
        state.batch = {
            version: 'v7.2',
            workflow_state: { fetched: true, applied: false, share_ids_reviewed: false, snapshots_reviewed: false, triage_reviewed: false, artifacts_reviewed: false, patches_reviewed: false },
            characters: [{ 'zh-HANS': '测试角色', 'en-US': 'Test Char', element: 'Pyro', share_id: '101', card_image_health: { ok: true }, avatar_image_health: { ok: true } }],
            actions: [{ 'zh-HANS': '测试行动', 'en-US': '', type: 'Event', cost: '1', element: 'Same', share_id: '201', icon_name: 'act_1', snapshot_top: 250, card_image_health: { ok: true } }],
            token_candidates: [{ 'zh-HANS': '测试衍生', 'en-US': 'Test Tok', decision: 'include', decision_auto: true, type: 'Token', cost: '0', element: 'Same', icon_name: 'tok_1', snapshot_top: 250, card_image_health: { ok: true } }],
            artifacts_plan: { anchor_internal_id: 104, has_new_artifacts: false, ordered_entries: [] },
            patches: [],
        };
        renderStage2(); renderStage3();`);
    // Dynamic visibility: artifacts & patches & ai_hints are omitted when absent.
    const s2FlowHtml = element("s2ChecklistFlow").innerHTML;
    assert.match(s2FlowHtml, /图片与字段[\s\S]*分享码排序[\s\S]*衍生卡收录与排序[\s\S]*裁剪预览 \(0\/2\)/);
    assert.doesNotMatch(s2FlowHtml, /AI 核对建议|圣遗物排序|旧卡变动/);
    // Missing en-US flags images_fields as error and jumpStage2Check selects the broken action card.
    assert.equal(run("computeStage2ChecklistItems().find(i => i.id === 'images_fields').done"), false);
    run("jumpStage2Check('images_fields')");
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.selected)")), { kind: "actions", index: 0 });
    // Visiting actions[0] counts as 1/2 snapshot seen (does NOT prematurely complete snapshots_reviewed).
    assert.equal(run("state.batch.workflow_state.snapshots_reviewed"), false);
    assert.match(element("s2ChecklistFlow").innerHTML, /裁剪预览 \(1\/2\)/);
    // Fix missing en-US -> images_fields turns green automatically.
    run("editField('actions', 0, 'en-US', 'Test Act', true)");
    assert.equal(run("computeStage2ChecklistItems().find(i => i.id === 'images_fields').done"), true);
    // Jumping to snapshots goes to the next unseen card (token_candidates[0]), completing 2/2 -> snapshots_reviewed = true.
    run("jumpStage2Check('snapshots')");
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.selected)")), { kind: "token_candidates", index: 0 });
    assert.equal(run("state.batch.workflow_state.snapshots_reviewed"), true);
    // Unchecking snapshots clears seen set & restores 0/2.
    run("toggleStage2Check('snapshots', false)");
    assert.equal(run("state.batch.workflow_state.snapshots_reviewed"), false);
    assert.match(element("s2ChecklistFlow").innerHTML, /裁剪预览 \(0\/2\)/);
    // Confirm all remaining Stage 2 items -> Stage 2 topbar badge turns green immediately & Stage 3 unlocks cleanly.
    assert.equal(element("s2Badge").innerHTML, "2");
    run("toggleStage2Check('share_ids', true); toggleStage2Check('tokens', true); toggleStage2Check('snapshots', true);");
    assert.match(element("s2Badge").innerHTML, /<svg/);
    run("switchStage(3);");
    assert.equal(run("getMissingStage2Checklist().length"), 0);
    assert.equal(element("btnApplyBuild").disabled, false);
    assert.equal(element("btnRunAllPipeline").disabled, false);
    // Unchecking a Stage 2 item reverts topbar badge back to "2" (rework flow).
    run("toggleStage2Check('snapshots', false);");
    assert.equal(element("s2Badge").innerHTML, "2");
    // Once applied === true, Stage 2 badge stays checked & Stage 3 resume is never blocked.
    run("state.batch.workflow_state.applied = true; state.batch.workflow_state.snapshots_reviewed = false; updateTopStageBadges(); renderStage3();");
    assert.match(element("s2Badge").innerHTML, /<svg/);
    assert.equal(run("getMissingStage2Checklist().length"), 0);
    assert.equal(element("btnRunAllPipeline").disabled, false);
    // PatchN.md label no longer shows invalid separator text.
    element("propVersionInput").value = "1.4.0";
    element("propBetaInput").value = "";
    element("propPatchInput").value = "2";
    run("renderPropsDraftStatus()");
    assert.equal(element("patchNotesLabel").textContent, "热修补丁说明（Patch2.md）");
    assert.doesNotMatch(element("patchNotesLabel").textContent, /三语分隔符/);

    // 9. Graceful Studio shutdown from Settings popover: blocked while jobs active, shuts down cleanly when idle.
    const shutdownCalls = [];
    const prevFetchShutdown = sandbox.fetch;
    sandbox.fetch = async (url, opts) => {
        if (url === "/api/shutdown") {
            shutdownCalls.push(url);
            return response({ ok: true, message: "Card Studio 服务正在关闭..." });
        }
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    sandbox.confirm = () => true;
    run("state.online = true; state.dirty = false; state.pendingSave = false; state.shuttingDown = false; state.busyDomains.clear(); state.activeJobs.clear(); beginDomainBusy('build_pkg');");
    await run("shutdownStudioServer()");
    assert.equal(shutdownCalls.length, 0);
    run("endDomainBusy('build_pkg');");
    await run("shutdownStudioServer()");
    assert.deepEqual(shutdownCalls, ["/api/shutdown"]);
    assert.equal(run("state.shuttingDown"), true);
    assert.equal(run("state.online"), false);
    assert.match(element("disconnectBannerText").textContent, /已手动关闭/);
    run("state.shuttingDown = false;");
    sandbox.fetch = prevFetchShutdown;

    // 10. Action cards: left rail sorted by share_id, drag/up-down swaps share_id bidirectionally with Overview,
    // Ctrl+Z undo, empty/dup guard, does not auto-check share_ids_reviewed, and locks after applied.
    run(`state.reviewHints = null; state.s2Mode = 'detail'; resetUndo();
        state.batch = {
            version: 'v7.2',
            workflow_state: { fetched: true, applied: false, share_ids_reviewed: false, snapshots_reviewed: false },
            characters: [],
            actions: [
                { 'zh-HANS': '浮槃之歌', 'en-US': 'Streaming Song', type: 'ArcaneLegend', element: 'Same', cost: '2', snapshot_top: 130, share_id: '637', icon_name: 'a7', card_image_health: { ok: true } },
                { 'zh-HANS': '彩特琳德', 'en-US': 'Zeitlind', type: 'Companion', element: 'Same', cost: '0', snapshot_top: 110, share_id: '635', icon_name: 'a5', card_image_health: { ok: true } },
                { 'zh-HANS': '燃烧祝佑', 'en-US': 'Burning', type: 'Transfiguration', element: 'Same', cost: '2', snapshot_top: 180, share_id: '636', icon_name: 'a6', card_image_health: { ok: true } },
            ],
            token_candidates: [],
            patches: [],
            share_codes: {
                input_codes: ['CODE_DEMO'],
                initial_ids: { characters: [], actions: ['637', '635', '636'] },
                analysis: {
                    ordered_new_char_sids: [],
                    ordered_new_action_sids: [635, 636, 637],
                    decoded_decks: [{
                        index: 0, code: 'CODE_DEMO', characters: [],
                        actions: [
                            { share_id: 635, count: 1, kind: 'new' },
                            { share_id: 636, count: 1, kind: 'new' },
                            { share_id: 637, count: 1, kind: 'new' },
                        ],
                    }],
                },
            },
        };
        selectItem('actions', 0);`);
    // Left rail sorts actions ascending by share_id: 635 -> 636 -> 637.
    assert.match(element("s2NavList").innerHTML, /彩特琳德[\s\S]*#635[\s\S]*燃烧祝佑[\s\S]*#636[\s\S]*浮槃之歌[\s\S]*#637/);
    assert.match(element("s2NavList").innerHTML, /action-draggable/);
    assert.deepEqual(JSON.parse(run("JSON.stringify(getFlatNavOrder().filter(x => x.kind === 'actions').map(x => x.index))")), [1, 2, 0]);
    // Index 0 (浮槃之歌, #637) is visually last -> Up enabled, Down disabled.
    assert.doesNotMatch(element("s2CenterActions").innerHTML, /id="btnMoveActionUp"[^>]*disabled/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveActionDown"[^>]*disabled/);
    // Move Up swaps #637 <-> #636 without changing array indices and keeps share_ids_reviewed false.
    run("moveActionOrder(0, -1)");
    assert.equal(run("state.batch.actions[0].share_id"), "636");
    assert.equal(run("state.batch.actions[2].share_id"), "637");
    assert.equal(run("state.batch.actions[1].share_id"), "635");
    assert.deepEqual(JSON.parse(run("JSON.stringify(state.selected)")), { kind: "actions", index: 0 });
    assert.equal(run("state.batch.workflow_state.share_ids_reviewed"), false);
    assert.match(element("s2NavList").innerHTML, /彩特琳德[\s\S]*#635[\s\S]*浮槃之歌[\s\S]*#636[\s\S]*燃烧祝佑[\s\S]*#637/);
    // Switching to Overview immediately reflects the updated #636/#637 slots & enables Reset Order.
    run("showOverview()");
    assert.match(element("s2PreviewBody").innerHTML, /data-slot-sid="635"[\s\S]*彩特琳德[\s\S]*data-slot-sid="636"[\s\S]*浮槃之歌[\s\S]*data-slot-sid="637"[\s\S]*燃烧祝佑/);
    assert.equal(run("isShareOrderModified(state.batch)"), true);
    // Dragging in Overview updates share_id and immediately re-sorts left rail bidirectionally.
    run("reorderShareSlots('actions', 0, 2); renderStage2();");
    assert.equal(run("state.batch.actions[0].share_id"), "635");
    assert.equal(run("state.batch.actions[2].share_id"), "636");
    assert.equal(run("state.batch.actions[1].share_id"), "637");
    assert.match(element("s2NavList").innerHTML, /浮槃之歌[\s\S]*#635[\s\S]*燃烧祝佑[\s\S]*#636[\s\S]*彩特琳德[\s\S]*#637/);
    // Undo restores previous order cleanly.
    run("undoDraftEdit(); renderStage2();");
    assert.equal(run("state.batch.actions[1].share_id"), "635");
    assert.equal(run("state.batch.actions[0].share_id"), "636");
    // Duplicate share_id refuses reorder cleanly.
    run("state.batch.actions[0].share_id = '635'; reorderActionOrder(0, 2);");
    assert.equal(run("state.batch.actions[2].share_id"), "637");
    // Applied batch disables left-rail action drag and detail up/down buttons.
    run("state.batch.actions[0].share_id = '636'; state.batch.workflow_state.applied = true; selectItem('actions', 0);");
    assert.doesNotMatch(element("s2NavList").innerHTML, /action-draggable/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveActionUp"[^>]*disabled/);
    assert.match(element("s2CenterActions").innerHTML, /id="btnMoveActionDown"[^>]*disabled/);
}
async function appOnlyChecks() {
    const response = data => ({ ok: true, status: 200, json: async () => data });
    const props = { version_number: "1.3.15", beta_number: "1", patch_number: "0", informational_version: "1.3.15-beta1", tag: "v1.3.15-beta1" };
    let authoritative = {
        mode: "app_only", version: "_app_release", app_props_key: "1.3.15|1|0", workflow_state: {},
        characters: [], actions: [], tokens: [], token_candidates: [], patches: [],
        changelog_draft: "notes", patch_notes_draft: "patch", manual_checklist: {},
    };
    const calls = [];
    let drift = { available: true, missing_in_csv: [], value_diffs: [], csv_only: ["Historical"] };
    sandbox.fetch = async (url, opts) => {
        calls.push({ url, body: opts?.body ? JSON.parse(opts.body) : null });
        if (url === "/api/state") return response({ ok: true, props, language_resx_drift: drift, credentials: { qq_docs_configured: true } });
        if (url === "/api/batch/_app_release") return response({ ok: true, batch: JSON.parse(JSON.stringify(authoritative)) });
        if (url === "/api/batch/_app_release/save") return response({ ok: true, batch: JSON.parse(JSON.stringify(authoritative)) });
        return response({ ok: true, lines: [], next_seq: 0 });
    };
    run(`state.version = ''; state.batch = null; state.batches = []; state.pendingSave = false; state.dirty = false;
        state.online = true; state.busyDomains.clear(); state.activeJobs.clear(); state.uiTasks.clear();
        updateStudioMeta = realUpdateStudioMeta; scheduleAutoSave = () => {}; flushAutoSave = async () => true;
        renderBatchSelect();`);
    assert.equal(element("batchSelect").classList.contains("hidden"), false);
    assert.match(element("batchSelect").innerHTML, /^<option value="" disabled selected>/);
    assert.equal(element("batchSelect").value, "");
    element("fetchVersion").value = "7.3";
    await element("batchSelect").events.change({ target: { value: "_app_release" } });
    assert.equal(run("state.stage"), 3);
    assert.ok(calls.some(c => c.url === "/api/state"));
    assert.equal(element("fetchVersion").value, "7.3");
    run("updateTopStageBadges(); renderStage1(); renderStage3();");
    assert.equal(element('[data-stage="2"]').disabled, true);
    assert.equal(element("s1Badge").innerHTML, "1");
    assert.equal(element("s2Badge").innerHTML, "2");
    for (const id of ["btnDryRun", "btnApplyBuild", "btnRollback", "btnGenTestCodes", "testCodesBox", "s3EagleCard", "s3QqDocsCard", "btnLoadQqPaste"]) {
        assert.equal(element(id).classList.contains("hidden"), true, id);
    }
    assert.equal(element("s3LocalAcceptRow").style.gridTemplateColumns, "1fr");
    assert.match(element("btnRunAllPipeline").innerHTML, /一键编译与回归/);
    assert.match(element("btnOpsVerifyFast").innerHTML, /冒烟与单测回归/);
    assert.equal(run("getActiveChecklistItems().length"), 6);
    assert.equal(run("getActiveChecklistItems().filter(i => i.prereq).length"), 3);
    assert.equal(run("getActiveChecklistItems().filter(i => i.check).every(i => i.kind === 'auto')"), true);
    assert.match(element("s3ManualChecklist").innerHTML, /auto[\s\S]*disabled/);
    run("state.batch.manual_checklist.local_pipeline = true;");
    assert.equal(run("isChecklistItemChecked(getActiveChecklistItems()[0], {}, state.batch.manual_checklist)"), false);
    run("switchStage(1); renderStage1();");
    assert.equal(run("state.stage"), 1);
    assert.equal(element("btnToggleAnn").disabled, true);
    assert.equal(element("draftActions").classList.contains("hidden"), true);
    assert.doesNotMatch(element("s1KpiStrip").innerHTML, /onclick=/);
    run("switchStage(2);");
    assert.equal(run("state.stage"), 1);
    run("autoPickStageAndSelection(); state.batch.token_candidates = [{decision:'pending'}]; renderStage3Local();");
    assert.equal(element("btnRunAllPipeline").disabled, false);
    run("state.batch.workflow_state = {built:true}; renderStage3Local();");
    assert.match(element("btnRunAllPipeline").innerHTML, /继续执行剩余流程/);
    run("state.batch.workflow_state = {built:true,fast_verified:true,packaged:true,release_dry_run_ok:true}; state.batch.manual_checklist.git_review_commit = true; renderStage3(); updateTopStageBadges();");
    assert.match(element("btnRunAllPipeline").innerHTML, /本地构建已通过/);
    assert.equal(element("btnReleaseDryRun").disabled, false);
    assert.match(element("s3Badge").innerHTML, /svg/);
    for (const value of [
        { available: true, missing_in_csv: ["A", "B"], value_diffs: ["C"] },
        { available: true, error: "missing language.csv" },
    ]) {
        run(`state.meta.language_resx_drift = ${JSON.stringify(value)}; renderStage3(); updateTopStageBadges();`);
        assert.equal(run("getActiveChecklistItems().length"), 7);
        assert.equal(element("s3QqDocsCard").classList.contains("hidden"), false);
        assert.equal(element("s3ResxDriftPill").classList.contains("hidden"), false);
        assert.equal(element("btnReleaseDryRun").disabled, true);
        assert.equal(element("s3Badge").innerHTML, "3");
    }
    run(`state.meta.language_resx_drift = {available:true}; state.batch.workflow_state.qq_sync_pending = true; renderStage3();`);
    assert.equal(run("getActiveChecklistItems().length"), 7);
    assert.equal(element("s3ResxDriftPill").textContent, "待完成 QQ 同步");
    run("state.batch.workflow_state.qq_sync_pending = false; state.batch.workflow_state.workbook_verified = true; renderStage3();");
    assert.equal(run("getActiveChecklistItems().length"), 7);
    assert.equal(element("s3ResxDriftPill").classList.contains("hidden"), true);
    assert.equal(element("btnReleaseDryRun").disabled, false);

    run("resetUndo(); pushUndoSnapshot(); state.batch.changelog_draft = 'edited'; state.batch.workflow_state.release_dry_run_ok = true; undoDraftEdit();");
    assert.equal(run("state.batch.workflow_state.release_dry_run_ok"), false);
    run("pushUndoSnapshot(); state.batch.patch_notes_draft = 'edited patch'; state.batch.workflow_state.release_dry_run_ok = true; undoDraftEdit();");
    assert.equal(run("state.batch.workflow_state.release_dry_run_ok"), false);
    authoritative = { ...authoritative, app_props_key: "1.3.15|1|1", workflow_state: { qq_sync_pending: true } };
    run("pushUndoSnapshot(); state.batch.changelog_draft = 'unsaved local notes'; state.pendingSave = true;");
    await run("refreshQqWorkflow('_app_release')");
    assert.equal(run("state.batch.changelog_draft"), "unsaved local notes");
    assert.equal(run("state.batch.app_props_key"), "1.3.15|1|1");
    assert.equal(run("state.undoStack.length"), 0);
    assert.equal(run("Object.keys(state.batch.manual_checklist).length"), 0);
    assert.equal(run("state.batch.workflow_state.qq_sync_pending"), true);
    run("renderStage3();");
    assert.equal(element("s3QqDocsCard").classList.contains("hidden"), false);

    const jobCallbacks = [];
    sandbox.captureAppJob = (...args) => jobCallbacks.push(args);
    run("const savedAppPolling = startJobPolling; startJobPolling = (...args) => captureAppJob(...args); state.pendingSave = false; state.dirty = false;");
    sandbox.fetch = async url => {
        if (url === "/api/qq-docs/sync" || url === "/api/qq-docs/diff") return response({ ok: true, job_id: "qq-job" });
        if (url === "/api/state") return response({ ok: true, props, language_resx_drift: drift, credentials: { qq_docs_configured: true } });
        if (url === "/api/batch/_app_release") return response({ ok: true, batch: JSON.parse(JSON.stringify(authoritative)) });
        return response({ ok: true, lines: [] });
    };
    sandbox.confirm = () => true;
    for (const id of ["btnQqRemoteSync", "btnQqRemoteDiff"]) {
        await element(id).events.click();
        const callbacks = jobCallbacks.pop();
        assert.ok(callbacks, id);
        run("state.batch.changelog_draft = 'still editing'; state.pendingSave = true; state.batch.workflow_state.qq_sync_pending = false;");
        await callbacks[2]({ error: "partial failure" });
        assert.equal(run("state.batch.workflow_state.qq_sync_pending"), true);
        assert.equal(run("state.batch.changelog_draft"), "still editing");
        assert.equal(element("s3QqDocsCard").classList.contains("hidden"), false);
        run("state.pendingSave = false;");
    }
    sandbox.fetch = async (url, opts) => {
        if (url === "/api/batch/_app_release/run-stage3-pipeline") return response({ ok: true, job_id: "build-job" });
        if (url === "/api/props") {
            authoritative = { ...authoritative, app_props_key: "1.3.15|1|2", manual_checklist: {}, workflow_state: {} };
            return response({ ok: true, changed: true, props: { ...props, patch_number: "2" }, batch: authoritative });
        }
        if (url === "/api/batch/_app_release/save") {
            const body = JSON.parse(opts.body);
            calls.push({ url, body });
            authoritative = { ...authoritative, changelog_draft: body.changelog_draft, patch_notes_draft: body.patch_notes_draft };
            return response({ ok: true, batch: authoritative });
        }
        return response({ ok: true, lines: [] });
    };
    run("state.batch.workflow_state = {}; state.pipelineProgress = null; syncPropsInputs(true);");
    await element("btnRunAllPipeline").events.click();
    const pipeline = jobCallbacks.pop();
    assert.equal(pipeline[3].domain, "build_pkg");
    assert.equal(run("state.pipelineProgress.map(s => s.id).join(',')"), "build,verify");
    run("state.batch.manual_checklist.git_review_commit = true; pushUndoSnapshot();");
    element("propPatchInput").value = "2";
    assert.equal(await run("ensurePropsReadyBeforeAction()"), true);
    assert.equal(run("state.batch.app_props_key"), "1.3.15|1|2");
    assert.equal(run("Object.keys(state.batch.manual_checklist).length"), 0);
    assert.equal(run("state.undoStack.length"), 0);
    run("state.pendingSave = true; state.dirty = true; saveQueued = false; saveInFlight = null;");
    await run("realFlushAutoSave()");
    const saved = calls.filter(c => c.url === "/api/batch/_app_release/save").pop();
    assert.equal(saved.body.app_props_key, "1.3.15|1|2");
    assert.equal(run("state.pendingSave"), false);
    run("startJobPolling = savedAppPolling;");

    // Newly introduced Lang*.resx drift discovered via Dry-Run or Execute rejection refreshes metadata/workflow,
    // reveals the QQ Docs recovery card and checklist item, and preserves unsaved draft notes.
    const rejectCalls = [];
    let nextDrift = { available: true, missing_in_csv: ["LateEditedKey"], value_diffs: [] };
    let nextAuth = {
        mode: "app_only", version: "_app_release", app_props_key: "1.3.15|1|2",
        workflow_state: { built: true, fast_verified: true, packaged: true, packaged_mode: "patch", qq_sync_pending: true, workbook_verified: false, release_dry_run_ok: false },
        changelog_draft: "saved notes", patch_notes_draft: "saved patch", manual_checklist: { git_review_commit: true },
    };
    sandbox.fetch = async (url) => {
        rejectCalls.push(url);
        if (url === "/api/ops/release-dry-run" || url === "/api/ops/release-execute") {
            return { ok: false, status: 400, json: async () => ({ ok: false, error: "Lang*.resx 尚未完成 QQ 文档同步与六表校验，请先完成同步。" }) };
        }
        if (url === "/api/state") return response({ ok: true, props: { ...props, patch_number: "2" }, language_resx_drift: nextDrift, credentials: { qq_docs_configured: true, release_configured: true } });
        if (url === "/api/batch/_app_release") return response({ ok: true, batch: JSON.parse(JSON.stringify(nextAuth)) });
        return response({ ok: true, lines: [] });
    };
    run(`state.version = '_app_release';
        state.meta = { props: ${JSON.stringify({ ...props, patch_number: "2" })}, language_resx_drift: { available: true, missing_in_csv: [], value_diffs: [] }, credentials: { qq_docs_configured: true, release_configured: true } };
        state.batch = { mode: 'app_only', version: '_app_release', app_props_key: '1.3.15|1|2',
            workflow_state: { built: true, fast_verified: true, packaged: true, packaged_mode: 'patch', release_dry_run_ok: true },
            changelog_draft: 'unsaved dry-run notes', patch_notes_draft: 'unsaved dry-run patch', manual_checklist: { git_review_commit: true } };
        state.pendingSave = false; state.dirty = false; renderStage3();`);
    element("changelogInput").value = "unsaved dry-run notes";
    element("patchNotesInput").value = "unsaved dry-run patch";
    assert.equal(element("s3QqDocsCard").classList.contains("hidden"), true);
    await element("btnReleaseDryRun").events.click();
    assert.ok(rejectCalls.includes("/api/state"), "Dry-Run rejection must refresh /api/state");
    assert.ok(rejectCalls.includes("/api/batch/_app_release"), "Dry-Run rejection must refresh /api/batch/_app_release");
    assert.equal(element("s3QqDocsCard").classList.contains("hidden"), false);
    assert.equal(element("s3ResxDriftPill").classList.contains("hidden"), false);
    assert.equal(run("getActiveChecklistItems().length"), 7);
    assert.equal(element("btnReleaseDryRun").disabled, true);
    assert.equal(run("state.batch.changelog_draft"), "unsaved dry-run notes");
    assert.equal(run("state.batch.patch_notes_draft"), "unsaved dry-run patch");
    assert.equal(run("state.s3ReleaseSummary.kind"), "err");

    // Repeat for Execute 400 rejection starting from a clean snapshot.
    rejectCalls.length = 0;
    run(`state.meta.language_resx_drift = { available: true, missing_in_csv: [], value_diffs: [] };
        state.batch.workflow_state = { built: true, fast_verified: true, packaged: true, packaged_mode: 'patch', release_dry_run_ok: true };
        state.batch.changelog_draft = 'unsaved execute notes'; state.batch.patch_notes_draft = 'unsaved execute patch';
        renderStage3();`);
    element("releaseConfirmTagInput").value = "v1.3.15-beta1";
    element("changelogInput").value = "unsaved execute notes";
    element("patchNotesInput").value = "unsaved execute patch";
    assert.equal(element("s3QqDocsCard").classList.contains("hidden"), true);
    await element("btnConfirmReleaseExecute").events.click();
    assert.ok(rejectCalls.includes("/api/state"), "Execute rejection must refresh /api/state");
    assert.ok(rejectCalls.includes("/api/batch/_app_release"), "Execute rejection must refresh /api/batch/_app_release");
    assert.equal(element("s3QqDocsCard").classList.contains("hidden"), false);
    assert.equal(element("s3ResxDriftPill").classList.contains("hidden"), false);
    assert.equal(run("state.batch.changelog_draft"), "unsaved execute notes");
    assert.equal(run("state.batch.patch_notes_draft"), "unsaved execute patch");
    assert.equal(run("state.s3ReleaseSummary.kind"), "err");

    run("state.version = 'v7.2'; state.batch = {workflow_state:{},characters:[],actions:[],token_candidates:[],patches:[]}; renderStage3(); updateTopStageBadges();");
    assert.equal(run("getActiveChecklistItems().length"), 8);
    assert.equal(element('[data-stage="2"]').disabled, false);
    assert.equal(element("s3LocalAcceptRow").style.gridTemplateColumns, "");
    for (const id of ["btnDryRun", "btnApplyBuild", "btnGenTestCodes", "testCodesBox", "s3EagleCard", "s3QqDocsCard", "btnLoadQqPaste"]) {
        assert.equal(element(id).classList.contains("hidden"), false, id);
    }
}

checks().catch(error => { console.error(error); process.exitCode = 1; });

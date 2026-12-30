// Multi-device render invariants for dashboard.js — runs in plain Node (no framework).
//
// Why this exists: the combined "Claude + Codex" tab is rendered by code paths SEPARATE
// from the single tabs (bmScopedHalf vs bmScopedRep) and is repainted by several timers.
// Two shipped bugs lived exactly here: (1) bmScopedHalf ignored remote devices' burn,
// (2) liveGaugeTick repainted with raw local halves and clobbered the cross-device
// aggregate every 5s (the "correct then $0" flicker). These run only with 2+ devices —
// which can't be reproduced on one dev machine — so they slipped past the Python tests.
//
// This harness evaluates the real dashboard.js with stubbed browser globals, feeds it a
// 2-device fixture (PC runs Claude, Mac runs Codex; each idle on the other source), and
// asserts the combined tab equals the single tab at EVERY window, and that the gauge value
// is the cross-device aggregate (never local-only). It would have caught both bugs.

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import assert from "node:assert/strict";

const __dirname = dirname(fileURLToPath(import.meta.url));
const JS_PATH = join(__dirname, "..", "burnmeter", "static", "dashboard.js");
const code = readFileSync(JS_PATH, "utf8");

// ---- stub browser globals so dashboard.js evaluates without a DOM ----
function stubEl() {
  return new Proxy(function () {}, {
    get(_t, k) {
      if (k === "classList") return { toggle() {}, add() {}, remove() {}, contains: () => false };
      if (k === "style") return {};
      if (k === "dataset") return {};
      if (k === "querySelectorAll") return () => [];
      if (k === "querySelector") return () => stubEl();
      if (k === "addEventListener" || k === "removeEventListener" || k === "appendChild") return () => {};
      if (k === "textContent" || k === "innerHTML" || k === "value") return "";
      return stubEl();
    },
    set() { return true; },
    apply() { return stubEl(); },
  });
}
const store = new Map();
const localStorageStub = {
  getItem: (k) => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
  clear: () => store.clear(),
};
const documentStub = {
  addEventListener() {}, removeEventListener() {},
  getElementById: () => stubEl(), querySelector: () => stubEl(), querySelectorAll: () => [],
  documentElement: { style: { setProperty() {} } },
  title: "", body: stubEl(), createElement: () => stubEl(),
};
const windowStub = {
  addEventListener() {}, removeEventListener() {}, matchMedia: () => ({ matches: false, addEventListener() {} }),
  __charts: {}, __reportCache: {}, location: { href: "", reload() {} },
};

globalThis.window = windowStub;
globalThis.document = documentStub;
globalThis.localStorage = localStorageStub;
globalThis.fetch = () => Promise.resolve({ ok: false, json: () => Promise.resolve({}) });
globalThis.Chart = function () { return { destroy() {} }; };
globalThis.setInterval = () => 0;
globalThis.setTimeout = () => 0;
globalThis.requestAnimationFrame = () => 0;
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.location = windowStub.location;

// Evaluate dashboard.js and capture the pure functions under test. Function declarations
// are local to the wrapper; the appended assignment captures them out.
const run = new Function(
  code + "\n; globalThis.__BM = { bmScopedHalf, bmScopedRep, bmDeviceAgg, bmDeviceAggFresh, liveBurnRate, bmPathParts, bmProjCell, liveWhere, refresh, fetchT, renderPricingNote, modelDisplay, bmNewChart, renderOverviewFleet, renderDeviceBreakdown, renderCombinedFleet, bmDur, bmChatCost, computeGaugeSpec, drawGaugeSvg, bmOnlineState, bmSnapFresh, proSyncNote, proDevicesHtml, proNote, proNoteHtml, proSignedInHeader, renderChats, bmChatList, showWarming, shareStats, sharePlanLine, shareText, bmCodexLimits, resetIn, fmtMoneyCell, alertLevelOf, bmWaitingNote, bmWaitingHint };"
);
run();
const { bmScopedHalf, bmScopedRep, liveBurnRate, bmPathParts, bmProjCell, liveWhere } = globalThis.__BM;

// ---- fixture: 2 devices. PC (this) runs Claude only; Mac runs Codex only. ----
const WINS = ["0.0833", "0.25", "1", "2", "4", "6"];
const macCodexBBH = { "0.0833": 21.58, "0.25": 18.0, "1": 14.15, "2": 10.48, "4": 6.91, "6": 6.5 };
const pcClaudeBBH = { "0.0833": 94.08, "0.25": 70.0, "1": 50.0, "2": 42.74, "4": 30.0, "6": 25.0 };
const zero = { "0.0833": 0, "0.25": 0, "1": 0, "2": 0, "4": 0, "6": 0 };

const mkLocal = (bbh, source) => ({
  _meta: { source, version: "test" },
  record_count: 1000,
  forecast: { burn_rates_by_hours: { ...bbh }, burn_rate_per_hour_recent: bbh["2"],
              recent_costs: [], today: { so_far: 1 }, month: { so_far: 10 } },
  totals: { cost_usd: 100, total_tokens: 1e6, cache_hit_rate: 0.9 },
  burn_rate_zones: { typical: 4, busy: 12, heavy: 25, max: 50 },
  recent_turns: [],
  cache_efficiency: { usd_saved: 100, usd_on_cache: 10, full_equiv_usd: 110, discount_pct: 0.909 },
  daily: [{ date: "2026-06-21", cost_usd: 7 }],
});
const mkSnap = (bbh) => ({
  burn_rates_by_hours: { ...bbh }, burn_rate_per_hour: bbh["2"],
  today_cost: 1, month_so_far: 10, lifetime_cost: 100, lifetime_tokens: 1e6,
  cache_hit_rate: 0.9, record_count: 1000, recent: [],
  cache_efficiency: { usd_saved: 50, usd_on_cache: 5, full_equiv_usd: 55, discount_pct: 0.909 },
  daily: [{ d: "2026-06-21", c: 4 }],
});
const devicesCache = {
  this_device: "PC",
  devices: [
    { device_id: "PC", label: "PC", os: "Windows", _updated_at: new Date(Date.now() - 5000).toISOString(), sources: { claude: mkSnap(pcClaudeBBH), codex: mkSnap(zero) } },
    { device_id: "MAC", label: "Mac", os: "Darwin", _updated_at: new Date(Date.now() - 90_000).toISOString(), sources: { claude: mkSnap(zero), codex: mkSnap(macCodexBBH) } },
  ],
};
// Mac is actively running a Codex model (30s ago) + ran another 10min ago.
const recentISO = new Date(Date.now() - 30_000).toISOString();
const oldISO = new Date(Date.now() - 600_000).toISOString();
devicesCache.devices[1].sources.codex.live = [
  { model_id: "gpt-5.5", tokens_per_min: 28000, messages: 5, cost_per_hour: 24, last_seen: recentISO, project: "Decentralized_AI", project_dir: "/Users/cihan/dev/Decentralized_AI", chat: "DAI Agent Training" },
  { model_id: "gpt-5.5-mini", tokens_per_min: 1000, messages: 1, cost_per_hour: 2, last_seen: oldISO, project: "Decentralized_AI", project_dir: "/Users/cihan/dev/Decentralized_AI" },
];
window.__devicesCache = devicesCache;

const clLocal = mkLocal(pcClaudeBBH, "claude");
const cxLocal = mkLocal(zero, "codex");
clLocal.live_active_models_by_window = {}; cxLocal.live_active_models_by_window = {};

let passed = 0;
const near = (a, b) => Math.abs(a - b) < 1e-6;

// === TEST 1: combined-tab burn == single-tab burn, every source, every window, scope=all ===
for (const [source, local, remoteBBH] of [["codex", cxLocal, macCodexBBH], ["claude", clLocal, pcClaudeBBH]]) {
  window.__scope = "all";
  window.__source = source;
  for (const W of WINS) {
    store.set("burnmeter_burn_hours_" + source, W);
    // single tab
    window.__lastReport = local;
    const single = bmScopedRep(local).forecast.burn_rate_per_hour_recent;
    // combined tab
    window.__lastReport = { _combined: true, claude: clLocal, codex: cxLocal };
    const half = bmScopedHalf(local, source);
    const combinedAgg = half.forecast.burn_rates_by_hours[W];
    const combinedGauge = liveBurnRate(half.forecast, W); // what the 5s tick + renderCombined paint
    assert.ok(near(single, combinedAgg),
      `combined==single mismatch [${source} ${W}]: single=${single} combinedAgg=${combinedAgg}`);
    assert.ok(near(combinedGauge, combinedAgg),
      `gauge!=aggregate [${source} ${W}]: gauge=${combinedGauge} agg=${combinedAgg} (liveBurnRate must read the aggregate, not local recent_costs)`);
    passed += 2;
  }
}

// === TEST 2: the exact flicker scenario — PC viewing combined Codex must show Mac's burn, NOT 0 ===
window.__scope = "all"; window.__source = "codex";
store.set("burnmeter_burn_hours_codex", "0.0833");
window.__lastReport = { _combined: true, claude: clLocal, codex: cxLocal };
const cxHalf = bmScopedHalf(cxLocal, "codex");
const cxGauge = liveBurnRate(cxHalf.forecast, "0.0833");
assert.ok(near(cxGauge, macCodexBBH["0.0833"]),
  `FLICKER REGRESSION: PC combined Codex 5m gauge=${cxGauge}, expected Mac's ${macCodexBBH["0.0833"]} (must NOT be local-only 0)`);
assert.ok(cxHalf.forecast.recent_costs === null,
  "bmScopedHalf must null recent_costs so liveBurnRate uses the cross-device aggregate");
passed += 2;

// === TEST 3: scope = a specific remote device shows THAT device's burn ===
window.__scope = "MAC"; window.__source = "codex";
store.set("burnmeter_burn_hours_codex", "1");
const macOnly = bmScopedHalf(cxLocal, "codex");
assert.ok(near(macOnly.forecast.burn_rates_by_hours["1"], macCodexBBH["1"]),
  `remote-device scope wrong: got ${macOnly.forecast.burn_rates_by_hours["1"]} expected ${macCodexBBH["1"]}`);
passed += 1;

// === TEST 4: static guard — periodic gauge repaint must NOT use raw report halves ===
const lgt = code.slice(code.indexOf("function liveGaugeTick"), code.indexOf("function liveGaugeTick") + 700);
assert.ok(/bmScopedHalf\(\s*rep\.claude/.test(lgt) && /bmScopedHalf\(\s*rep\.codex/.test(lgt),
  "liveGaugeTick must repaint the combined gauge via bmScopedHalf(rep.claude/codex), not raw halves");
assert.ok(!/paintBurnGauge\([^)]*\},\s*rep\.(claude|codex),/.test(lgt),
  "liveGaugeTick must not pass a raw report half straight to paintBurnGauge");
passed += 2;

// === TEST 5: combined Codex live panel shows the Mac's RUNNING model (cross-device) ===
window.__scope = "all"; window.__source = "codex";
window.__lastReport = { _combined: true, claude: clLocal, codex: cxLocal };
const cxHalf2 = bmScopedHalf(cxLocal, "codex");
const live5 = ((cxHalf2.live_active_models_by_window || {})["5"] || {}).models || [];
const macRunning = live5.find((m) => m.device === "Mac" && m.model_id === "gpt-5.5");
assert.ok(macRunning, "combined Codex 'Live active model' (5m) must include the Mac's running model");
assert.ok(macRunning.seconds_since_last <= 300, `recomputed seconds_since_last out of window: ${macRunning?.seconds_since_last}`);
// the 10-minute-old model must NOT appear in the 5m window, but SHOULD in 15m
const stale5 = live5.find((m) => m.model_id === "gpt-5.5-mini");
assert.ok(!stale5, "a 10m-old model must not show in the 5m live window");
const live15 = ((cxHalf2.live_active_models_by_window || {})["15"] || {}).models || [];
assert.ok(live15.find((m) => m.model_id === "gpt-5.5-mini"), "a 10m-old model SHOULD show in the 15m window");
passed += 3;

// === TEST 6: single-tab scoped rep (bmScopedRep) also carries cross-device live models ===
window.__scope = "all"; window.__source = "codex";
window.__lastReport = cxLocal;
const sr = bmScopedRep(cxLocal);
const sr5 = ((sr.live_active_models_by_window || {})["5"] || {}).models || [];
assert.ok(sr5.find((m) => m.device === "Mac" && m.model_id === "gpt-5.5"),
  "single-tab scoped rep must also include the Mac's running model (refresh/picker paths use it)");
passed += 1;

// === TEST 7: bmPathParts splits dir into folder name + compact path + full (hover) ===
const pp1 = bmPathParts("/Users/cihan/dev/BURNMETER/repo", "repo");
assert.equal(pp1.name, "repo", "name = basename");
assert.equal(pp1.sub, "…/dev/BURNMETER", `sub should be last-2 parent segments, got ${pp1.sub}`);
assert.equal(pp1.full, "/Users/cihan/dev/BURNMETER/repo", "full = whole path for hover");
const pp2 = bmPathParts("C:\\work\\repo", "repo");
assert.equal(pp2.sub, "C:/work", `backslash parent (last-2 segments), got ${pp2.sub}`);
const pp3 = bmPathParts("", "repo");
assert.ok(pp3.name === "repo" && pp3.sub === "", "empty dir → name only, no sub");
const pp4 = bmPathParts(null, null);
assert.equal(pp4.name, "unknown", "null dir+label → 'unknown', no throw");
passed += 5;

// === TEST 8: project_dir flows through the live-model merge (path shown cross-device) ===
window.__scope = "all"; window.__source = "codex";
window.__lastReport = { _combined: true, claude: clLocal, codex: cxLocal };
const cxHalf3 = bmScopedHalf(cxLocal, "codex");
const macRun = (((cxHalf3.live_active_models_by_window || {})["5"] || {}).models || []).find((m) => m.device === "Mac");
assert.ok(macRun && macRun.project_dir === "/Users/cihan/dev/Decentralized_AI",
  `remote live model must carry project_dir, got ${macRun && macRun.project_dir}`);
passed += 1;

// === TEST 9: liveBurnRate uses the frozen per-window value, not the live recent_costs recompute ===
// (keeps the gauge needle == the breakdown == the all-devices contribution — no drift)
const fcMix = { burn_rates_by_hours: { "2": 50 }, recent_costs: [[Date.now() / 1000 - 60, 999]], burn_rate_per_hour_recent: 7 };
assert.equal(liveBurnRate(fcMix, "2"), 50, "must use burn_rates_by_hours[window], not recompute from recent_costs");
const fcNoByh = { recent_costs: [[Date.now() / 1000 - 60, 10]], burn_rate_per_hour_recent: 7 };
assert.ok(liveBurnRate(fcNoByh, "1") > 0, "falls back to recent_costs when burn_rates_by_hours absent");
passed += 2;

// === TEST 10: fleet Cache savings + daily sparkline SUM across devices; staleness set ===
window.__scope = "all"; window.__source = "claude"; window.__lastReport = clLocal;
store.set("burnmeter_burn_hours_claude", "2");
const srAll = bmScopedRep(clLocal);
assert.ok(near(srAll.cache_efficiency.usd_saved, 150),
  `fleet cache usd_saved must SUM (PC 100 + Mac 50 = 150), got ${srAll.cache_efficiency.usd_saved}`);
assert.ok(srAll.cache_efficiency.discount_pct > 0, "fleet discount_pct recomputed from sum");
assert.ok(srAll.daily.length === 1 && near(srAll.daily[0].cost_usd, 11),
  `fleet daily must sum per-date (PC 7 + Mac 4 = 11), got ${JSON.stringify(srAll.daily)}`);
assert.ok(window.__scopedAsOf === null, "ALL scope must NOT set __scopedAsOf (local half is live → no false 'synced Xm ago')");
passed += 3;
window.__scope = "MAC"; bmScopedRep(clLocal);
assert.ok(window.__scopedAsOf, "a specific REMOTE device scope DOES set __scopedAsOf (all data is as-of-last-sync)");
window.__scope = "this"; bmScopedRep(clLocal);
assert.ok(window.__scopedAsOf === null, "scope=this clears __scopedAsOf (local data is live)");
passed += 2;

// === TEST 11: bmRefreshHero (scope-change re-render) MUST re-render the cache card + daily chart
// — else they freeze at the this-device value while the KPI shows fleet (the v0.1.71 regression). ===
const brh = code.slice(code.indexOf("function bmRefreshHero"), code.indexOf("function bmRefreshHero") + 600);
assert.ok(/renderCache\(\s*h\s*\)/.test(brh), "bmRefreshHero must call renderCache(h) so the card matches the scoped KPI");
assert.ok(/renderDaily\(\s*h\s*\)/.test(brh), "bmRefreshHero must call renderDaily(h) so the chart matches the scoped KPI");
passed += 2;

// === TEST 12: chat title (sohbet adı) flows through merge + renders big with folder·path sub ===
window.__scope = "all"; window.__source = "codex";
window.__lastReport = { _combined: true, claude: clLocal, codex: cxLocal };
const cxHalf4 = bmScopedHalf(cxLocal, "codex");
const macLive = (((cxHalf4.live_active_models_by_window || {})["5"] || {}).models || []).find((m) => m.device === "Mac");
assert.equal(macLive && macLive.chat, "DAI Agent Training", "remote live model must carry the chat title through bmMergeLive");
const lw = liveWhere(macLive);
assert.ok(lw.includes("DAI Agent Training"), "liveWhere must show the chat title");
assert.ok(lw.includes("Decentralized_AI"), "liveWhere sub must still show the folder");
const cell = bmProjCell("/x/y/repo", "repo", null, "World Intelligence");
assert.ok(cell.includes('bm-proj-name">World Intelligence<'), "bmProjCell: chat title is the BIG name");
assert.ok(/bm-proj-sub">repo/.test(cell), "bmProjCell: folder moves to the sub line under the chat");
const cellNoChat = bmProjCell("/x/y/repo", "repo", null, null);
assert.ok(cellNoChat.includes('bm-proj-name">repo<') && !cellNoChat.includes("World"), "no chat → folder-big fallback unchanged");
passed += 5;

// === TEST 13: bmShowSection derives valid sections from the DOM, never a hardcoded list ===
// (v0.3.0 bug: "chats" wasn't in the hardcoded whitelist → the nav button silently no-oped)
const bss = code.slice(code.indexOf("window.bmShowSection"), code.indexOf("window.bmShowSection") + 500);
assert.ok(bss.includes('querySelectorAll("main > .section")'),
  "bmShowSection must derive the valid-section list from the DOM");
assert.ok(!/valid = \[\s*"overview"/.test(bss), "no hardcoded section whitelist");
// every section in the HTML must have a matching nav button and vice versa
const html = readFileSync(join(__dirname, "..", "burnmeter", "static", "dashboard.html"), "utf8");
const sections = [...html.matchAll(/class="section[^"]*" data-section="([^"]+)"/g)].map(m => m[1]);
const navs = [...html.matchAll(/nav-item[^>]*data-section="([^"]+)"/g)].map(m => m[1]);
navs.forEach(n => assert.ok(sections.includes(n), `nav "${n}" has no matching section`));
passed += 2 + navs.length;

// === TEST 14: the poll loop must be un-wedgeable (v0.3.1 live-data freeze bug) ===
// Shipped bug: refresh() latched a boolean __refreshInFlight and fetched with no
// timeout; one hung fetch (sleep/resume, dead keep-alive) wedged the flag forever —
// every 10s tick silently no-oped until the user "touched" the app. These guards
// pin the three layers of the fix: bounded fetches, zombie takeover, wake hooks.

// (a) every report fetch goes through the aborting wrapper — no bare fetch may hang
assert.ok(code.includes("function fetchT("), "fetchT (AbortController wrapper) must exist");
const lrf = code.slice(code.indexOf("async function loadReportFor"), code.indexOf("async function loadReportFor") + 700);
assert.ok(lrf.includes("fetchT("), "loadReportFor must use the timeout fetch, never bare fetch");
const rfBody = code.slice(code.indexOf("async function refresh"), code.indexOf("async function refresh") + 2600);
assert.ok(rfBody.includes("__refreshToken"), "refresh must use ownership tokens (stale-paint guard)");
assert.ok(rfBody.includes("__refreshStartedMs"), "refresh must timestamp in-flight polls (zombie takeover)");

// (b) wake hooks: shell-callable + page wiring for visibility/focus/online/sleep-gap
assert.ok(code.includes("window.__bmWake"), "__bmWake self-heal hook must exist");
assert.ok(code.includes('"visibilitychange"') || code.includes("'visibilitychange'"), "visibilitychange revive must be wired");
assert.ok(code.includes('"online"') || code.includes("'online'"), "online revive must be wired");
assert.ok(code.includes("__bmHeartMs"), "sleep detector (heartbeat gap) must be wired");
assert.ok(code.includes("__syncDevicesBusy"), "renderSyncDevices must have an anti-stacking guard");
passed += 8;

// === TEST 15 (behavioral): a wedged flag is TAKEN OVER; a fresh in-flight is respected ===
let fetchCalls = 0;
const okReport = () => ({ ok: true, json: async () => ({ _meta: { source: "claude" }, record_count: 1, forecast: { burn_rates_by_hours: {} } }) });
globalThis.fetch = () => { fetchCalls++; return Promise.resolve(okReport()); };
globalThis.setTimeout = (fn, ms) => 0;            // fetch resolves instantly; no timer needed
globalThis.clearTimeout = () => {};
window.__source = "claude";
window.__scope = "all";
window.__renderSig = null;

// fresh in-flight (started 5s ago) → tick must respect the lock and NOT fetch
window.__refreshInFlight = true;
window.__refreshStartedMs = Date.now() - 5_000;
await globalThis.__BM.refresh(false);
assert.equal(fetchCalls, 0, "a FRESH in-flight poll must still be respected (no stampede)");

// wedged in-flight (started 2min ago — the shipped freeze) → tick must TAKE OVER
window.__refreshStartedMs = Date.now() - 120_000;
await globalThis.__BM.refresh(false);
assert.ok(fetchCalls >= 1, "a poll stuck >60s must be taken over by the next tick (freeze self-heals)");
assert.equal(window.__refreshInFlight, false, "the takeover must clear the flag when done");

// __bmWake: drops any wedge and refreshes immediately (shell resume / focus / online)
window.__refreshInFlight = true;
window.__refreshStartedMs = Date.now() - 5_000;   // even a FRESH lock must not survive a wake
window.__bmWakeMs = 0;
const before = fetchCalls;
await window.__bmWake();
assert.ok(fetchCalls > before, "__bmWake must force a refresh straight through a held lock");
passed += 4;

// === TEST 16 (behavioral): fetchT turns a never-settling fetch into a rejection ===
globalThis.setTimeout = (fn, ms) => { fn(); return 0; };   // fire the abort timer immediately
globalThis.fetch = (url, opts) => new Promise((res, rej) => {
  if (opts && opts.signal) {
    if (opts.signal.aborted) return rej(Object.assign(new Error("aborted"), { name: "AbortError" }));
    opts.signal.addEventListener("abort", () => rej(Object.assign(new Error("aborted"), { name: "AbortError" })));
  }
  /* otherwise: hang forever — the exact bug */
});
await assert.rejects(globalThis.__BM.fetchT("/api/report", 10), "a hung socket must become a rejection, never an eternal await");
passed += 1;

// === TEST 17: the price-table honesty note actually reaches the user ===
// v0.3.1 priced Sonnet 5 and Fable 5.1 by a generic family match and said nothing.
// The backend now flags guessed rates; these guards keep the UI from swallowing them.
{
  const note = { innerHTML: "", style: {} };
  const realGet = documentStub.getElementById;
  documentStub.getElementById = (id) => (id === "pricing-note" ? note : realGet(id));

  // clean report → no warning, and the box stays hidden
  globalThis.__BM.renderPricingNote({ pricing_coverage: { verified_at: "2026-09-06", estimated: [], unpriced: [] } });
  assert.equal(note.innerHTML, "", "a fully-priced report must show no warning");
  assert.equal(note.style.display, "none", "clean report hides the note box");

  // a model priced by family fallback → named, with its spend and the check date
  globalThis.__BM.renderPricingNote({
    pricing_coverage: {
      verified_at: "2026-09-06",
      estimated: [{ model_id: "claude-opus-9-turbo", cost_usd: 12.5, total_tokens: 5 }],
      unpriced: [{ model_id: "mystery-model", cost_usd: 0, total_tokens: 7 }],
      estimated_cost_usd: 12.5,
    },
  });
  assert.ok(note.style.display !== "none", "a flagged report must reveal the note");
  assert.ok(/family rates/.test(note.innerHTML), "estimated models must say they are family-rated");
  assert.ok(note.innerHTML.includes("mystery-model"), "unpriced models must be named");
  assert.ok(note.innerHTML.includes("2026-09-06"), "the note must date the price check");

  // an older report with no pricing_coverage at all must not crash the render
  globalThis.__BM.renderPricingNote({});
  assert.equal(note.style.display, "none", "missing coverage block degrades quietly");

  documentStub.getElementById = realGet;
  passed += 6;
}

// === TEST 18: renderModelTable emits the note (wiring, not just the function) ===
assert.ok(/function renderModelTable\([^)]*\)\s*\{\s*renderPricingNote\(/.test(code),
  "renderModelTable must call renderPricingNote so the warning can never be orphaned");
passed += 1;

// === TEST 19: a stale snapshot adds nothing to "now", "today" or "this month" ===
// A Mac last synced in July once kept its July burn/today/month in the fleet totals.
{
  const { bmDeviceAgg } = globalThis.__BM;
  const stale = { device_id: "OLD", _updated_at: new Date(Date.now() - 100 * 86400e3).toISOString(),
                  sources: { claude: mkSnap(pcClaudeBBH) } };
  store.set("burnmeter_burn_hours_claude", "2");
  const a = bmDeviceAgg(stale, ["claude"]);
  assert.equal(a.burn, 0, "a 100-day-old snapshot has no burn now");
  assert.equal(a.today, 0, "nor a today");
  assert.equal(a.month, 0, "nor a this-month");
  assert.equal(a.lifetime, 100, "lifetime totals stay valid at any age");
  // A minute ago, but never yesterday: in the first minute after midnight it would be.
  const minuteAgo = Math.max(Date.now() - 60e3, new Date().setHours(0, 0, 0, 0));
  const fresh = bmDeviceAgg({ ...stale, _updated_at: new Date(minuteAgo).toISOString() }, ["claude"]);
  assert.ok(near(fresh.burn, pcClaudeBBH["2"]) && fresh.today === 1 && fresh.month === 10,
    "a snapshot pushed a minute ago counts in full");

  // and through the scoped "All devices" report: adding the stale device changes no live figure
  window.__devicesCache = devicesCache;          // the refresh tests above swapped it out
  window.__source = "claude"; window.__scope = "all"; window.__lastReport = clLocal;
  const before = bmScopedRep(clLocal).forecast;
  devicesCache.devices.push(stale);
  const after = bmScopedRep(clLocal).forecast;
  devicesCache.devices.pop();
  assert.ok(near(after.burn_rate_per_hour_recent, before.burn_rate_per_hour_recent), "stale device must not add burn");
  assert.equal(after.today.so_far, before.today.so_far, "stale device must not add to today");
  assert.equal(after.month.so_far, before.month.so_far, "stale device must not add to this month");
  passed += 8;

  // the fleet chips and the month bar say "—" for it, not "$0"
  const els = { "overview-fleet": { innerHTML: "", style: {} }, "device-breakdown": { innerHTML: "", style: {} },
                "cv-fleet": { innerHTML: "", style: {} } };
  const realGet = documentStub.getElementById;
  documentStub.getElementById = (id) => els[id] || realGet(id);
  devicesCache.devices.push({ ...stale, label: "OldMac" });
  globalThis.__BM.renderOverviewFleet();
  globalThis.__BM.renderDeviceBreakdown();
  window.__lastReport = { _combined: true, claude: clLocal, codex: clLocal };
  globalThis.__BM.renderCombinedFleet();
  window.__lastReport = clLocal;
  devicesCache.devices.pop();
  documentStub.getElementById = realGet;
  const chip = (html) => (html.match(/OldMac<\/span><span class="ovf-v">([^<]*)</) || [])[1];
  assert.equal(chip(els["overview-fleet"].innerHTML), "—", "overview chip of an unsynced device");
  assert.equal(chip(els["cv-fleet"].innerHTML), "—", "combined-view chip of an unsynced device");
  assert.ok(/OldMac <b>—<\/b>/.test(els["device-breakdown"].innerHTML), "month bar legend of an unsynced device");
  assert.ok(/>Mac<\/span><span class="ovf-v">\$/.test(els["overview-fleet"].innerHTML),
    "a device synced this month keeps its amount");
  passed += 4;
}

// === TEST 20: model names keep the minor version and never read a date as one ===
{
  const { modelDisplay } = globalThis.__BM;
  for (const [id, want] of [
    ["claude-opus-5-5", "Opus 5.5"], ["claude-fable-5-1", "Fable 5.1"], ["claude-sonnet-5", "Sonnet 5"],
    ["claude-opus-4-20250514", "Opus 4"], ["claude-3-5-sonnet-20241022", "Sonnet 3.5"],
    ["claude-haiku-4-5-20251001", "Haiku 4.5"], ["claude-opus-5-5[1m]", "Opus 5.5"],
    ["gpt-5.5-codex", "GPT-5.5 Codex"],
    ["gpt-6.3-astra", "GPT-6.3 Astra"],
    ["gpt-6.2-sol", "GPT-6.2 Sol"],
    ["gpt-5.4-mini", "GPT-5.4 mini"],
    ["gpt-5.2", "GPT-5.2"],
  ]) { assert.equal(modelDisplay(id), want, id); passed += 1; }
}

// === TEST 21: no Chart.js (CDN offline) skips the chart instead of throwing ===
{
  const realChart = globalThis.Chart;
  delete globalThis.Chart;
  assert.equal(globalThis.__BM.bmNewChart({}, { type: "bar" }), null, "missing Chart.js must not throw");
  globalThis.Chart = realChart;
  passed += 1;
}

// === TEST 22: chat durations and costs fit their fixed-width columns ===
{
  const { bmDur, bmChatCost } = globalThis.__BM;
  for (const [sec, want] of [[42, "42s"], [600, "10m"], [171000, "47.5h"], [342360, "4d"], [11753094, "136d"]]) {
    assert.equal(bmDur(sec), want, `duration ${sec}s`); passed += 1;
  }
  for (const [usd, want] of [[0.756, "$0.76"], [99.5, "$99.50"], [310.4, "$310"], [3338.83, "$3,339"]]) {
    assert.equal(bmChatCost(usd), want, `cost ${usd}`); passed += 1;
  }
}

// === TEST 23: the pace beside the gauge is the needle's own ratio ===
// It came from a projection of the block's first minutes and read "10.4×" next to
// a needle in the yellow.
{
  const { computeGaugeSpec } = globalThis.__BM;
  const zones = { typical: 12, busy: 45, heavy: 90, max: 135 };
  const spec = (rate, extra = {}) => computeGaugeSpec({
    forecast: { burn_rates_by_hours: { "2": rate } },
    burn_rate_zones: { ...zones, ...extra },
    current_window: { vs_baseline_ratio: 10.36 },
  }, false, "2").g;
  const busy = spec(33);
  assert.equal(busy.zone[1], "🟡 above normal");
  assert.ok(Math.abs(busy.ratio - 2.75) < 1e-9, `ratio follows the needle, got ${busy.ratio}`);
  assert.equal(spec(6).ratio, null, "under typical reads 'below normal', not a ratio");
  assert.equal(spec(6).below, true);
  assert.equal(spec(33, { insufficient_history: true }).ratio, null, "a market estimate is not your pace");
  passed += 5;
}

// === TEST 24: no gauge label runs off the canvas ===
// The viewBox is 0..400 wide. "your typical" sits near the left end and read "ypical".
{
  const { computeGaugeSpec, drawGaugeSvg } = globalThis.__BM;
  const cases = [
    { typical: 12, busy: 45, heavy: 90, max: 135 },
    { typical: 4, busy: 12, heavy: 25, max: 50 },
    { typical: 4, busy: 12, heavy: 25, max: 50, insufficient_history: true },
  ];
  for (const z of cases) {
    const { g } = computeGaugeSpec({ forecast: { burn_rates_by_hours: { "2": 6 } }, burn_rate_zones: z }, false, "2");
    const svg = { innerHTML: "" };
    drawGaugeSvg(svg, g);
    const labels = [...svg.innerHTML.matchAll(/<text class="speedo-tick-label" x="([-\d.]+)" y="[-\d.]+" text-anchor="(\w+)"[^>]*>([^<]*)</g)];
    assert.equal(labels.length, 4, "four tick labels");
    for (const [, xs, anc, text] of labels) {
      const x = Number(xs), w = text.length * 7;
      const left = anc === "end" ? x - w : anc === "middle" ? x - w / 2 : x;
      assert.ok(left >= 0 && left + w <= 400, `"${text}" spans ${left.toFixed(1)}..${(left + w).toFixed(1)} in a 400-wide box (${JSON.stringify(z)})`);
      passed += 1;
    }
  }
}

// === TEST 25: device freshness follows the 0.3.6 sync cadence ===
// A device now checks every 10 min and pushes only a changed snapshot; pulls are 5-min
// cached. The old 6-min "online" and 15-min burn windows would call a busy device idle
// between its pushes and drop its burn from the fleet gauge.
{
  const { bmOnlineState, bmSnapFresh, proSyncNote, proDevicesHtml } = globalThis.__BM;
  const ago = (min) => new Date(Date.now() - min * 60000).toISOString();
  assert.equal(bmOnlineState(ago(20)).txt, "online");
  assert.equal(bmOnlineState(ago(30)).txt, "idle");
  assert.equal(bmOnlineState(ago(25 * 60)).txt, "offline");
  assert.equal(bmSnapFresh({ _updated_at: ago(20) }).burn, true);
  assert.equal(bmSnapFresh({ _updated_at: ago(30) }).burn, false);
  // A refused push is shown instead of swallowed; a plan refusal links to Pro.
  const note = proSyncNote({ sync: { error: { kind: "plan", message: "sync is a Pro feature, and this account has no Pro plan" } } });
  assert.ok(note.includes("no Pro plan") && note.includes("--warn"), note);
  assert.ok(proSyncNote({ sync: { last_ok_at: Date.now() / 1000 - 120 } }).includes("synced 2m ago"));
  const refused = proDevicesHtml({ error: "sync is a Pro feature, and this account has no Pro plan", kind: "plan", devices: [] });
  assert.ok(refused.includes("About Pro") && !refused.includes("couldn't reach"), refused);
  assert.ok(proDevicesHtml({ error: "server" }).includes("local Burnmeter server"));
  passed += 9;
}

// === TEST 26: the Push-now / rename note survives the next repaint of the Pro bar ===
// It used to be written into #pro-msg after the re-render, so a render already in flight
// (or the next tick) painted the bar again without it.
{
  const { proSyncNote, proNote, proNoteHtml, proSignedInHeader } = globalThis.__BM;
  const st = { configured: true, verified: true, plan: "pro", email: "x",
    sync: { last_ok_at: Date.now() / 1000 - 120, pending: true, next_in: 190 } };
  assert.ok(proSyncNote(st).includes("synced 2m ago · next in 3m"), proSyncNote(st));
  assert.ok(!proSyncNote({ sync: { last_ok_at: Date.now() / 1000 - 120, next_in: 400 } }).includes("next in"),
    "the next check is only shown for a queued push");
  window.__proNote = null;
  proNote("queued: Firebase takes one update per device every 5 min");
  assert.ok(proSignedInHeader(st).includes("queued: Firebase"), "the note is in the repainted bar");
  assert.ok(proSignedInHeader(st).includes("queued: Firebase"), "and in the one after");
  proNote("renamed on this device; not synced yet", true);
  assert.ok(proNoteHtml().includes("--warn") && proNoteHtml().includes("not synced yet"));
  window.__proNote.until = Date.now() - 1;
  assert.ok(!proSignedInHeader(st).includes("not synced yet"), "a note expires after a minute");
  passed += 6;
}

// === TEST 27: the Chats page reaches every chat ===
// It stopped at 60 rows with no way to see the rest (60 of 195 on the maker's PC).
{
  const { renderChats } = globalThis.__BM;
  const tbody = { innerHTML: "" };
  const realQS = documentStub.querySelector, realFetch = globalThis.fetch;
  documentStub.querySelector = (sel) => (sel === "#chats-tbl tbody" ? tbody : realQS(sel));
  const chat = (i, cost = 1) => ({ session_id: "s" + i, total_tokens: 10, cost_usd: cost, models: [],
    project_label: "p", ended_at: new Date(Date.now() - i * 60000).toISOString() });
  const rows = () => (tbody.innerHTML.match(/class="chats-goal"/g) || []).length;   // chat rows only
  window.__chatsSort = "recent"; window.__chatsAll = false; window.__chatsOlder = {};
  const rep = { _meta: { source: "claude" }, by_session: Array.from({ length: 75 }, (_, i) => chat(i)), by_session_total: 75 };
  window.__lastReport = rep;
  renderChats(rep);
  assert.equal(rows(), 60, "60 chats at first");
  assert.ok(tbody.innerHTML.includes("Show all 75 chats"));
  window.bmChatsShowAll();
  assert.equal(rows(), 75, "then every chat");
  assert.ok(!tbody.innerHTML.includes("Show all"));
  passed += 4;

  // Past the report's newest 200, the rest come from /api/chats, and "Most $" ranks them too.
  window.__chatsAll = false; window.__chatsSort = "cost";
  const asked = [];
  globalThis.fetch = async (url) => { asked.push(url); return { ok: true,
    json: async () => ({ by_session: Array.from({ length: 250 }, (_, i) => chat(i, i === 240 ? 999 : 1)) }) }; };
  const big = { _meta: { source: "claude" }, by_session: Array.from({ length: 200 }, (_, i) => chat(i)), by_session_total: 250 };
  window.__lastReport = big;
  renderChats(big);
  await window.__chatsLoading;
  assert.deepEqual(asked, ["/api/chats?source=claude"]);
  assert.ok(tbody.innerHTML.split("<tr>")[1].includes("$999"), "the costliest chat, older than the newest 200, comes first");
  assert.equal(rows(), 60);
  assert.ok(tbody.innerHTML.includes("Show all 250 chats"));
  window.bmChatsShowAll();
  assert.equal(rows(), 250);
  renderChats(big);
  assert.equal(asked.length, 1, "the full list is fetched once");
  passed += 6;
  documentStub.querySelector = realQS; globalThis.fetch = realFetch;
  window.__chatsSort = "recent"; window.__chatsAll = false; window.__chatsOlder = {};
}

// The loading screen of a fresh install's first read: what it says at each stage.
{
  const { showWarming } = globalThis.__BM;
  const els = Object.fromEntries(["warming-card", "wm-lead", "wm-fill", "wm-line", "wm-body", "last-updated"]
    .map((id) => [id, { textContent: "", style: {}, classList: { toggle() {} } }]));
  const realGet = documentStub.getElementById;
  documentStub.getElementById = (id) => els[id] || realGet(id);
  showWarming("claude", { phase: "reading", fresh: true, files_done: 10, files_total: 40,
                          bytes_done: 1.5e9, bytes_total: 6e9, eta_s: 125 }, false);
  assert.equal(els["wm-lead"].textContent, "Reading your Claude Code history for the first time");
  assert.equal(els["wm-line"].textContent, "25% · 10 of 40 logs · 1.5 GB of 6.0 GB · about 2 min left");
  assert.equal(els["wm-fill"].style.width, "25%");
  assert.equal(els["last-updated"].textContent, "Reading your history · 25%");
  assert.equal(els["warming-card"].style.display, "", "the card is shown");
  showWarming("both", { phase: "quick", fresh: true }, false);
  assert.equal(els["wm-line"].textContent, "Getting your last 24 hours first…");
  assert.equal(els["wm-lead"].textContent, "Reading your Claude Code and Codex history for the first time");
  showWarming("codex", { phase: "reading" }, false);
  assert.equal(els["wm-lead"].textContent, "Loading your Codex history");
  assert.equal(els["wm-line"].textContent, "Reading your logs…");
  showWarming("claude", { error: "the logs drive was unplugged" }, false);
  assert.equal(els["wm-line"].textContent, "The first read stopped: the logs drive was unplugged — trying again…");
  els["last-updated"].textContent = "kept";
  showWarming("claude", { phase: "building", fresh: true }, true);
  assert.equal(els["wm-line"].textContent, "Putting your dashboard together…");
  assert.ok(els["wm-body"].textContent.startsWith("Showing your last 24 hours"));
  assert.equal(els["last-updated"].textContent, "kept", "a partial report keeps its own header line");
  documentStub.getElementById = realGet;
  passed += 13;
}

// A restart's first answer is the last run's report (_meta.stale): no needle, and the card
// says it's updating. A quick last-24h report has no needle past 24 hours.
{
  const { computeGaugeSpec, showWarming } = globalThis.__BM;
  const z = { typical: 4, busy: 12, heavy: 25, max: 50 };
  const fc = { burn_rates_by_hours: { "2": 9, "24": 3, "48": 2 } };
  const g = (meta, h) => computeGaugeSpec({ forecast: fc, burn_rate_zones: z, _meta: meta }, false, h).g;
  assert.equal(g({}, "48").value, 2, "the 48 h window reads its own key");
  assert.equal(g({ stale: true }, "2").valueText, "…", "no needle from the last run's report");
  assert.equal(g({ stale: true }, "2").value, 0);
  assert.equal(g({ partial: true }, "48").valueText, "…", "a quick 24 h report has no 48 h");
  assert.equal(g({ partial: true }, "24").value, 3, "but it has 24 h");
  const els = Object.fromEntries(["warming-card", "wm-lead", "wm-fill", "wm-line", "wm-body", "last-updated"]
    .map((id) => [id, { textContent: "", style: {}, classList: { toggle() {} } }]));
  const realGet = documentStub.getElementById;
  documentStub.getElementById = (id) => els[id] || realGet(id);
  els["last-updated"].textContent = "kept";
  const t = new Date(); t.setHours(14, 32, 0, 0);
  showWarming("claude", { phase: "reading", files_done: 5, files_total: 3499 }, false, t.getTime() / 1000);
  assert.equal(els["wm-lead"].textContent, "Updating your Claude Code figures");
  assert.ok(els["wm-body"].textContent.startsWith("Showing them as of 14:32 "), els["wm-body"].textContent);
  assert.equal(els["last-updated"].textContent, "kept", "the live stamp writes 'as of … · updating…'");
  showWarming("claude", {}, false, null);
  assert.ok(els["wm-body"].textContent.includes("as of your last visit"));
  documentStub.getElementById = realGet;
  passed += 9;
}

// ---- the share card's figures: periods, both tools summed per day, the plan line ----
{
  const { shareStats, sharePlanLine, shareText } = globalThis.__BM;
  const now = new Date(2026, 10, 1, 15, 0);   // 1 Nov 2026, local time
  const row = (date, cost) => ({ date, cost_usd: cost, total_tokens: cost * 1e6,
                                 input_tokens: 10, cache_creation_tokens: 90, cache_read_tokens: 900 });
  const claude = { daily: [row("2026-09-30", 999), row("2026-10-03", 40), row("2026-10-14", 300),
                           row("2026-10-31", 60), row("2026-11-01", 5)] };
  const codex = { daily: [row("2026-10-14", 20), row("2026-11-01", 1)] };
  const d30 = shareStats([claude], "30d", now);
  assert.deepEqual([d30.from, d30.to, d30.days.length], ["2026-10-03", "2026-11-01", 30], "30 days, quiet ones kept");
  assert.equal(d30.cost, 405, "30 Sep is outside the last 30 days");
  assert.equal(d30.activeDays, 4);
  assert.deepEqual([d30.busiest.date, d30.busiest.cost], ["2026-10-14", 300]);
  assert.equal(d30.cacheHit, 0.9);
  const oct = shareStats([claude, codex], "lastmonth", now);
  assert.deepEqual([oct.label, oct.days.length, oct.cost, oct.busiest.cost], ["October 2026", 31, 420, 320],
    "both tools, summed per day");
  assert.equal(shareStats([claude], "month", now).cost, 5);
  const all = shareStats([claude], "all", now);
  assert.deepEqual([all.from, all.days.length, all.cost], ["2026-09-30", 33, 1404]);
  assert.equal(sharePlanLine(d30, 0), "", "no plan, no comparison");
  assert.equal(sharePlanLine(d30, 200), "2× my $200/mo plan");
  assert.equal(sharePlanLine({ ...d30, cost: 9412 }, 200), "47× my $200/mo plan");
  assert.equal(sharePlanLine({ ...d30, cost: 50 }, 200), "25% of my $200/mo plan");
  assert.equal(sharePlanLine(all, 100), "13× my $100/mo plan", "all time: the plan paid every month since day one");
  assert.equal(shareText({ ...d30, cost: 9412 }, "claude", 200),
    "My Claude Code usage over the last 30 days: $9,412 at API list prices, 47× my $200/mo plan. " +
    "Tracked locally with Burnmeter: https://burnmeter.dev");
  assert.equal(shareText(oct, "both", 0),
    "My Claude Code + Codex usage in October 2026: $420 at API list prices. Tracked locally with Burnmeter: https://burnmeter.dev");
  passed += 15;
}

// === 0.3.9: the gauge reads the zones of its own window; no plan is guessed ===
{
  const { computeGaugeSpec, bmScopedRep, bmScopedHalf } = globalThis.__BM;
  const z5m = { typical: 8, busy: 9, heavy: 18, max: 27, blend_ratio: 1, insufficient_history: false };
  const z2h = { typical: 2, busy: 4, heavy: 8, max: 12, blend_ratio: 1, insufficient_history: false };
  const fc = { burn_rates_by_hours: { "0.0833": 8, "1": 3, "2": 3 } };
  const rep = { forecast: fc, burn_rate_zones: z2h, burn_rate_zones_by_hours: { "0.0833": z5m, "2": z2h } };
  const g5 = computeGaugeSpec(rep, false, "0.0833").g;
  assert.equal(g5.max, 27, "the 5-minute needle uses the 5-minute zones");
  assert.equal(g5.zone[1], "🟡 above normal", "$8/h against a $8 typical is not the heavy zone");
  assert.equal(computeGaugeSpec(rep, false, "1").g.max, 12, "a window without its own zones falls back to burn_rate_zones");
  assert.equal(computeGaugeSpec({ forecast: fc }, false, "1").g.max, 50, "an old report without zones: the default");
  assert.ok(g5.note.startsWith("Tuned to you"), g5.note);
  assert.equal(g5.onStartingScale, false, "fully personal: no starting-scale line");
  const gb = computeGaugeSpec({ ...rep, burn_rate_zones_by_hours: { "0.0833": { ...z5m, blend_ratio: 0.5 } } }, false, "0.0833").g;
  assert.equal(gb.onStartingScale, true, "blending: the starting-scale line shows");
  const gs = computeGaugeSpec({ forecast: fc, burn_rate_zones: { ...z2h, insufficient_history: true } }, false, "2").g;
  assert.ok(/starting scale/.test(gs.note) && gs.onStartingScale, gs.note);
  // all-devices views scale every window's zones by the same factor as the default key
  const loc = { ...clLocal, burn_rate_zones_by_hours: { "0.0833": z5m, "2": z2h } };
  for (const v of [bmScopedRep(loc), bmScopedHalf(loc, "claude")]) {
    const k = v.burn_rate_zones.typical / (loc.burn_rate_zones || { typical: 4 }).typical;
    assert.ok(v.burn_rate_zones_by_hours && near(v.burn_rate_zones_by_hours["0.0833"].typical, 8 * k),
      "scaled per-window zones kept in the scoped view");
  }
  // the share card's plan price is only what the user typed; no plan names in the page code
  const open = code.slice(code.indexOf("async function bmOpenShare"), code.indexOf("function bmCloseShare"));
  assert.ok(!/chosen_plan|SHARE_PLAN_USD/.test(open) && /kept != null \? kept : ""/.test(open), "share plan not pre-filled");
  assert.ok(!/Max 5|Max 20|max5|max20|Market-normal/.test(code), "no plan tier in the dashboard");
  const htmlS = readFileSync(join(__dirname, "..", "burnmeter", "static", "dashboard.html"), "utf8");
  assert.ok(/id="share-plan"[^>]*placeholder="e.g. 200"/.test(htmlS), "share plan placeholder");
  passed += 14;
}

// === 0.3.10: Codex limits are named by their length, not by their slot ===
{
  const { bmCodexLimits, resetIn, fmtMoneyCell, alertLevelOf } = globalThis.__BM;
  const now = Date.now() / 1000, wrap = (dev) => ({ codex_rate_limits: { pc: dev } });
  // Codex Pro since December 2026: one window, a week long, in "primary".
  const pro = bmCodexLimits(wrap({ plan_type: "pro", primary: { used_percent: 26, window_minutes: 10080, resets_at: now + 5e5 }, secondary: null }));
  assert.equal(pro.windows.length, 1, "no invented second bar");
  assert.deepEqual([pro.windows[0].label, pro.windows[0].pct, pro.plan], ["weekly limit", 26, "Pro"]);
  const plus = bmCodexLimits(wrap({ plan_type: "plus", primary: { used_percent: 40, window_minutes: 300, resets_at: now + 900 }, secondary: { used_percent: 12, window_minutes: 10080, resets_at: now + 9e4 } }));
  assert.deepEqual(plus.windows.map(w => [w.label, w.pct]), [["weekly limit", 12], ["5-hour limit", 40]]);
  const old = bmCodexLimits(wrap({ primary: { used_percent: 5 }, secondary: { used_percent: 6 } }));
  assert.deepEqual(old.windows.map(w => w.label), ["weekly limit", "5-hour limit"], "logs without window_minutes keep the old slots");
  const over = bmCodexLimits(wrap({ primary: { used_percent: 97, window_minutes: 300, resets_at: now - 60 } }));
  assert.deepEqual([over.windows[0].pct, over.windows[0].resetsAt], [0, 0], "a window past its reset is empty");
  assert.equal(alertLevelOf({ codex_rate_limits: { pc: { primary: { used_percent: 97, window_minutes: 300, resets_at: now - 60 } } } }, true).level, 0);
  assert.equal(alertLevelOf({ codex_rate_limits: { pc: { primary: { used_percent: 97, window_minutes: 10080, resets_at: now + 60 } } } }, true).level, 3);
  assert.deepEqual(bmCodexLimits({}), { windows: [], plan: "" });
  const two = bmCodexLimits({ codex_rate_limits: { mac: { _ts: 1, primary: { used_percent: 90, window_minutes: 300, resets_at: now + 60 } }, pc: { _ts: 2, primary: { used_percent: 3, window_minutes: 300, resets_at: now + 60 } } } });
  assert.equal(two.windows[0].pct, 3, "the device that ran Codex last");
  assert.equal(resetIn(now + 150 * 3600 + 42 * 60 + 5), "6d 6h");
  assert.equal(resetIn(now + 47 * 3600 + 65), "47h 1m");
  assert.deepEqual([fmtMoneyCell(148.98), fmtMoneyCell(99.5), fmtMoneyCell(null)], ["$149", "$99.50", "$0.00"]);
  assert.ok(/rep\.__scopeLabel \? "90 days per device" : "last 90 days"/.test(code), "several devices: not one shared 90-day window");
  const { bmWaitingNote, bmWaitingHint } = globalThis.__BM, w = (n) => ({ _meta: { waiting_logs: n } });
  assert.deepEqual([bmWaitingNote(w(0)), bmWaitingNote({}), bmWaitingHint(w(0))], ["", "", ""]);
  assert.deepEqual([bmWaitingNote(w(1)), bmWaitingNote(w(1), w(2))], [" · 1 chat catching up", " · 3 chats catching up"]);
  assert.ok(/virus scanner/.test(bmWaitingHint(w(1))));
  const css = readFileSync(join(__dirname, "..", "burnmeter", "static", "dashboard.css"), "utf8");
  assert.equal((css.match(/100vh/g) || []).length, 1, "heights use --win-h: 100vh is wrong on a zoomed page");
  passed += 13;
}

console.log(`dashboard_render: ${passed} assertions passed`);

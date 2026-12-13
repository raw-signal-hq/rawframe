// Runs the real service worker code (extension/background.js) against stand-in chrome.* APIs.
//
//   node tests/background.test.mjs          upload-page lock, toolbar state, option sync, downloads
//   node tests/background.test.mjs --live   also the lookup services on the internet (video info, stats)
import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const LIVE = process.argv.includes("--live");
const UPLOAD = "https://www.tiktok.com/tiktokstudio/upload";

/* ---- stand-ins ------------------------------------------------------------------------- */
const area = () => {
  const data = {};
  const pick = (keys) => {
    if (keys === null || keys === undefined) return { ...data };
    if (typeof keys === "string") return keys in data ? { [keys]: data[keys] } : {};
    if (Array.isArray(keys)) return Object.fromEntries(keys.filter((k) => k in data).map((k) => [k, data[k]]));
    return Object.fromEntries(Object.keys(keys).map((k) => [k, k in data ? data[k] : keys[k]]));
  };
  return {
    data,
    get: async (keys) => pick(keys),
    set: async (patch) => {
      const changes = {};
      for (const [k, v] of Object.entries(patch)) {
        if (JSON.stringify(data[k]) !== JSON.stringify(v)) changes[k] = { oldValue: data[k], newValue: v };
        data[k] = v;
      }
      return changes;
    },
    remove: async (keys) => {
      for (const k of [].concat(keys)) delete data[k];
    }
  };
};
const local = area();
const session = area();
const listeners = { message: null, updated: null, removed: null, storage: [] };
const downloads = [];
const painted = {}; // tabId -> { icon, text, title }
const scripts = []; // every chrome.scripting.executeScript call
const tabs = {}; // tabId -> { id, url, status, hasContent }
const paint = (tabId) => (painted[tabId] = painted[tabId] || {});

const chrome = {
  runtime: {
    id: "rawframe-test",
    lastError: null,
    getURL: (path) => `chrome-extension://rawframe-test/${path}`,
    getPlatformInfo: async () => ({ os: "win" }),
    onMessage: { addListener: (fn) => (listeners.message = fn) },
    onInstalled: { addListener: () => {} },
    onStartup: { addListener: () => {} }
  },
  downloads: { download: (options, cb) => { downloads.push(options); cb(7); } },
  declarativeNetRequest: { updateDynamicRules: async () => {} },
  storage: {
    local: { get: local.get, remove: local.remove, set: async (patch) => {
      const changes = await local.set(patch);
      if (Object.keys(changes).length) for (const fn of listeners.storage) fn(changes, "local");
    } },
    session,
    onChanged: { addListener: (fn) => listeners.storage.push(fn) }
  },
  action: {
    setIcon: async ({ tabId, path }) => { paint(tabId).icon = path[16]; },
    setBadgeText: async ({ tabId, text }) => { paint(tabId).text = text; },
    setBadgeBackgroundColor: async () => {},
    setBadgeTextColor: async () => {},
    setTitle: async ({ tabId, title }) => { paint(tabId).title = title; }
  },
  tabs: {
    get: async (tabId) => { if (!tabs[tabId]) throw new Error("No tab"); return tabs[tabId]; },
    onUpdated: { addListener: (fn) => (listeners.updated = fn) },
    onRemoved: { addListener: (fn) => (listeners.removed = fn) }
  },
  scripting: {
    executeScript: async (call) => {
      scripts.push(call);
      const tab = tabs[call.target.tabId];
      if (call.func) return [{ result: Boolean(tab.hasContent) }];
      if (call.files.includes("content.js")) tab.hasContent = true;
      return [{}];
    }
  }
};

// the desktop app's /options, as app/service.py answers it
const app = { online: true, current: { fps: "120", model: "rife-v4.6", encoder: "h264_nvenc", cq: 16 }, updated: 1000, posts: [] };
const realFetch = fetch;
const fakeFetch = async (url, init = {}) => {
  if (!String(url).startsWith("http://127.0.0.1:8798/")) return realFetch(url, init);
  if (!app.online) throw new TypeError("Failed to fetch");
  if (init.method === "POST") {
    const body = JSON.parse(init.body);
    app.posts.push(body);
    for (const key of ["fps", "model", "encoder", "cq"]) if (key in body && !(key === "model" && body.model === "no-such-model")) app.current[key] = body[key];
    app.updated = body.at;
  }
  return { ok: true, status: 200, json: async () => ({ current: { ...app.current }, updated: app.updated }) };
};

const worker = vm.createContext(
  { chrome, fetch: fakeFetch, AbortSignal, setTimeout, encodeURIComponent, console, Promise, Number, String, Array, Boolean, Error, Object, JSON, Date });
// the worker's own importScripts: the named file of the extension runs in the worker's scope (it loads contract.js)
worker.importScripts = (...files) => files.forEach((file) => vm.runInContext(readFileSync(join(here, "..", "extension", file), "utf8"), worker));
vm.runInContext(readFileSync(join(here, "..", "extension", "background.js"), "utf8"), worker);

const tick = () => new Promise((resolve) => setTimeout(resolve, 30));
// with no sender named, the message comes from the popup (the worker checks who is asking: tests/worker.test.mjs)
const ask = (message, sender = { id: chrome.runtime.id, url: chrome.runtime.getURL("popup.html") }) =>
  new Promise((resolve) => { if (listeners.message(message, sender, resolve) !== true) resolve({ unhandled: true }); });
let failed = 0;
let passed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
};

/* ---- upload-page lock and the toolbar icon ---------------------------------------------- */
// sender.url is the address the document was loaded as; the tab itself knows where it is now
const from = (tabId, loadedAs) => ({ id: chrome.runtime.id, url: loadedAs, frameId: 0, tab: { id: tabId } });
tabs[1] = { id: 1, url: UPLOAD, status: "complete", hasContent: true };
tabs[2] = { id: 2, url: "https://www.tiktok.com/foryou", status: "complete" };
tabs[3] = { id: 3, url: UPLOAD, status: "complete" };

let reply = await ask({ type: "rf:tabState", uploadPage: true, armed: true }, from(1, UPLOAD));
check("lock: an armed upload tab gets the colour icon and ON", reply.state === "armed" && painted[1].icon === "icons/icon16.png" && painted[1].text === "ON",
  JSON.stringify(painted[1]));
reply = await ask({ type: "rf:tabState", uploadPage: true, armed: false }, from(1, UPLOAD));
check("lock: the same tab switched off shows OFF", reply.state === "idle" && painted[1].text === "OFF" && session.data["tab:1"] === "idle");
reply = await ask({ type: "rf:tabState", uploadPage: true, armed: true }, from(2, "https://www.tiktok.com/foryou"));
check("lock: a tab that is not on the upload page cannot be armed", reply.state === "away" && painted[2].icon === "icons/muted16.png" && painted[2].text === "" &&
  !("tab:2" in session.data), JSON.stringify(painted[2]));
reply = await ask({ type: "rf:tabState", uploadPage: true, armed: true }, { id: "another-extension", url: UPLOAD, frameId: 0, tab: { id: 3 } });
check("lock: only RawFrame's own content script may report", reply.ok === false && !painted[3]);
// TikTok moved to the upload page without loading it: the document was loaded as another page
tabs[7] = { id: 7, url: UPLOAD, status: "complete", hasContent: true };
reply = await ask({ type: "rf:tabState", uploadPage: true, armed: true }, from(7, "https://www.tiktok.com/tiktokstudio/content"));
const key = "ab".repeat(24);
const granted = await ask({ type: "rf:bridgeKey", key }, from(7, "https://www.tiktok.com/tiktokstudio/content"));
check("lock: a tab that reached the upload page without a page load is armed and gets its bridge",
  reply.state === "armed" && painted[7].text === "ON" && granted.ok === true && `bridge:${key}` in session.data, JSON.stringify({ reply, granted }));
tabs[7].url = "https://www.tiktok.com/tiktokstudio/content";
const refused = await ask({ type: "rf:bridgeKey", key: "cd".repeat(24) }, from(7, UPLOAD));
check("lock: a tab that has left the upload page gets no bridge, whatever it was loaded as", refused.ok === false && !(`bridge:${"cd".repeat(24)}` in session.data));
check("lock: a frame inside the upload page gets no bridge",
  (await ask({ type: "rf:bridgeKey", key: "ef".repeat(24) }, { ...from(1, UPLOAD), frameId: 5 })).ok === false);

await ask({ type: "rf:tabState", uploadPage: true, armed: true }, from(1, UPLOAD));
tabs[1].url = "https://www.tiktok.com/tiktokstudio/content";
await listeners.updated(1, { url: tabs[1].url }, tabs[1]);
check("lock: navigating away disarms the tab and mutes its icon", !("tab:1" in session.data) && painted[1].icon === "icons/muted16.png" && painted[1].text === "",
  JSON.stringify(painted[1]));

// some other site: the address is not readable there, and nothing is touched
tabs[4] = { id: 4, status: "complete" };
const before = scripts.length;
await listeners.updated(4, { status: "complete" }, tabs[4]);
check("lock: tabs on other sites are left alone (no script, no icon change)", scripts.length === before && !painted[4]);

// TikTok moves to the upload page without a page load: the scripts are put in, once
tabs[5] = { id: 5, url: UPLOAD, status: "complete", hasContent: false };
await listeners.updated(5, { url: UPLOAD }, tabs[5]);
const put = scripts.filter((call) => call.target.tabId === 5 && call.files);
check("lock: in-app navigation to the upload page gets hooks (page world) and the content script",
  put.length === 2 && put[0].world === "MAIN" && put[0].files.join() === "hooks.js" && put[1].files.join() === "contract.js,mp4.js,content.js" && !put[1].world,
  JSON.stringify(put.map((call) => [call.world || "ISOLATED", call.files])));
await listeners.updated(5, { status: "complete" }, tabs[5]);
check("lock: a tab that has the scripts is not given them twice", scripts.filter((call) => call.target.tabId === 5 && call.files).length === 2);
tabs[6] = { id: 6, url: "https://www.tiktok.com/foryou", status: "complete" };
reply = await ask({ type: "rf:ensure", tabId: 6 });
check("lock: scripts are never put into a page that is not the upload page", reply.ok === false && reply.error === "NOT_UPLOAD_PAGE" &&
  !scripts.some((call) => call.target.tabId === 6));
await session.set({ "tab:5": "armed" });
listeners.removed(5);
await tick();
check("lock: a closed tab leaves nothing behind", !("tab:5" in session.data));

/* ---- one set of options, shared with the desktop app -------------------------------------- */
reply = await ask({ type: "rf:syncOptions" });
check("sync: a fresh extension takes the app's options",
  reply.ok && reply.result === "pulled" && local.data.mode === "gpu" && local.data.baseMode === "gpu" && local.data.gpuFps === 120 &&
    local.data.gpuModel === "rife-v4.6" && local.data.gpuEncoder === "h264_nvenc" && local.data.gpuCq === 16 && local.data.optionsAt === 1000,
  JSON.stringify(local.data));
reply = await ask({ type: "rf:syncOptions" });
check("sync: nothing to do when both sides agree", reply.result === "same" && app.posts.length === 0);

// the popup changes an option: the stamp alone makes the background push it
await chrome.storage.local.set({ gpuEncoder: "hevc_nvenc", gpuCq: 21, optionsAt: 5000 });
await tick();
check("sync: a change in the popup reaches the app at once", app.current.encoder === "hevc_nvenc" && app.current.cq === 21 && app.updated === 5000,
  JSON.stringify(app));
await chrome.storage.local.set({ mode: "patch", baseMode: "patch", optionsAt: 6000 });
await tick();
check("sync: Patch in the popup is PATCH ONLY in the app", app.current.fps === "patch");

// the app changes an option
Object.assign(app.current, { fps: "60", cq: 18 });
app.updated = 7000;
reply = await ask({ type: "rf:syncOptions" });
check("sync: a change in the app reaches the popup", reply.result === "pulled" && local.data.mode === "gpu" && local.data.gpuFps === 60 && local.data.gpuCq === 18 &&
  local.data.optionsAt === 7000, JSON.stringify(local.data));

// Direct is the popup's own mode: the app keeps its target, and a change there does not end Direct
const posts = app.posts.length;
await chrome.storage.local.set({ mode: "direct" });
await tick();
reply = await ask({ type: "rf:syncOptions" });
check("sync: Direct is not sent to the app", reply.result === "same" && app.posts.length === posts && app.current.fps === "60");
app.current.fps = "120";
app.updated = 8000;
reply = await ask({ type: "rf:syncOptions" });
check("sync: under Direct the app's target is kept for later", local.data.mode === "direct" && local.data.baseMode === "gpu" && local.data.gpuFps === 120);

// both changed while apart: the later change wins, whichever side made it
await chrome.storage.local.set({ mode: "gpu" });
app.online = false;
await chrome.storage.local.set({ gpuCq: 25, optionsAt: 9000 });
await tick();
reply = await ask({ type: "rf:syncOptions" });
check("sync: with the app closed nothing is lost and nothing breaks", reply.ok === false && reply.error === "APP_OFFLINE" && local.data.gpuCq === 25);
app.online = true;
app.current.cq = 14;
app.updated = 8500; // the app's change is the older one
reply = await ask({ type: "rf:syncOptions" });
check("sync: the newer change wins (here the popup's)", reply.result === "pushed" && app.current.cq === 25 && local.data.gpuCq === 25);
app.current.cq = 15;
app.updated = 9500;
reply = await ask({ type: "rf:syncOptions" });
check("sync: the newer change wins (here the app's)", reply.result === "pulled" && local.data.gpuCq === 15 && app.current.cq === 15);
await chrome.storage.local.set({ gpuModel: "no-such-model", optionsAt: 9900 });
await tick();
check("sync: a choice the app does not know is replaced by what the app holds", local.data.gpuModel === "rife-v4.6", local.data.gpuModel);

/* ---- downloads ---------------------------------------------------------------------------- */
const dl = await ask({ type: "rf:download", url: "https://example.com/v.mp4", filename: "../../evil name?.mp4" });
check("download goes to the RawFrame folder with a safe name", dl.ok && downloads[0].filename === "RawFrame/evil_name_.mp4", downloads[0] && downloads[0].filename);
const dlBad = await ask({ type: "rf:download", url: "javascript:alert(1)", filename: "x.mp4" });
check("non-https download refused", !dlBad.ok && downloads.length === 1);
const bad = await ask({ type: "rf:profileStats", username: "not a name!" });
check("bad username refused before any request", !bad.ok && bad.error === "BAD_USERNAME");
check("unknown messages are ignored", (await ask({ type: "something-else" })).unhandled === true);

/* ---- the lookup services on the internet (only when asked for) ----------------------------- */
if (LIVE) {
  const VIDEO = "https://www.tiktok.com/@tiktok/video/7106594312292453675";
  const info = await ask({ type: "rf:videoInfo", url: VIDEO });
  check("live: video lookup returns a playable file", info.ok && /^https:\/\//.test(info.playUrl || ""), `author=${info.author} views=${info.views}`);
  const stats = await ask({ type: "rf:profileStats", username: "@tiktok" });
  check("live: profile stats return videos", stats.ok && stats.videos.length > 0, stats.ok ? `${stats.videos.length} videos` : stats.error);
  const hd = await ask({ type: "rf:hdVideo", url: VIDEO });
  check("live: original-quality lookup returns a file", hd.ok && /^https:\/\//.test(hd.playUrl || ""), hd.ok ? "" : hd.error);
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);

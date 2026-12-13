// The service worker's own rules, on the real code (extension/background.js) with stand-in chrome.* APIs:
// who may send which message, one option sync at a time, what is accepted from the app's /options,
// bridge keys that were never claimed, listeners that fail, and how long the two slow lookups may wait.
//
//   node tests/worker.test.mjs
//
// No browser, no port, no internet. Time inside the worker is a counter this file moves: a lookup that
// "takes 40 s" costs nothing here, and every wait the worker asks for is written down.
import { readFileSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";
import vm from "node:vm";

const here = dirname(fileURLToPath(import.meta.url));
const C = createRequire(import.meta.url)(join(here, "..", "extension", "contract.js"));
const MSG = C.MESSAGES;
const ID = "rawframe-test";
const UPLOAD = "https://www.tiktok.com/tiktokstudio/upload";
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* ---- stand-ins ------------------------------------------------------------------------- */
const area = () => {
  const data = {};
  const pick = (keys) => {
    if (keys === null || keys === undefined) return { ...data };
    if (typeof keys === "string") return keys in data ? { [keys]: data[keys] } : {};
    if (Array.isArray(keys)) return Object.fromEntries(keys.filter((k) => k in data).map((k) => [k, data[k]]));
    return Object.fromEntries(Object.keys(keys).map((k) => [k, k in data ? data[k] : keys[k]]));
  };
  const store = {
    data,
    broken: false, // true: every call fails, as when the browser is shutting the profile down
    get: async (keys) => { if (store.broken) throw new Error("storage is gone"); return pick(keys); },
    set: async (patch) => {
      if (store.broken) throw new Error("storage is gone");
      const changes = {};
      for (const [k, v] of Object.entries(patch)) {
        if (JSON.stringify(data[k]) !== JSON.stringify(v)) changes[k] = { oldValue: data[k], newValue: v };
        data[k] = v;
      }
      return changes;
    },
    remove: async (keys) => { if (store.broken) throw new Error("storage is gone"); for (const k of [].concat(keys)) delete data[k]; }
  };
  return store;
};
const local = area();
const session = area();
const listeners = { message: null, updated: null, removed: null, storage: [] };
const downloads = [];
const scripts = [];
const tabs = {};
let touched = 0; // calls of an extension API made only to tell Chrome the worker is still at work

const chrome = {
  runtime: {
    id: ID,
    lastError: null,
    getURL: (path) => `chrome-extension://${ID}/${path}`,
    getPlatformInfo: async () => { touched++; return { os: "win" }; },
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
  action: { setIcon: async () => {}, setBadgeText: async () => {}, setBadgeBackgroundColor: async () => {}, setBadgeTextColor: async () => {}, setTitle: async () => {} },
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

// the worker's clock: moved by its own sleeps and by the lookups below, never by real time
const clock = { now: 1_700_000_000_000 };
const fakeTimeout = (fn, ms) => { clock.now += ms || 0; return setTimeout(fn, 0); };
const json = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });

// the desktop app's /options
const app = { online: true, delay: 0, current: { fps: "120", model: "rife-v4.6", encoder: "h264_nvenc", cq: 16, coremedia: 0 }, updated: 1000,
  gets: 0, posts: [], active: 0, most: 0, getAnswer: null, postAnswer: null };
// the lookups on the internet: each is a function of the call number, answering { after, body } / { after, status } / { fail }
const net = { log: [], stats: null, info: null, submit: null, result: null, user: null };
const lookups = [
  ["https://tiktok-api-8czj.onrender.com/", "stats"], ["https://www.tikwm.com/api/video/task/submit", "submit"],
  ["https://www.tikwm.com/api/video/task/result", "result"], ["https://www.tikwm.com/api/", "info"], ["https://www.tiktok.com/passport/", "user"]
];

const fakeFetch = async (url, init = {}) => {
  url = String(url);
  if (url.startsWith("http://127.0.0.1:8798/")) {
    app.active++;
    app.most = Math.max(app.most, app.active);
    try {
      await pause(app.delay);
      if (!app.online) throw new TypeError("Failed to fetch");
      if (init.method === "POST") {
        const body = JSON.parse(init.body);
        app.posts.push(body);
        if (app.postAnswer) return json(app.postAnswer);
        for (const key of ["fps", "model", "encoder", "cq", "coremedia"]) if (key in body) app.current[key] = body[key];
        app.updated = body.at;
      } else {
        app.gets++;
        if (app.getAnswer) return json(app.getAnswer);
      }
      return json({ current: { ...app.current }, updated: app.updated });
    } finally {
      app.active--;
    }
  }
  const found = lookups.find(([prefix]) => url.startsWith(prefix));
  if (!found) throw new Error(`the worker asked for something this test does not know: ${url}`);
  const name = found[1];
  const limit = init.signal ? init.signal.ms : Infinity;
  const call = net.log.filter((entry) => entry.name === name).length;
  net.log.push({ name, limit, at: clock.now });
  const plan = net[name] ? net[name](call) : { fail: true };
  await pause(0);
  if (plan.fail) throw new TypeError("Failed to fetch");
  if (plan.after >= limit) {
    clock.now += limit;
    throw Object.assign(new Error("The operation timed out."), { name: "TimeoutError" });
  }
  clock.now += plan.after || 0;
  return json(plan.body, plan.status || 200);
};

const worker = vm.createContext({
  chrome, fetch: fakeFetch, AbortSignal: { timeout: (ms) => ({ ms }) }, setTimeout: fakeTimeout, Date: { now: () => clock.now },
  encodeURIComponent, console, Promise, Number, String, Array, Boolean, Error, Object, JSON, Math
});
worker.importScripts = (...files) => files.forEach((file) => vm.runInContext(readFileSync(join(here, "..", "extension", file), "utf8"), worker));
vm.runInContext(readFileSync(join(here, "..", "extension", "background.js"), "utf8"), worker);

const unhandled = [];
process.on("unhandledRejection", (reason) => unhandled.push(String((reason && reason.message) || reason)));

const ask = (message, sender) =>
  new Promise((resolve) => { if (listeners.message(message, sender, resolve) !== true) resolve({ unhandled: true }); });
let failed = 0;
let passed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
};

/* ---- who is asking ---------------------------------------------------------------------- */
tabs[1] = { id: 1, url: UPLOAD, status: "complete", hasContent: true };
tabs[2] = { id: 2, url: "https://www.tiktok.com/foryou", status: "complete", hasContent: true };
tabs[9] = { id: 9, url: `chrome-extension://${ID}/popup.html?tab=1`, status: "complete" };
const popup = { id: ID, url: `chrome-extension://${ID}/popup.html`, origin: `chrome-extension://${ID}` };
const popupAsPage = { id: ID, url: tabs[9].url, frameId: 0, tab: { id: 9 } }; // how the browser suites open it
const script = (tabId) => ({ id: ID, url: tabs[tabId].url, origin: "https://www.tiktok.com", frameId: 0, tab: { id: tabId } });
const bridgeFrame = { id: ID, url: `chrome-extension://${ID}/bridge.html#${"ab".repeat(24)}`, frameId: 7, tab: { id: 1 } };
const stranger = { id: "another-extension", url: popup.url };
const lookalike = { id: ID, url: "https://example.com/popup.html" };

const quick = () => {
  net.log.length = 0;
  net.user = () => ({ body: { data: { username: "me" } } });
  net.info = () => ({ body: { code: 0, data: { play: "/v.mp4" } } });
  net.submit = () => ({ body: { code: 0, data: { task_id: "t1" } } });
  net.result = () => ({ body: { code: 0, data: { play_url: "/hd.mp4" } } });
  net.stats = () => ({ body: { success: true, data: [{ id: 1 }] } });
};
const popupOnly = [
  { type: MSG.ensure, tabId: 1 }, { type: MSG.activeUser }, { type: MSG.profileStats, username: "someone" },
  { type: MSG.videoInfo, url: "https://www.tiktok.com/@a/video/1" }, { type: MSG.hdVideo, url: "https://www.tiktok.com/@a/video/1" },
  { type: MSG.download, url: "https://example.com/v.mp4", filename: "v.mp4" }
];
const didNothing = () => net.log.length === 0 && downloads.length === 0 && scripts.length === 0;

quick();
for (const [who, sender] of [["a content script on the upload page", script(1)], ["a content script elsewhere on TikTok", script(2)],
  ["the bridge frame", bridgeFrame], ["another extension", stranger], ["a web page that calls itself popup.html", lookalike], ["nobody", undefined]]) {
  const replies = [];
  for (const message of popupOnly) replies.push(await ask(message, sender));
  check(`sender: ${who} may not use the popup's messages, and nothing is done`,
    replies.every((reply) => reply.ok === false && reply.error === "FORBIDDEN") && didNothing(),
    JSON.stringify({ replies: replies.map((reply) => reply.error || reply), lookups: net.log.length, downloads: downloads.length, scripts: scripts.length }));
  net.log.length = downloads.length = scripts.length = 0;
}
for (const [who, sender] of [["the popup", popup], ["the popup opened as a page", popupAsPage]]) {
  quick();
  const replies = [];
  for (const message of popupOnly) replies.push(await ask(message, sender));
  check(`sender: ${who} may use every one of them`, replies.every((reply) => reply.ok === true) && downloads.length === 1,
    JSON.stringify(replies.map((reply) => reply.error || "ok")));
  downloads.length = scripts.length = 0;
}
let reply = await ask({ type: MSG.bridgeKey, key: "cd".repeat(24) }, popup);
check("sender: only the upload page's script gets a bridge key (not the popup)", reply.ok === false && !(`bridge:${"cd".repeat(24)}` in session.data));
reply = await ask({ type: MSG.bridgeKey, key: "cd".repeat(24) }, script(1));
check("sender: the upload page's script gets its bridge key", reply.ok === true && `bridge:${"cd".repeat(24)}` in session.data);
reply = await ask({ type: MSG.tabState, uploadPage: true, armed: true }, popup);
check("sender: the popup cannot arm a tab", reply.ok === false);
const both = [await ask({ type: MSG.syncOptions }, popup), await ask({ type: MSG.syncOptions }, script(1)), await ask({ type: MSG.sdkSync }, script(1))];
check("sender: the option sync answers the popup and the page's script, the SDK rule the page's script", both.every((r) => r.ok === true),
  JSON.stringify(both.map((r) => r.error || "ok")));
reply = await ask({ type: MSG.syncOptions }, stranger);
check("sender: another extension gets nothing from the option sync", reply.ok === false && reply.error === "FORBIDDEN");
const served = [MSG.sdkSync, MSG.bridgeKey, MSG.tabState, MSG.ensure, MSG.syncOptions, MSG.activeUser, MSG.profileStats, MSG.videoInfo, MSG.hdVideo, MSG.download];
const answered = [];
for (const type of served) answered.push((await ask({ type }, stranger)).unhandled !== true);
check("sender: every message the worker serves has a rule; the rest are not its business",
  answered.every(Boolean) && (await ask({ type: MSG.ping }, popup)).unhandled === true && (await ask({ type: "something-else" }, popup)).unhandled === true);

/* ---- one option sync at a time ----------------------------------------------------------- */
await pause(30);
Object.assign(app, { delay: 25, gets: 0, most: 0, posts: [] });
let replies = await Promise.all([1, 2, 3, 4, 5].map(() => ask({ type: MSG.syncOptions }, popup)));
check("sync: five asks at once never talk to the app two at a time", app.most === 1, `most at once: ${app.most}`);
check("sync: they share two rounds (the one running and one more), and all get an answer", app.gets === 2 && replies.every((r) => r.ok === true),
  `rounds: ${app.gets}, answers: ${replies.map((r) => (r.ok ? r.result : r.error))}`);

Object.assign(app, { gets: 0, most: 0, posts: [] });
const running = ask({ type: MSG.syncOptions }, popup);
await pause(5); // the first round is waiting for the app now
await chrome.storage.local.set({ gpuCq: 22, optionsAt: app.updated + 5000 }); // the user moves the quality knob meanwhile
await running;
await pause(120);
check("sync: a change made while a round is running still reaches the app, one request at a time",
  app.current.cq === 22 && app.most === 1 && local.data.gpuCq === 22, JSON.stringify({ cq: app.current.cq, most: app.most, posts: app.posts.length }));

app.online = false;
reply = await ask({ type: MSG.syncOptions }, popup);
app.online = true;
const after = await ask({ type: MSG.syncOptions }, popup);
check("sync: a failed round does not block the next one", reply.ok === false && reply.error === "APP_OFFLINE" && after.ok === true,
  JSON.stringify({ first: reply.error, second: after.ok }));
app.delay = 0;

/* ---- what is accepted from the app -------------------------------------------------------- */
const good = () => ({ fps: "60", model: "rife-v4.6", encoder: "hevc_nvenc", cq: 20, coremedia: 1 });
const kept = () => JSON.stringify(local.data);
const bad = {
  "an fps it does not offer": { ...good(), fps: "999" },
  "an encoder it does not offer": { ...good(), encoder: "rm -rf" },
  "a quality that is not a number": { ...good(), cq: "19; DROP" },
  "a quality outside the range": { ...good(), cq: 99 },
  "a model name with a path in it": { ...good(), model: "..\\..\\evil" },
  "a list instead of options": [1, 2, 3],
  "a handler choice that is neither on nor off": { ...good(), coremedia: "maybe" }
};
for (const [what, current] of Object.entries(bad)) {
  const before = kept();
  app.getAnswer = { current, updated: clock.now + 1e9 }; // newer than anything here: it would be taken over
  reply = await ask({ type: MSG.syncOptions }, popup);
  check(`options: ${what} is not taken over`, reply.ok === false && reply.error === "OLD_APP" && kept() === before, JSON.stringify(reply).slice(0, 160));
}
app.getAnswer = null;
// the extension holds the newer choice, so it pushes; the app's answer to the push is checked the same way
await chrome.storage.local.set({ gpuCq: 24, optionsAt: app.updated + 9000 });
await pause(60);
let before = kept();
await chrome.storage.local.set({ gpuCq: 25, optionsAt: app.updated + 9000 });
app.postAnswer = { ok: true }; // no "current" at all
await pause(60);
reply = await ask({ type: MSG.syncOptions }, popup);
check("options: an answer to a push without options in it is refused by name, nothing else is stored",
  reply.ok === false && reply.error === "OLD_APP" && local.data.gpuCq === 25 && local.data.gpuEncoder === JSON.parse(before).gpuEncoder,
  JSON.stringify(reply).slice(0, 160));
app.postAnswer = null;
await pause(60);
app.getAnswer = { current: { fps: "60", model: "rife-v4.6", encoder: "h264_nvenc", cq: 17 }, updated: clock.now + 2e9 }; // an app from before the handler switch
reply = await ask({ type: MSG.syncOptions }, popup);
check("options: an app that does not send the handler choice is still followed", reply.ok === true && reply.result === "pulled" && local.data.gpuCq === 17 &&
  local.data.gpuCoreMedia === false, JSON.stringify(reply).slice(0, 200));
app.getAnswer = null;

/* ---- bridge keys nobody claimed ------------------------------------------------------------ */
for (const key of Object.keys(session.data)) delete session.data[key];
session.data["tab:1"] = "armed";
session.data[`bridge:${"11".repeat(24)}`] = clock.now - C.BRIDGE_KEY_LIFE - 1000; // registered, frame never came
session.data[`bridge:${"22".repeat(24)}`] = clock.now - 1000; // still waiting for its frame
reply = await ask({ type: MSG.bridgeKey, key: "33".repeat(24) }, script(1));
check("bridge: registering a key throws out keys that waited too long",
  reply.ok === true && !(`bridge:${"11".repeat(24)}` in session.data), Object.keys(session.data).join());
check("bridge: a key still in time, the new key and the tab's state stay",
  `bridge:${"22".repeat(24)}` in session.data && `bridge:${"33".repeat(24)}` in session.data && session.data["tab:1"] === "armed");

/* ---- listeners that fail ------------------------------------------------------------------- */
session.broken = true;
tabs[4] = { id: 4, url: "https://www.tiktok.com/foryou", status: "complete" };
listeners.updated(4, { status: "complete" }, tabs[4]);
listeners.removed(4);
await pause(40);
session.broken = false;
check("listeners: a storage failure in a tab event is caught, not left as an unhandled rejection", unhandled.length === 0, unhandled.join(" | "));
tabs[5] = { id: 5, url: UPLOAD, status: "complete" };
await listeners.updated(5, { status: "complete" }, tabs[5]);
await pause(20);
check("listeners: tab events still do their work", tabs[5].hasContent === true);

/* ---- the two slow lookups ------------------------------------------------------------------ */
const stats = async (plan) => {
  net.log.length = 0;
  touched = 0;
  net.stats = plan;
  const from = clock.now;
  const answer = await ask({ type: MSG.profileStats, username: "someone" }, popup);
  const calls = net.log.filter((entry) => entry.name === "stats");
  return { answer, calls, took: clock.now - from, longest: Math.max(...calls.map((entry) => entry.limit)) };
};
let run = await stats((call) => (call === 0 ? { after: 40000 } : { after: 3000, body: { success: true, data: [{ id: 1 }, { id: 2 }] } }));
check("stats: a service that is waking up is asked again and answers", run.answer.ok === true && run.answer.videos.length === 2 && run.calls.length === 2,
  JSON.stringify({ answer: run.answer.error || "ok", calls: run.calls.length }));
check("stats: no single request is left waiting 30 s or more (Chrome may stop the worker there)", run.longest < 30000, `longest wait allowed: ${run.longest} ms`);
check("stats: between two tries the worker tells Chrome it is still at work", touched >= 1, `calls: ${touched}`);
run = await stats(() => ({ after: 10 * 60000 }));
check("stats: a service that never answers is given up on after about 70 s, as before",
  run.answer.ok === false && run.answer.error === "SERVICE_OFFLINE" && run.took >= 60000 && run.took <= 75000 && run.longest < 30000,
  JSON.stringify({ error: run.answer.error, took: run.took, calls: run.calls.length, longest: run.longest }));
run = await stats(() => ({ fail: true }));
check("stats: a service that cannot be reached is not asked twice", run.answer.error === "SERVICE_OFFLINE" && run.calls.length === 1 && run.took === 0,
  JSON.stringify({ error: run.answer.error, calls: run.calls.length, took: run.took }));
run = await stats(() => ({ after: 200, status: 502, body: {} }));
check("stats: an error answer is not asked for twice either", run.answer.error === "SERVICE_OFFLINE" && run.calls.length === 1,
  JSON.stringify({ error: run.answer.error, calls: run.calls.length }));

const hd = async (submit, result) => {
  net.log.length = 0;
  Object.assign(net, { submit, result });
  const from = clock.now;
  const answer = await ask({ type: MSG.hdVideo, url: "https://www.tiktok.com/@a/video/1" }, popup);
  return { answer, took: clock.now - from, polls: net.log.filter((entry) => entry.name === "result").length };
};
const task = () => ({ after: 300, body: { code: 0, data: { task_id: "t1" } } });
run = await hd(task, (call) => (call < 2 ? { after: 200, body: { code: 0, data: {} } } : { after: 200, body: { code: 0, data: { detail: { play_url: "/hd.mp4" } } } }));
check("hd: a file that is ready on the third ask is returned", run.answer.ok === true && run.answer.playUrl === "https://www.tikwm.com/hd.mp4" && run.polls === 3,
  JSON.stringify(run));
run = await hd(task, () => ({ after: 200, body: { code: 0, data: {} } }));
check("hd: a file that never gets ready is asked for ten times, then TIMEOUT, as before", run.answer.error === "TIMEOUT" && run.polls === 10, JSON.stringify(run));
run = await hd(task, () => ({ after: 10 * 60000 }));
check("hd: a service that stops answering is given up on within a minute (it was close to four)", run.answer.error === "TIMEOUT" && run.took <= 60000,
  JSON.stringify(run));
run = await hd(() => ({ after: 10 * 60000 }), () => ({ fail: true }));
check("hd: a submit that never answers fails as before", run.answer.ok === false && run.polls === 0, JSON.stringify(run));

await pause(40);
check("nothing in this whole run was left as an unhandled rejection", unhandled.length === 0, unhandled.join(" | "));

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);

/*
 * RawFrame — service worker. Stateless: every message and event is answered from scratch,
 * what has to last is kept in chrome.storage.
 * - upload-page lock: puts the scripts into a tab that reaches the upload page without a page
 *   load, and shows on the toolbar icon whether this tab is armed (muted everywhere else)
 * - keeps the render options the same as the desktop app's (its /options)
 * - the cross-origin lookups the popup and the HD button need
 */
"use strict";

// ports, patterns, defaults and message names: one file, shared with every other script
importScripts("contract.js");
const C = RawFrameContract;
const MSG = C.MESSAGES;

const STATS_API = "https://tiktok-api-8czj.onrender.com/api/analyze";
const TIKWM = "https://www.tikwm.com";
const DOWNLOAD_DIR = "RawFrame";

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

async function getJson(url, init, timeoutMs = 20000) {
  const response = await fetch(url, { ...init, signal: AbortSignal.timeout(timeoutMs) });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

const absolute = (url) => (typeof url === "string" && url.startsWith("/") ? TIKWM + url : url || null);

async function activeUser() {
  const body = await getJson("https://www.tiktok.com/passport/web/account/info/", { credentials: "include" }, 8000);
  if (!body || !body.data || !body.data.username) return { ok: false, error: "NOT_SIGNED_IN" };
  return { ok: true, username: body.data.username, avatar: body.data.avatar_url || null };
}

async function profileStats(username) {
  const name = String(username || "").trim().replace(/^@/, "");
  if (!/^[\w.]{1,40}$/.test(name)) return { ok: false, error: "BAD_USERNAME" };
  let body;
  try {
    // the stats service sleeps when idle; the first call can take a while
    body = await getJson(`${STATS_API}?username=${encodeURIComponent(name)}`, undefined, 70000);
  } catch (_) {
    return { ok: false, error: "SERVICE_OFFLINE" };
  }
  // The service answers { success: false, error } whenever it cannot read an account's video list.
  // That is the same answer for a name that does not exist, a private account and one with no
  // public videos, so that is all the popup can honestly say.
  if (!body || !body.success || !Array.isArray(body.data)) return { ok: false, error: "ACCOUNT_UNREADABLE", username: name };
  if (!body.data.length) return { ok: false, error: "NO_VIDEOS", username: name };
  return { ok: true, username: name, videos: body.data };
}

async function videoInfo(url) {
  const body = await getJson(`${TIKWM}/api/?url=${encodeURIComponent(url)}`);
  if (!body || body.code !== 0 || !body.data) return { ok: false, error: "NOT_FOUND" };
  const data = body.data;
  return {
    ok: true,
    cover: absolute(data.cover),
    title: data.title || "",
    author: (data.author && (data.author.unique_id || data.author.nickname)) || "",
    playUrl: absolute(data.play || data.hdplay),
    musicUrl: absolute(data.music),
    views: Number(data.play_count) || 0,
    likes: Number(data.digg_count) || 0
  };
}

async function hdVideo(url) {
  const submit = await getJson(`${TIKWM}/api/video/task/submit`, {
    method: "POST",
    headers: {
      "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
      "X-Requested-With": "XMLHttpRequest"
    },
    body: `url=${encodeURIComponent(url)}&web=1`
  });
  const taskId = submit && submit.code === 0 && submit.data && submit.data.task_id;
  if (!taskId) return { ok: false, error: "NO_TASK" };

  // the task usually finishes within a few seconds; keep asking for a while
  for (let attempt = 0; attempt < 10; attempt++) {
    await sleep(attempt === 0 ? 2000 : 1500);
    let result;
    try {
      result = await getJson(`${TIKWM}/api/video/task/result?task_id=${encodeURIComponent(taskId)}`);
    } catch (_) {
      continue;
    }
    if (!result || result.code !== 0 || !result.data) continue;
    const detail = result.data.detail || result.data;
    const playUrl = absolute(detail.play_url || detail.download_url || detail.play);
    if (playUrl) return { ok: true, playUrl };
  }
  return { ok: false, error: "TIMEOUT" };
}

function download(url, filename) {
  if (typeof url !== "string" || !/^https:\/\//i.test(url)) return { ok: false, error: "BAD_URL" };
  const safe = String(filename || "").replace(/[^\w.\-]+/g, "_").replace(/^[._]+/, "").slice(0, 80) || "video.mp4";
  return new Promise((resolve) => {
    chrome.downloads.download({ url, filename: `${DOWNLOAD_DIR}/${safe}`, saveAs: false }, (id) => {
      if (chrome.runtime.lastError || id === undefined) {
        resolve({ ok: false, error: (chrome.runtime.lastError && chrome.runtime.lastError.message) || "DOWNLOAD_FAILED" });
      } else {
        resolve({ ok: true, id });
      }
    });
  });
}

/* ---- Enhanced mode: keep TikTok's in-browser video SDK from loading ---------------- */

// Same rule as the original extension (id 8846), limited to requests made by tiktok.com pages.
// On while RawFrame is on with an H.265 render; rebuilt from storage every time, nothing is kept here.
const SDK_RULE_ID = 8846;
const SDK_RULE = {
  id: SDK_RULE_ID,
  priority: 1,
  action: { type: "block" },
  condition: { urlFilter: "*local-video-sdk*", initiatorDomains: ["tiktok.com"], resourceTypes: ["script", "xmlhttprequest", "other"] }
};

async function syncSdkRule() {
  const stored = await chrome.storage.local.get({ enabled: C.SETTINGS.enabled, mode: C.SETTINGS.mode, gpuEncoder: C.SETTINGS.gpuEncoder });
  const block = Boolean(stored.enabled && stored.mode === "gpu" && stored.gpuEncoder === "hevc_nvenc");
  await chrome.declarativeNetRequest.updateDynamicRules({ removeRuleIds: [SDK_RULE_ID], addRules: block ? [SDK_RULE] : [] });
  return { ok: true, block };
}

chrome.runtime.onInstalled.addListener(() => syncSdkRule().catch(() => {}));
chrome.runtime.onStartup.addListener(() => syncSdkRule().catch(() => {}));
chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && ("enabled" in changes || "mode" in changes || "gpuEncoder" in changes)) syncSdkRule().catch(() => {});
});

/* ---- upload-page lock ------------------------------------------------------------- */

// The one page RawFrame acts on (the manifest, hooks.js, content.js and the popup use the same test).
const UPLOAD_TAB = C.UPLOAD_URL;
const ICONS = (name) => ({ 16: `icons/${name}16.png`, 48: `icons/${name}48.png`, 128: `icons/${name}128.png` });
const tabKey = (tabId) => `tab:${tabId}`;

/** The toolbar icon of one tab: "armed" (on, upload page), "idle" (upload page, switched off), "away". */
async function paint(tabId, state) {
  const look = {
    armed: { icon: "icon", text: "ON", back: "#d7ff3e", ink: "#000000", title: "RawFrame is on in this tab" },
    idle: { icon: "icon", text: "OFF", back: "#3a3a33", ink: "#f3f0e7", title: "RawFrame is off — click to switch it on" },
    away: { icon: "muted", text: "", back: "#3a3a33", ink: "#f3f0e7", title: "RawFrame — only on TikTok Studio Upload" }
  }[state];
  try {
    await Promise.all([
      chrome.action.setIcon({ tabId, path: ICONS(look.icon) }),
      chrome.action.setBadgeText({ tabId, text: look.text }),
      chrome.action.setBadgeBackgroundColor({ tabId, color: look.back }),
      chrome.action.setBadgeTextColor({ tabId, color: look.ink }),
      chrome.action.setTitle({ tabId, title: look.title })
    ]);
  } catch (_) {
    /* the tab closed meanwhile */
  }
}

/**
 * Is this message from RawFrame's own content script in a tab that is on the upload page now?
 * The tab is asked for its address: sender.url still names the page the document was loaded as,
 * which is wrong once TikTok has moved on without a page load.
 */
async function fromUploadPage(sender) {
  if (!sender || sender.id !== chrome.runtime.id || !sender.tab || sender.frameId) return false;
  try {
    return UPLOAD_TAB.test((await chrome.tabs.get(sender.tab.id)).url || "");
  } catch (_) {
    return false;
  }
}

/** content.js reports whether its tab is armed (RawFrame on + upload page). Kept per tab. */
async function tabState(message, sender) {
  if (!sender || sender.id !== chrome.runtime.id || !sender.tab) return { ok: false };
  const tabId = sender.tab.id;
  const here = Boolean(message.uploadPage) && (await fromUploadPage(sender));
  const state = here ? (message.armed ? "armed" : "idle") : "away";
  if (state === "away") await chrome.storage.session.remove(tabKey(tabId));
  else await chrome.storage.session.set({ [tabKey(tabId)]: state });
  await paint(tabId, state);
  return { ok: true, state };
}

/** Put the scripts into an upload-page tab that has none (TikTok moved there without a page load). */
async function ensureInjected(tabId) {
  try {
    const tab = await chrome.tabs.get(tabId);
    if (!UPLOAD_TAB.test(tab.url || "")) return { ok: false, error: "NOT_UPLOAD_PAGE" };
    const [probe] = await chrome.scripting.executeScript({ target: { tabId }, func: () => Boolean(window.__rawframeContent) });
    if (probe && probe.result) return { ok: true, injected: false };
    await chrome.scripting.executeScript({ target: { tabId }, files: ["hooks.js"], world: "MAIN", injectImmediately: true });
    await chrome.scripting.executeScript({ target: { tabId }, files: ["contract.js", "mp4.js", "content.js"], injectImmediately: true });
    return { ok: true, injected: true };
  } catch (error) {
    return { ok: false, error: String((error && error.message) || error) };
  }
}

chrome.tabs.onUpdated.addListener(async (tabId, change, tab) => {
  if (!("url" in change) && !change.status) return;
  // tab.url is only there for tiktok.com (the one site this extension may read)
  if (UPLOAD_TAB.test(tab.url || "")) {
    if (tab.status !== "complete") return; // a page load: the manifest puts the scripts in
    await ensureInjected(tabId);
    const stored = await chrome.storage.session.get(tabKey(tabId));
    await paint(tabId, stored[tabKey(tabId)] || "idle");
    return;
  }
  // left the upload page (or never was on it): this tab is disarmed and its icon muted
  const stored = await chrome.storage.session.get(tabKey(tabId));
  if (!stored[tabKey(tabId)]) return;
  await chrome.storage.session.remove(tabKey(tabId));
  await paint(tabId, "away");
});

chrome.tabs.onRemoved.addListener((tabId) => {
  chrome.storage.session.remove(tabKey(tabId)).catch(() => {});
});

/* ---- one set of render options, shared with the desktop app ---------------------- */

const APP = C.APP;
// the settings that are shared with the app, with their values before anything is chosen
const SHARED = ["mode", "baseMode", "gpuFps", "gpuModel", "gpuEncoder", "gpuCq", "gpuCoreMedia", "optionsAt"];
const OPTION_DEFAULTS = Object.fromEntries(SHARED.map((key) => [key, C.SETTINGS[key]]));

/** The extension's settings as the app names them. Direct is the popup's own; under it the app keeps the last target. */
function toApp(local) {
  const base = local.mode === "direct" ? local.baseMode : local.mode;
  return { fps: base === "gpu" ? (local.gpuFps === 60 ? "60" : "120") : "patch", model: local.gpuModel, encoder: local.gpuEncoder, cq: local.gpuCq, coremedia: local.gpuCoreMedia ? 1 : 0 };
}

function fromApp(theirs, local, at) {
  const gpu = theirs.fps === "120" || theirs.fps === "60";
  const out = { baseMode: gpu ? "gpu" : "patch", gpuModel: theirs.model, gpuEncoder: theirs.encoder, gpuCq: theirs.cq, gpuCoreMedia: Boolean(theirs.coremedia), optionsAt: at };
  if (gpu) out.gpuFps = Number(theirs.fps);
  out.mode = local.mode === "direct" ? "direct" : out.baseMode;
  return out;
}

const sameOptions = (mine, theirs) =>
  mine.fps === theirs.fps && (!mine.model || mine.model === theirs.model) && mine.encoder === theirs.encoder &&
  mine.cq === theirs.cq && Boolean(mine.coremedia) === Boolean(theirs.coremedia);

/**
 * Make the popup's options and the app's the same. Whoever changed them last wins; when
 * that cannot be told, the app does. Returns what the extension holds afterwards.
 */
async function syncOptions() {
  let remote;
  try {
    remote = await getJson(`${APP}/options`, { cache: "no-store" }, 1500);
  } catch (_) {
    return { ok: false, error: "APP_OFFLINE" };
  }
  if (!remote || !remote.current) return { ok: false, error: "OLD_APP" };
  const local = await chrome.storage.local.get(OPTION_DEFAULTS);
  const at = Number(remote.updated) || 0;
  let result = "same";
  if (!sameOptions(toApp(local), remote.current) || !local.gpuModel) {
    if (at >= local.optionsAt) {
      Object.assign(local, fromApp(remote.current, local, at));
      result = "pulled";
    } else {
      const mine = toApp(local);
      const body = { fps: mine.fps, encoder: mine.encoder, cq: mine.cq, coremedia: mine.coremedia, at: local.optionsAt };
      if (mine.model) body.model = mine.model;
      const answer = await getJson(`${APP}/options`, { method: "POST", body: JSON.stringify(body), cache: "no-store" }, 1500);
      // the app keeps only what it knows: take over what it settled on
      Object.assign(local, fromApp(answer.current, local, Number(answer.updated) || local.optionsAt));
      result = "pushed";
    }
    await chrome.storage.local.set(local);
  }
  return { ok: true, result, settings: local, updated: local.optionsAt };
}

chrome.storage.onChanged.addListener((changes, area) => {
  // any change of a shared option carries a new optionsAt: hand it to the app at once
  if (area === "local" && "optionsAt" in changes) syncOptions().catch(() => {});
});

/* ---- bridge keys ---------------------------------------------------------------- */

// bridge.html can be framed by tiktok.com, so a frame proves nothing by itself. The content
// script registers a one-time key here before it creates its frame, and bridge.js serves only
// a frame whose address carries a registered key. Page script cannot send this message.
const BRIDGE_KEY = C.BRIDGE_KEY;

async function bridgeKey(key, sender) {
  if (!(await fromUploadPage(sender))) return { ok: false };
  if (typeof key !== "string" || !BRIDGE_KEY.test(key)) return { ok: false };
  await chrome.storage.session.set({ [`bridge:${key}`]: Date.now() });
  return { ok: true };
}

const HANDLERS = {
  [MSG.sdkSync]: () => syncSdkRule(),
  [MSG.bridgeKey]: (m, sender) => bridgeKey(m.key, sender),
  [MSG.tabState]: (m, sender) => tabState(m, sender),
  [MSG.ensure]: (m) => ensureInjected(Number(m.tabId)),
  [MSG.syncOptions]: () => syncOptions(),
  [MSG.activeUser]: () => activeUser(),
  [MSG.profileStats]: (m) => profileStats(m.username),
  [MSG.videoInfo]: (m) => videoInfo(m.url),
  [MSG.hdVideo]: (m) => hdVideo(m.url),
  [MSG.download]: (m) => download(m.url, m.filename)
};

chrome.runtime.onMessage.addListener((message, sender, respond) => {
  const handler = message && HANDLERS[message.type];
  if (!handler) return false;
  Promise.resolve()
    .then(() => handler(message, sender))
    .then(respond, (error) => respond({ ok: false, error: String((error && error.message) || error) }));
  return true;
});

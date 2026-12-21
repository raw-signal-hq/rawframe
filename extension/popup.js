/* RawFrame popup. Laid out like the RawFrame desktop app.
   - It works on one page only: on any tab that is not the TikTok upload page the switch is
     locked and the main button jumps to the upload tab.
   - The render options are the desktop app's: background.js keeps chrome.storage.local and
     the app's /options the same, in both directions (the side that changed last wins).
   content.js reacts to every change in chrome.storage.local. */
"use strict";

const C = RawFrameContract; // contract.js, loaded by popup.html before this file
const MSG = C.MESSAGES;
const ENHANCER = C.APP;
const UPLOAD_URL = C.UPLOAD_ENTRY;
// Same test as the manifest, the background and the content script: the one page RawFrame acts on.
const UPLOAD_PAGE = C.UPLOAD_URL;
const UPLOAD_MATCH = [...C.UPLOAD_MATCH];

// The settings the popup reads out of chrome.storage, with their values before the user changes
// them (the badge's folded state is the content script's alone).
const DEFAULTS = Object.fromEntries(Object.entries(C.SETTINGS).filter(([key]) => key !== "badgeMin"));
const ENCODER_LABEL = C.ENCODER_LABEL;
const MODES = [
  { value: "120", label: "120 FPS" },
  { value: "60", label: "60 FPS" },
  { value: "patch", label: "Patch" },
  { value: "direct", label: "Direct" }
];
const MODE_HINT = { 120: "render in the app", 60: "render in the app", patch: "no render", direct: "60 fps, no render" };
const ON_OFF = [
  { value: true, label: "ON" },
  { value: false, label: "OFF" }
];

const settings = { ...DEFAULTS };
// what the desktop app offers; these are its shipped defaults until it answers /options
const engine = {
  checked: false,
  online: false,
  gpu: "",
  backend: "",
  busy: false,
  queue: 0,
  loaded: false,
  synced: false,
  models: ["rife-v4.25", "rife-v4.6"],
  defaultModel: "rife-v4.25",
  encoders: [...C.ENCODERS],
  cq: { ...C.CQ },
  coremedia: false
};
// the tab this popup was opened on. locked: it is not the TikTok upload page
const tab = { known: false, locked: true, other: false, kind: "idle", state: "Checking", detail: "Checking this tab…", action: null, check: "", checkTone: "" };

const $ = (id) => document.getElementById(id);
const save = (patch) => {
  Object.assign(settings, patch);
  render();
  return chrome.storage.local.set(patch);
};
// an option the desktop app shows too: stamped, so the background hands it to the app at once
const saveShared = (patch) => save({ ...patch, optionsAt: Date.now() });
const send = (message) =>
  new Promise((resolve) => {
    try {
      chrome.runtime.sendMessage(message, (reply) => {
        resolve(chrome.runtime.lastError || !reply ? { ok: false, error: "NO_REPLY" } : reply);
      });
    } catch (_) {
      resolve({ ok: false, error: "NO_REPLY" });
    }
  });
const compact = (value) => {
  const n = Number(value) || 0;
  if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
  if (n >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return String(Math.round(n));
};
const setCover = (el, url) => {
  el.style.backgroundImage = typeof url === "string" && /^https:\/\//.test(url) ? `url(${JSON.stringify(url)})` : "";
};

/* ---- rendering ------------------------------------------------------------------ */

function fillSeg(container, items, current, onPick) {
  // rebuilt only when something changed, so a status poll never disturbs a click
  const signature = JSON.stringify([items, current]);
  if (container.dataset.signature === signature) return;
  container.dataset.signature = signature;
  container.replaceChildren(
    ...items.map(({ value, label }) => {
      const button = document.createElement("button");
      button.type = "button";
      button.setAttribute("role", "radio");
      button.setAttribute("aria-checked", String(value === current));
      button.dataset.value = String(value);
      button.textContent = label;
      button.title = label;
      button.addEventListener("click", () => onPick(value));
      return button;
    })
  );
}

const fps = () => (settings.gpuFps === 60 ? 60 : 120);
/** The one mode in force: "120" | "60" | "patch" | "direct". */
const modeNow = () => (settings.mode === "direct" ? "direct" : settings.mode === "gpu" ? String(fps()) : "patch");

// the original's "Enhanced" mode: an H.265 render (content.js adds the SDK block and the audience lock)
const enhanced = () => settings.mode === "gpu" && settings.gpuEncoder === "hevc_nvenc";

function summary() {
  if (settings.mode === "direct") return "Direct  ·  60 FPS";
  if (enhanced()) return `Enhanced  ·  ${fps()} FPS H.265`;
  if (settings.mode === "gpu") return `${fps()} FPS render in the app`;
  return "Patch  ·  no render";
}

function pickMode(value) {
  if (value === "direct") return save({ mode: "direct" }); // the popup's own: the app keeps its target
  if (value === "patch") return saveShared({ baseMode: "patch", mode: "patch" });
  saveShared({ baseMode: "gpu", mode: "gpu", gpuFps: Number(value) });
  checkEngine();
}

function render() {
  const mode = modeNow();
  const locked = tab.locked;

  // corner card = on/off, locked off the upload page
  const power = $("power");
  power.disabled = locked;
  power.dataset.locked = String(locked);
  power.setAttribute("aria-pressed", String(settings.enabled && !locked));
  if (!tab.known) {
    $("powerTitle").textContent = "RawFrame";
    $("powerSub").textContent = "checking this tab…";
  } else if (locked) {
    $("powerTitle").textContent = "RawFrame is off";
    $("powerSub").textContent = "TikTok Studio Upload only  ·  cannot be turned on here";
  } else {
    $("powerTitle").textContent = settings.enabled ? "RawFrame is on" : "RawFrame is off";
    $("powerSub").textContent = settings.enabled ? `${summary()}  ·  click to switch off` : `click to switch on  ·  ${summary()}`;
  }
  $("renderOptions").hidden = locked;

  // one mode out of four, then the secondary render & page options inside Advanced
  fillSeg($("optMode"), MODES, mode, pickMode);
  $("modeCap").textContent = `Mode  ·  ${MODE_HINT[mode]}`;
  $("renderOptions").dataset.render = String(settings.mode === "gpu");
  const model = engine.models.includes(settings.gpuModel) ? settings.gpuModel : engine.defaultModel;
  const advSum = $("advSummary");
  if (advSum) {
    const shortModel = String(model || "").replace(/^rife-/, "");
    const encLabel = ENCODER_LABEL[settings.gpuEncoder] || settings.gpuEncoder;
    const tags = [settings.gpuEnhance ? "+Clarity" : "", settings.gpuUpscale ? "2×AI" : "", settings.gpuLook === "tiktok" ? "TikTok" : ""].filter(Boolean);
    advSum.textContent = `${shortModel}  ·  ${encLabel}  ·  CQ ${settings.gpuCq}${tags.length ? "  ·  " + tags.join(" ") : ""}`;
  }
  fillSeg(
    $("optModel"),
    engine.models.map((name) => ({ value: name, label: name })),
    model,
    (value) => saveShared({ gpuModel: value })
  );
  fillSeg(
    $("optEncoder"),
    engine.encoders.map((name) => ({ value: name, label: ENCODER_LABEL[name] || name })),
    settings.gpuEncoder,
    (value) => saveShared({ gpuEncoder: value })
  );
  $("encoderCap").textContent = enhanced() ? "Encoder  ·  Enhanced mode" : "Encoder";
  $("encoderCap").dataset.tone = enhanced() ? "ok" : "";
  $("modeNote").hidden = !(mode === "direct" || enhanced());
  $("modeNote").textContent =
    mode === "direct"
      ? "Direct holds “Who can watch” on Friends while it is on, as the original did."
      : "H.265 is the original’s Enhanced mode: RawFrame also blocks TikTok’s local video SDK (the page reloads once) and holds “Who can watch” on Friends.";
  const cq = $("optCq");
  cq.min = engine.cq.min;
  cq.max = engine.cq.max;
  if (document.activeElement !== cq) {
    cq.value = settings.gpuCq;
    $("cqCap").textContent = `Quality  ·  CQ ${settings.gpuCq}  (lower = better)`;
  }
  fillSeg($("optEnhance"), ON_OFF, settings.gpuEnhance, (value) => saveShared({ gpuEnhance: value }));
  fillSeg($("optUpscale"), [{ value: false, label: "OFF" }, { value: true, label: "2× AI" }], Boolean(settings.gpuUpscale), (value) => saveShared({ gpuUpscale: value }));
  fillSeg($("optLook"), [{ value: "none", label: "OFF" }, { value: "tiktok", label: "PRO" }], settings.gpuLook === "tiktok" ? "tiktok" : "none", (value) => saveShared({ gpuLook: value }));
  fillSeg($("optCoreMedia"), ON_OFF, settings.gpuCoreMedia, (value) => saveShared({ gpuCoreMedia: value }));
  $("coreMediaCap").textContent = engine.coremedia ? "Apple handler names  ·  iPhone-style" : "Apple handler names  ·  not offered by this app";
  $("optCoreMedia").dataset.off = String(!engine.coremedia);

  // page options
  fillSeg(
    $("optFallback"),
    [
      { value: true, label: "USE PATCH" },
      { value: false, label: "STOP" }
    ],
    settings.gpuFallback,
    (value) => save({ gpuFallback: value })
  );
  fillSeg($("optBadge"), ON_OFF, settings.badge, (value) => save({ badge: value }));
  $("injectState").textContent = tab.check || "…";
  $("injectState").dataset.tone = tab.checkTone || "";
  $("injectRun").disabled = locked;

  const backendTag = engine.backend === "trt" ? "  ·  TRT" : engine.backend === "vulkan" ? "  ·  VK" : "";
  // header line + the two status rows
  $("engineLine").textContent = !engine.checked
    ? "looking for app…"
    : engine.online
      ? `${engine.gpu || "GPU"}${backendTag}  ·  :${C.APP_PORT}`
      : `app offline  ·  :${C.APP_PORT}`;

  $("jobTab").dataset.tone = tab.kind;
  $("tabState").textContent = tab.state;
  $("tabDetail").textContent = tab.detail;
  const strip = $("hooksStrip");
  if (strip) {
    const h = !locked && tab.hooks;
    strip.hidden = !h;
    if (h) {
      $("hkRewrite").dataset.ok = String(Boolean(h.rewrite));
      $("hkUrl").dataset.ok = String(Boolean(h.objectUrl));
      $("hkInput").dataset.ok = String(Boolean(h.input));
    }
  }
  const action = $("tabAction");
  action.hidden = !tab.action;
  action.onclick = tab.action;

  const needsApp = settings.mode === "gpu";
  $("jobApp").dataset.tone = !engine.checked ? "idle" : engine.online ? "ok" : needsApp ? "bad" : "idle";
  $("appState").textContent = !engine.checked ? "Checking" : engine.online ? (engine.busy ? "Rendering" : "Online") : "Offline";
  $("appDetail").textContent = !engine.checked
    ? "Looking for the RawFrame app…"
    : engine.online
      ? `${engine.synced ? "Options in sync with the app" : "Ready for 120 / 60 FPS renders"}${engine.queue ? `  ·  ${engine.queue} waiting` : ""}.`
      : needsApp
        ? settings.gpuFallback
          ? "Not running: uploads will use Patch. Open RawFrame from the Desktop."
          : "Not running: uploads will stop. Open RawFrame from the Desktop."
        : "Not running. Only needed for 120 / 60 FPS renders.";

  // the main button: a clip into TikTok on the upload page, the way to that page anywhere else
  $("goUpload").textContent = !locked ? "Upload an enhanced clip" : tab.other ? "Go to the TikTok Studio Upload tab" : "Open TikTok Studio Upload";
  $("openUpload").hidden = locked;
}

/* ---- this tab ------------------------------------------------------------------- */

function showTab(kind, state, detail, action, check, checkTone, hooks) {
  Object.assign(tab, {
    known: true,
    locked: false,
    other: false,
    kind,
    state,
    detail,
    action: action || null,
    check: check || "",
    checkTone: checkTone || "",
    hooks: hooks || null
  });
  render();
}

/** The tab this popup belongs to. (popup.html?tab=<id> names one: the popup opened as a page, in tests.) */
async function thisTab() {
  try {
    const named = Number(new URLSearchParams(window.location.search).get("tab"));
    if (named) return await chrome.tabs.get(named);
    const [active] = await chrome.tabs.query({ active: true, currentWindow: true });
    return active || null;
  } catch (_) {
    return null;
  }
}

/** An upload page that is open: this tab if it is one, else any other. */
async function uploadTab() {
  try {
    const active = await thisTab();
    if (active && UPLOAD_PAGE.test(active.url || "")) return active;
    const open = await chrome.tabs.query({ url: UPLOAD_MATCH });
    return open.find((each) => UPLOAD_PAGE.test(each.url || "")) || null;
  } catch (_) {
    return null;
  }
}

/** One click to the upload page: the tab that is open already, or a new one. */
async function jumpToUpload() {
  const open = await uploadTab();
  if (!open) return chrome.tabs.create({ url: UPLOAD_URL });
  await chrome.tabs.update(open.id, { active: true });
  if (open.windowId !== undefined) chrome.windows.update(open.windowId, { focused: true });
}

/**
 * One run of a check at a time. Asked again while it is running, the caller gets the one run that
 * follows it (so a change made meanwhile is still looked at); busy() lets the poll skip its turn.
 */
function single(task) {
  let running = null;
  let next = null;
  const run = () => {
    if (!running) {
      running = Promise.resolve()
        .then(task)
        .finally(() => {
          running = null;
        });
      return running;
    }
    if (!next) {
      next = running.then(() => {}, () => {}).then(() => {
        next = null;
        return run();
      });
    }
    return next;
  };
  run.busy = () => Boolean(running);
  return run;
}

/** Lock the popup off the upload page; on it, ask the tab to prove its injection right now. */
const checkTab = single(async function readTab() {
  const active = await thisTab();
  // the address is readable on tiktok.com only, which is all that is needed here
  const url = (active && active.url) || "";
  if (!UPLOAD_PAGE.test(url)) {
    const other = Boolean(await uploadTab());
    Object.assign(tab, {
      known: true,
      locked: true,
      other,
      kind: "idle",
      state: "Locked",
      detail: "Only available on TikTok Studio Upload. RawFrame does nothing on this page.",
      action: null,
      check: "ONLY ON THE UPLOAD PAGE",
      checkTone: "",
      hooks: null
    });
    return render();
  }
  const reload = () => {
    chrome.tabs.reload(active.id);
    setTimeout(checkTab, 2500);
  };
  const selftest = async () => {
    try {
      return await chrome.tabs.sendMessage(active.id, { type: MSG.selftest });
    } catch (_) {
      return null;
    }
  };
  let reply = await selftest();
  if (!reply || !reply.ok) {
    // TikTok came to this page without loading it: have the background put the scripts in
    const fixed = await send({ type: MSG.ensure, tabId: active.id });
    if (fixed.ok && fixed.injected) {
      await new Promise((resolve) => setTimeout(resolve, 400));
      reply = await selftest();
    }
  }
  if (!reply || !reply.ok) {
    return showTab("bad", "Reload", "RawFrame is not in this tab yet. Reload it.", reload, "NOT INJECTED", "bad");
  }
  const seen = reply.inject;
  if (!seen || !seen.ok) {
    const what = !seen || !seen.hooks ? "Page hooks are not answering" : "The post rewrite test failed";
    return showTab("bad", "Reload", `${what}. Reload this tab.`, reload, "FAILED", "bad");
  }
  const hooks = { rewrite: Boolean(seen.rewrite), objectUrl: Boolean(seen.objectUrl), input: Boolean(seen.input) };
  const passed = seen.input ? "PASSED 3/3" : "PASSED 2/3  ·  NO UPLOAD FIELD YET";
  if (reply.busy) return showTab("ok", "Working", "Preparing the picked video…", null, passed, "ok", hooks);
  if (reply.last) {
    const sent = reply.last;
    return showTab(
      sent.tone === "warn" ? "idle" : "ok",
      sent.posted ? "Posted" : "Sent",
      [sent.title, sent.facts, sent.posted ? "post request patched" : ""].filter(Boolean).join("  ·  "),
      null,
      passed,
      "ok",
      hooks
    );
  }
  const field = seen.input ? "upload field found" : "waiting for the upload field";
  showTab(
    "ok",
    settings.enabled ? "Armed" : "Injected",
    settings.enabled
      ? `Hooks live, post rewrite tested, ${field}${reply.rewrites ? `  ·  ${reply.rewrites} post request${reply.rewrites > 1 ? "s" : ""} patched` : ""}.`
      : `Hooks live, ${field}. Switch RawFrame on.`,
    null,
    passed,
    "ok",
    hooks
  );
});

/* ---- desktop app ---------------------------------------------------------------- */

async function fetchJson(path) {
  const response = await fetch(ENHANCER + path, { signal: AbortSignal.timeout(1200), cache: "no-store" });
  if (!response.ok) throw new Error(String(response.status));
  return response.json();
}

const checkEngine = single(async function readEngine() {
  try {
    const status = await fetchJson("/status");
    engine.online = Boolean(status && status.ok);
    engine.gpu = status.gpu && status.gpu !== "unknown" ? status.gpu : "";
    engine.backend = typeof status.backend === "string" ? status.backend : "";
    engine.busy = Boolean(status.busy);
    engine.queue = Number(status.queue) || 0;
  } catch (_) {
    engine.online = false;
    engine.synced = false;
  }
  engine.checked = true;
  if (engine.online && !engine.loaded) {
    try {
      const options = await fetchJson("/options");
      if (Array.isArray(options.models) && options.models.length) engine.models = options.models.map(String);
      if (typeof options.default_model === "string") engine.defaultModel = options.default_model;
      if (Array.isArray(options.encoders) && options.encoders.length) engine.encoders = options.encoders.map(String);
      if (options.cq && Number.isFinite(options.cq.min) && Number.isFinite(options.cq.max)) engine.cq = options.cq;
      engine.coremedia = Boolean(options.coremedia && Array.isArray(options.coremedia.values) && options.coremedia.values.includes(1));
    } catch (_) {
      /* an older app without /options: keep the built-in choices */
    }
    engine.loaded = true;
  }
  if (engine.online) {
    // both ways: what was changed here goes to the app, what was changed in the app comes here
    // (it arrives through chrome.storage, see the listener at the end of this file)
    const synced = await send({ type: MSG.syncOptions });
    engine.synced = Boolean(synced.ok);
  }
  render();
});

/* ---- download view -------------------------------------------------------------- */

function setMsg(el, text, tone) {
  el.textContent = text || "";
  el.dataset.tone = tone || "";
}

async function busyButton(button, work) {
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "…";
  try {
    return await work();
  } finally {
    button.disabled = false;
    button.textContent = label;
  }
}

let clip = null;

async function findClip(event) {
  event.preventDefault();
  const url = $("dlUrl").value.trim();
  const msg = $("dlMsg");
  $("dlCard").hidden = true;
  clip = null;
  if (!/^https:\/\/([\w-]+\.)?tiktok\.com\//i.test(url)) return setMsg(msg, "That is not a TikTok link.", "bad");
  setMsg(msg, "Looking up the video…");
  const reply = await busyButton($("dlGo"), () => send({ type: MSG.videoInfo, url }));
  if (!reply.ok) return setMsg(msg, "Could not find that video. Check the link and try again.", "bad");
  clip = { ...reply, url };
  setCover($("dlCover"), reply.cover);
  $("dlAuthor").textContent = reply.author ? "@" + reply.author : "Unknown author";
  $("dlTitle").textContent = reply.title || "No caption";
  $("dlViews").textContent = compact(reply.views);
  $("dlLikes").textContent = compact(reply.likes);
  $("dlAudio").hidden = !reply.musicUrl;
  $("dlCard").hidden = false;
  setMsg(msg, "");
}

async function saveFile(url, name) {
  const msg = $("dlMsg");
  if (!url) return setMsg(msg, "No file link for that one.", "bad");
  const reply = await send({ type: MSG.download, url, filename: name });
  setMsg(msg, reply.ok ? "Download started." : "Download failed. Try again.", reply.ok ? "ok" : "bad");
}

/* ---- stats view ----------------------------------------------------------------- */

function bestHour(videos) {
  const hours = new Map();
  for (const video of videos) {
    if (!video.create_time) continue;
    const hour = new Date(video.create_time * 1000).getHours();
    const slot = hours.get(hour) || { views: 0, count: 0 };
    slot.views += Number(video.views) || 0;
    slot.count++;
    hours.set(hour, slot);
  }
  let best = null;
  for (const [hour, slot] of hours) {
    const average = slot.views / slot.count;
    if (!best || average > best.average) best = { hour, average };
  }
  return best;
}

// Chrome gives a popup 600 px of height; ten rows alone need more. So the list shows a few videos
// at a time, with a tab for each part under it.
const STATS_SHOWN = 10; // videos listed
const STATS_PAGE = 5; // videos on one tab

function statsPages(items) {
  const list = $("stList");
  const tabs = $("stPages");
  const count = Math.ceil(items.length / STATS_PAGE);
  const open = (page) => {
    list.replaceChildren(...items.slice(page * STATS_PAGE, (page + 1) * STATS_PAGE));
    Array.from(tabs.children).forEach((tab, index) => tab.setAttribute("aria-selected", String(index === page)));
  };
  list.style.minHeight = "";
  tabs.replaceChildren(
    ...Array.from({ length: count > 1 ? count : 0 }, (_, page) => {
      const first = page * STATS_PAGE + 1;
      const last = Math.min(items.length, first + STATS_PAGE - 1);
      const tab = document.createElement("button");
      tab.type = "button";
      tab.setAttribute("role", "tab");
      tab.textContent = first === last ? `Video ${first}` : `Videos ${first}–${last}`;
      tab.addEventListener("click", () => open(page));
      return tab;
    })
  );
  tabs.hidden = count < 2;
  open(0);
  // a last tab with fewer videos keeps the height of a full one, so the tabs stay where they are
  if (count > 1) list.style.minHeight = `${list.offsetHeight}px`;
}

async function analyze(event) {
  if (event) event.preventDefault();
  const username = $("stUser").value.trim().replace(/^@/, "");
  const msg = $("stMsg");
  $("stBest").hidden = true;
  statsPages([]);
  if (!username) return setMsg(msg, "Type a TikTok username first.", "bad");
  setMsg(msg, "Reading recent videos… the first lookup can take up to a minute.");
  const reply = await busyButton($("stGo"), () => send({ type: MSG.profileStats, username }));
  if (!reply.ok) {
    const text =
      {
        ACCOUNT_UNREADABLE: `The stats service could not read @${username}. It only works for public accounts with public videos: check the spelling, and that the account is not private.`,
        NO_VIDEOS: `@${username} has no public videos yet.`,
        BAD_USERNAME: "That does not look like a TikTok username.",
        SERVICE_OFFLINE: "The third-party stats service is offline or asleep. Try again in a minute."
      }[reply.error] || "The stats service did not answer. Try again in a moment.";
    return setMsg(msg, text, "bad");
  }
  chrome.storage.local.set({ statsUser: username });
  const videos = reply.videos.filter((video) => Number(video.views) > 0);
  if (!videos.length) return setMsg(msg, `@${username} has no public videos with views yet.`, "bad");

  const best = bestHour(videos);
  if (best) {
    const pad = (hour) => String(hour).padStart(2, "0");
    $("stBestTime").textContent = `${pad(best.hour)}:00 - ${pad((best.hour + 1) % 24)}:00`;
    $("stBestNote").textContent = `Videos posted in this hour average ${compact(best.average)} views.`;
    $("stBest").hidden = false;
  }

  const shown = videos.slice(0, STATS_SHOWN);
  statsPages(
    shown.map((video, index) => {
      const item = document.createElement("li");
      const thumb = document.createElement("div");
      thumb.className = "thumb";
      setCover(thumb, video.cover);
      const body = document.createElement("div");
      body.style.minWidth = "0";
      const title = document.createElement("div");
      title.className = "title";
      title.textContent = (video.title || "").trim() || `Video ${index + 1}`;
      title.title = video.title || "";
      const views = Number(video.views) || 0;
      const engaged = (Number(video.likes) || 0) + (Number(video.comments) || 0) + (Number(video.shares) || 0);
      const sub = document.createElement("div");
      sub.className = "sub";
      sub.textContent = `${((engaged / views) * 100).toFixed(1)}% engagement`;
      body.append(title, sub);
      const count = document.createElement("div");
      count.className = "views mono";
      count.textContent = compact(views);
      item.append(thumb, body, count);
      return item;
    })
  );
  setMsg(msg, videos.length > shown.length
    ? `${shown.length} of ${videos.length} recent videos from @${reply.username} shown.`
    : `${videos.length} recent videos from @${reply.username}.`);
}

/* ---- upload view: clips in the app's own folder ---------------------------------- */

const size = (bytes) => (bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`);
const when = (seconds) =>
  new Date(seconds * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

async function loadClips() {
  const msg = $("upMsg");
  $("upList").replaceChildren();
  setMsg(msg, "Reading the RawFrame folder…");
  let data = null;
  try {
    // POST: the app gives its folder only to a caller the browser names as the extension
    const response = await fetch(`${ENHANCER}/clips`, { method: "POST", signal: AbortSignal.timeout(3000), cache: "no-store" });
    if (!response.ok) throw new Error(String(response.status));
    data = await response.json();
  } catch (error) {
    const old = /^40[345]$/.test(String(error && error.message));
    return setMsg(msg, old ? "This RawFrame app is an older version: close it and open it again from the Desktop." : "The RawFrame app is not running. Open it from the Desktop, then press Upload again.", "bad");
  }
  const clips = Array.isArray(data.clips) ? data.clips : [];
  $("upPath").textContent = data.folder ? `  ·  ${data.folder}` : "";
  if (!clips.length) return setMsg(msg, "No enhanced clips yet. Drop a video on the RawFrame app first.", "bad");
  $("upList").replaceChildren(
    ...clips.map((clip) => {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.type = "button";
      button.title = clip.name;
      const body = document.createElement("div");
      body.style.minWidth = "0";
      const title = document.createElement("div");
      title.className = "title";
      title.textContent = clip.name;
      const sub = document.createElement("div");
      sub.className = "sub mono";
      sub.textContent = `${size(Number(clip.size) || 0)}  ·  ${when(Number(clip.modified) || 0)}`;
      body.append(title, sub);
      const go = document.createElement("span");
      go.className = "go";
      go.textContent = "UPLOAD";
      button.append(body, go);
      button.addEventListener("click", async () => {
        const all = Array.from($("upList").querySelectorAll("button"));
        for (const each of all) each.disabled = true;
        go.textContent = "SENDING…";
        try {
          await sendClip(clip.name);
        } finally {
          for (const each of all) each.disabled = false;
          go.textContent = "UPLOAD";
        }
      });
      item.appendChild(button);
      return item;
    })
  );
  setMsg(msg, `${clips.length} clip${clips.length === 1 ? "" : "s"} ready.`);
}

async function sendClip(name) {
  const msg = $("upMsg");
  setMsg(msg, `Sending ${name} to TikTok…`);
  const tab = await uploadTab();
  if (!tab) {
    // no upload page yet: open one, content.js takes the clip over when the page is ready
    await chrome.storage.local.set({ pendingClip: { name, at: Date.now() } });
    chrome.tabs.create({ url: UPLOAD_URL });
    return setMsg(msg, "Opening the TikTok upload page. The clip goes in as soon as the page is ready.", "ok");
  }
  let reply = null;
  try {
    reply = await chrome.tabs.sendMessage(tab.id, { type: MSG.uploadClip, name });
  } catch (_) {}
  if (reply && reply.ok) {
    if (!tab.active) chrome.tabs.update(tab.id, { active: true });
    return setMsg(msg, reply.checked ? `${name} is in TikTok's upload field: checked and injected by RawFrame.` : `${name} is in TikTok's upload field. RawFrame is off, so the post request will not be patched.`, "ok");
  }
  const text =
    {
      BUSY: "RawFrame is still working on another video in that tab.",
      NO_FIELD: "That TikTok tab has no empty upload field. Open a fresh upload page and try again.",
      NO_CLIP: "That clip is no longer in the folder.",
      FILE_TOO_LARGE: "This clip is over 700 MB — drag it straight from the RawFrame folder into TikTok.",
      OLD_APP: "This RawFrame app is an older version: close it and open it again from the Desktop.",
      APP_OFFLINE: "The RawFrame app is not running. Open it from the Desktop.",
      APP_ERROR: "The RawFrame app could not send the clip."
    }[reply && reply.error] || "That TikTok tab does not answer. Reload it and try again.";
  setMsg(msg, text, "bad");
}

/* ---- wiring --------------------------------------------------------------------- */

function showView(name) {
  for (const view of document.querySelectorAll(".view")) view.hidden = view.id !== `view-${name}`;
  window.scrollTo(0, 0);
}

function wire() {
  $("power").addEventListener("click", () => {
    if (tab.locked) return; // the switch works on the TikTok upload page only
    save({ enabled: !settings.enabled });
    checkTab();
  });
  $("optCq").addEventListener("input", (event) => {
    $("cqCap").textContent = `Quality  ·  CQ ${event.target.value}  (lower = better)`;
  });
  $("optCq").addEventListener("change", (event) => {
    event.target.blur(); // so the next sync may move the slider again
    saveShared({ gpuCq: Number(event.target.value) });
  });

  $("injectRun").addEventListener("click", async () => {
    $("injectState").dataset.tone = "";
    $("injectState").textContent = "RUNNING…";
    await busyButton($("injectRun"), checkTab);
  });

  $("goUpload").addEventListener("click", () => {
    if (tab.locked) return jumpToUpload();
    showView("upload");
    loadClips();
  });
  $("upFolder").addEventListener("click", async () => {
    try {
      const response = await fetch(`${ENHANCER}/open-folder`, { method: "POST", signal: AbortSignal.timeout(3000) });
      if (!response.ok) throw new Error(String(response.status));
      setMsg($("upMsg"), "Folder opened on this PC.", "ok");
    } catch (_) {
      setMsg($("upMsg"), "Could not open the folder: the RawFrame app is not running, or it is an older version.", "bad");
    }
  });
  $("goDownload").addEventListener("click", () => showView("download"));
  $("goStats").addEventListener("click", () => showView("stats"));
  for (const back of document.querySelectorAll("[data-back]")) back.addEventListener("click", () => showView("main"));
  $("openUpload").addEventListener("click", () => chrome.tabs.create({ url: UPLOAD_URL }));

  $("dlForm").addEventListener("submit", findClip);
  $("dlVideo").addEventListener("click", () => clip && saveFile(clip.playUrl, `rawframe_${Date.now()}.mp4`));
  $("dlAudio").addEventListener("click", () => clip && saveFile(clip.musicUrl, `rawframe_audio_${Date.now()}.mp3`));
  $("dlHd").addEventListener("click", async () => {
    if (!clip) return;
    setMsg($("dlMsg"), "Asking for the original file… this takes a few seconds.");
    const reply = await busyButton($("dlHd"), () => send({ type: MSG.hdVideo, url: clip.url }));
    if (!reply.ok || !reply.playUrl) return setMsg($("dlMsg"), "The original file is not available for this video.", "bad");
    saveFile(reply.playUrl, `rawframe_hd_${Date.now()}.mp4`);
  });

  $("stForm").addEventListener("submit", analyze);
  $("stMe").addEventListener("click", async () => {
    setMsg($("stMsg"), "Checking who is signed in…");
    const reply = await send({ type: MSG.activeUser });
    if (!reply.ok) return setMsg($("stMsg"), "No TikTok account is signed in in this browser.", "bad");
    $("stUser").value = "@" + reply.username;
    analyze();
  });
}

// Whatever changes the settings (this popup, the background taking over the app's options)
// shows here at once.
chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return;
  for (const key of Object.keys(changes)) {
    if (key in DEFAULTS) settings[key] = changes[key].newValue === undefined ? DEFAULTS[key] : changes[key].newValue;
  }
  render();
});

chrome.storage.local.get(DEFAULTS, (stored) => {
  Object.assign(settings, stored);
  // settings saved by an earlier popup had no baseMode
  if (settings.mode === "gpu" && settings.baseMode !== "gpu") settings.baseMode = "gpu";
  if (settings.statsUser) $("stUser").value = "@" + settings.statsUser;
  wire();
  render();
  checkTab();
  checkEngine();
  setInterval(() => {
    if ($("view-main").hidden) return;
    // a check that is still out (a slow app, a tab that does not answer) is not started a second time
    if (!checkEngine.busy()) checkEngine();
    if (!checkTab.busy()) checkTab();
  }, 2500);
});

// End-to-end check of the real extension in real Chrome.
//
//   node tests/e2e.mjs            (close the RawFrame app first: tray icon -> Quit)
//
// Chrome is started on a throw-away profile, the unpacked extension from extension/ is loaded into
// it, and tiktok.com addresses are answered with a small stand-in page (tests/e2e/) that carries
// the security headers TikTok's upload page really sends (tests/e2e/tiktok-headers.json). Nothing
// is sent to TikTok and no account is used. What runs is the shipped code: the manifest's own
// matching and injection, chrome.storage, extension messaging, the real popup page, the bridge
// frame, and the real RawFrame engine on 127.0.0.1:8798.
// The engine is the test's own: app/service.py started here on port 8798 with its own
// output folder (tests/tmp/clips) and its own options file (tests/tmp/e2e-settings.json). Renders
// are jobs the app keeps and options are shared with the app, so a test against the app that is
// really open would fill the real Videos\RawFrame folder and change the real options. That is why
// the port has to be free.
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, utimesSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const EXT = join(here, "..", "extension");
const TMP = join(here, "tmp");
const CHROME = process.env.CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const UPLOAD = "https://www.tiktok.com/tiktokstudio/upload";
const HEADERS = JSON.parse(readFileSync(join(here, "e2e", "tiktok-headers.json"), "utf8"));
const APP = "http://127.0.0.1:8798";
const mp4 = createRequire(import.meta.url)(join(EXT, "mp4.js")); // the shipped patch code, to compare files with

let passed = 0;
let failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra !== "" ? "  — " + extra : ""}`);
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const sha = (buffer) => createHash("sha256").update(buffer).digest("hex");

/* ---- files the stand-in site can serve under /__test/ ------------------------------------ */
const clips = {};
for (const name of ["app120.mp4", "source30.mp4"]) {
  const path = join(TMP, name);
  if (existsSync(path)) clips[name] = readFileSync(path);
}
if (!clips["app120.mp4"] || !clips["source30.mp4"]) {
  console.log('tests/tmp/app120.mp4 and source30.mp4 are needed: run  python tests/quality_test.py "<a 60 fps clip>"  first.');
  process.exit(2);
}
// source30.mp4 with the RawFrame patch in it, made by the shipped mp4.js
const patched30 = Buffer.from(await (await mp4.patchBlob(new Blob([clips["source30.mp4"]], { type: "video/mp4" }))).blob.arrayBuffer());
const assets = {
  "/__test/patched30.mp4": { type: "video/mp4", body: patched30 },
  "/__test/site.js": { type: "text/javascript", body: readFileSync(join(here, "e2e", "site.js")) },
  "/__test/local-video-sdk.js": { type: "text/javascript", body: "window.__sdk = true;" },
  "/__test/app120.mp4": { type: "video/mp4", body: clips["app120.mp4"] },
  "/__test/source30.mp4": { type: "video/mp4", body: clips["source30.mp4"] }
};
const pageHtml = readFileSync(join(here, "e2e", "page.html"));

/* ---- the test's own engine on 8798 --------------------------------------------------------- */
if (await fetch(`${APP}/status`).then((r) => r.ok, () => false)) {
  console.log("Port 8798 is in use: close the RawFrame app (tray icon -> Quit) and run this again.\n" +
    "The test starts its own engine there, so your real folder and options are not touched.");
  process.exit(2);
}
const CLIPS = join(TMP, "clips");
const SETTINGS = join(TMP, "e2e-settings.json");
const SEEDED = ["older_60fps.mp4", "enhanced_120fps.mp4"];
rmSync(CLIPS, { recursive: true, force: true });
mkdirSync(CLIPS, { recursive: true });
writeFileSync(join(CLIPS, "older_60fps.mp4"), clips["source30.mp4"]);
utimesSync(join(CLIPS, "older_60fps.mp4"), Date.now() / 1000 - 3600, Date.now() / 1000 - 3600);
writeFileSync(join(CLIPS, "enhanced_120fps.mp4"), clips["app120.mp4"]);
// what the app's window was last set to, before the browser is opened
writeFileSync(SETTINGS, JSON.stringify({ fps: "patch", model: "rife-v4.6", encoder: "h264_nvenc", cq: 22, updated: Date.now() - 60000 }));
const engine = spawn(process.env.PYTHON || "python", [join(here, "..", "app", "service.py")], {
  env: { ...process.env, RAWFRAME_PORT: "8798", RAWFRAME_OUTPUT_DIR: CLIPS, RAWFRAME_SETTINGS: SETTINGS },
  stdio: "ignore"
});
const appOptions = () => fetch(`${APP}/options`).then((r) => r.json());
// a change made in the app itself (its window calls the same set_options): a program on this PC, no browser
const setAppOptions = (changes) => fetch(`${APP}/options`, { method: "POST", body: JSON.stringify(changes) }).then((r) => r.json());

/* ---- Chrome over the DevTools pipe --------------------------------------------------------- */
const profile = mkdtempSync(join(tmpdir(), "rawframe-e2e-"));
const chrome = spawn(
  CHROME,
  [
    `--user-data-dir=${profile}`,
    "--remote-debugging-pipe",
    "--enable-unsafe-extension-debugging",
    "--headless=new",
    "--window-size=1280,900",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-search-engine-choice-screen",
    "about:blank"
  ],
  { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] }
);
let seq = 0;
const waiting = new Map();
const handlers = [];
const send = (method, params = {}, sessionId) =>
  new Promise((resolve, reject) => {
    const id = ++seq;
    waiting.set(id, { resolve, reject, method });
    chrome.stdio[3].write(JSON.stringify({ id, method, params, sessionId }) + "\0");
  });
let buffer = "";
chrome.stdio[4].setEncoding("utf8");
chrome.stdio[4].on("data", (chunk) => {
  buffer += chunk;
  for (let end = buffer.indexOf("\0"); end >= 0; end = buffer.indexOf("\0")) {
    const message = JSON.parse(buffer.slice(0, end));
    buffer = buffer.slice(end + 1);
    if (message.id) {
      const entry = waiting.get(message.id);
      waiting.delete(message.id);
      if (message.error) entry.reject(new Error(`${entry.method}: ${message.error.message}`));
      else entry.resolve(message.result);
    } else {
      for (const handler of handlers) handler(message);
    }
  }
});

// answer tiktok.com / example.com with the stand-in page; let everything else through
handlers.push(async (message) => {
  if (message.method !== "Fetch.requestPaused") return;
  const { requestId, request, resourceType } = message.params;
  const url = new URL(request.url);
  const reply = (status, headers, body) =>
    send(
      "Fetch.fulfillRequest",
      { requestId, responseCode: status, responseHeaders: headers, body: Buffer.from(body).toString("base64") },
      message.sessionId
    ).catch(() => {});
  const asset = assets[url.pathname];
  if (asset) {
    return reply(200, [{ name: "Content-Type", value: asset.type }, { name: "Cross-Origin-Resource-Policy", value: "cross-origin" }], asset.body);
  }
  if (resourceType === "Document") {
    const headers = [{ name: "Content-Type", value: "text/html; charset=utf-8" }];
    if (url.hostname === "www.tiktok.com") {
      for (const [name, value] of Object.entries(HEADERS)) headers.push({ name, value });
    }
    return reply(200, headers, pageHtml);
  }
  reply(404, [{ name: "Content-Type", value: "text/plain" }], "not part of the test");
});

const PATTERNS = [{ urlPattern: "https://www.tiktok.com/*" }, { urlPattern: "https://example.com/*" }, { urlPattern: "https://s20.tiktokcdn.com/__test/*" }];
const frames = []; // addresses of the child frames that got a process of their own (the bridge)
handlers.push((message) => {
  if (message.method !== "Target.attachedToTarget") return;
  const child = message.params.sessionId;
  send("Runtime.runIfWaitingForDebugger", {}, child)
    .then(() => sleep(500))
    // the address the frame really ended up on, asked from inside it
    .then(() => send("Runtime.evaluate", { expression: "location.href", returnByValue: true }, child))
    .then((out) => frames.push(String(out.result && out.result.value)))
    .catch(() => {});
});

async function openTab(url) {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  await send("Page.enable", {}, sessionId);
  await send("Runtime.enable", {}, sessionId);
  await send("Fetch.enable", { patterns: PATTERNS }, sessionId);
  // the bridge frame is a frame of the extension's own origin, so it is a target of its own
  await send("Target.setAutoAttach", { autoAttach: true, waitForDebuggerOnStart: true, flatten: true }, sessionId);
  const tab = { sessionId, targetId };
  if (url) await go(tab, url);
  return tab;
}
async function go(tab, url) {
  const loaded = new Promise((resolve) => {
    const handler = (message) => {
      if (message.method === "Page.loadEventFired" && message.sessionId === tab.sessionId) {
        handlers.splice(handlers.indexOf(handler), 1);
        resolve();
      }
    };
    handlers.push(handler);
  });
  await send("Page.navigate", { url }, tab.sessionId);
  await Promise.race([loaded, sleep(15000)]);
  await sleep(700); // content scripts, first injection check
}
async function run(tab, expression) {
  const out = await send("Runtime.evaluate", { expression: `(async () => { ${expression} })()`, awaitPromise: true, returnByValue: true }, tab.sessionId);
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
}

/* ---- the test ----------------------------------------------------------------------------- */
let exitCode = 1;
try {
  let engineUp = false;
  for (let i = 0; i < 80 && !engineUp; i++) {
    engineUp = await fetch(`${APP}/status`).then((r) => r.ok, () => false);
    if (!engineUp) await sleep(250);
  }
  check("engine: the test's own RawFrame engine is up on 127.0.0.1:8798 (own folder, own options file)", engineUp);

  const { id: extensionId } = await send("Extensions.loadUnpacked", { path: EXT });
  const manifest = JSON.parse(readFileSync(join(EXT, "manifest.json"), "utf8"));
  const version = (await send("Browser.getVersion")).product;
  console.log(`${version}, extension ${manifest.name} ${manifest.version} loaded as ${extensionId}\n`);

  // the real popup page: used to press its buttons and to talk to the tab like the popup does.
  // Opened as a page it belongs to no tab, so popup.html?tab=<id> names the tab it is "opened on".
  const POPUP = `chrome-extension://${extensionId}/popup.html`;
  const popup = await openTab();
  await go(popup, POPUP);
  await sleep(1200);
  const press = (selector) => run(popup, `document.querySelector(${JSON.stringify(selector)}).click(); await new Promise(r => setTimeout(r, 350));`);
  const stored = () => run(popup, `return await chrome.storage.local.get(null);`);
  const view = () =>
    run(popup, `const id = (name) => document.getElementById(name);
      const picked = (name) => { const on = id(name).querySelector('[aria-checked="true"]'); return on ? on.dataset.value : null; };
      return { title: id("powerTitle").textContent, sub: id("powerSub").textContent, disabled: id("power").disabled, pressed: id("power").getAttribute("aria-pressed"),
        primary: id("goUpload").textContent, another: !id("openUpload").hidden, tabState: id("tabState").textContent, tabDetail: id("tabDetail").textContent,
        check: id("injectState").textContent, checkCut: id("injectState").scrollWidth > id("injectState").clientWidth, runDisabled: id("injectRun").disabled,
        mode: picked("optMode"), modes: Array.from(id("optMode").children, (b) => b.textContent).join("|"), model: picked("optModel"), encoder: picked("optEncoder"),
        cq: Number(id("optCq").value), cqCap: id("cqCap").textContent, app: id("appState").textContent, appDetail: id("appDetail").textContent,
        more: Array.from(document.querySelectorAll(".more button"), (b) => b.textContent).join("|"),
        footer: Array.from(document.querySelectorAll("footer.foot.main button"), (b) => b.id).join("|") };`);
  const popupShot = async (name) =>
    writeFileSync(join(TMP, name), Buffer.from((await send("Page.captureScreenshot", { format: "png", clip: { x: 0, y: 0, width: 580, height: 640, scale: 2 } }, popup.sessionId)).data, "base64"));

  // ---- lock 1: the popup on a page that is not TikTok ----
  let seen = await view();
  check("lock: on a page that is not TikTok the switch is locked and says why",
    seen.title === "Only available on TikTok Studio Upload" && seen.disabled === true && seen.pressed === "false" && seen.tabState === "Locked" && seen.runDisabled,
    JSON.stringify({ title: seen.title, disabled: seen.disabled, tabState: seen.tabState }));
  await press("#power");
  check("lock: pressing the locked switch changes nothing", (await stored()).enabled !== true);
  check("lock: the main button is the way to the upload page", seen.primary === "Open TikTok Studio Upload" && seen.another === false, seen.primary);
  const made = await run(popup, `const stub = (options) => { window.__made = options.url; return Promise.resolve({}); };
    chrome.tabs.create = stub;
    if (chrome.tabs.create !== stub) return "stub failed";
    document.getElementById("goUpload").click();
    await new Promise((r) => setTimeout(r, 500));
    return window.__made;`);
  check("lock: one click opens TikTok Studio Upload when no upload tab is open", typeof made === "string" && made.includes("tiktokstudio%2Fupload"), String(made));
  const appOnline = seen.app === "Online";
  check("popup: sees the RawFrame app (extension origin, no permission prompt)", appOnline, seen.app);
  let app = await appOptions();
  check("sync: on opening, the popup shows the app's options (Patch, H.264, CQ 22)",
    seen.mode === "patch" && seen.encoder === "h264_nvenc" && seen.cq === 22 && seen.cqCap.includes("CQ 22") && (await stored()).optionsAt === app.updated,
    JSON.stringify({ mode: seen.mode, encoder: seen.encoder, cq: seen.cq, app: app.current }));
  check("popup: one 4-way mode selector, no separate Direct switch",
    seen.modes === "120 FPS|60 FPS|Patch|Direct" && (await run(popup, `return document.getElementById("optDirect") === null && document.getElementById("optTarget") === null;`)), seen.modes);
  check("popup: upload buttons are the footer, Download and Account stats sit in a small second row",
    seen.footer === "goUpload|openUpload" && seen.more === "Download a video|Account stats", JSON.stringify({ footer: seen.footer, more: seen.more }));
  await popupShot("e2e-popup-locked.png");

  // ---- lock 2: TikTok, but not the upload page ----
  let tab = await openTab("https://www.tiktok.com/foryou");
  let tabId = await run(popup, `const [tab] = await chrome.tabs.query({ url: "https://www.tiktok.com/*" }); return tab ? tab.id : 0;`);
  const ask = (type) =>
    run(popup, `try { return await chrome.tabs.sendMessage(${tabId}, { type: ${JSON.stringify(type)} }); } catch (e) { return { error: String(e.message || e) }; }`);
  const toolbar = () => run(popup, `return { text: await chrome.action.getBadgeText({ tabId: ${tabId} }), title: await chrome.action.getTitle({ tabId: ${tabId} }) };`);
  const MUTED = "RawFrame — only on TikTok Studio Upload";
  const onPopup = async () => {
    await go(popup, `${POPUP}?tab=${tabId}`);
    await sleep(900);
  };
  await onPopup();
  seen = await view();
  let bar = await toolbar();
  check("lock: on TikTok outside the upload page the switch is locked too",
    seen.title === "Only available on TikTok Studio Upload" && seen.disabled === true && seen.check === "ONLY ON THE UPLOAD PAGE", JSON.stringify({ title: seen.title, check: seen.check }));
  check("lock: toolbar icon muted there, no badge", bar.text === "" && bar.title === MUTED, JSON.stringify(bar));

  // ---- on the upload page: unlocked ----
  await go(tab, UPLOAD);
  await onPopup();
  seen = await view();
  bar = await toolbar();
  check("unlock: on tiktok.com/tiktokstudio/upload the switch works",
    seen.title === "RawFrame is off" && seen.disabled === false && seen.primary === "Upload an enhanced clip" && seen.another === true, JSON.stringify({ title: seen.title, disabled: seen.disabled, primary: seen.primary }));
  check("popup: injection check line is shown in full, not cut", seen.check === "PASSED 3/3" && seen.checkCut === false, seen.check);
  check("toolbar: upload page with RawFrame off shows OFF", bar.text === "OFF", JSON.stringify(bar));
  check("upload page: stand-in page is up under TikTok's own security headers",
    (await run(tab, `return typeof window.__site === "object" && window.crossOriginIsolated === true;`)) === true);
  check("injection: page-world hooks are in at document_start", (await run(tab, `return window.__rawframeHooks === true;`)) === true);
  let reply = await ask("rf:selftest");
  check("injection: self-test passes (hooks live, post rewrite, upload field found)",
    Boolean(reply.inject && reply.inject.ok && reply.inject.hooks && reply.inject.rewrite && reply.inject.input), JSON.stringify(reply.inject || reply));
  check("off: post request left alone", (await run(tab, `return __post().post_common_info.post_type;`)) === 2);
  const count = () => run(tab, `return __site.changes.length;`);
  await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
  let got = await run(tab, `return await __received(0, 4000);`);
  check("off: picked file reaches the site untouched", got && got.sha256 === sha(clips["source30.mp4"]));

  await press("#power");
  check("popup: power button switches RawFrame on", (await stored()).enabled === true);
  await sleep(500);
  seen = await view();
  bar = await toolbar();
  check("unlock: the switch reads on, this tab is armed", seen.title === "RawFrame is on" && seen.pressed === "true" && seen.tabState === "Armed", JSON.stringify({ title: seen.title, tabState: seen.tabState }));
  check("toolbar: armed upload tab shows ON", bar.text === "ON" && bar.title === "RawFrame is on in this tab", JSON.stringify(bar));
  await popupShot("e2e-popup-armed.png");
  const post = await run(tab, `return __post();`);
  check("on: post request rewritten in the page (post_type 3, draft and canvas removed)",
    post.post_common_info.post_type === 3 && !("draft" in post.single_post_req_list[0]) &&
      post.single_post_req_list[0].vedit_common_info.cloud_edit_is_use_video_canvas === false &&
      !("canvas_config" in post.single_post_req_list[0].single_post_feature_info) &&
      post.single_post_req_list[0].single_post_feature_info.text === "hello");
  reply = await ask("rf:ping");
  check("on: the extension saw that rewrite", reply.rewrites === 1, `rewrites=${reply.rewrites}`);
  check("on: badge is on the page", (await run(tab, `return Boolean(document.getElementById("rawframe-badge"));`)) === true);

  // ---- one set of options: popup and app never differ ----
  const same = async () => {
    const [now, held, engineSide] = [await view(), await stored(), await appOptions()];
    const fps = held.mode === "direct" ? (held.baseMode === "gpu" ? String(held.gpuFps) : "patch") : now.mode;
    return { ok: fps === engineSide.current.fps && now.model === engineSide.current.model && now.encoder === engineSide.current.encoder && now.cq === engineSide.current.cq,
      popup: { mode: now.mode, fps, model: now.model, encoder: now.encoder, cq: now.cq }, app: engineSide.current };
  };
  const settle = async (done) => {
    for (let i = 0; i < 30 && !(await done()); i++) await sleep(200);
    return done();
  };
  await press('#optMode button[data-value="120"]');
  await press('#optEncoder button[data-value="libx264"]');
  await run(popup, `const cq = document.getElementById("optCq"); cq.focus(); cq.value = "17";
    cq.dispatchEvent(new Event("input", { bubbles: true })); cq.dispatchEvent(new Event("change", { bubbles: true }));`);
  const otherModel = await run(popup, `const off = document.querySelector('#optModel button[aria-checked="false"]'); if (off) off.click(); return off ? off.dataset.value : null;`);
  await settle(async () => (await appOptions()).current.cq === 17 && (otherModel === null || (await appOptions()).current.model === otherModel));
  app = await appOptions();
  check("sync: mode, encoder, quality and model changed in the popup are the app's at once",
    app.current.fps === "120" && app.current.encoder === "libx264" && app.current.cq === 17 && (otherModel === null || app.current.model === otherModel), JSON.stringify(app.current));
  check("sync: the app saved them to its options file", JSON.stringify(JSON.parse(readFileSync(SETTINGS, "utf8"))) === JSON.stringify({ ...app.current, updated: app.updated }));
  // the other way: changed in the app (as its window does), seen in the open popup without a click
  await setAppOptions({ fps: "60", encoder: "h264_nvenc", cq: 20, model: "rife-v4.6" });
  await settle(async () => (await view()).cq === 20);
  seen = await view();
  let held = await stored();
  check("sync: mode, encoder, quality and model changed in the app show in the open popup",
    seen.mode === "60" && seen.encoder === "h264_nvenc" && seen.cq === 20 && seen.cqCap.includes("CQ 20") && seen.model === "rife-v4.6" && held.mode === "gpu" && held.gpuFps === 60,
    JSON.stringify({ mode: seen.mode, encoder: seen.encoder, cq: seen.cq, model: seen.model }));
  check("sync: the popup says so", /in sync/.test(seen.appDetail), seen.appDetail);
  await press('#optMode button[data-value="direct"]');
  check("mode: Direct is one of the four, and the app keeps its target under it", (await stored()).mode === "direct" && (await appOptions()).current.fps === "60" && (await view()).mode === "direct");
  await setAppOptions({ fps: "120" });
  await settle(async () => (await stored()).gpuFps === 120);
  held = await stored();
  check("mode: a change in the app does not end Direct", held.mode === "direct" && held.baseMode === "gpu" && held.gpuFps === 120, JSON.stringify({ mode: held.mode, base: held.baseMode, fps: held.gpuFps }));
  await press('#optMode button[data-value="patch"]');
  await settle(async () => (await appOptions()).current.fps === "patch");
  let both = await same();
  check("sync: after all of that popup and app hold exactly the same options", both.ok && both.app.fps === "patch", JSON.stringify(both));

  // Patch: one byte changes
  const shot = async (name) =>
    writeFileSync(join(TMP, name), Buffer.from((await send("Page.captureScreenshot", { format: "png" }, tab.sessionId)).data, "base64"));
  const panel = () =>
    run(tab, `const host = document.getElementById("rawframe-overlay");
      return { inCard: Boolean(host && host.parentElement && host.parentElement.matches('[data-e2e="select_video_container"]')),
        covers: Boolean(host) && host.getBoundingClientRect().width >= 500, received: __site.changes.length };`);
  await run(tab, `await __pick("/__test/source30.mp4", "raw.mp4");`);
  await sleep(250);
  reply = await ask("rf:ping");
  let now = await panel();
  check("control: RawFrame's panel takes over TikTok's upload card", reply.busy === true && reply.overlay === "card" && now.inCard && now.covers,
    JSON.stringify({ busy: reply.busy, overlay: reply.overlay, ...now }));
  check("control: TikTok has not been given the file yet", now.received === 1, `changes=${now.received}`);
  await shot("e2e-in-control.png");
  await sleep(1100);
  await shot("e2e-in-control-2.png");
  got = await run(tab, `return await __received(1, 15000);`);
  check("patch: file reaches the site patched (same size, different bytes)",
    got && got.size === clips["source30.mp4"].length && got.sha256 !== sha(clips["source30.mp4"]), got ? `${got.size} bytes` : "nothing arrived");
  check("patch: it is the one-byte RawFrame patch, the same file mp4.js makes", got && got.sha256 === sha(patched30));
  await sleep(500);
  reply = await ask("rf:ping");
  check("control: panel stays up at 100 % after TikTok swaps the card for its upload bar", reply.overlay === "page", `overlay=${reply.overlay}`);
  await shot("e2e-injected.png");
  check("patch: upload card says so", reply.last && reply.last.title === "Patched video sent", JSON.stringify(reply.last));
  let midway = null;
  for (let i = 0; i < 40 && !(reply.last && reply.last.upload && reply.last.upload.done); i++) {
    await sleep(250);
    reply = await ask("rf:ping");
    if (!midway && reply.last && reply.last.upload && !reply.last.upload.done && reply.overlay === "") {
      midway = reply.last.upload.percent;
      await shot("e2e-uploading.png");
    }
  }
  check("upload: card follows TikTok's own upload bar while it runs", typeof midway === "number" && midway > 0 && midway < 100, `midway=${midway}`);
  check("upload: card reports TikTok finished uploading", Boolean(reply.last && reply.last.upload && reply.last.upload.done), JSON.stringify(reply.last));

  // No double patch: the patched file picked again goes through as it is
  await run(tab, `__pick("/__test/patched30.mp4", "patched.mp4");`);
  got = await run(tab, `return await __received(2, 15000);`);
  reply = await ask("rf:ping");
  check("no double patch: an already patched file picked again arrives byte-identical",
    got && got.sha256 === sha(patched30) && Boolean(reply.last) && reply.last.title === "Patched video sent", JSON.stringify({ size: got && got.size, last: reply.last && reply.last.title }));

  // A file the app already rendered: accepted as it is
  await run(tab, `__pick("/__test/app120.mp4", "enhanced.mp4");`);
  got = await run(tab, `return await __received(3, 15000);`);
  check("app-rendered file: reaches the site byte-identical", got && got.sha256 === sha(clips["app120.mp4"]));
  reply = await ask("rf:ping");
  check("app-rendered file: card says accepted, 120 fps",
    reply.last && reply.last.title === "Enhanced video accepted" && /^120 fps/.test(reply.last.facts), JSON.stringify(reply.last));
  await sleep(2600);
  await shot("e2e-upload-page.png");

  // GPU: the app renders it, as a job of its own
  if (appOnline) {
    const outputs = () => readdirSync(CLIPS).filter((name) => /^raw_60fps/.test(name)).sort();
    const jobOf = async () => {
      for (let i = 0; i < 100; i++) {
        const saved = await run(tab, `return sessionStorage.getItem("rawframe_job");`).catch(() => null);
        if (saved) return JSON.parse(saved);
        await sleep(100);
      }
      return null;
    };
    const jobDone = async (id, seconds) => {
      let state = null;
      for (let i = 0; i < seconds * 4; i++) {
        state = await fetch(`${APP}/jobs/${id}`).then((r) => r.json(), () => null);
        if (state && (state.stage === "done" || state.stage === "error")) break;
        await sleep(250);
      }
      return state || {};
    };
    await press('#optMode button[data-value="60"]');
    await press('#optFallback button[title="STOP"]');
    check("popup: mode button sets a 60 FPS render", (await stored()).mode === "gpu" && (await stored()).gpuFps === 60 && (await appOptions()).current.fps === "60");
    let n = await count();
    await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
    got = await run(tab, `return await __received(${n}, 180000);`);
    reply = await ask("rf:ping");
    check("gpu: the app rendered the picked file and the site received it", Boolean(got) && got.sha256 !== sha(clips["source30.mp4"]),
      got ? `${got.size} bytes` : "nothing arrived");
    check("gpu: card says rendered, 60 fps", reply.last && reply.last.title === "Rendered in the RawFrame app" && /^60 fps/.test(reply.last.facts), JSON.stringify(reply.last));
    check("gpu: the app was reached through the extension's own bridge frame", reply.route === "bridge", `route=${reply.route}`);
    check("gpu: the app kept the render under the video's own name", outputs().join() === "raw_60fps.mp4", outputs().join());
    const first = outputs().length ? readFileSync(join(CLIPS, "raw_60fps.mp4")) : Buffer.alloc(0);
    const firstSeen = await mp4.inspect(new Blob([first]));
    check("no double patch: TikTok got the app's patched file byte for byte, the extension patched nothing again",
      Boolean(got) && got.sha256 === sha(first) && firstSeen.patched === true && Math.abs(firstSeen.fps - 60) < 0.01, JSON.stringify({ patched: firstSeen.patched, fps: firstSeen.fps }));
    for (let i = 0; i < 30 && (await ask("rf:ping")).busy; i++) await sleep(200); // the panel holds for a moment after the hand-over
    await run(popup, `await checkTab();`);
    seen = await view();
    check("popup: status line says it once (no “Rendered at 60 fps · 60 fps”)",
      /^Rendered in the RawFrame app {2}· {2}60 fps · \d+×\d+ · H\.264$/.test(seen.tabDetail) && seen.tabDetail.match(/fps/g).length === 1, seen.tabDetail);

    // The bridge frame is destroyed in the middle of a render (in real Chrome a debugger attaching
    // to the tab does exactly this). The render is the app's job: RawFrame builds a new bridge,
    // asks about the same job and delivers it. Nothing is rendered twice.
    const bridges = () => frames.filter((url) => url.includes("/bridge.html#")).length;
    // killed after 1.2 s: around the hand-over of the file; after 6 s: while the app renders it
    for (const [wait, when] of [[1200, "at the hand-over"], [6000, "mid-render"]]) {
      const bridgesBefore = bridges();
      const outputsBefore = outputs().length;
      n = await count();
      await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
      await sleep(wait);
      const killed = await run(tab, `const host = document.getElementById("rawframe-bridge"); if (host) host.remove(); return Boolean(host);`);
      got = await run(tab, `return await __received(${n}, 240000);`);
      reply = await ask("rf:ping");
      const rebuilt = await run(tab, `return Boolean(document.getElementById("rawframe-bridge"));`);
      check(`lost link: bridge killed ${when}, RawFrame rebuilt it and still delivered the render`,
        killed && rebuilt && bridges() === bridgesBefore + 1 && Boolean(got) && got.sha256 !== sha(clips["source30.mp4"]) &&
          Boolean(reply.last) && reply.last.title === "Rendered in the RawFrame app" && reply.route === "bridge",
        JSON.stringify({ killed, rebuilt, bridges: [bridgesBefore, bridges()], size: got && got.size, last: reply.last && reply.last.title, route: reply.route }));
      check(`lost link: bridge killed ${when}, the video was rendered once, not twice`, outputs().length === outputsBefore + 1, outputs().join());
      await sleep(600);
    }

    // The tab is reloaded in the middle of a render: the app goes on, the new page takes the job up again.
    let outputsBefore = outputs().length;
    await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
    let job = await jobOf();
    await sleep(1500);
    let state = job ? await fetch(`${APP}/jobs/${job.id}`).then((r) => r.json()) : {};
    const during = state.stage;
    await go(tab, UPLOAD);
    state = job ? await jobDone(job.id, 180) : {};
    check("reloaded tab: the render was under way when the tab was reloaded, and the app finished it",
      Boolean(job) && ["queued", "extract", "interpolate", "encode", "verify"].includes(during) && state.stage === "done" && state.error === "",
      JSON.stringify({ during, stage: state.stage, error: state.error, detail: state.detail }));
    got = await run(tab, `return await __received(0, 60000);`);
    const kept = state.output ? readFileSync(join(CLIPS, state.output.name)) : Buffer.alloc(0);
    await sleep(600);
    reply = await ask("rf:ping");
    check("reloaded tab: the new page fetched that render and put it into TikTok's upload field",
      Boolean(got) && got.name === "raw.mp4" && got.sha256 === sha(kept) && Boolean(reply.last) && reply.last.title === "Enhanced video accepted", JSON.stringify({ got: got && got.name, last: reply.last && reply.last.title }));
    check("reloaded tab: rendered once", outputs().length === outputsBefore + 1, outputs().join());
    await run(tab, `await __idle(10000);`);

    // The tab is closed in the middle of a render: nothing is left to fetch it, the app finishes it all the same.
    outputsBefore = outputs().length;
    await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
    job = await jobOf();
    await sleep(1500);
    await send("Target.closeTarget", { targetId: tab.targetId });
    state = job ? await jobDone(job.id, 180) : {};
    const left = state.output ? readFileSync(join(CLIPS, state.output.name)) : Buffer.alloc(0);
    const leftSeen = await mp4.inspect(new Blob([left]));
    check("closed tab: the app finished the render and kept the file, patched and checked",
      Boolean(job) && state.stage === "done" && state.error === "" && outputs().length === outputsBefore + 1 && leftSeen.patched === true &&
        Boolean(state.result) && state.result.patched === true && state.result.playable === true,
      JSON.stringify({ stage: state.stage, error: state.error, output: state.output, result: state.result && { patched: state.result.patched, playable: state.result.playable } }));
    const log = readFileSync(join(here, "..", "app", "rawframe.log"), "utf8").split("\n").slice(-400).join("\n");
    check("closed tab: nothing in the app's log about a client that went away", !/client disconnected/i.test(log));
    tab = await openTab(UPLOAD);
    tabId = await run(popup, `const [tab] = await chrome.tabs.query({ url: "https://www.tiktok.com/*" }); return tab ? tab.id : 0;`);
    await onPopup();

    // tiktok.com is allowed to frame bridge.html, so page script can make such a frame too.
    // It must get nothing: no key the content script registered, no service.
    const forged = await run(tab, `const key = "ab".repeat(24);
      const frame = document.createElement("iframe");
      const loaded = new Promise((resolve) => frame.addEventListener("load", resolve));
      frame.src = "chrome-extension://${extensionId}/bridge.html#" + key;
      document.body.appendChild(frame);
      await Promise.race([loaded, new Promise((resolve) => setTimeout(resolve, 3000))]);
      const channel = new MessageChannel();
      let answered = false;
      channel.port1.onmessage = () => { answered = true; };
      frame.contentWindow.postMessage({ source: "rawframe", secret: key }, "*", [channel.port2]);
      channel.port1.postMessage({ n: 1, op: "status" });
      await new Promise((resolve) => setTimeout(resolve, 1500));
      frame.remove();
      return answered;`);
    check("bridge: a frame made by page script really loads, and is served nothing",
      forged === false && frames.some((url) => url.endsWith("/bridge.html#" + "ab".repeat(24))), `answered=${forged} frames=${JSON.stringify(frames.map((url) => url.slice(-24)))}`);
    await press('#optFallback button[title="USE PATCH"]');
  } else {
    console.log("SKIP  gpu render: the RawFrame engine did not start");
  }

  // Enhanced (the original's third mode): H.265 render + TikTok's local video SDK blocked + audience on Friends
  const rules = () =>
    run(popup, `return (await chrome.declarativeNetRequest.getDynamicRules()).map((r) => r.id + ":" + r.action.type + ":" + r.condition.urlFilter);`);
  const audience = () =>
    run(tab, `return { selected: __site.selected, disabled: Array.from(document.querySelectorAll('[role="option"]'), (o) => o.getAttribute("aria-disabled") === "true").join() };`);
  await press('#optEncoder button[data-value="h264_nvenc"]');
  await go(tab, UPLOAD);
  check("enhanced off: TikTok's local video SDK loads, nothing blocked, audience free",
    (await run(tab, `return window.__sdk === true;`)) === true && (await rules()).length === 0 && (await audience()).disabled === "false,false,false");
  await run(tab, `window.__mark = true;`);
  await press('#optMode button[data-value="60"]');
  await press('#optEncoder button[data-value="hevc_nvenc"]');
  check("enhanced: block rule for local-video-sdk installed (id 8846, as the original)", (await rules()).join() === "8846:block:*local-video-sdk*", (await rules()).join());
  let fresh = null;
  for (let i = 0; i < 30 && !(fresh && fresh.site && !fresh.mark); i++) {
    await sleep(300);
    try {
      fresh = await run(tab, `return { site: typeof window.__site === "object", mark: window.__mark === true, sdk: window.__sdk === true, flag: sessionStorage.getItem("rawframe_sdk_reloaded") };`);
    } catch (_) {}
  }
  check("enhanced: the page that had the SDK is reloaded once", Boolean(fresh && fresh.site && !fresh.mark && fresh.flag === "true"), JSON.stringify(fresh));
  check("enhanced: after the reload the SDK script is blocked", Boolean(fresh && fresh.sdk === false), JSON.stringify(fresh));
  await sleep(1500);
  reply = await ask("rf:selftest");
  check("enhanced: injection still passes, SDK block and audience lock reported",
    Boolean(reply.inject && reply.inject.ok && reply.sdk && reply.sdk.block && !reply.sdk.loaded && reply.lock === true), JSON.stringify({ inject: reply.inject, sdk: reply.sdk, lock: reply.lock }));
  check("enhanced: no second reload", (await run(tab, `window.__mark2 = true; await new Promise((r) => setTimeout(r, 1500)); return window.__mark2 === true;`)) === true);
  let who = await audience();
  check("enhanced: audience held on Friends, the other two disabled", who.selected === "1" && who.disabled === "true,false,true", JSON.stringify(who));
  if (appOnline) {
    await press('#optFallback button[title="STOP"]');
    await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
    got = await run(tab, `return await __received(0, 180000);`);
    reply = await ask("rf:ping");
    check("enhanced: the app rendered H.265 and the site received it", Boolean(got) && got.sha256 !== sha(clips["source30.mp4"]) && Boolean(reply.last) && /H\.265|HEVC/i.test(reply.last.facts),
      JSON.stringify(reply.last));
    await run(tab, `await __idle(10000);`);
    await press('#optFallback button[title="USE PATCH"]');
  }
  await press('#optEncoder button[data-value="h264_nvenc"]');
  await sleep(500);
  who = await audience();
  reply = await ask("rf:ping");
  check("enhanced off again: rule removed, audience released", (await rules()).length === 0 && who.disabled === "false,false,false" && reply.lock === false,
    JSON.stringify({ rules: await rules(), who, lock: reply.lock }));
  both = await same();
  check("sync: still the same options on both sides after the renders", both.ok, JSON.stringify(both));

  // Upload button: clips from the app's own folder, straight into TikTok's upload field
  for (const name of readdirSync(CLIPS)) if (!SEEDED.includes(name)) rmSync(join(CLIPS, name), { force: true });
  await go(tab, UPLOAD);
  await run(popup, `await checkTab();`);
  await press("#goUpload");
  await sleep(900);
  const listed = await run(popup, `return { names: Array.from(document.querySelectorAll("#upList .title"), (e) => e.textContent), msg: document.getElementById("upMsg").textContent,
    shown: !document.getElementById("view-upload").hidden };`);
  check("upload: the button opens the app's enhanced clips, newest first",
    listed.shown && listed.names.join() === "enhanced_120fps.mp4,older_60fps.mp4" && listed.msg === "2 clips ready.", JSON.stringify(listed));
  writeFileSync(join(TMP, "e2e-popup-upload.png"), Buffer.from((await send("Page.captureScreenshot", { format: "png" }, popup.sessionId)).data, "base64"));
  await run(popup, `document.querySelector("#upList button").click();`);
  got = await run(tab, `return await __received(0, 30000);`);
  check("upload: clicking a clip puts that exact file into TikTok's upload field (not patched a second time)",
    got && got.name === "enhanced_120fps.mp4" && got.sha256 === sha(clips["app120.mp4"]), got ? `${got.name}, ${got.size} bytes` : "nothing arrived");
  await sleep(600);
  reply = await ask("rf:ping");
  const told = await run(popup, `return document.getElementById("upMsg").textContent;`);
  check("upload: it went through RawFrame's check (card: accepted, 120 fps) and the popup says so",
    Boolean(reply.last) && reply.last.title === "Enhanced video accepted" && reply.last.name === "enhanced_120fps.mp4" && /checked and injected/.test(told) && reply.route === "bridge",
    JSON.stringify({ last: reply.last, told, route: reply.route }));
  await run(tab, `await __idle(10000);`);
  const tell = (name) => run(popup, `return await chrome.tabs.sendMessage(${tabId}, { type: "rf:uploadClip", name: ${JSON.stringify(name)} });`);
  const missing = await tell("not-there.mp4");
  check("upload: a clip that is not in the folder is refused, nothing reaches TikTok",
    missing.ok === false && missing.error === "NO_CLIP" && (await count()) === 1, JSON.stringify(missing));
  // no upload page open when the button is pressed: the popup leaves the name, the next upload page takes it
  await go(tab, "https://www.tiktok.com/tiktokstudio/content");
  await run(popup, `await chrome.storage.local.set({ pendingClip: { name: "enhanced_120fps.mp4", at: Date.now() } });`);
  await sleep(600);
  check("upload: a page that is not the upload page leaves the chosen clip alone",
    (await run(popup, `return (await chrome.storage.local.get("pendingClip")).pendingClip.name;`)) === "enhanced_120fps.mp4" && (await count()) === 0);
  await go(tab, UPLOAD);
  got = await run(tab, `return await __received(0, 30000);`);
  check("upload: a clip chosen before the upload page was open goes in when the page is ready",
    got && got.name === "enhanced_120fps.mp4" && (await run(popup, `return (await chrome.storage.local.get("pendingClip")).pendingClip === undefined;`)),
    got ? `${got.name}, ${got.size} bytes` : "nothing arrived");
  await run(tab, `await __idle(10000);`);
  await run(popup, `document.querySelector("#view-upload [data-back]").click();`);

  // Direct mode: decoy object URL
  await press('#optMode button[data-value="direct"]');
  await sleep(400);
  who = await audience();
  check("direct: audience held on Friends, the other two disabled", who.selected === "1" && who.disabled === "true,false,true", JSON.stringify(who));
  check("direct: every object URL is the one decoy",
    (await run(tab, `const a = URL.createObjectURL(new Blob(["a"])), b = URL.createObjectURL(new Blob(["b"])); return a === b;`)) === true);
  await press('#optMode button[data-value="patch"]');
  await sleep(400);
  check("direct off: real object URLs again",
    (await run(tab, `const a = URL.createObjectURL(new Blob(["a"])), b = URL.createObjectURL(new Blob(["b"])); return a !== b;`)) === true);

  // Watchdog: the page throws the hook away
  await run(tab, `const frame = document.createElement("iframe"); document.body.append(frame);
    JSON.stringify = frame.contentWindow.JSON.stringify; window.__lost = __post().post_common_info.post_type;`);
  await sleep(1600);
  check("watchdog: hook removed by the page is back within 1.6 s",
    (await run(tab, `return [window.__lost, __post().post_common_info.post_type];`)).join() === "2,3");

  // ---- scope: this tab is armed on the upload page and nowhere else ----
  const before = await count();
  await run(tab, `history.pushState({}, "", "/tiktokstudio/content");`);
  await sleep(900);
  check("scope: left the upload page inside TikTok Studio → post request untouched", (await run(tab, `return __post().post_common_info.post_type;`)) === 2);
  check("scope: left the upload page → no badge, no card", (await run(tab, `return document.getElementById("rawframe-badge");`)) === null);
  await run(tab, `__pick("/__test/source30.mp4", "raw.mp4");`);
  got = await run(tab, `return await __received(${before}, 4000);`);
  check("scope: left the upload page → picked file untouched", got && got.sha256 === sha(clips["source30.mp4"]));
  reply = await ask("rf:selftest");
  check("scope: left the upload page → the tab reports itself disarmed", reply.uploadPage === false && reply.armed === false && reply.inject === null, JSON.stringify(reply));
  bar = await toolbar();
  check("scope: left the upload page → toolbar icon muted again, badge gone", bar.text === "" && bar.title === MUTED, JSON.stringify(bar));
  await run(popup, `await checkTab();`);
  seen = await view();
  check("scope: left the upload page → the popup locks", seen.title === "Only available on TikTok Studio Upload" && seen.disabled === true, seen.title);
  await run(tab, `history.pushState({}, "", "/tiktokstudio/upload");`);
  await sleep(900);
  bar = await toolbar();
  check("scope: back on the upload page (in-app navigation) → armed again, toolbar ON",
    (await run(tab, `return __post().post_common_info.post_type;`)) === 3 && (await run(tab, `return Boolean(document.getElementById("rawframe-badge"));`)) && bar.text === "ON", JSON.stringify(bar));

  // The manifest puts nothing into TikTok Studio outside the upload page. When TikTok then moves
  // to the upload page without loading it, the background puts the scripts in.
  await go(tab, "https://www.tiktok.com/tiktokstudio/content");
  reply = await ask("rf:ping");
  check("strict lock: TikTok Studio loaded outside the upload page has no RawFrame script at all",
    (await run(tab, `return window.__rawframeHooks !== true && Function.prototype.toString.call(JSON.stringify).includes("[native code]");`)) === true && Boolean(reply.error), JSON.stringify(reply));
  await run(tab, `history.pushState({}, "", "/tiktokstudio/upload");`);
  for (let i = 0; i < 25 && (await run(tab, `return window.__rawframeHooks !== true;`)); i++) await sleep(200);
  await sleep(1200);
  reply = await ask("rf:selftest");
  bar = await toolbar();
  check("strict lock: moving to the upload page inside TikTok injects RawFrame, self-test 3/3",
    Boolean(reply.inject && reply.inject.ok && reply.inject.hooks && reply.inject.rewrite && reply.inject.input) && reply.armed === true, JSON.stringify(reply.inject || reply));
  check("strict lock: that tab is armed (post request rewritten, toolbar ON)",
    (await run(tab, `return __post().post_common_info.post_type;`)) === 3 && bar.text === "ON", JSON.stringify(bar));
  // and it reaches the app like any upload page: a clip from the app's folder goes in over the bridge
  const viaSpa = await tell("enhanced_120fps.mp4");
  got = await run(tab, `return await __received(0, 30000);`);
  reply = await ask("rf:ping");
  check("strict lock: that tab gets its bridge to the app (clip from the app's folder arrives unchanged)",
    viaSpa.ok === true && Boolean(got) && got.sha256 === sha(clips["app120.mp4"]) && reply.route === "bridge", JSON.stringify({ viaSpa, route: reply.route }));
  await run(tab, `await __idle(10000);`);

  // from any other tab the popup's main button goes to the upload tab that is open
  const other = await openTab();
  await go(other, POPUP);
  await sleep(1200);
  const jump = await run(other, `const label = document.getElementById("goUpload").textContent;
    const locked = document.getElementById("power").disabled;
    const before = (await chrome.tabs.get(${tabId})).active;
    document.getElementById("goUpload").click();
    await new Promise((r) => setTimeout(r, 700));
    return { label, before, after: (await chrome.tabs.get(${tabId})).active, locked };`);
  check("lock: from another tab, one click focuses the TikTok Studio Upload tab that is open",
    jump.locked === true && jump.label === "Go to the TikTok Studio Upload tab" && jump.before === false && jump.after === true, JSON.stringify(jump));
  await send("Target.closeTarget", { targetId: other.targetId });

  for (const address of ["https://www.tiktok.com/foryou", "https://www.tiktok.com/@upload/video/7300000000000000000", "https://www.tiktok.com/upload",
    "https://www.tiktok.com/tiktokstudio", "https://www.tiktok.com/tiktokstudio/content", "https://example.com/tiktokstudio/upload"]) {
    await go(tab, address);
    const seen = await run(tab, `await __pick("/__test/source30.mp4", "raw.mp4"); const file = await __received(0, 4000);
      return { hooks: window.__rawframeHooks === true, native: Function.prototype.toString.call(JSON.stringify).includes("[native code]"),
        badge: Boolean(document.getElementById("rawframe-badge")), bridge: Boolean(document.getElementById("rawframe-bridge")),
        postType: __post().post_common_info.post_type, sha: file && file.sha256 };`);
    const answer = await ask("rf:ping");
    const icon = await toolbar();
    check(`scope: ${address.replace("https://", "")} → extension not present at all, toolbar muted`,
      !seen.hooks && seen.native && !seen.badge && !seen.bridge && seen.postType === 2 && seen.sha === sha(clips["source30.mp4"]) && Boolean(answer.error) &&
        icon.text === "" && icon.title === MUTED,
      JSON.stringify({ ...seen, sha: undefined, icon }));
  }

  console.log(`\n${passed} passed, ${failed} failed`);
  exitCode = failed ? 1 : 0;
} catch (error) {
  console.log(`\nABORTED: ${error.stack || error}`);
} finally {
  try {
    await Promise.race([send("Browser.close"), sleep(3000)]);
  } catch (_) {}
  await sleep(800);
  chrome.kill();
  engine.kill();
  for (let i = 0; i < 5; i++) {
    try {
      rmSync(profile, { recursive: true, force: true });
      break;
    } catch (_) {
      await sleep(500);
    }
  }
  process.exit(exitCode);
}

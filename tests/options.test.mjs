// The "Apple handler names" switch, followed from the popup to the request the app receives.
//
//   node tests/options.test.mjs            (close the RawFrame app first: tray icon -> Quit)
//
// Real Chrome on a throw-away profile with the unpacked extension, the stand-in upload page of
// tests/e2e/ under a tiktok.com address, and the real popup page. In place of the app there is a
// small stand-in on 127.0.0.1:8798 that answers like the app and writes down what it is asked for;
// it renders nothing (every job is answered "cancelled", so the tab falls back to Patch). That
// keeps this suite to seconds and off the GPU. What the app does with coremedia=1 is checked by
// tests/options_test.py and tests/coremedia_ab.py.
import { spawn, spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const EXT = join(here, "..", "extension");
const WORK = join(here, "tmp", "options-ext");
const CHROME = process.env.CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const UPLOAD = "https://www.tiktok.com/tiktokstudio/upload";
const HEADERS = JSON.parse(readFileSync(join(here, "e2e", "tiktok-headers.json"), "utf8"));
const PORT = 8798;

let passed = 0;
let failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra !== "" ? "  — " + extra : ""}`);
};
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const until = async (test, ms) => {
  for (const end = Date.now() + ms; Date.now() < end; await sleep(150)) if (await test()) return true;
  return Boolean(await test());
};

/* ---- a one-second clip, made here ------------------------------------------------------------ */
mkdirSync(WORK, { recursive: true });
const clipPath = join(WORK, "plain.mp4");
const made = spawnSync("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-t", "1",
  "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", clipPath], { encoding: "utf8" });
if (made.status !== 0) {
  console.log("ffmpeg could not make the test clip:", String(made.stderr || made.error).slice(-300));
  process.exit(2);
}
const assets = {
  "/__test/plain.mp4": { type: "video/mp4", body: readFileSync(clipPath) },
  "/__test/site.js": { type: "text/javascript", body: readFileSync(join(here, "e2e", "site.js")) },
  "/__test/local-video-sdk.js": { type: "text/javascript", body: "window.__sdk = true;" }
};
const pageHtml = readFileSync(join(here, "e2e", "page.html"));

/* ---- the stand-in for the app: answers like it, writes down what it is asked ----------------- */
const standIn = { current: { fps: "patch", model: "rife-v4.6", encoder: "h264_nvenc", cq: 19, coremedia: 0 }, updated: Date.now() - 60000, jobs: [], posts: [] };
const offer = () => ({ fps: [60, 120], models: ["rife-v4.6", "rife-v4"], default_model: "rife-v4.6", encoders: ["h264_nvenc", "hevc_nvenc", "libx264"],
  default_encoder: "h264_nvenc", cq: { min: 14, max: 28, default: 19 }, coremedia: { values: [0, 1], default: 0 }, current: { ...standIn.current }, updated: standIn.updated });
const server = createServer((request, response) => {
  const url = new URL(request.url, `http://127.0.0.1:${PORT}`);
  const chunks = [];
  request.on("data", (chunk) => chunks.push(chunk));
  request.on("end", () => {
    const answer = (status, payload) => {
      response.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store", "Access-Control-Allow-Origin": "*" });
      response.end(JSON.stringify(payload));
    };
    if (request.method === "GET" && url.pathname === "/status") return answer(200, { ok: true, app: "RawFrame", busy: false, gpu: "stand-in", version: "2.4.1", queue: 0 });
    if (request.method === "GET" && url.pathname === "/options") return answer(200, offer());
    if (request.method === "POST" && url.pathname === "/options") {
      const body = JSON.parse(Buffer.concat(chunks).toString("utf8") || "{}");
      standIn.posts.push(body);
      for (const key of ["fps", "model", "encoder", "cq", "coremedia"]) if (key in body) standIn.current[key] = body[key];
      standIn.updated = Number(body.at) || Date.now();
      return answer(200, offer());
    }
    if (request.method === "POST" && url.pathname === "/jobs") {
      standIn.jobs.push({ ...Object.fromEntries(url.searchParams), bytes: Buffer.concat(chunks).length });
      return answer(201, { id: url.searchParams.get("id"), name: url.searchParams.get("name") });
    }
    if (request.method === "GET" && /^\/jobs\/[A-Za-z0-9_-]+$/.test(url.pathname)) {
      return answer(200, { id: url.pathname.slice(6), stage: "error", code: "CANCELLED", error: "the stand-in renders nothing", overall: 0 });
    }
    answer(404, { error: "NOT_FOUND", detail: "Not part of the stand-in." });
  });
});
const listening = await new Promise((resolve) => {
  server.once("error", () => resolve(false));
  server.listen(PORT, "127.0.0.1", () => resolve(true));
});
if (!listening) {
  console.log(`127.0.0.1:${PORT} is taken: close the RawFrame app first (tray icon -> Quit).`);
  process.exit(2);
}

/* ---- Chrome over the DevTools pipe (as tests/e2e.mjs does it) -------------------------------- */
const profile = mkdtempSync(join(tmpdir(), "rawframe-options-"));
const chrome = spawn(CHROME, [`--user-data-dir=${profile}`, "--remote-debugging-pipe", "--enable-unsafe-extension-debugging", "--headless=new",
  "--window-size=1280,900", "--no-first-run", "--no-default-browser-check", "--disable-search-engine-choice-screen", "about:blank"],
  { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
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
// tiktok.com is answered with the stand-in page; nothing is sent to TikTok
handlers.push((message) => {
  if (message.method !== "Fetch.requestPaused") return;
  const { requestId, request, resourceType } = message.params;
  const url = new URL(request.url);
  const reply = (status, headers, body) =>
    send("Fetch.fulfillRequest", { requestId, responseCode: status, responseHeaders: headers, body: Buffer.from(body).toString("base64") }, message.sessionId).catch(() => {});
  const asset = assets[url.pathname];
  if (asset) return reply(200, [{ name: "Content-Type", value: asset.type }, { name: "Cross-Origin-Resource-Policy", value: "cross-origin" }], asset.body);
  if (resourceType === "Document") {
    const headers = [{ name: "Content-Type", value: "text/html; charset=utf-8" }];
    for (const [name, value] of Object.entries(HEADERS)) headers.push({ name, value });
    return reply(200, headers, pageHtml);
  }
  reply(404, [{ name: "Content-Type", value: "text/plain" }], "not part of the test");
});
const PATTERNS = [{ urlPattern: "https://www.tiktok.com/*" }, { urlPattern: "https://s20.tiktokcdn.com/__test/*" }];
async function openTab() {
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  await send("Page.enable", {}, sessionId);
  await send("Runtime.enable", {}, sessionId);
  await send("Fetch.enable", { patterns: PATTERNS }, sessionId);
  return { sessionId, targetId };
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
  await sleep(700);
}
async function run(tab, expression) {
  const out = await send("Runtime.evaluate", { expression: `(async () => { ${expression} })()`, awaitPromise: true, returnByValue: true }, tab.sessionId);
  if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
  return out.result.value;
}

let exitCode = 1;
try {
  const { id: extensionId } = await send("Extensions.loadUnpacked", { path: EXT });
  const POPUP = `chrome-extension://${extensionId}/popup.html`;
  const popup = await openTab();
  await go(popup, POPUP);
  const tab = await openTab();
  await go(tab, UPLOAD);
  const tabId = await run(popup, `const [tab] = await chrome.tabs.query({ url: "https://www.tiktok.com/*" }); return tab ? tab.id : 0;`);
  await go(popup, `${POPUP}?tab=${tabId}`);
  await sleep(1200);
  const press = (selector) => run(popup, `document.querySelector(${JSON.stringify(selector)}).click(); await new Promise(r => setTimeout(r, 350));`);
  const stored = () => run(popup, `return await chrome.storage.local.get(null);`);
  const shown = () => run(popup, `const on = document.querySelector('#optCoreMedia [aria-checked="true"]');
    return { picked: on ? on.dataset.value : null, off: document.getElementById("optCoreMedia").dataset.off, cap: document.getElementById("coreMediaCap").textContent };`);
  const ping = () => run(popup, `try { return await chrome.tabs.sendMessage(${tabId}, { type: "rf:ping" }); } catch (e) { return { error: String(e.message || e) }; }`);
  // act like a user picking a video on the upload page; returns what the app was asked for
  let picks = 0;
  const pick = async () => {
    const before = standIn.jobs.length;
    await until(async () => (await ping()).busy === false, 15000);
    const sent = await run(tab, `const n = __site.changes.length; __pick("/__test/plain.mp4", "clip${++picks}.mp4"); return n;`);
    await until(() => standIn.jobs.length > before, 15000);
    await run(tab, `await __received(${sent}, 20000); await __idle(15000);`); // the Patch fallback hands the file to the page
    return standIn.jobs[before] || null;
  };

  await press("#power");
  await press('#optMode button[data-value="60"]');
  let held = await stored();
  check("setup: RawFrame is on in this tab, set to a 60 FPS render in the app",
    held.enabled === true && held.mode === "gpu" && held.gpuFps === 60 && (await until(() => standIn.current.fps === "60", 4000)), JSON.stringify({ mode: held.mode, fps: held.gpuFps, app: standIn.current.fps }));
  let seen = await shown();
  check("popup: the switch is offered (this app knows the option) and starts off", seen.off === "false" && seen.picked === "false", JSON.stringify(seen));

  let job = await pick();
  check("off: a render is asked for without the rename", Boolean(job) && job.coremedia === "0" && job.fps === "60" && job.bytes > 0, JSON.stringify(job));

  await press('#optCoreMedia button[data-value="true"]');
  await until(async () => (await stored()).gpuCoreMedia === true && standIn.current.coremedia === 1, 5000);
  held = await stored();
  check("on in the popup: kept in the extension and handed to the app's options", held.gpuCoreMedia === true && standIn.current.coremedia === 1,
    JSON.stringify({ kept: held.gpuCoreMedia, app: standIn.current.coremedia }));
  job = await pick();
  check("on in the popup: the next render is asked for with the rename", Boolean(job) && job.coremedia === "1", JSON.stringify(job));
  check("on in the popup: the other choices travel as before", Boolean(job) && job.fps === "60" && job.encoder === "h264_nvenc" && job.cq === "19" && /^[A-Za-z0-9-]{1,64}$/.test(job.id) && job.name === `clip${picks}.mp4`,
    JSON.stringify(job));

  await go(tab, UPLOAD); // a page load: the content script starts from what is kept in the extension
  job = await pick();
  check("on, after the page was loaded again: still asked for with the rename", Boolean(job) && job.coremedia === "1", JSON.stringify(job));

  await press('#optCoreMedia button[data-value="false"]');
  await until(async () => (await stored()).gpuCoreMedia === false && standIn.current.coremedia === 0, 5000);
  job = await pick();
  check("off in the popup: the next render is asked for without it", Boolean(job) && job.coremedia === "0" && standIn.current.coremedia === 0, JSON.stringify(job));

  // switched on in the app itself (its options change, with a newer time): the popup takes it over
  standIn.current.coremedia = 1;
  standIn.updated = Date.now() + 1000;
  const taken = await until(async () => (await stored()).gpuCoreMedia === true, 8000);
  seen = await shown();
  check("on in the app: the popup shows it", taken && seen.picked === "true", JSON.stringify(seen));
  job = await pick();
  check("on in the app: the next render is asked for with the rename", Boolean(job) && job.coremedia === "1", JSON.stringify(job));

  const route = (await ping()).route;
  check("every request went through the extension's own bridge frame", route === "bridge", `route=${route}`);
  check("the page was handed a file after every pick (Patch fallback)", (await run(tab, `return __site.changes.length;`)) >= 1 && standIn.jobs.length === picks, `${standIn.jobs.length} jobs for ${picks} picks`);
  exitCode = 0;
} catch (error) {
  console.log("FAILED", error && error.stack ? error.stack : error);
  failed++;
} finally {
  chrome.kill();
  server.close();
  await sleep(500);
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed || exitCode ? 1 : 0);

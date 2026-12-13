// The popup's Download and Account stats views in real Chrome, at the size Chrome gives a popup
// (580 wide, at most 600 high): every state has to fit without scrolling, the stats list is split
// into tabs at the bottom, and the 2.5 s poll must not start a check while the last one is running.
//
//   node tests/popup_views.mjs
//
// The shipped popup runs unchanged. What would leave this page is answered here with made-up data:
// the two outside lookups, the app's /status, and (slowed down, for the poll checks) the option sync
// and the tab lookup. So it needs no app, no port, no internet and no account. Screenshots of every
// state go to tests/tmp/popup-*.png.
import { spawn } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const here = dirname(fileURLToPath(import.meta.url));
const EXT = join(here, "..", "extension");
const SHOTS = join(here, "tmp");
const CHROME = process.env.CHROME || "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const profile = mkdtempSync(join(tmpdir(), "rawframe-views-"));
const chrome = spawn(CHROME, [`--user-data-dir=${profile}`, "--remote-debugging-pipe", "--enable-unsafe-extension-debugging",
  "--headless=new", "--window-size=1280,900", "--no-first-run", "--no-default-browser-check",
  "--disable-search-engine-choice-screen", "about:blank"], { stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"] });
let seq = 0;
const waiting = new Map();
const send = (method, params = {}, sessionId) => new Promise((resolve, reject) => {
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
    if (!message.id) continue;
    const entry = waiting.get(message.id);
    waiting.delete(message.id);
    if (message.error) entry.reject(new Error(`${entry.method}: ${message.error.message}`));
    else entry.resolve(message.result);
  }
});

const cover = "data:image/svg+xml," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="64" height="86"><rect width="64" height="86" fill="#3a4a1a"/><circle cx="32" cy="43" r="14" fill="#d7ff3e"/></svg>');
const titles = ["Morning ride through the old town, part 3 of the series with a very long caption that keeps going", "Short one",
  "How I set up the camera for 120 fps clips", "Behind the scenes", "Q&A: answering your questions about editing",
  "Sunset timelapse", "", "Trying the new lens for the first time", "Night market walk", "Rain on the window, slowed down",
  "Eleventh clip", "Twelfth clip"];
const FAKE = {
  info: { ok: true, cover, title: "Morning ride through the old town, part 3 of the series. A caption long enough to need two lines and then be cut off at the end of the second one for sure.",
    author: "example_creator_with_a_long_name", playUrl: "https://example.invalid/v.mp4", musicUrl: "https://example.invalid/a.mp3", views: 1234567, likes: 98765 },
  stats: { ok: true, username: "example_user", videos: titles.map((title, i) => ({ title, cover, views: 1500000 - i * 110000, likes: 90000 - i * 5000,
    comments: 1200 - i * 60, shares: 800 - i * 40, create_time: 1765000000 + i * 5400 })) }
};

let failed = 0;
let passed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
};

let exitCode = 1;
try {
  mkdirSync(SHOTS, { recursive: true });
  const { id: extensionId } = await send("Extensions.loadUnpacked", { path: EXT });
  const { targetId } = await send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await send("Target.attachToTarget", { targetId, flatten: true });
  await send("Page.enable", {}, sessionId);
  await send("Runtime.enable", {}, sessionId);
  // the popup's own box: 580 wide (its body), 600 high (the most Chrome gives a popup)
  await send("Emulation.setDeviceMetricsOverride", { width: 580, height: 600, deviceScaleFactor: 2, mobile: false }, sessionId);
  await send("Page.navigate", { url: `chrome-extension://${extensionId}/popup.html` }, sessionId);
  await sleep(2500);
  const run = async (expression) => {
    const out = await send("Runtime.evaluate", { expression: `(async () => { ${expression} })()`, awaitPromise: true, returnByValue: true }, sessionId);
    if (out.exceptionDetails) throw new Error(out.exceptionDetails.exception?.description || out.exceptionDetails.text);
    return out.result.value;
  };
  const swapped = await run(`
    const real = chrome.runtime.sendMessage.bind(chrome.runtime);
    const fake = ${JSON.stringify(FAKE)};
    window.__next = {};
    window.__slow = 0; // ms the option sync and the tab lookup take
    window.__seen = { sync: { now: 0, most: 0, started: 0 }, tab: { now: 0, most: 0, started: 0 } };
    const held = (counter, answer) => new Promise((resolve) => {
      counter.now++; counter.started++; counter.most = Math.max(counter.most, counter.now);
      setTimeout(() => { counter.now--; resolve(answer); }, window.__slow);
    });
    chrome.runtime.sendMessage = (message, respond) => {
      if (message && message.type === "rf:syncOptions") return void held(window.__seen.sync, { ok: true, result: "same" }).then(respond);
      const canned = message && { "rf:videoInfo": window.__next.info, "rf:profileStats": window.__next.stats, "rf:download": { ok: true, id: 1 },
        "rf:activeUser": { ok: false, error: "NOT_SIGNED_IN" } }[message.type];
      if (canned === undefined) return real(message, respond);
      setTimeout(() => respond(canned), 30);
    };
    const realQuery = chrome.tabs.query.bind(chrome.tabs);
    chrome.tabs.query = (query) => (query && query.active ? held(window.__seen.tab, []) : realQuery(query));
    // the desktop app: always there, nothing to choose from (the popup keeps its built-in choices)
    const realFetch = window.fetch.bind(window);
    window.fetch = async (url, init) => {
      if (!String(url).startsWith("http://127.0.0.1:8798/")) return realFetch(url, init);
      if (String(url).endsWith("/status")) return new Response(JSON.stringify({ ok: true, app: "RawFrame", gpu: "TEST GPU", busy: false, queue: 0 }), { status: 200 });
      return new Response("{}", { status: 404 });
    };
    window.__fake = fake;
    return chrome.runtime.sendMessage !== real;`);
  if (!swapped) throw new Error("could not stand in for the outside lookups");

  // ---- the 2.5 s poll, with checks that take longer than that
  await sleep(3000); // whatever started before the stand-ins is over
  await run(`window.__slow = 6000; for (const c of Object.values(window.__seen)) Object.assign(c, { most: 0, started: 0 });`);
  await sleep(9500); // room for three more polls while the first check is still out
  let seen = await run(`return window.__seen;`);
  check("poll: the engine check is not started again while one is running", seen.sync.started >= 1 && seen.sync.most === 1,
    `started ${seen.sync.started}, most at once ${seen.sync.most}`);
  check("poll: the tab check is not started again while one is running", seen.tab.started >= 1 && seen.tab.most === 1,
    `started ${seen.tab.started}, most at once ${seen.tab.most}`);
  const before = seen;
  await run(`window.__slow = 0;`);
  await sleep(9000);
  seen = await run(`return window.__seen;`);
  check("poll: once the slow checks are over, checking goes on", seen.sync.started >= before.sync.started + 2 && seen.tab.started >= before.tab.started + 2,
    `engine checks ${before.sync.started} -> ${seen.sync.started}, tab checks ${before.tab.started} -> ${seen.tab.started}`);

  // ---- the views
  const measure = async (name) => {
    await sleep(350);
    const view = await run(`
      const view = Array.from(document.querySelectorAll("main.view")).find((m) => !m.hidden);
      const cut = Array.from(view.querySelectorAll("button, .sub-head b, .msg, .note, .state, .views, .meta, input"))
        .filter((el) => el.offsetParent && el.scrollWidth > el.clientWidth + 1).map((el) => el.id || el.className || el.tagName);
      const shown = Array.from(view.querySelectorAll("*")).filter((el) => el.offsetParent);
      const box = (el) => (el && el.offsetParent ? el.getBoundingClientRect() : null);
      const pages = document.getElementById("stPages");
      const tabs = pages && pages.offsetParent ? Array.from(pages.querySelectorAll("button")) : [];
      const list = box(document.getElementById("stList"));
      return { view: view.id, height: document.documentElement.scrollHeight, width: document.documentElement.scrollWidth,
        rightEdge: Math.round(Math.max(...shown.map((el) => el.getBoundingClientRect().right))),
        lowest: Math.round(Math.max(...shown.map((el) => el.getBoundingClientRect().bottom))),
        cut, msg: (view.querySelector(".msg") || {}).textContent || "",
        rows: Array.from(document.querySelectorAll("#stList li .title")).filter((el) => el.offsetParent).map((el) => el.textContent),
        tabs: tabs.map((el) => ({ text: el.textContent.trim(), role: el.getAttribute("role"), on: el.getAttribute("aria-selected") === "true",
          top: Math.round(el.getBoundingClientRect().top), bottom: Math.round(el.getBoundingClientRect().bottom) })),
        listBottom: list ? Math.round(list.bottom) : null, tabsTop: tabs.length ? Math.round(pages.getBoundingClientRect().top) : null };`);
    const shot = await send("Page.captureScreenshot", { format: "png", captureBeyondViewport: true,
      clip: { x: 0, y: 0, width: 580, height: Math.max(600, view.height), scale: 2 } }, sessionId);
    writeFileSync(join(SHOTS, `popup-${name}.png`), Buffer.from(shot.data, "base64"));
    view.fits = view.height <= 600 && view.width <= 580 && view.rightEdge <= 580 && view.cut.length === 0;
    return view;
  };
  const fits = (label, view) => check(`${label}: fits 580 x 600, nothing cut`, view.fits,
    `${view.width} x ${view.height}, right edge ${view.rightEdge}${view.cut.length ? ", cut: " + view.cut.join() : ""}`);
  const type = (id, value) => run(`const el = document.getElementById(${JSON.stringify(id)}); el.value = ${JSON.stringify(value)};`);
  const submit = (id) => run(`document.getElementById(${JSON.stringify(id)}).requestSubmit();`);

  await run(`document.getElementById("goDownload").click();`);
  fits("download, empty", await measure("download-empty"));
  await type("dlUrl", "not a link");
  await run(`document.getElementById("dlForm").noValidate = true;`);
  await submit("dlForm");
  fits("download, not a link", await measure("download-bad-link"));
  await run(`window.__next.info = { ok: false, error: "NOT_FOUND" };`);
  await type("dlUrl", "https://www.tiktok.com/@example_user/video/1234567890123456789");
  await submit("dlForm");
  fits("download, video not found", await measure("download-not-found"));
  await run(`window.__next.info = window.__fake.info;`);
  await submit("dlForm");
  fits("download, video found", await measure("download-found"));
  await run(`document.getElementById("dlVideo").click();`);
  fits("download, started", await measure("download-started"));
  await run(`document.querySelector("#view-download [data-back]").click();`);

  await run(`document.getElementById("goStats").click();`);
  fits("stats, empty", await measure("stats-empty"));
  await run(`window.__next.stats = { ok: false, error: "ACCOUNT_UNREADABLE", username: "example_user" };`);
  await type("stUser", "@example_user");
  await submit("stForm");
  fits("stats, account unreadable", await measure("stats-unreadable"));
  await run(`window.__next.stats = { ...window.__fake.stats, videos: window.__fake.stats.videos.slice(0, 3) };`);
  await submit("stForm");
  let view = await measure("stats-3-videos");
  fits("stats, 3 videos", view);
  check("stats, 3 videos: all three in one list, no tabs needed", view.rows.length === 3 && view.tabs.length === 0, JSON.stringify({ rows: view.rows.length, tabs: view.tabs.length }));
  check("stats, 3 videos: the message counts them", /^3 recent videos from @example_user/.test(view.msg), view.msg);

  // 12 videos come back; the popup shows the first ten
  const wanted = titles.slice(0, 10).map((title, index) => title || `Video ${index + 1}`);
  await run(`window.__next.stats = window.__fake.stats;`);
  await submit("stForm");
  view = await measure("stats-10-videos");
  fits("stats, 10 videos (first tab)", view);
  check("stats, 10 videos: the list is split into two or three tabs", view.tabs.length >= 2 && view.tabs.length <= 3 && view.tabs.every((tab) => tab.role === "tab"),
    JSON.stringify(view.tabs.map((tab) => tab.text)));
  check("stats, 10 videos: the tabs are at the bottom, under the list, the first one lit",
    view.tabs.length > 0 && view.tabs.every((tab) => tab.top >= view.listBottom && view.lowest - tab.bottom <= 3) && view.tabs.map((tab) => tab.on).join() === view.tabs.map((_, i) => i === 0).join(),
    JSON.stringify({ listBottom: view.listBottom, lowest: view.lowest, tabs: view.tabs }));
  check("stats, 10 videos: the message says ten of the twelve are shown", /\b10 of 12\b/.test(view.msg), view.msg);
  const pages = [view];
  for (let index = 1; index < view.tabs.length; index++) {
    await run(`document.querySelectorAll("#stPages button")[${index}].click();`);
    const page = await measure(`stats-10-videos-tab${index + 1}`);
    fits(`stats, 10 videos (tab ${index + 1})`, page);
    pages.push(page);
  }
  const shown = pages.flatMap((page) => page.rows);
  check("stats, 10 videos: every video is on exactly one tab, in order", pages.length >= 2 && JSON.stringify(shown) === JSON.stringify(wanted),
    JSON.stringify(pages.map((page) => page.rows.length)));
  check("stats, 10 videos: the tab that is open is the one lit, and the tabs do not move",
    pages.length >= 2 && pages.every((page, index) => page.tabs.map((tab) => tab.on).join() === page.tabs.map((_, i) => i === index).join() && page.tabsTop === pages[0].tabsTop),
    JSON.stringify(pages.map((page) => ({ on: page.tabs.findIndex((tab) => tab.on), top: page.tabsTop }))));
  if (pages.length >= 2) await run(`document.querySelectorAll("#stPages button")[0].click();`);
  view = await measure("stats-10-videos-back");
  check("stats, 10 videos: back on the first tab the first videos are there again", view.tabs.length >= 2 && JSON.stringify(view.rows) === JSON.stringify(pages[0].rows) && view.rows.length > 0);
  await run(`window.__next.stats = { ...window.__fake.stats, videos: window.__fake.stats.videos.slice(0, 3) };`);
  await submit("stForm");
  view = await measure("stats-3-after-10");
  check("stats: a new lookup with few videos takes the tabs away again", view.fits && view.rows.length === 3 && view.tabs.length === 0,
    JSON.stringify({ rows: view.rows.length, tabs: view.tabs.length, height: view.height }));

  exitCode = failed ? 1 : 0;
} catch (error) {
  failed++;
  console.log("FAIL  the run itself  —", error.message);
} finally {
  chrome.kill();
  await sleep(500);
  try { rmSync(profile, { recursive: true, force: true }); } catch (_) {}
}
console.log(`\n${passed} passed, ${failed} failed`);
process.exit(exitCode);

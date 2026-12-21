/*
 * RawFrame — content script (isolated world, TikTok upload page only, document_start).
 *
 * The manifest loads it on the TikTok upload page and nowhere else; when TikTok moves to that
 * page without a page load, background.js puts it in. If the tab then leaves the upload page
 * (TikTok is a single-page app) it disarms itself and stays idle.
 * - tells the background whether this tab is armed, for the toolbar icon
 * - keeps hooks.js (page world) in sync with the settings in chrome.storage, and checks it is live
 * - Patch / GPU modes: catches the picked video, patches or renders it, hands it back
 * - Direct mode: pins the audience picker to the option the method needs
 * - draws the progress overlay, the on-page badge and the upload card
 */
(() => {
  "use strict";
  if (window.__rawframeContent) return;
  window.__rawframeContent = true;

  const SOURCE = "rawframe";
  const C = RawFrameContract; // contract.js, loaded before this file
  const MSG = C.MESSAGES;
  const ENHANCER = C.APP;
  // The settings this script reads out of chrome.storage, with their values before the user
  // changes them. Every option a render is asked for with (renderParams) has to be among them:
  // one that is missing here never arrives, whatever the popup shows.
  const DEFAULTS = Object.fromEntries(
    ["enabled", "mode", "gpuFps", "gpuModel", "gpuEncoder", "gpuCq", "gpuCoreMedia", "gpuEnhance", "gpuUpscale", "gpuLook", "gpuFallback", "badge", "badgeMin"].map((key) => [key, C.SETTINGS[key]])
  );
  // The only page RawFrame acts on (hooks.js carries the same test).
  const UPLOAD_PATH = C.UPLOAD_PATH;
  const MODE_LABEL = { patch: "Patch", gpu: "GPU", direct: "Direct" };
  // The original's "Enhanced" mode: an H.265 render. It also blocks TikTok's local video SDK
  // and holds the audience on Friends (see `sdk` and `lock`).
  const enhanced = () => settings.mode === "gpu" && settings.gpuEncoder === "hevc_nvenc";
  const modeLabel = () => (enhanced() ? "Enhanced" : MODE_LABEL[settings.mode] || "Patch");

  const settings = { ...DEFAULTS };
  let hooksReady = false;
  let rewrites = 0;
  let lastHref = "";

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const alive = () => {
    try {
      return Boolean(chrome.runtime && chrome.runtime.id);
    } catch (_) {
      return false;
    }
  };
  const onUploadPage = () => UPLOAD_PATH.test(window.location.pathname);
  const armed = () => settings.enabled && onUploadPage();

  /* ---- state sync --------------------------------------------------------------- */

  function pushState() {
    window.postMessage(
      // off the upload page this tab is disarmed, whatever the switch says
      { source: SOURCE, from: "extension", type: "state", enabled: armed(), mode: settings.mode },
      window.location.origin
    );
  }

  // The background keeps one state per tab and shows it on the toolbar icon.
  let reported = "";
  function report() {
    if (!alive()) return;
    const now = `${onUploadPage()}|${armed()}`;
    if (now === reported) return;
    reported = now;
    try {
      chrome.runtime.sendMessage({ type: MSG.tabState, uploadPage: onUploadPage(), armed: armed() }, () => void chrome.runtime.lastError);
    } catch (_) {}
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window) return;
    const data = event.data;
    if (!data || data.source !== SOURCE || data.from !== "page") return;
    if (data.type === "hello") {
      hooksReady = true;
      pushState();
    } else if (data.type === "rewrote") {
      rewrites++;
      badge.flash("Post request patched");
      badge.posted();
    } else if (data.type === "probe-result") {
      hooksReady = true;
      inject.answer(data);
    }
  });

  chrome.runtime.onMessage.addListener((message, _sender, respond) => {
    if (!message) return;
    const reply = () =>
      respond({
        ok: true,
        uploadPage: onUploadPage(),
        armed: armed(),
        hooksReady,
        rewrites,
        busy,
        inject: inject.last(),
        overlay: overlay.place(),
        sdk: sdk.state(),
        lock: lock.on(),
        route: app.route(),
        last: badge.summary()
      });
    if (message.type === MSG.ping) reply();
    else if (message.type === MSG.uploadClip) {
      uploadClip(String(message.name || "")).then(respond);
      return true;
    } else if (message.type === MSG.selftest) {
      inject.check().then(reply);
      return true; // the answer comes after the check
    }
  });

  function refresh() {
    pushState();
    report();
    badge.render();
    lock.sync();
    sdk.sync();
    inject.check();
    pendingClip();
    resumeJob();
  }

  // TikTok is a single-page app: watch for route changes. On the upload page the injection
  // is re-checked every few seconds, so the badge and the popup never show a stale "armed".
  let ticks = 0;
  setInterval(() => {
    if (window.location.href !== lastHref) {
      lastHref = window.location.href;
      refresh();
    } else if (++ticks % 6 === 0 && onUploadPage() && !document.hidden) {
      inject.check();
      sdk.sync();
    }
  }, 500);

  /* ---- shared look -------------------------------------------------------------- */

  const BASE_CSS = `
    :host { all: initial; }
    * { box-sizing: border-box; }
    .rf {
      --bg: #0d0d0b; --panel: #161613; --line: #2b2b25; --ink: #f3f0e7; --dim: #8f8c80;
      --accent: #d7ff3e; --warn: #ffb02e; --bad: #ff5a3d;
      font-family: "Segoe UI Variable Text", "Segoe UI", system-ui, sans-serif;
      color: var(--ink); font-size: 13px; line-height: 1.4;
    }
    .mono { font-family: "Cascadia Code", "Cascadia Mono", Consolas, ui-monospace, monospace; }
  `;

  function makeHost(id, css, html) {
    const host = document.createElement("div");
    host.id = id;
    const root = host.attachShadow({ mode: "closed" });
    const style = document.createElement("style");
    style.textContent = BASE_CSS + css;
    const wrap = document.createElement("div");
    wrap.className = "rf";
    wrap.innerHTML = html;
    root.append(style, wrap);
    document.documentElement.appendChild(host);
    return { host, wrap };
  }

  /* ---- progress overlay --------------------------------------------------------- */

  // While a picked video is being prepared, RawFrame takes over TikTok's own upload card: the
  // panel sits inside the card (as the original extension's did), shows which step is running
  // and a bar that runs from taking control to the file being injected. If the card cannot be
  // found, or TikTok redraws it away, the same panel is shown over the middle of the page.
  const overlay = (() => {
    let ui = null;
    let anchor = null; // { card, position } while the panel sits inside the upload card

    const STEPS = [
      ["control", "Control"],
      ["read", "Read"],
      ["process", "Patch"],
      ["verify", "Verify"],
      ["inject", "Inject"]
    ];

    const CSS = `
      .scrim {
        position: absolute; inset: 0; display: grid; place-items: center; overflow: hidden;
        background: rgba(8, 8, 6, 0.9); backdrop-filter: blur(8px);
        animation: in 0.18s ease-out;
      }
      .scrim[data-place="page"] { position: fixed; z-index: 2147483646; background: rgba(8, 8, 6, 0.72); }
      .card {
        position: relative; width: min(400px, calc(100% - 28px)); padding: 18px 22px 16px; background: var(--bg);
        border: 1px solid var(--line);
      }
      .card::before, .card::after {
        content: ""; position: absolute; width: 14px; height: 14px; border: 2px solid var(--tone);
        transition: border-color 0.2s;
      }
      .card::before { top: -1px; left: -1px; border-right: 0; border-bottom: 0; }
      .card::after { bottom: -1px; right: -1px; border-left: 0; border-top: 0; }
      .card { --tone: var(--accent); }
      .card[data-tone="warn"] { --tone: var(--warn); }
      .card[data-tone="bad"] { --tone: var(--bad); }
      .head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px;
        font-size: 11px; letter-spacing: 0.16em; text-transform: uppercase; color: var(--dim); white-space: nowrap; }
      .head b { color: var(--ink); font-weight: 600; }
      .head b i { font-style: normal; color: var(--tone); }
      .readout { margin: 8px 0 8px; font-size: 52px; line-height: 1; font-weight: 600;
        letter-spacing: -0.04em; font-variant-numeric: tabular-nums; color: var(--ink); }
      .readout small { font-size: 18px; color: var(--dim); margin-left: 4px; letter-spacing: 0; }
      .bar { height: 10px; background:
        repeating-linear-gradient(90deg, var(--line) 0 1px, transparent 1px 6px); position: relative; }
      .fill { position: absolute; inset: 0 auto 0 0; width: 0%;
        background: repeating-linear-gradient(90deg, var(--tone) 0 2px, transparent 2px 6px);
        transition: width 0.3s ease-out; }
      .card[data-busy="true"] .fill { width: 100% !important; opacity: 0.55;
        animation: slide 0.8s linear infinite; }
      .status { margin-top: 11px; font-size: 14px; font-weight: 600; color: var(--ink); min-height: 20px; }
      .status::before { content: "> "; color: var(--tone); animation: blink 1s step-end infinite; }
      .card[data-done="true"] .status::before { content: "✓ "; animation: none; }
      .note { margin-top: 2px; font-size: 12px; color: var(--dim); min-height: 17px; }
      .steps { display: flex; gap: 4px; margin: 12px 0 0; padding: 0; list-style: none; }
      .steps li { flex: 1; min-width: 0; padding-top: 6px; border-top: 2px solid var(--line);
        font-size: 9.5px; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: var(--dim);
        white-space: nowrap; overflow: hidden; text-overflow: ellipsis; transition: color 0.2s, border-color 0.2s; }
      .steps li[data-state="active"] { color: var(--ink); border-color: var(--tone); }
      .steps li[data-state="done"] { color: var(--tone); border-color: var(--tone); }
      .steps li[data-state="done"]::before { content: "✓ "; }
      @keyframes in { from { opacity: 0; } }
      @keyframes slide { to { background-position: 6px 0; } }
      @keyframes blink { 50% { opacity: 0; } }
      @media (prefers-reduced-motion: reduce) {
        .scrim, .card[data-busy="true"] .fill, .status::before { animation: none; }
      }
    `;
    const HTML = `
      <div class="scrim">
        <div class="card" role="status" aria-live="polite">
          <div class="head"><b>RawFrame <i>· in control</i></b><span class="tag"></span></div>
          <div class="readout mono"><span class="pct">0</span><small>%</small></div>
          <div class="bar"><div class="fill"></div></div>
          <div class="status"></div>
          <div class="note"></div>
          <ol class="steps">${STEPS.map(([key, label]) => `<li data-step="${key}">${label}</li>`).join("")}</ol>
        </div>
      </div>`;

    /** TikTok's upload card, or the nearest box around the file field that can hold the panel. */
    function findCard(input) {
      let el = document.querySelector('[data-e2e="select_video_container"]') || (input && input.parentElement);
      for (let i = 0; el && i < 8; i++, el = el.parentElement) {
        if (el === document.body || el === document.documentElement) return null;
        const box = el.getBoundingClientRect();
        if (box.width >= 320 && box.height >= 250) return el;
      }
      return null;
    }

    function release() {
      if (anchor && anchor.card.isConnected) anchor.card.style.position = anchor.position;
      anchor = null;
    }

    /** Put the panel inside the upload card, or over the page when there is no usable card. */
    function place(card) {
      release();
      if (card) {
        anchor = { card, position: card.style.position };
        if (window.getComputedStyle(card).position === "static") card.style.position = "relative";
        ui.host.style.cssText = "position:absolute;inset:0;z-index:100;display:block;border-radius:inherit;overflow:hidden";
        card.appendChild(ui.host);
      } else {
        ui.host.style.cssText = "";
        document.documentElement.appendChild(ui.host);
      }
      ui.scrim.dataset.place = card ? "card" : "page";
    }

    function open(tag, input, processLabel) {
      if (!ui) {
        const made = makeHost("rawframe-overlay", CSS, HTML);
        const q = (sel) => made.wrap.querySelector(sel);
        ui = { host: made.host, scrim: q(".scrim"), card: q(".card"), tag: q(".tag"), pct: q(".pct"), fill: q(".fill"),
          status: q(".status"), note: q(".note"), steps: Array.from(made.wrap.querySelectorAll(".steps li")) };
        // keep clicks, drops and keys away from the page while a file is in flight
        for (const type of ["click", "mousedown", "pointerdown", "dragover", "drop", "keydown"]) {
          made.wrap.addEventListener(type, (event) => {
            event.stopPropagation();
            if (type === "dragover" || type === "drop") event.preventDefault();
          });
        }
      }
      place(findCard(input));
      ui.tag.textContent = tag || "";
      ui.card.dataset.done = "false";
      for (const item of ui.steps) {
        item.dataset.state = "";
        if (item.dataset.step === "process") item.textContent = processLabel || "Patch";
      }
      set({ status: "Starting…", note: "", percent: 0, tone: "ok" });
    }

    /** Mark `key` as the running step; every step before it is done. "end" finishes them all. */
    function step(key) {
      if (!ui) return;
      const at = key === "end" ? ui.steps.length : ui.steps.findIndex((item) => item.dataset.step === key);
      ui.steps.forEach((item, i) => (item.dataset.state = i < at ? "done" : i === at ? "active" : ""));
      ui.card.dataset.done = String(key === "end");
    }

    function set(change) {
      if (!ui) return;
      if (!ui.host.isConnected) place(null); // TikTok redrew the card: carry on over the page
      if ("status" in change) ui.status.textContent = change.status || "";
      if ("note" in change) ui.note.textContent = change.note || "";
      if ("tone" in change) ui.card.dataset.tone = change.tone || "ok";
      if ("percent" in change) {
        const value = change.percent;
        const busy = value === null || value === undefined || !Number.isFinite(Number(value));
        ui.card.dataset.busy = String(busy);
        if (busy) {
          ui.pct.textContent = "··";
        } else {
          const clamped = Math.max(0, Math.min(100, Math.round(Number(value))));
          ui.pct.textContent = String(clamped);
          ui.fill.style.width = clamped + "%";
        }
      }
    }

    function close() {
      if (!ui) return;
      ui.host.remove();
      release();
      ui = null;
    }

    return { open, step, set, close, place: () => (ui ? ui.scrim.dataset.place : "") };
  })();

  /* ---- on-page badge + upload card ---------------------------------------------- */

  // The pill shows that RawFrame is armed. The card above it appears once a video has been
  // handed to TikTok and stays there while TikTok uploads it: what was sent, and what was checked.
  const badge = (() => {
    let ui = null;
    let flashTimer = 0;
    let flashText = "";
    let session = null; // { title, name, tone, facts, lines: [{ key, mark, text, meter }], posted, hidden, upload }
    let watchTimer = 0;

    const MARK = { ok: "✓", warn: "!", wait: "·" };

    const CSS = `
      .dock {
        position: fixed; right: 20px; bottom: 20px; z-index: 2147483645;
        display: flex; flex-direction: column; align-items: flex-end; gap: 8px;
      }
      .card {
        position: relative; width: 310px; padding: 13px 16px 14px; background: var(--bg);
        border: 1px solid var(--line); box-shadow: 0 6px 24px rgba(0, 0, 0, 0.45);
        --tone: var(--accent); animation: in 0.18s ease-out;
      }
      .card[hidden] { display: none; }
      .card[data-tone="warn"] { --tone: var(--warn); }
      .card::before, .card::after {
        content: ""; position: absolute; width: 12px; height: 12px; border: 2px solid var(--tone);
      }
      .card::before { top: -1px; left: -1px; border-right: 0; border-bottom: 0; }
      .card::after { bottom: -1px; right: -1px; border-left: 0; border-top: 0; }
      .head { display: flex; align-items: center; gap: 8px; }
      .mark { width: 8px; height: 8px; background: var(--tone); flex: none; }
      .head b { font-size: 11px; font-weight: 700; letter-spacing: 0.04em; margin-right: auto; white-space: pre; }
      .x { width: 22px; height: 22px; margin: -4px -6px -4px 0; padding: 0; border: 0; background: none;
        color: var(--dim); font: inherit; font-size: 16px; line-height: 1; cursor: pointer; }
      .x:hover { color: var(--ink); }
      .x:focus-visible { outline: 2px solid var(--accent); }
      .title { margin-top: 9px; font-size: 14px; font-weight: 700; color: var(--tone); }
      .file { margin-top: 2px; font-size: 11px; color: var(--dim);
        white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .checks { list-style: none; margin: 9px 0 0; padding: 9px 0 0; border-top: 1px solid var(--line);
        display: flex; flex-direction: column; gap: 4px; }
      .checks li { display: flex; gap: 8px; font-size: 12px; color: var(--ink); }
      .checks i { flex: none; width: 10px; font-style: normal; font-weight: 700; text-align: center; color: var(--accent); }
      .checks li[data-mark="warn"] i { color: var(--warn); }
      .checks li[data-mark="wait"] { color: var(--dim); }
      .checks li[data-mark="wait"] i { color: var(--dim); }
      .checks li[data-meter] { flex-wrap: wrap; }
      .checks li[data-meter] span { flex: 1; min-width: 0; }
      .meter { flex: 0 0 calc(100% - 18px); height: 4px; margin: 1px 0 2px 18px; background: var(--line); }
      .meter div { height: 100%; background: var(--accent); transition: width 0.4s ease-out; }
      @keyframes in { from { opacity: 0; transform: translateY(6px); } }
      @media (prefers-reduced-motion: reduce) { .card { animation: none; } }
      .pill {
        display: flex; align-items: center; gap: 9px; height: 34px; padding: 0 13px 0 11px;
        background: var(--bg); color: var(--ink); border: 1px solid var(--line); border-radius: 0;
        font: inherit; font-size: 12px; cursor: pointer; user-select: none;
        box-shadow: 0 6px 24px rgba(0, 0, 0, 0.45);
      }
      .pill[hidden] { display: none; }
      .pill:hover { border-color: var(--dim); }
      .pill:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
      .dot { width: 8px; height: 8px; background: var(--dim); flex: none; }
      .pill[data-on="true"] .dot { background: var(--accent); box-shadow: 0 0 0 3px rgba(215, 255, 62, 0.18); }
      .name { font-weight: 600; letter-spacing: 0.12em; text-transform: uppercase; font-size: 10.5px; }
      .txt { color: var(--dim); }
      .pill[data-on="true"] .txt { color: var(--accent); }
      .pill[data-bad="true"] .dot { background: var(--bad); box-shadow: 0 0 0 3px rgba(255, 90, 61, 0.18); }
      .pill[data-bad="true"] .txt { color: var(--bad); }
      .pill[data-min="true"] { padding: 0; width: 34px; justify-content: center; }
      .pill[data-min="true"] .name, .pill[data-min="true"] .txt { display: none; }
    `;
    const HTML = `
      <div class="dock">
        <section class="card" role="status" aria-live="polite" hidden>
          <div class="head"><i class="mark"></i><b>R A W F R A M E</b><button class="x" type="button" title="Hide" aria-label="Hide">×</button></div>
          <div class="title"></div>
          <div class="file mono"></div>
          <ul class="checks"></ul>
        </section>
        <button class="pill" type="button" title="RawFrame — click to shrink or expand">
          <i class="dot"></i><span class="name">RawFrame</span><span class="txt mono"></span>
        </button>
      </div>`;

    function ensure() {
      if (ui || !document.documentElement) return;
      const made = makeHost("rawframe-badge", CSS, HTML);
      const q = (sel) => made.wrap.querySelector(sel);
      ui = { host: made.host, pill: q(".pill"), txt: q(".txt"), card: q(".card"), title: q(".title"),
        file: q(".file"), checks: q(".checks") };
      ui.pill.addEventListener("click", () => {
        if (!alive()) return;
        chrome.storage.local.set({ badgeMin: !settings.badgeMin });
      });
      q(".x").addEventListener("click", () => {
        if (session) session.hidden = true;
        render();
      });
    }

    function render() {
      if (!onUploadPage()) session = null; // the upload is over once the page is left
      const card = Boolean(session && !session.hidden);
      if (!onUploadPage() || !(settings.badge || card)) {
        if (ui) {
          ui.host.remove();
          ui = null;
        }
        return;
      }
      ensure();
      if (!ui) return;
      const on = settings.enabled;
      ui.pill.hidden = !settings.badge;
      ui.pill.dataset.on = String(on);
      ui.pill.dataset.min = String(settings.badgeMin);
      // "armed" is only shown once the injection check has passed on this page
      const checked = inject.last();
      const broken = on && checked && !checked.ok;
      ui.pill.dataset.bad = String(Boolean(broken));
      ui.pill.title = checked
        ? `RawFrame — page hooks ${checked.hooks ? "live" : "missing"}, post rewrite ${checked.rewrite ? "working" : "failing"}, upload field ${checked.input ? "found" : "not found yet"}`
        : "RawFrame";
      const armedText = sdk.state().reload
        ? "reload page · Enhanced"
        : `${modeLabel()} ${checked && checked.ok ? "armed" : "starting"}`;
      ui.txt.textContent = flashText || (broken ? "not injected · reload page" : on ? armedText : "off");

      ui.card.hidden = !card;
      if (!card) return;
      ui.card.dataset.tone = session.tone;
      ui.title.textContent = session.title;
      ui.file.textContent = session.name;
      ui.file.title = session.name;
      ui.checks.replaceChildren(
        ...session.lines.map((line) => {
          const li = document.createElement("li");
          li.dataset.mark = line.mark;
          const mark = document.createElement("i");
          mark.textContent = MARK[line.mark] || MARK.wait;
          const text = document.createElement("span");
          text.textContent = line.text;
          li.append(mark, text);
          if (typeof line.meter === "number") {
            li.dataset.meter = "";
            const meter = document.createElement("div");
            meter.className = "meter";
            const fill = document.createElement("div");
            fill.style.width = `${Math.max(0, Math.min(100, line.meter))}%`;
            meter.appendChild(fill);
            li.appendChild(meter);
          }
          return li;
        })
      );
    }

    /** Show the card for a video that was just handed to TikTok (null clears it). */
    function track(next) {
      session = next ? { ...next, posted: false, hidden: false, upload: null } : null;
      render();
      watchUpload();
    }

    /** The percentage TikTok's own upload bar shows right now, or null when there is none on the page. */
    function readUploadBar() {
      if (!document.body) return null;
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const text = node.nodeValue;
        if (text.length > 80 || text.indexOf("%") < 0) continue;
        const match = /^\s*(\d{1,3}(?:\.\d+)?)\s*%\s*$/.exec(text) || (/upload/i.test(text) && /(\d{1,3}(?:\.\d+)?)\s*%/.exec(text));
        if (!match || Number(match[1]) > 100) continue;
        const el = node.parentElement;
        if (el && el.getClientRects().length && !el.closest("script, style, textarea, input")) return Number(match[1]);
      }
      const bar = document.querySelector('[role="progressbar"][aria-valuenow]');
      if (bar && bar.getClientRects().length) {
        const max = Number(bar.getAttribute("aria-valuemax")) || 100;
        const now = Number(bar.getAttribute("aria-valuenow"));
        if (Number.isFinite(now) && max > 0) return Math.max(0, Math.min(100, (now / max) * 100));
      }
      return null;
    }

    // After the hand-off: follow TikTok's own upload bar on the card until it reaches the end.
    function watchUpload() {
      clearInterval(watchTimer);
      const mine = session;
      if (!mine) return;
      const started = Date.now();
      let seen = false;
      let misses = 0;
      let value = 0;
      const write = (change, upload) => {
        const line = mine.lines.find((entry) => entry.key === "upload");
        if (!line) return;
        const before = `${line.mark}|${line.text}|${line.meter}`;
        Object.assign(line, change);
        mine.upload = upload;
        if (before !== `${line.mark}|${line.text}|${line.meter}`) render();
      };
      watchTimer = setInterval(() => {
        if (session !== mine || !onUploadPage()) return clearInterval(watchTimer);
        const now = readUploadBar();
        if (now !== null) {
          seen = true;
          misses = 0;
          value = now;
          if (now < 99.5) return write({ mark: "wait", text: `TikTok is uploading · ${Math.floor(now)}%`, meter: now }, { percent: now, done: false });
        } else if (!seen) {
          if (Date.now() - started > 60000) {
            clearInterval(watchTimer);
            write({ mark: "wait", text: "TikTok's upload bar was not found: follow it on the page" }, null);
          }
          return;
        } else if (++misses < 3) {
          return;
        }
        // the bar reached the end, or left the page after getting close to it
        clearInterval(watchTimer);
        if (value >= 90) write({ mark: "ok", text: "TikTok finished uploading the file", meter: 100 }, { percent: 100, done: true });
        else write({ mark: "wait", text: `TikTok's upload bar closed at ${Math.floor(value)}%` }, { percent: value, done: false });
      }, 700);
    }

    /** hooks.js rewrote a post request: tick the last line of the card. */
    function posted() {
      if (!session || session.posted) return;
      session.posted = true;
      const waiting = session.lines.find((line) => line.key === "post");
      if (waiting) Object.assign(waiting, { mark: "ok", text: "Post request patched" });
      render();
    }

    const summary = () =>
      session
        ? { title: session.title, name: session.name, facts: session.facts, tone: session.tone, posted: session.posted, upload: session.upload }
        : null;

    function flash(text) {
      flashText = text;
      render();
      clearTimeout(flashTimer);
      flashTimer = setTimeout(() => {
        flashText = "";
        render();
      }, 4000);
    }

    return { render, flash, track, posted, summary };
  })();

  /* ---- injection check ----------------------------------------------------------- */

  // Proof, not assumption: hooks.js sends a real post request through the page's own
  // JSON.stringify and reports what came out. The result drives the badge and the popup.
  const inject = (() => {
    const waiting = new Map();
    let last = null; // { ok, hooks, rewrite, objectUrl, input, repaired, at }

    function probe() {
      return new Promise((resolve) => {
        const id = `${Date.now()}-${Math.random().toString(36).slice(2)}`;
        const timeout = setTimeout(() => {
          waiting.delete(id);
          resolve(null);
        }, 800);
        waiting.set(id, (result) => {
          clearTimeout(timeout);
          resolve(result);
        });
        window.postMessage({ source: SOURCE, from: "extension", type: "probe", id }, window.location.origin);
      });
    }

    function answer(data) {
      const done = waiting.get(data.id);
      if (!done) return;
      waiting.delete(data.id);
      done(data.result || null);
    }

    /** Run the check now. Resolves the result, or null away from the upload page. */
    async function check() {
      if (!onUploadPage()) {
        last = null;
        return null;
      }
      const result = await probe();
      const hooks = Boolean(result && result.stringify && result.objectUrl);
      const rewrite = Boolean(result && result.rewrite);
      const before = last;
      last = {
        ok: hooks && rewrite,
        hooks,
        rewrite,
        input: Boolean(findInput()),
        repaired: Boolean(result && result.reinstalls),
        at: Date.now()
      };
      if (!before || before.ok !== last.ok || before.input !== last.input) badge.render();
      return last;
    }

    return { check, answer, last: () => last };
  })();

  /* ---- local render app client (GPU mode) ---------------------------------------- */

  const ENHANCER_ERRORS = {
    SERVICE_OFFLINE: "RawFrame app is not running",
    PERMISSION: "Allow local network access for TikTok",
    INVALID_VIDEO: "The app could not read this video",
    BAD_REQUEST: "The app rejected the request",
    FORBIDDEN: "The app refused this page",
    ENHANCE_FAILED: "GPU render failed",
    VERIFY_FAILED: "The render did not pass the app's check",
    UNKNOWN_JOB: "The app no longer knows this render",
    CANCELLED: "Render was cancelled in the app",
    NO_SPACE: "Not enough free disk space in the RawFrame folder",
    FILE_TOO_LARGE: "Render is too large for browser transfer — upload it from the RawFrame folder",
    NETWORK_ERROR: "Lost connection to the app"
  };
  const STAGE_TEXT = {
    upload: "Sending to the app…",
    queued: "Waiting in the queue…",
    extract: "Extracting frames…",
    interpolate: "Interpolating frames…",
    encode: "Encoding…",
    verify: "Checking the render…"
  };

  const LINK_MISSES = 3; // unanswered status pings in a row (4 s each) before the bridge counts as gone
  const LINK_PATIENCE = 45000; // ms the app may stay unreachable during a render before the wait ends
  const JOB_KEY = "rawframe_job"; // sessionStorage: the render this tab waits for, so a reload finds it again
  const JOB_LIFE = 2 * 60 * 60 * 1000;
  const enhancerError = (code, status) =>
    new Error(ENHANCER_ERRORS[code] || (status ? `GPU render failed (HTTP ${status})` : ENHANCER_ERRORS.ENHANCE_FAILED));

  async function localAccessBlocked() {
    for (const name of ["loopback-network", "local-network-access"]) {
      try {
        return (await navigator.permissions.query({ name })).state !== "granted";
      } catch (_) {}
    }
    return false;
  }

  /** What the app needs to know about one render: the job's id, the file's real name, the options. */
  function renderParams(id, name) {
    const plain = String(name || "").replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_").slice(0, 120) || "video.mp4";
    const params = { id, name: plain, fps: settings.gpuFps === 60 ? "60" : "120" };
    if (C.MODEL.test(settings.gpuModel || "")) params.model = settings.gpuModel;
    if (C.ENCODERS.includes(settings.gpuEncoder)) params.encoder = settings.gpuEncoder;
    const cq = Math.round(Number(settings.gpuCq));
    if (cq >= C.CQ.min && cq <= C.CQ.max) params.cq = String(cq);
    params.coremedia = settings.gpuCoreMedia ? "1" : "0";
    params.enhance = settings.gpuEnhance ? "1" : "0";
    params.upscale = settings.gpuUpscale ? "2" : "0";
    params.look = settings.gpuLook === "tiktok" ? "tiktok" : "none";
    return params;
  }

  /** Take over the options the desktop app holds right now (the background does the asking). */
  async function syncOptions() {
    if (!alive()) return;
    try {
      const reply = await chrome.runtime.sendMessage({ type: MSG.syncOptions });
      if (!reply || !reply.ok || !reply.settings) return;
      for (const key of Object.keys(reply.settings)) if (key in DEFAULTS) settings[key] = reply.settings[key];
    } catch (_) {}
  }

  // The render this tab is waiting for. Kept in sessionStorage, so a reloaded tab finds it again.
  const jobs = {
    remember(id, name) {
      try {
        sessionStorage.setItem(JOB_KEY, JSON.stringify({ id, name: String(name || "video.mp4"), at: Date.now() }));
      } catch (_) {}
    },
    pending() {
      try {
        const saved = JSON.parse(sessionStorage.getItem(JOB_KEY) || "null");
        const good = saved && typeof saved.name === "string" && C.JOB_ID.test(saved.id) && Date.now() - Number(saved.at) < JOB_LIFE;
        return good ? saved : null;
      } catch (_) {
        return null;
      }
    },
    forget(id) {
      try {
        const saved = jobs.pending();
        if (!saved || saved.id === id) sessionStorage.removeItem(JOB_KEY);
      } catch (_) {}
    }
  };

  // How the app is reached. First choice is the bridge: a hidden frame of the extension's own
  // origin (bridge.html), so the requests come from the extension and Chrome asks for no
  // local-network permission on tiktok.com. If the frame cannot load, the page's own fetch is used.
  const app = (() => {
    let port = null;
    let opening = null;
    let dead = false;
    let seq = 0;
    let host = null;
    const pending = new Map();

    function open() {
      if (port) return Promise.resolve(true);
      if (dead || !alive()) return Promise.resolve(false);
      if (opening) return opening;
      opening = new Promise((resolve) => {
        let settled = false;
        const finish = (ok) => {
          if (settled) return;
          settled = true;
          opening = null;
          if (!ok) {
            dead = true;
            if (host) host.remove();
            host = null;
          }
          resolve(ok);
        };
        (async () => {
          // a one-time key, registered with the background before the frame exists: bridge.js
          // serves only a frame that carries it, so a frame made by page script gets nothing
          const secret = Array.from(crypto.getRandomValues(new Uint8Array(24)), (b) => b.toString(16).padStart(2, "0")).join("");
          const granted = await chrome.runtime.sendMessage({ type: MSG.bridgeKey, key: secret });
          if (!granted || !granted.ok) return finish(false);
          const url = chrome.runtime.getURL("bridge.html");
          host = document.createElement("div");
          host.id = "rawframe-bridge";
          host.style.cssText = "position:fixed;width:0;height:0;overflow:hidden;visibility:hidden";
          const frame = document.createElement("iframe");
          frame.setAttribute("aria-hidden", "true");
          frame.tabIndex = -1;
          frame.addEventListener("load", () => {
            const channel = new MessageChannel();
            channel.port1.onmessage = (event) => {
              const data = event.data || {};
              if (data.ready) {
                port = channel.port1;
                finish(true);
                return;
              }
              const done = pending.get(data.n);
              if (done) {
                pending.delete(data.n);
                done(data);
              }
            };
            try {
              frame.contentWindow.postMessage({ source: SOURCE, secret }, new URL(url).origin, [channel.port2]);
            } catch (_) {
              finish(false);
            }
          });
          frame.addEventListener("error", () => finish(false));
          frame.src = `${url}#${secret}`;
          host.attachShadow({ mode: "closed" }).appendChild(frame);
          document.documentElement.appendChild(host);
          setTimeout(() => finish(false), 2500);
        })().catch(() => finish(false));
      });
      return opening;
    }

    /** Drop a bridge that stopped answering, so the next request builds a new one. */
    function reset() {
      if (port) {
        try {
          port.close();
        } catch (_) {}
      }
      port = null;
      if (host) host.remove();
      host = null;
      const waiting = [...pending.values()];
      pending.clear();
      waiting.forEach((done) => done({ failed: true, error: "link" }));
    }

    function viaBridge(request, timeout) {
      return new Promise((resolve, reject) => {
        const n = ++seq;
        const timer = timeout
          ? setTimeout(() => {
              pending.delete(n);
              reject(new Error("timeout"));
            }, timeout)
          : 0;
        pending.set(n, (data) => {
          clearTimeout(timer);
          if (data.failed) reject(new Error(data.error || "failed"));
          else resolve(data);
        });
        port.postMessage({ n, ...request });
      });
    }

    // the same four requests bridge.js makes, from the page itself
    async function direct(request) {
      const quick = { signal: AbortSignal.timeout(2000), cache: "no-store" };
      let response;
      if (request.op === "status") response = await fetch(`${ENHANCER}/status`, quick);
      else if (request.op === "jobState") response = await fetch(`${ENHANCER}/jobs/${request.id}`, quick);
      else if (request.op === "jobFile") response = await fetch(`${ENHANCER}/jobs/${request.id}/file`, { cache: "no-store" });
      else if (request.op === "job") {
        response = await fetch(`${ENHANCER}/jobs?${new URLSearchParams(request.params)}`, {
          method: "POST",
          headers: { "Content-Type": "application/octet-stream" },
          body: request.file
        });
      } else throw new Error("bad request");
      if (response.ok && request.op === "jobFile") return { ok: true, status: response.status, blob: await response.blob() };
      return { ok: response.ok, status: response.status, body: await response.json().catch(() => null) };
    }

    const LONG = new Set(["job", "jobFile", "clip"]); // a whole video travels: no time limit

    /** { ok, status, body? , blob? } from the app, or throws when it cannot be reached. */
    async function ask(request) {
      if (await open()) {
        if (LONG.has(request.op)) return viaBridge(request, 0);
        try {
          return await viaBridge(request, 4000);
        } catch (error) {
          // The frame itself answers within 2 s even when the app is down, so no answer at all
          // means the frame is gone. For the status check: build a new bridge and ask once more.
          if (request.op !== "status" || !error || error.message !== "timeout") throw error;
          reset();
          if (!(await open())) throw error;
          return viaBridge(request, 4000);
        }
      }
      if (request.op === "clip") throw new Error("bridge"); // the app gives its folder to the extension only
      return direct(request);
    }

    return { ask, reset, route: () => (port ? "bridge" : dead ? "direct" : "") };
  })();

  /**
   * Render `file` in the RawFrame app and return the finished video.
   *
   * The render is a job that belongs to the app: this tab hands the file over once, then only
   * asks how the job is doing and fetches the result. A bridge frame that is torn down (a
   * debugger attaching to the tab does it, so does a reload) costs nothing but a new bridge.
   */
  async function enhance(file, onProgress) {
    if (!file || !Number.isFinite(file.size) || file.size <= 0) throw enhancerError("INVALID_VIDEO");
    try {
      const status = await app.ask({ op: "status" });
      if (!status.ok) throw new Error("status");
    } catch (_) {
      throw enhancerError(app.route() !== "bridge" && (await localAccessBlocked()) ? "PERMISSION" : "SERVICE_OFFLINE");
    }

    // The id is made here, so a hand-over whose answer got lost is not a second render: the
    // app answers "known" when the same id arrives again.
    const id = crypto.randomUUID();
    onProgress({ stage: "upload" });
    let reply;
    try {
      reply = await watched({ op: "job", params: renderParams(id, file.name), file });
    } catch (_) {
      throw enhancerError("NETWORK_ERROR");
    }
    if (!reply.ok) throw enhancerError(reply.body && reply.body.error, reply.status);
    jobs.remember(id, file.name);
    try {
      return await follow(id, onProgress);
    } finally {
      jobs.forget(id); // not reached when the tab reloads: the next page takes the job up again
    }
  }

  /** Wait for a job the app is running, then fetch its file. This only watches: the app renders. */
  async function follow(id, onProgress) {
    let quiet = 0;
    for (;;) {
      await sleep(500);
      let reply = null;
      try {
        reply = await app.ask({ op: "jobState", id });
      } catch (error) {
        // the bridge said nothing at all: it is gone. Build a new one and go on asking.
        if (error && error.message === "timeout") app.reset();
      }
      if (reply && reply.status === 404) throw enhancerError("UNKNOWN_JOB"); // the app was restarted
      const state = reply && reply.ok && reply.body;
      if (!state) {
        quiet = quiet || Date.now();
        if (Date.now() - quiet > LINK_PATIENCE) throw enhancerError("NETWORK_ERROR");
        continue;
      }
      quiet = 0;
      if (state.stage === "error") throw enhancerError(state.code || "ENHANCE_FAILED");
      if (state.stage === "done") break;
      onProgress(state);
    }
    let reply;
    try {
      reply = await watched({ op: "jobFile", id });
    } catch (_) {
      throw enhancerError("NETWORK_ERROR");
    }
    if (!reply.ok) throw enhancerError(reply.body && reply.body.error, reply.status);
    if (!(reply.blob instanceof Blob) || !reply.blob.size) throw enhancerError("NETWORK_ERROR");
    return reply.blob;
  }

  // A render was running when this tab was reloaded. The app went on with it: wait for it here
  // and put the finished file into the upload field, as if the reload had not happened.
  let resuming = false;
  async function resumeJob() {
    const saved = jobs.pending();
    if (resuming || busy || !saved || !onUploadPage() || !alive()) return;
    resuming = true;
    try {
      let shown = -1;
      const blob = await follow(saved.id, (state) => {
        const now = Number(state.overall) || 0;
        if (now !== shown) badge.flash(`Render continues in the RawFrame app · ${now}%`);
        shown = now;
      });
      for (let i = 0; i < 60 && !findInput(); i++) await sleep(500);
      const input = findInput();
      if (!input || busy || (input.files && input.files.length) || badge.summary()) {
        badge.flash("Render finished · it is in the RawFrame folder");
        return;
      }
      const name = saved.name.replace(/\.[^.]*$/, "") + ".mp4";
      const file = new File([blob], name, { type: "video/mp4", lastModified: Date.now() });
      if (intercepting()) handle([file], input);
      else deliver(input, [file]);
    } catch (error) {
      badge.flash(`${(error && error.message) || "Render lost"} · see the RawFrame app`);
    } finally {
      jobs.forget(saved.id);
      resuming = false;
    }
  }

  /* ---- file interception (Patch / GPU) ------------------------------------------- */

  let busy = false;
  let passthrough = false;

  const VIDEO_EXT = /\.(mp4|mov|m4v|webm|mkv|avi|3gp|ts|mts|flv|wmv)$/i;
  const isVideo = (file) => Boolean(file) && ((file.type || "").startsWith("video/") || VIDEO_EXT.test(file.name || ""));
  const intercepting = () => armed() && (settings.mode === "patch" || settings.mode === "gpu");
  const findInput = () =>
    document.querySelector('input[type="file"][accept*="video"]') || document.querySelector('input[type="file"]');

  document.addEventListener(
    "change",
    (event) => {
      if (passthrough) return;
      const input = event.target;
      if (!(input instanceof HTMLInputElement) || input.type !== "file") return;
      const files = Array.from(input.files || []);
      if (!intercepting() || !files.some(isVideo)) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      if (!busy) handle(files, input);
    },
    true
  );

  document.addEventListener(
    "drop",
    (event) => {
      if (passthrough || !intercepting()) return;
      const files = Array.from((event.dataTransfer && event.dataTransfer.files) || []);
      if (!files.some(isVideo)) return;
      const input = findInput();
      if (!input) return; // nothing to hand the file back to: let the page deal with it
      event.preventDefault();
      event.stopImmediatePropagation();
      if (!busy) handle(files, input);
    },
    true
  );

  const PATCH_TEXT = {
    patched: "Patch applied",
    already: "Already patched",
    "not-mp4": "Not an MP4/MOV — sent unchanged",
    "no-video-track": "No video track found — sent unchanged",
    "unsupported-tkhd": "Unknown track header — sent unchanged",
    // mp4.js compared the patched file with the original and found more than the patch changed
    unproven: "Patch could not be confirmed — sent unchanged"
  };

  /** "120 fps · 1664×936 · H.264" from what mp4.js read out of the file. */
  function describe(info) {
    if (!info || info.status !== "ok") return "";
    const parts = [];
    if (info.fps) parts.push(`${Math.round(info.fps * 100) / 100} fps`);
    if (info.width && info.height) parts.push(`${info.width}×${info.height}`);
    if (info.codec) parts.push(info.codec);
    return parts.join(" · ");
  }

  /** A file the RawFrame app already rendered: patched and at 60 fps or more. */
  const enhancedAlready = (info) => info.status === "ok" && info.patched && info.fps >= 59.5;

  /**
   * The RawFrame patch goes into a file once. A file that already carries it (rendered by the
   * app, patched by an earlier pick, sent with "Upload an enhanced clip") is handed on as the
   * very same File: not read into memory, not written, not patched a second time.
   */
  async function patchOnce(file) {
    const seen = await RawFrameMP4.inspect(file);
    if (seen.status === "ok" && seen.patched) return { file, status: "already" };
    return RawFrameMP4.patchFile(file);
  }

  const clock = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

  /**
   * Prepare one picked file. `show(stepKey, status, percent, extra)` draws progress for this file.
   */
  async function processOne(file, show) {
    if (!isVideo(file)) return { file, status: "skipped" };
    const done = async (result) => ({ ...result, info: await RawFrameMP4.inspect(result.file) });
    const mode = settings.mode;
    const fps = settings.gpuFps === 60 ? 60 : 120;
    let note = "";

    show("read", "Reading the video…", 6, { note: file.name || "" });
    const before = await RawFrameMP4.inspect(file);
    await sleep(350);

    // Rendered in the app beforehand: take it as it is, never render it a second time.
    if (enhancedAlready(before)) {
      show("process", "Already enhanced by RawFrame", 85, { note: describe(before) });
      await sleep(450);
      return { file, status: "already", preEnhanced: true, info: before };
    }

    if (mode === "gpu") {
      try {
        show("process", "Connecting to the RawFrame app…", 10, { note: describe(before) });
        // on the bar (per file): hand-over 10-14, the app's own 0-100 on 14-84
        const blob = await enhance(file, (state) => {
          const text = STAGE_TEXT[state.stage];
          if (!text) return;
          const ahead = state.stage === "queued" && state.queue_position > 0 ? `  ·  ${state.queue_position} ahead` : "";
          const left = Number(state.eta) > 0 ? `about ${clock(Number(state.eta))} left` : "";
          const percent = state.stage === "upload" ? 10 : 14 + 0.7 * Math.max(0, Math.min(100, Number(state.overall) || 0));
          show("process", text, percent, { note: [state.detail ? state.detail + ahead : "", left].filter(Boolean).join("  ·  ") });
        });
        const name = (file.name || "video.mp4").replace(/\.[^.]*$/, "") + ".mp4";
        const rendered = new File([blob], name, { type: "video/mp4" });
        // the app patched and checked its render; this only confirms it and patches nothing twice
        const result = await patchOnce(rendered);
        return done({ file: result.file, status: result.status, rendered: fps });
      } catch (error) {
        if (!settings.gpuFallback) throw error;
        note = `${error.message} — using Patch instead`;
        show("process", "Falling back to Patch…", 30, { note, tone: "warn" });
        await sleep(1800);
      }
    }

    show("process", "Patching track header…", 45, { note: note || describe(before) });
    const result = await patchOnce(file);
    await sleep(400);
    return done({ file: result.file, status: result.status, note });
  }

  /** Put the files into TikTok's upload field and check that the field really holds them. */
  function deliver(input, files) {
    const target = input && input.isConnected ? input : findInput();
    if (!target) throw new Error("Upload field disappeared — pick the video again");
    const transfer = new DataTransfer();
    for (const file of files) transfer.items.add(file);
    passthrough = true;
    try {
      target.files = transfer.files;
      const held = Array.from(target.files || []);
      if (held.length !== files.length || held.some((file, i) => file.size !== files[i].size)) {
        throw new Error("The upload field did not take the file — pick the video again");
      }
      target.dispatchEvent(new Event("change", { bubbles: true }));
    } finally {
      passthrough = false;
    }
  }

  /* ---- Upload button: a clip from the app's own folder ---------------------------- */

  /** A long request to the app, watched by status pings so a dead bridge cannot hang it. */
  async function watched(request) {
    for (let attempt = 0; ; attempt++) {
      let done = false;
      let timer = 0;
      let silent = 0;
      let lost = () => {};
      const link = new Promise((_, reject) => {
        lost = () => reject(new Error("silent"));
      });
      const beat = async () => {
        try {
          await app.ask({ op: "status" });
          silent = 0;
        } catch (error) {
          silent = error && error.message === "timeout" ? silent + 1 : 0;
          if (silent >= LINK_MISSES && !done) lost();
        }
        if (!done) timer = setTimeout(beat, 2000);
      };
      timer = setTimeout(beat, 2000);
      try {
        return await Promise.race([app.ask(request), link]);
      } catch (error) {
        const gone = error && (error.message === "silent" || error.message === "link");
        if (error && error.message === "silent") app.reset();
        if (gone && attempt < 1) continue;
        throw error;
      } finally {
        done = true;
        clearTimeout(timer);
      }
    }
  }

  /** Fetch `name` from the RawFrame app's output folder and put it into TikTok's upload field. */
  async function uploadClip(name) {
    if (!onUploadPage()) return { ok: false, error: "NOT_UPLOAD_PAGE" };
    if (busy) return { ok: false, error: "BUSY" };
    const input = findInput();
    if (!input) return { ok: false, error: "NO_FIELD" };
    busy = true;
    let file;
    try {
      const reply = await watched({ op: "clip", name });
      if (!reply.ok || !(reply.blob instanceof Blob)) {
        return {
          ok: false,
          error:
            reply.status === 413 ? "FILE_TOO_LARGE" : reply.status === 404 ? "NO_CLIP" : reply.status === 403 ? "OLD_APP" : "APP_ERROR"
        };
      }
      file = new File([reply.blob], name, { type: "video/mp4", lastModified: Date.now() });
    } catch (_) {
      return { ok: false, error: "APP_OFFLINE" };
    } finally {
      busy = false;
    }
    if (intercepting()) {
      handle([file], input); // same path as a picked file: checked, shown on the card, then injected
    } else {
      try {
        deliver(input, [file]);
      } catch (_) {
        return { ok: false, error: "NO_FIELD" };
      }
    }
    return { ok: true, name, size: file.size, checked: intercepting() };
  }

  // The popup's Upload button was pressed while no upload page was open: it opened one and left
  // the clip's name in storage. Take it over as soon as this page has its upload field.
  let takingPending = false;
  function pendingClip() {
    if (takingPending || !onUploadPage() || !alive()) return;
    takingPending = true;
    chrome.storage.local.get({ pendingClip: null }, async (stored) => {
      try {
        const wanted = stored && stored.pendingClip;
        if (!wanted || typeof wanted.name !== "string") return;
        chrome.storage.local.remove("pendingClip");
        if (Date.now() - Number(wanted.at) > 3 * 60 * 1000) return; // stale: the user moved on
        for (let i = 0; i < 60 && !findInput(); i++) await sleep(500);
        const result = await uploadClip(wanted.name);
        if (!result.ok) badge.flash(result.error === "NO_FIELD" ? "Upload field not found" : "Clip not sent · open the popup");
      } finally {
        takingPending = false;
      }
    });
  }

  /** What the upload card says about the video that was just handed over. */
  function sessionFor(result, count) {
    const info = result.info || {};
    const good = result.status === "patched" || result.status === "already";
    const facts = describe(info);
    const lines = [];
    if (facts) {
      const slow = info.fps > 0 && info.fps < 59.5;
      lines.push({ mark: slow ? "warn" : "ok", text: slow ? `${facts} — under 60 fps, render it for more` : facts });
    }
    if (result.status !== "skipped") {
      lines.push(good ? { mark: "ok", text: "RawFrame patch is in the file" } : { mark: "warn", text: PATCH_TEXT[result.status] || "Not patched" });
    }
    if (result.note) lines.push({ mark: "warn", text: result.note });
    const size = (result.file.size / 1048576).toFixed(result.file.size < 10485760 ? 2 : 1);
    lines.push({ mark: "ok", text: `Injected into TikTok's uploader · ${size} MB` });
    lines.push({ key: "upload", mark: "wait", text: "Waiting for TikTok's upload bar…" });
    lines.push({ key: "post", mark: "wait", text: "Post request gets patched when you post" });

    let title = "Video sent unchanged";
    if (result.preEnhanced) title = "Enhanced video accepted";
    else if (result.rendered && good) title = "Rendered in the RawFrame app";
    else if (good) title = "Patched video sent";
    return {
      title,
      name: (result.file.name || "video") + (count > 1 ? `  (+${count - 1} more)` : ""),
      facts,
      tone: lines.some((line) => line.mark === "warn") ? "warn" : "ok",
      lines
    };
  }

  /** Wait, keeping the panel on screen even if TikTok redraws the upload card meanwhile. */
  async function hold(ms) {
    for (let waited = 0; waited < ms; waited += 150) {
      await sleep(150);
      overlay.set({});
    }
  }

  async function handle(files, input) {
    busy = true;
    badge.track(null);
    // the options in force are the ones the desktop app shows; an app that is closed is not waited for
    await Promise.race([syncOptions(), sleep(800)]);
    const gpu = settings.mode === "gpu";
    overlay.open(gpu ? `GPU · ${settings.gpuFps === 60 ? 60 : 120}` : "Patch", input, gpu ? "Render" : "Patch");
    try {
      overlay.step("control");
      overlay.set({ status: "Taking control of the upload…", note: "TikTok gets the file only after RawFrame has checked it.", percent: 2 });
      await sleep(450);

      const out = [];
      let last = null;
      for (let i = 0; i < files.length; i++) {
        const prefix = files.length > 1 ? `${i + 1}/${files.length} · ` : "";
        // each file gets its own share of the bar up to 85 %
        const show = (key, status, percent, extra) => {
          overlay.step(key);
          overlay.set({ ...extra, status: prefix + status, percent: ((i + Math.min(percent, 85) / 85) / files.length) * 85 });
        };
        last = await processOne(files[i], show);
        out.push(last.file);
      }

      const good = last.status === "patched" || last.status === "already";
      let headline = PATCH_TEXT[last.status] || "Ready";
      if (last.preEnhanced) headline = "Already enhanced by RawFrame";
      else if (last.rendered) headline = "Rendered in the RawFrame app";
      const tone = good ? (last.note ? "warn" : "ok") : "warn";
      const facts = describe(last.info);

      overlay.step("verify");
      overlay.set({ status: "Verifying the file…", note: facts || headline, percent: 90, tone });
      await sleep(500);
      overlay.set({
        status: good ? "Verified: RawFrame patch is in the file" : PATCH_TEXT[last.status] || "Not patched",
        note: [headline, facts].filter(Boolean).join("  ·  "),
        percent: 95,
        tone
      });
      await sleep(good ? 500 : 1300);

      overlay.step("inject");
      overlay.set({ status: "Injecting into TikTok…", percent: 98, tone });
      await sleep(450);
      deliver(input, out); // throws unless the upload field really holds the file
      overlay.step("end");
      overlay.set({
        status: good ? "Injected and verified" : "Injected unchanged",
        note: last.note || [headline, facts].filter(Boolean).join("  ·  "),
        percent: 100,
        tone
      });
      badge.track(sessionFor(last, out.length));
      await hold(good && !last.note ? 1200 : 1800);
    } catch (error) {
      try {
        input.value = "";
      } catch (_) {}
      overlay.set({
        status: (error && error.message) || "Something went wrong",
        note: "Nothing was uploaded. Pick the video again.",
        percent: 0,
        tone: "bad"
      });
      await hold(4200);
    } finally {
      overlay.close();
      busy = false;
    }
  }

  /* ---- TikTok's local video SDK (Enhanced mode) ---------------------------------- */

  // In Enhanced mode the background blocks TikTok's `local-video-sdk` script. A page that had
  // already loaded it is reloaded once, as the original did, but never with a video in flight.
  const sdk = (() => {
    const FLAG = "rawframe_sdk_reloaded";
    const open = []; // [from, to] in page time: stretches in which the SDK was free to load
    let openFrom = 0; // start of the stretch still running, or null while the block is on
    let asked = "";
    let current = { block: false, loaded: false, reload: false };

    const ask = () =>
      new Promise((resolve) => {
        if (!alive()) return resolve(null);
        try {
          chrome.runtime.sendMessage({ type: MSG.sdkSync }, (reply) => resolve(chrome.runtime.lastError ? null : reply));
        } catch (_) {
          resolve(null);
        }
      });

    // was the block already there when this page started?
    const ready = ask().then((reply) => {
      if (reply && reply.block) openFrom = null; // blocked since before this page started
    });

    function loadedUnblocked() {
      const entries = performance.getEntriesByType("resource").filter((entry) => entry.name.includes("local-video-sdk"));
      if (entries.some((entry) => entry.transferSize > 1000 || entry.decodedBodySize > 1000)) return true; // the original's test
      // or: it was asked for while nothing was blocking it
      return entries.some((entry) => open.some(([from, to]) => entry.startTime >= from && entry.startTime < to));
    }

    async function sync() {
      if (!onUploadPage()) return;
      const want = Boolean(settings.enabled && enhanced());
      if (asked === String(want)) return apply(want);
      asked = String(want);
      await ready;
      const reply = await ask();
      if (!reply) return;
      if (reply.block && openFrom !== null) {
        open.push([openFrom, performance.now()]);
        openFrom = null;
      } else if (!reply.block && openFrom === null) {
        openFrom = performance.now();
      }
      current.block = Boolean(reply.block);
      apply(want);
    }

    function apply(want) {
      const before = current.reload;
      try {
        if (!want || !current.block) {
          if (!want) sessionStorage.removeItem(FLAG);
          current.loaded = false;
          current.reload = false;
        } else {
          current.loaded = loadedUnblocked();
          const again = sessionStorage.getItem(FLAG) === "true";
          if (current.loaded && !again && !busy && !badge.summary()) {
            sessionStorage.setItem(FLAG, "true");
            badge.flash("Reloading for Enhanced mode");
            setTimeout(() => window.location.reload(), 900);
          }
          current.reload = current.loaded && !again && (busy || Boolean(badge.summary()));
        }
      } catch (_) {}
      if (before !== current.reload) badge.render();
    }

    return { sync, state: () => ({ ...current }) };
  })();

  /* ---- audience lock (Direct and Enhanced modes) --------------------------------- */

  const lock = (() => {
    const savedAttrs = new Map();
    const savedOrder = new Map();
    let clicked = new WeakMap(); // option -> { tries, at }
    let openedFor = new WeakSet();
    let opener = null;
    let timer = 0;

    const BOX = '[data-e2e="video_visibility_container"]';
    const active = () => armed() && (settings.mode === "direct" || enhanced());

    function optionValue(el) {
      if (!el || el.getAttribute("role") !== "option") return null;
      const raw = el.getAttribute("data-value");
      return raw == null ? null : raw.replace(/^["']|["']$/g, "");
    }

    // an option of the 3-way audience listbox (values 0, 1, 2), nothing else
    function isAudienceOption(el) {
      const value = optionValue(el);
      if (value !== "0" && value !== "1" && value !== "2") return false;
      const list = el.closest('[role="listbox"]');
      if (!list) return false;
      const values = new Set(Array.from(list.querySelectorAll('[role="option"]'), optionValue));
      return ["0", "1", "2"].every((v) => values.has(v));
    }

    function restore() {
      for (const [el, attrs] of savedAttrs) {
        for (const [name, value] of Object.entries(attrs)) {
          if (value === null) el.removeAttribute(name);
          else el.setAttribute(name, value);
        }
      }
      savedAttrs.clear();
      for (const [el, order] of savedOrder) {
        if (order.value) el.style.setProperty("order", order.value, order.priority);
        else el.style.removeProperty("order");
      }
      savedOrder.clear();
      clicked = new WeakMap();
      openedFor = new WeakSet();
      opener = null;
    }

    function tick() {
      if (!active()) {
        stop();
        return;
      }
      let wanted = null;
      for (const option of document.querySelectorAll('[role="option"][data-value]')) {
        if (!isAudienceOption(option)) continue;
        if (optionValue(option) === "1") {
          wanted = option;
          if (!savedOrder.has(option)) {
            savedOrder.set(option, {
              value: option.style.getPropertyValue("order"),
              priority: option.style.getPropertyPriority("order")
            });
          }
          if (option.style.getPropertyValue("order") !== "-1" || option.style.getPropertyPriority("order") !== "important") {
            option.style.setProperty("order", "-1", "important");
          }
          continue;
        }
        if (!savedAttrs.has(option)) {
          savedAttrs.set(option, {
            "data-disabled": option.getAttribute("data-disabled"),
            "aria-disabled": option.getAttribute("aria-disabled")
          });
        }
        if (option.getAttribute("data-disabled") !== "true") option.setAttribute("data-disabled", "true");
        if (option.getAttribute("aria-disabled") !== "true") option.setAttribute("aria-disabled", "true");
      }
      for (const el of savedAttrs.keys()) if (!el.isConnected) savedAttrs.delete(el);
      for (const el of savedOrder.keys()) if (!el.isConnected) savedOrder.delete(el);

      if (wanted) {
        const box = document.querySelector(BOX);
        if (box) openedFor.add(box);
        const selected =
          wanted.getAttribute("data-selected") === "true" || wanted.getAttribute("aria-selected") === "true";
        // a click the page was not ready for is lost: try again, a few times
        const tried = clicked.get(wanted) || { tries: 0, at: 0 };
        if (!selected && tried.tries < 5 && Date.now() - tried.at > 1500) {
          clicked.set(wanted, { tries: tried.tries + 1, at: Date.now() });
          opener = null;
          wanted.click();
        } else if (selected && opener) {
          if (opener.isConnected && opener.getAttribute("aria-expanded") === "true") opener.click();
          opener = null;
        }
      } else if (!opener) {
        const box = document.querySelector(BOX);
        const button = box && box.querySelector('button[role="combobox"][aria-haspopup="dialog"]');
        if (button && button.getClientRects().length > 0 && !openedFor.has(box)) {
          openedFor.add(box);
          opener = button;
          button.click();
        }
      }
    }

    function stop() {
      if (timer) {
        clearInterval(timer);
        timer = 0;
      }
      restore();
    }

    function sync() {
      if (active()) {
        if (!timer) {
          tick();
          timer = setInterval(tick, 100);
        }
      } else {
        stop();
      }
    }

    // the other two audience options stay unclickable while the lock is on
    document.addEventListener(
      "click",
      (event) => {
        if (!active()) return;
        const option = event.target instanceof Element ? event.target.closest('[role="option"]') : null;
        if (!option || !isAudienceOption(option)) return;
        const value = optionValue(option);
        if (value !== "0" && value !== "2") return;
        event.preventDefault();
        event.stopImmediatePropagation();
      },
      true
    );

    return { sync, on: active };
  })();

  /* ---- start (last, so every part above exists before the first refresh) --------- */

  chrome.storage.local.get(DEFAULTS, (stored) => {
    Object.assign(settings, stored);
    // Auto-enable on TikTok Studio Upload so it activates automatically when visiting the upload page.
    if (onUploadPage() && !settings.enabled) {
      settings.enabled = true;
      if (alive()) chrome.storage.local.set({ enabled: true });
    }
    pushState();
    refresh();
  });

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== "local") return;
    for (const key of Object.keys(changes)) {
      if (key in DEFAULTS) {
        const value = changes[key].newValue;
        settings[key] = value === undefined ? DEFAULTS[key] : value;
      }
    }
    pushState();
    refresh();
  });

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", refresh);
})();

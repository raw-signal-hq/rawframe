/*
 * RawFrame — bridge to the desktop app.
 *
 * A hidden frame of the extension's own origin that content.js places on the TikTok upload page.
 * Requests to the RawFrame app (contract.js: APP) are made from here, so they come from the
 * extension and not from tiktok.com: the browser asks for no local-network permission on TikTok,
 * and the app sees a chrome-extension:// caller. Videos travel as Blobs (never copied into text).
 *
 * tiktok.com may frame this page too, so the frame serves nobody until it has proved that the
 * extension's own content script made it: the key in its address must be one the content script
 * registered with the background a moment ago (page script cannot do that). A key works for one
 * frame, and the frame answers one MessagePort and only the five requests below.
 *
 * A render is a job in the app: "job" hands the file over, "jobState" asks how it is doing,
 * "jobFile" fetches the result. Nothing here keeps a render alive: if this frame dies, the
 * app goes on rendering and the next frame asks about the same job.
 */
(() => {
  "use strict";

  const C = RawFrameContract; // contract.js, loaded by bridge.html before this file
  const APP = C.APP;
  const PARENT = C.UPLOAD_ORIGIN;
  const secret = window.location.hash.slice(1);
  const KEY = C.BRIDGE_KEY;
  const KEY_LIFE = C.BRIDGE_KEY_LIFE;
  const ID = C.JOB_ID;
  const MODEL = C.MODEL;
  const ENCODERS = C.ENCODERS;
  const NAME = C.FILE_NAME; // a plain Windows file name, no path
  const MAX_BRIDGE_BYTES = 700 * 1024 * 1024; // 700 MB cap to prevent browser tab OOM
  const activeControllers = new Map();

  function abortAll() {
    for (const controller of activeControllers.values()) {
      try { controller.abort(); } catch (_) {}
    }
    activeControllers.clear();
  }

  window.addEventListener("pagehide", abortAll);
  window.addEventListener("beforeunload", abortAll);
  const STALL_MS = 30000; // abort a stalled video transfer after 30 s with no bytes

  async function readBlobSafely(response, controller) {
    const lengthHeader = Number(response.headers && response.headers.get("content-length"));
    if (Number.isFinite(lengthHeader) && lengthHeader > MAX_BRIDGE_BYTES) {
      try { await response.body?.cancel(); } catch (_) {}
      return { ok: false, status: 413, body: { error: "FILE_TOO_LARGE", size: lengthHeader } };
    }
    if (!response.body || typeof response.body.getReader !== "function") {
      const blob = await response.blob();
      if (blob.size > MAX_BRIDGE_BYTES) return { ok: false, status: 413, body: { error: "FILE_TOO_LARGE", size: blob.size } };
      return { ok: true, status: response.status, blob };
    }
    const reader = response.body.getReader();
    const chunks = [];
    let total = 0;
    let timer = 0;
    const arm = () => {
      clearTimeout(timer);
      timer = setTimeout(() => controller.abort(new DOMException("Transfer stalled", "TimeoutError")), STALL_MS);
    };
    try {
      arm();
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        arm();
        total += value.byteLength;
        if (total > MAX_BRIDGE_BYTES) {
          try { await reader.cancel(); } catch (_) {}
          return { ok: false, status: 413, body: { error: "FILE_TOO_LARGE", size: total } };
        }
        chunks.push(value);
      }
    } finally {
      clearTimeout(timer);
    }
    const type = (response.headers && response.headers.get("content-type")) || "video/mp4";
    return { ok: true, status: response.status, blob: new Blob(chunks, { type }) };
  }

  // true only when the key in the address was registered by the content script; claimed once
  const trusted = (async () => {
    if (!KEY.test(secret)) return false;
    const name = `bridge:${secret}`;
    const stored = await chrome.storage.session.get(name);
    const at = stored[name];
    if (!at) return false;
    await chrome.storage.session.remove(name);
    return Date.now() - at < KEY_LIFE;
  })().catch(() => false);

  async function getJson(path, timeout) {
    const response = await fetch(APP + path, { signal: AbortSignal.timeout(timeout), cache: "no-store" });
    return { ok: response.ok, status: response.status, body: await response.json().catch(() => null) };
  }

  /** The query of POST /jobs, built here from checked parts; null when a part is not what it should be. */
  function jobQuery(params) {
    if (!params || !ID.test(params.id) || typeof params.name !== "string" || !NAME.test(params.name)) return null;
    if (params.fps !== "120" && params.fps !== "60") return null;
    const query = new URLSearchParams({ id: params.id, name: params.name, fps: params.fps });
    if (params.model !== undefined) {
      if (!MODEL.test(params.model)) return null;
      query.set("model", params.model);
    }
    if (params.encoder !== undefined) {
      if (!ENCODERS.includes(params.encoder)) return null;
      query.set("encoder", params.encoder);
    }
    if (params.cq !== undefined) {
      if (!/^\d{1,2}$/.test(params.cq)) return null;
      query.set("cq", params.cq);
    }
    if (params.coremedia !== undefined) {
      if (params.coremedia !== "0" && params.coremedia !== "1") return null;
      query.set("coremedia", params.coremedia);
    }
    if (params.enhance !== undefined) {
      if (params.enhance !== "0" && params.enhance !== "1") return null;
      query.set("enhance", params.enhance);
    }
    if (params.upscale !== undefined) {
      if (params.upscale !== "0" && params.upscale !== "2") return null;
      query.set("upscale", params.upscale);
    }
    if (params.look !== undefined) {
      if (params.look !== "none" && params.look !== "tiktok") return null;
      query.set("look", params.look);
    }
    return query.toString();
  }

  async function serve(request) {
    if (request.op === "status") return getJson("/status", 1500);
    if (request.op === "jobState" && ID.test(request.id)) return getJson(`/jobs/${request.id}`, 2000);
    if (request.op === "job" && request.file instanceof Blob) {
      const query = jobQuery(request.params);
      if (!query) throw new Error("bad request");
      const response = await fetch(`${APP}/jobs?${query}`, {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream" },
        body: request.file
      });
      return { ok: response.ok, status: response.status, body: await response.json().catch(() => null) };
    }
    if (request.op === "jobFile" && ID.test(request.id)) {
      const controller = new AbortController();
      if (request.n !== undefined) activeControllers.set(request.n, controller);
      try {
        const response = await fetch(`${APP}/jobs/${request.id}/file`, { cache: "no-store", signal: controller.signal });
        if (response.ok) return await readBlobSafely(response, controller);
        return { ok: false, status: response.status, body: await response.json().catch(() => null) };
      } finally {
        if (request.n !== undefined) activeControllers.delete(request.n);
      }
    }
    // one clip out of the app's own output folder (the popup's Upload button)
    if (request.op === "clip" && typeof request.name === "string" && NAME.test(request.name)) {
      const controller = new AbortController();
      if (request.n !== undefined) activeControllers.set(request.n, controller);
      try {
        const response = await fetch(`${APP}/clip?name=${encodeURIComponent(request.name)}`, {
          method: "POST",
          cache: "no-store",
          signal: controller.signal
        });
        if (response.ok) return await readBlobSafely(response, controller);
        return { ok: false, status: response.status, body: await response.json().catch(() => null) };
      } finally {
        if (request.n !== undefined) activeControllers.delete(request.n);
      }
    }
    throw new Error("bad request");
  }

  let bound = false;

  window.addEventListener("message", async (event) => {
    if (event.origin !== PARENT || event.source !== window.parent) return;
    const data = event.data;
    if (!secret || !data || data.source !== "rawframe" || data.secret !== secret) return;
    const port = event.ports && event.ports[0];
    if (!port || bound) return;
    if (!(await trusted) || bound) return;
    bound = true;
    port.onmessage = async (message) => {
      const request = message.data || {};
      if (request.op === "abort") {
        const ctrl = activeControllers.get(request.target);
        if (ctrl) {
          try { ctrl.abort(); } catch (_) {}
          activeControllers.delete(request.target);
        }
        return;
      }
      try {
        port.postMessage({ n: request.n, ...(await serve(request)) });
      } catch (error) {
        port.postMessage({ n: request.n, failed: true, error: String((error && error.name) || error) });
      }
    };
    port.postMessage({ ready: true });
  });
})();

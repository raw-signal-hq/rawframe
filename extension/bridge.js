/*
 * RawFrame — bridge to the desktop app.
 *
 * A hidden frame of the extension's own origin that content.js places on the TikTok upload page.
 * Requests to the RawFrame app (127.0.0.1:8798) are made from here, so they come from the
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

  const APP = "http://127.0.0.1:8798";
  const PARENT = "https://www.tiktok.com";
  const secret = window.location.hash.slice(1);
  const KEY = /^[a-f0-9]{48}$/;
  const KEY_LIFE = 30000;
  const ID = /^[A-Za-z0-9-]{1,64}$/;
  const MODEL = /^[A-Za-z0-9_.-]{1,64}$/;
  const ENCODERS = ["h264_nvenc", "hevc_nvenc", "libx264"];
  const NAME = /^[^\\/:*?"<>|\u0000-\u001f]{1,200}$/; // a plain Windows file name, no path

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
      const response = await fetch(`${APP}/jobs/${request.id}/file`, { cache: "no-store" });
      if (response.ok) return { ok: true, status: response.status, blob: await response.blob() };
      return { ok: false, status: response.status, body: await response.json().catch(() => null) };
    }
    // one clip out of the app's own output folder (the popup's Upload button)
    if (request.op === "clip" && typeof request.name === "string" && NAME.test(request.name)) {
      const response = await fetch(`${APP}/clip?name=${encodeURIComponent(request.name)}`, { method: "POST", cache: "no-store" });
      if (response.ok) return { ok: true, status: response.status, blob: await response.blob() };
      return { ok: false, status: response.status, body: await response.json().catch(() => null) };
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
      try {
        port.postMessage({ n: request.n, ...(await serve(request)) });
      } catch (error) {
        port.postMessage({ n: request.n, failed: true, error: String((error && error.name) || error) });
      }
    };
    port.postMessage({ ready: true });
  });
})();

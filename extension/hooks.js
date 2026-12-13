/*
 * RawFrame — page-world hooks (MAIN world, document_start, TikTok upload page only).
 *
 * Two hooks, both pass-through unless RawFrame is switched on and the tab is on
 * the TikTok upload page:
 *   1. JSON.stringify  — rewrites the post request so the upload is published as-is.
 *   2. URL.createObjectURL — Direct mode only: hands the page a decoy blob so its
 *      in-browser video pipeline never touches the file.
 *
 * State arrives from content.js through window.postMessage. The hooks check themselves:
 * a watchdog puts them back if the page replaces either function, and a "probe" message
 * runs a real post request through the live JSON.stringify and reports what came out.
 */
(() => {
  "use strict";
  if (window.__rawframeHooks) return;
  window.__rawframeHooks = true;

  const SOURCE = "rawframe";
  const UPLOAD_PATH = /^\/(?:tiktokstudio\/upload|creator-center\/upload)(?:\/|$)/;
  const state = { enabled: false, mode: null };

  const onUploadPage = () => UPLOAD_PATH.test(window.location.pathname);
  const armed = () => state.enabled && onUploadPage();

  const tell = (type, extra) => {
    try {
      window.postMessage({ source: SOURCE, from: "page", type, ...extra }, window.location.origin);
    } catch (_) {}
  };

  /* ---- 1. post request rewrite -------------------------------------------------- */

  // `inner` is whatever was in place when the hook went in: the browser's own function, or
  // the page's replacement if the watchdog had to put the hook back on top of one.
  const inner = { stringify: JSON.stringify, createObjectURL: URL.createObjectURL };
  const STRIP_KEYS = ["draft", "canvas_config", "vedit_segment_info"];
  const hasOwn = Object.prototype.hasOwnProperty;
  const PING = Object.freeze({}); // the watchdog's marker value
  const reached = { stringify: false, createObjectURL: false };
  let forced = false; // true only while a self-test payload goes through
  let reinstalls = 0;

  function rewrite(node, seen, stats) {
    if (!node || typeof node !== "object" || seen.has(node)) return;
    seen.add(node);
    for (const key of STRIP_KEYS) {
      if (hasOwn.call(node, key)) {
        delete node[key];
        stats.stripped++;
      }
    }
    if (node.cloud_edit_is_use_video_canvas !== undefined && node.cloud_edit_is_use_video_canvas !== false) {
      node.cloud_edit_is_use_video_canvas = false;
      stats.canvas++;
    }
    if (node.post_type === 2) {
      node.post_type = 3;
      stats.postType++;
    }
    for (const key in node) {
      const value = node[key];
      if (value && typeof value === "object") rewrite(value, seen, stats);
    }
  }

  function stringify(value) {
    if (value === PING) reached.stringify = true;
    else if (value && typeof value === "object" && (forced || armed())) {
      try {
        if (value.single_post_req_list || value.vedit_common_info || value.post_common_info) {
          const stats = { stripped: 0, canvas: 0, postType: 0 };
          rewrite(value, new WeakSet(), stats);
          if (!forced) tell("rewrote", { stats });
        }
      } catch (_) {
        /* never break the page's own serialisation */
      }
    }
    return inner.stringify.apply(this, arguments);
  }

  /* ---- 2. decoy object URL (Direct mode) ---------------------------------------- */

  const PING_BLOB = new Blob([]);
  let decoyUrl = null;

  function createObjectURL(target) {
    if (target === PING_BLOB) {
      reached.createObjectURL = true;
      return "";
    }
    if (state.mode === "direct" && armed()) {
      try {
        if (!decoyUrl) {
          const bytes = new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8]);
          decoyUrl = inner.createObjectURL.call(URL, new Blob([bytes], { type: "application/octet-stream" }));
        }
        return decoyUrl;
      } catch (_) {}
    }
    return inner.createObjectURL.apply(this, arguments);
  }

  JSON.stringify = stringify;
  URL.createObjectURL = createObjectURL;

  /* ---- self-check ---------------------------------------------------------------- */

  /** Is each hook still on the path of a real call? Puts back any that the page removed. */
  function verify() {
    reached.stringify = reached.createObjectURL = false;
    try {
      JSON.stringify(PING);
    } catch (_) {}
    try {
      const made = URL.createObjectURL(PING_BLOB);
      if (made && !reached.createObjectURL) URL.revokeObjectURL(made); // someone else's function made a real one
    } catch (_) {}
    const live = { stringify: reached.stringify, createObjectURL: reached.createObjectURL };
    if (!live.stringify) {
      inner.stringify = JSON.stringify;
      JSON.stringify = stringify;
      reinstalls++;
    }
    if (!live.createObjectURL) {
      inner.createObjectURL = URL.createObjectURL;
      URL.createObjectURL = createObjectURL;
      reinstalls++;
    }
    return live;
  }

  /** Send a real post request through the live JSON.stringify and look at the result. */
  function selfTest() {
    const first = verify(); // puts back anything the page removed…
    const live = verify(); // …and this is the state after that
    const repaired = !first.stringify || !first.createObjectURL;
    let rewriteOk = false;
    forced = true;
    try {
      const out = JSON.parse(
        JSON.stringify({
          post_common_info: { post_type: 2 },
          single_post_req_list: [
            {
              draft: "x",
              vedit_segment_info: {},
              vedit_common_info: { cloud_edit_is_use_video_canvas: true },
              single_post_feature_info: { text: "caption", canvas_config: {} }
            }
          ]
        })
      );
      const post = out.single_post_req_list[0];
      rewriteOk =
        out.post_common_info.post_type === 3 &&
        !("draft" in post) &&
        !("vedit_segment_info" in post) &&
        post.vedit_common_info.cloud_edit_is_use_video_canvas === false &&
        !("canvas_config" in post.single_post_feature_info) &&
        post.single_post_feature_info.text === "caption";
    } catch (_) {
    } finally {
      forced = false;
    }
    return { stringify: live.stringify, objectUrl: live.createObjectURL, rewrite: rewriteOk, repaired, reinstalls, uploadPage: onUploadPage() };
  }

  window.addEventListener("message", (event) => {
    if (event.source !== window) return;
    const data = event.data;
    if (!data || data.source !== SOURCE || data.from !== "extension") return;
    if (data.type === "state") {
      state.enabled = data.enabled === true;
      state.mode = typeof data.mode === "string" ? data.mode : null;
    } else if (data.type === "probe") {
      tell("probe-result", { id: data.id, result: selfTest() });
    }
  });

  // The page may swap either function out after load: look once a second while it matters.
  setInterval(() => {
    if (armed()) verify();
  }, 1000);

  tell("hello");
})();

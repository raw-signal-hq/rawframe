/*
 * RawFrame — the contract: every fact the parts of the extension and the desktop app have to
 * agree on, written down once.
 *
 * Loaded before the scripts that use it: the content script (manifest), the service worker
 * (importScripts), the popup and the bridge frame (a script tag). hooks.js runs in the page's own
 * world and keeps its own copy of the upload-page test, so nothing of this is visible to the page.
 * The app's side of the same facts is service.contract() in app/service.py, and
 * tests/contract.test.mjs holds the two, the manifest and popup.html against each other.
 *
 * Works in the extension (global RawFrameContract) and in Node (module.exports).
 */
(function (root) {
  "use strict";

  const deepFreeze = (value) => {
    if (value && typeof value === "object" && !(value instanceof RegExp)) Object.values(value).forEach(deepFreeze);
    return Object.freeze(value);
  };

  const APP_HOST = "127.0.0.1";
  const APP_PORT = 8798;
  const UPLOAD_ORIGIN = "https://www.tiktok.com";

  const api = deepFreeze({
    /* ---- the desktop app ---- */
    APP_HOST,
    APP_PORT,
    APP: `http://${APP_HOST}:${APP_PORT}`,

    /* ---- the one page RawFrame acts on (the manifest carries the same two patterns) ---- */
    UPLOAD_ORIGIN,
    UPLOAD_MATCH: [`${UPLOAD_ORIGIN}/tiktokstudio/upload*`, `${UPLOAD_ORIGIN}/creator-center/upload*`],
    UPLOAD_URL: /^https:\/\/www\.tiktok\.com\/(?:tiktokstudio\/upload|creator-center\/upload)(?:[/?#]|$)/,
    UPLOAD_PATH: /^\/(?:tiktokstudio\/upload|creator-center\/upload)(?:\/|$)/,
    // where "open the upload page" goes: TikTok's sign-in, which hands on to the upload page
    UPLOAD_ENTRY: "https://www.tiktok.com/login/qrcode?redirect_url=https%3A%2F%2Fwww.tiktok.com%2Ftiktokstudio%2Fupload",

    /* ---- render options (the app offers the same: GET /options) ---- */
    ENCODERS: ["h264_nvenc", "hevc_nvenc", "av1_nvenc", "h264_amf", "hevc_amf", "h264_qsv", "hevc_qsv", "libx264"],
    ENCODER_LABEL: {
      h264_nvenc: "H.264", hevc_nvenc: "H.265", av1_nvenc: "AV1",
      h264_amf: "H.264 AMF", hevc_amf: "H.265 AMF",
      h264_qsv: "H.264 QSV", hevc_qsv: "H.265 QSV",
      libx264: "CPU"
    },
    CQ: { min: 14, max: 28, default: 19 },
    FPS: [60, 120],

    /* ---- everything kept in chrome.storage.local, with its value before the user changes it ---- */
    SETTINGS: {
      enabled: true,
      mode: "patch", // what content.js runs: "patch" | "gpu" | "direct"
      baseMode: "patch", // the app's target kept under Direct: "patch" | "gpu"
      gpuFps: 120, // 120 | 60
      gpuModel: "", // "" = the app's default RIFE model
      gpuEncoder: "h264_nvenc",
      gpuCq: 19, // CQ.min (best) .. CQ.max (smallest)
      gpuCoreMedia: false,
      gpuEnhance: false,
      gpuUpscale: false,
      gpuLook: "none",
      optionsAt: 0, // when a shared option was last changed in the extension, ms since 1970
      gpuFallback: true,
      badge: true,
      badgeMin: false,
      statsUser: ""
    },

    /* ---- what may travel in a request to the app ---- */
    JOB_ID: /^[A-Za-z0-9-]{1,64}$/, // the app itself also takes "_"
    MODEL: /^[A-Za-z0-9_.-]{1,64}$/,
    FILE_NAME: /^[^\\/:*?"<>|\u0000-\u001f]{1,200}$/, // a plain Windows file name, no path
    BRIDGE_KEY: /^[a-f0-9]{48}$/,
    BRIDGE_KEY_LIFE: 30000, // ms a registered key may wait for its frame

    /* ---- messages inside the extension ---- */
    MESSAGES: {
      sdkSync: "rf:sdkSync",
      bridgeKey: "rf:bridgeKey",
      tabState: "rf:tabState",
      ensure: "rf:ensure",
      syncOptions: "rf:syncOptions",
      activeUser: "rf:activeUser",
      profileStats: "rf:profileStats",
      videoInfo: "rf:videoInfo",
      hdVideo: "rf:hdVideo",
      download: "rf:download",
      selftest: "rf:selftest",
      uploadClip: "rf:uploadClip",
      ping: "rf:ping"
    },

    /* ---- what the app answers with ---- */
    STAGES: ["queued", "upload", "extract", "interpolate", "encode", "verify", "patch", "done", "error"],
    ERRORS: ["BAD_REQUEST", "CANCELLED", "ENHANCE_FAILED", "FORBIDDEN", "INVALID_VIDEO", "METHOD_NOT_ALLOWED",
      "NO_SPACE", "NOT_FOUND", "NOT_READY", "UNKNOWN_JOB", "VERIFY_FAILED"]
  });

  if (typeof module === "object" && module.exports) module.exports = api;
  else root.RawFrameContract = api;
})(typeof globalThis !== "undefined" ? globalThis : this);

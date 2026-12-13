// Test-only stand-in for the chrome.* APIs so the popup and content script can run in a normal tab.
// Not part of the extension. Behaviour is picked with the page's query string:
//   ?tab=upload | sent | broken | stale | feed | other     what the "active tab" looks like to the popup
(() => {
  const KEY = "rf-shim-storage";
  const params = new URLSearchParams(location.search);
  const read = () => JSON.parse(localStorage.getItem(KEY) || "{}");
  const changeListeners = [];
  const messageListeners = [];
  const calls = (window.__shimCalls = []);

  const emit = (changes) => changeListeners.forEach((fn) => fn(changes, "local"));
  window.addEventListener("storage", (event) => {
    if (event.key !== KEY) return;
    const before = JSON.parse(event.oldValue || "{}");
    const after = JSON.parse(event.newValue || "{}");
    const changes = {};
    for (const k of new Set([...Object.keys(before), ...Object.keys(after)])) {
      if (JSON.stringify(before[k]) !== JSON.stringify(after[k])) changes[k] = { oldValue: before[k], newValue: after[k] };
    }
    emit(changes);
  });

  const mock = {
    "rf:videoInfo": () => ({
      ok: true, cover: "", title: "A sample caption for the downloader card #test", author: "sample.creator",
      playUrl: "https://example.com/v.mp4", musicUrl: "https://example.com/a.mp3", views: 1284000, likes: 90400
    }),
    "rf:hdVideo": () => ({ ok: true, playUrl: "https://example.com/hd.mp4" }),
    "rf:download": () => ({ ok: true, id: 1 }),
    "rf:activeUser": () => ({ ok: true, username: "sample.creator" }),
    "rf:profileStats": (m) => (m.username === "private.account" ? { ok: false, error: "ACCOUNT_UNREADABLE", username: m.username } : {
      ok: true, username: m.username,
      videos: Array.from({ length: 12 }, (_, i) => ({
        title: `Sample video number ${i + 1} with a long caption that should truncate`, cover: "",
        views: 5000 + i * 37100, likes: 300 + i * 2100, comments: 20 + i * 40, shares: 5 + i * 25,
        create_time: 1796900000 + i * 5400
      }))
    })
  };

  window.chrome = {
    runtime: {
      id: "shim",
      lastError: null,
      onMessage: { addListener: (fn) => messageListeners.push(fn) },
      sendMessage: (message, callback) => {
        calls.push(message);
        const handler = mock[message.type];
        setTimeout(() => callback && callback(handler ? handler(message) : { ok: false }), 150);
      }
    },
    storage: {
      local: {
        get: (defaults, callback) => setTimeout(() => callback({ ...defaults, ...read() }), 0),
        set: (patch) => {
          const before = read();
          localStorage.setItem(KEY, JSON.stringify({ ...before, ...patch }));
          const changes = {};
          for (const k of Object.keys(patch)) changes[k] = { oldValue: before[k], newValue: patch[k] };
          emit(changes);
        }
      },
      onChanged: { addListener: (fn) => changeListeners.push(fn) }
    },
    tabs: {
      query: async () => {
        const kind = params.get("tab") || "upload";
        const url = { other: "https://example.com/", feed: "https://www.tiktok.com/foryou" }[kind] || "https://www.tiktok.com/tiktokstudio/upload";
        return [{ id: 1, url }];
      },
      sendMessage: async (_id, message) => {
        if (params.get("tab") === "stale") throw new Error("no receiver");
        const last = params.get("tab") === "sent"
          ? { title: "Enhanced video accepted", name: "clip.mp4", facts: "120 fps · 1664×936 · H.264", tone: "ok", posted: false }
          : null;
        const good = params.get("tab") !== "broken";
        const inject = { ok: good, hooks: good, rewrite: good, input: true, repaired: false };
        return { ok: true, uploadPage: true, hooksReady: good, rewrites: 0, busy: false, inject, route: "bridge", last };
      },
      reload: () => calls.push({ type: "tabs.reload" }),
      create: (options) => calls.push({ type: "tabs.create", ...options })
    }
  };
})();

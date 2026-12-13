// The "site" side of the stand-in page: what a page like TikTok's would see and do.
// No RawFrame code here — the real extension is loaded into the browser by tests/e2e.mjs.
(() => {
  window.__site = { changes: [], selected: "0", clicksOnBlocked: 0, uploading: false, uploads: 0 };
  const log = (line) => (document.getElementById("log").textContent += line + "\n");

  // like a framework root: listens high up, capture phase
  document.body.addEventListener(
    "change",
    (event) => {
      if (event.target.id !== "file") return;
      const files = Array.from(event.target.files);
      window.__site.changes.push(files);
      log("site received: " + files.map((f) => `${f.name} (${f.size} bytes)`).join(", "));
      if (files.length) upload(files[0]);
    },
    true
  );

  // like TikTok: once it has the file, the select card is swapped for an upload bar that runs to 100 %
  const input = document.getElementById("file");
  const card = document.querySelector('[data-e2e="select_video_container"]');
  function upload(file) {
    window.__site.uploading = true;
    setTimeout(() => {
      card.remove();
      document.getElementById("upname").textContent = file.name;
      document.getElementById("uppct").textContent = "0%";
      document.getElementById("uploading").hidden = false;
      let percent = 0;
      const timer = setInterval(() => {
        percent = Math.min(100, percent + 4);
        document.getElementById("uppct").textContent = percent + "%";
        if (percent < 100) return;
        clearInterval(timer);
        setTimeout(() => {
          document.getElementById("uploading").hidden = true;
          document.getElementById("slot").appendChild(card);
          window.__site.uploading = false;
          window.__site.uploads++;
        }, 900);
      }, 100);
    }, 120);
  }
  window.__idle = async (timeoutMs) => {
    const end = Date.now() + timeoutMs;
    while (window.__site.uploading && Date.now() < end) await new Promise((r) => setTimeout(r, 100));
    return !window.__site.uploading;
  };

  const combo = document.getElementById("combo");
  const list = document.getElementById("list");
  combo.addEventListener("click", () => {
    const open = combo.getAttribute("aria-expanded") !== "true";
    combo.setAttribute("aria-expanded", String(open));
    list.hidden = !open;
  });
  list.addEventListener("click", (event) => {
    const option = event.target.closest('[role="option"]');
    if (!option) return;
    if (option.dataset.value !== "1") window.__site.clicksOnBlocked++;
    window.__site.selected = option.dataset.value;
    for (const each of list.querySelectorAll('[role="option"]')) each.setAttribute("aria-selected", String(each === option));
    combo.setAttribute("aria-expanded", "false");
    list.hidden = true;
  });

  const hex = async (blob) =>
    Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer())))
      .map((b) => b.toString(16).padStart(2, "0"))
      .join("");

  // act like a user picking a file
  window.__pick = async (url, name) => {
    await window.__idle(10000);
    const blob = await (await fetch(url)).blob();
    const file = new File([blob], name, { type: "video/mp4" });
    const transfer = new DataTransfer();
    transfer.items.add(file);
    input.files = transfer.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
    return file.size;
  };
  // wait for the next file to reach the site, and describe it
  window.__received = async (after, timeoutMs) => {
    const end = Date.now() + timeoutMs;
    while (window.__site.changes.length <= after && Date.now() < end) await new Promise((r) => setTimeout(r, 200));
    const files = window.__site.changes[after];
    if (!files) return null;
    return { name: files[0].name, size: files[0].size, sha256: await hex(files[0]) };
  };
  // what the page does when the user posts
  window.__post = () =>
    JSON.parse(
      JSON.stringify({
        post_common_info: { post_type: 2 },
        single_post_req_list: [
          { draft: "x", vedit_common_info: { cloud_edit_is_use_video_canvas: true }, single_post_feature_info: { text: "hello", canvas_config: {} } }
        ]
      })
    );
})();

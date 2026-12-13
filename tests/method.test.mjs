// RawFrame method tests: node tests/method.test.mjs
// Checks the new MP4 patch and page hooks against the behaviour of the previous build
// (custom/inject.js), on real ffmpeg-made files and synthetic edge cases.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = dirname(fileURLToPath(import.meta.url));
const ext = join(here, "..", "extension");
const app = join(here, "..", "app");
const require = createRequire(import.meta.url);
const mp4 = require(join(ext, "mp4.js"));

let passed = 0;
let failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
};

/* ---- the previous build's patch, verbatim logic (custom/inject.js applyTkhdPatch) ---- */
function findBytes(e, t, n = 0) {
  for (let a = n; a <= e.length - t.length; a++) {
    let ok = true;
    for (let o = 0; o < t.length; o++) if (e[a + o] !== t[o]) { ok = false; break; }
    if (ok) return a;
  }
  return -1;
}
function legacyPatch(buffer) {
  const t = new Uint8Array(buffer), n = new DataView(buffer);
  const a = [109, 111, 111, 118], o = [116, 114, 97, 107], i = [104, 100, 108, 114], r = [118, 105, 100, 101], s = [116, 107, 104, 100];
  const l = findBytes(t, a);
  if (l === -1) return null;
  let c = l;
  while (true) {
    const a2 = findBytes(t, o, c);
    if (a2 === -1) break;
    let l2 = findBytes(t, o, a2 + 4);
    if (l2 === -1) l2 = t.length;
    const d = findBytes(t, i, a2);
    if (d !== -1 && d < l2) {
      if (t[d + 12] === r[0] && t[d + 13] === r[1] && t[d + 14] === r[2] && t[d + 15] === r[3]) {
        const o2 = findBytes(t, s, a2);
        if (o2 !== -1 && o2 < l2) {
          if (t[o2 + 4] === 0) { n.setUint32(o2 + 48, 1, false); return buffer; }
        }
        break;
      }
    }
    c = a2 + 4;
  }
  return null;
}

const sameBytes = (a, b) => a.length === b.length && Buffer.compare(Buffer.from(a), Buffer.from(b)) === 0;
const diffOffsets = (a, b) => { const out = []; for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) out.push(i); return out; };

/* ---- real files ---------------------------------------------------------------- */
const dir = mkdtempSync(join(tmpdir(), "rawframe-test-"));
const ff = (args) => execFileSync("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", ...args]);
const src = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=60:duration=1", "-f", "lavfi", "-i", "sine=frequency=440:duration=1"];
const enc = ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"];
const files = {
  "faststart.mp4": [...src, ...enc, "-movflags", "+faststart"],
  "moov-at-end.mp4": [...src, ...enc],
  "audio-first.mp4": [...src, "-map", "1:a", "-map", "0:v", ...enc],
  "quicktime.mov": [...src, ...enc],
  "video-only.mp4": ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=120:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p"]
};

try {
  for (const [name, args] of Object.entries(files)) {
    const path = join(dir, name);
    ff([...args, path]);
    const original = readFileSync(path);

    const legacyBuf = original.buffer.slice(original.byteOffset, original.byteOffset + original.byteLength);
    const legacy = legacyPatch(legacyBuf);
    const result = await mp4.patchBlob(new Blob([original], { type: "video/mp4" }));
    const patched = new Uint8Array(await result.blob.arrayBuffer());

    check(`${name}: patched`, result.status === "patched", `status=${result.status} tkhd v${result.version}`);
    check(`${name}: same bytes as the previous build's patch`, legacy !== null && sameBytes(patched, new Uint8Array(legacy)));
    const changed = diffOffsets(original, patched);
    check(`${name}: exactly one byte differs (…00 -> …01)`, changed.length === 1 && patched[changed[0]] === 1 && changed[0] === result.offset + 3,
      `changed=${changed}`);

    const again = await mp4.patchBlob(new Blob([patched]));
    check(`${name}: second pass reports already patched`, again.status === "already");
    // no double patch: a patched file handed in again comes back as the very same object, byte for byte
    const patchedFile = new File([patched], name, { type: "video/mp4" });
    const twice = await mp4.patchFile(patchedFile);
    const thrice = await mp4.patchFile(twice.file);
    check(`${name}: patched again and again, it stays the same file (no double patch)`,
      twice.status === "already" && thrice.status === "already" && twice.file === patchedFile && thrice.file === patchedFile &&
        sameBytes(new Uint8Array(await thrice.file.arrayBuffer()), patched));

    const outPath = join(dir, "patched-" + name);
    writeFileSync(outPath, patched);
    const probe = (p) => execFileSync("ffprobe", ["-v", "error", "-select_streams", "v:0", "-show_entries",
      "stream=r_frame_rate,nb_frames,width,height", "-of", "csv=p=0", p]).toString().trim();
    check(`${name}: still a valid video with the same stream`, probe(path) === probe(outPath), probe(outPath));

    // the desktop engine's patch must land on the same byte
    const pyPath = join(dir, "py-" + name);
    writeFileSync(pyPath, original);
    const py = execFileSync("python", ["-c",
      "import sys;sys.path.insert(0,sys.argv[1]);import service;print(service.patch_tkhd(sys.argv[2]))", app, pyPath]).toString().trim();
    check(`${name}: desktop engine writes the identical file`, py === "True" && sameBytes(readFileSync(pyPath), patched));

    // inspect() must read the same facts ffprobe reads, and see the patch only after patching
    const facts = JSON.parse(execFileSync("ffprobe", ["-v", "error", "-show_entries",
      "stream=codec_type,codec_name,width,height,nb_frames,avg_frame_rate", "-of", "json", path]).toString()).streams;
    const video = facts.find((s) => s.codec_type === "video");
    const [num, den] = video.avg_frame_rate.split("/").map(Number);
    const seenBefore = await mp4.inspect(new Blob([original]));
    const seenAfter = await mp4.inspect(new Blob([patched]));
    check(`${name}: inspect reads fps, frames, size, codec, audio like ffprobe`,
      seenBefore.status === "ok" && Math.abs(seenBefore.fps - num / den) < 0.01 && seenBefore.frames === Number(video.nb_frames) &&
      seenBefore.width === video.width && seenBefore.height === video.height && seenBefore.codec === "H.264" &&
      seenBefore.audio === facts.some((s) => s.codec_type === "audio"),
      `${seenBefore.fps} fps, ${seenBefore.frames} frames, ${seenBefore.width}x${seenBefore.height}, ${seenBefore.codec}, audio=${seenBefore.audio}`);
    check(`${name}: inspect sees the patch only after patching`, seenBefore.patched === false && seenAfter.patched === true);
  }

  // files the RawFrame app really rendered (left by tests/quality_test.py), if they are there
  for (const [name, fps] of [["app60.mp4", 60], ["app120.mp4", 120]]) {
    let bytes;
    try { bytes = readFileSync(join(here, "tmp", name)); } catch (_) { console.log(`SKIP  ${name}: run tests/quality_test.py first`); continue; }
    const seen = await mp4.inspect(new Blob([bytes]));
    check(`${name} (app output): recognised as already enhanced`, seen.status === "ok" && seen.patched && Math.abs(seen.fps - fps) < 0.01,
      `${seen.fps} fps, ${seen.width}x${seen.height}, ${seen.codec}, patched=${seen.patched}`);
    const again = await mp4.patchFile(new File([bytes], name, { type: "video/mp4" }));
    check(`${name} (app output): passes through untouched`, again.status === "already" && again.file.size === bytes.length &&
      sameBytes(new Uint8Array(await again.file.arrayBuffer()), bytes));
  }
  const webmSeen = await mp4.inspect(new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12])]));
  check("inspect: a non-MP4 is reported as such", webmSeen.status === "not-mp4");

  // not an MP4
  const webm = join(dir, "clip.webm");
  ff(["-f", "lavfi", "-i", "testsrc2=size=160x120:rate=30:duration=1", "-c:v", "libvpx", "-b:v", "200k", webm]);
  const webmBytes = readFileSync(webm);
  const webmResult = await mp4.patchBlob(new Blob([webmBytes]));
  check("webm: left untouched", webmResult.status === "not-mp4" && sameBytes(new Uint8Array(await webmResult.blob.arrayBuffer()), webmBytes));

  /* ---- synthetic boxes -------------------------------------------------------- */
  const box = (type, ...parts) => {
    const body = Buffer.concat(parts.map((p) => Buffer.from(p)));
    const head = Buffer.alloc(8);
    head.writeUInt32BE(8 + body.length, 0);
    head.write(type, 4, "latin1");
    return Buffer.concat([head, body]);
  };
  const hdlr = (kind) => box("hdlr", Buffer.alloc(8), Buffer.from(kind, "latin1"), Buffer.alloc(13));
  const tkhd = (version) => {
    const body = Buffer.alloc(version === 1 ? 96 : 84);
    body[0] = version;
    const matrix = 4 + (version === 1 ? 32 : 20) + 16;
    body.writeUInt32BE(0x00010000, matrix);
    body.writeUInt32BE(0x00010000, matrix + 16);
    body.writeUInt32BE(0x40000000, matrix + 32);
    return box("tkhd", body);
  };
  const trak = (kind, version) => box("trak", tkhd(version), box("mdia", box("mdhd", Buffer.alloc(24)), hdlr(kind)));
  const ftyp = box("ftyp", Buffer.from("isom"), Buffer.alloc(4), Buffer.from("isomiso2"));

  for (const version of [0, 1]) {
    // a "trak"/"moov" decoy inside mdat must not confuse the walk
    const mdat = box("mdat", Buffer.from("xxmoovxxtrakxxhdlrxxxxxxxxvidexxtkhd"), Buffer.alloc(64));
    const moov = box("moov", box("mvhd", Buffer.alloc(100)), trak("soun", version), trak("vide", version));
    const file = Buffer.concat([ftyp, mdat, moov]);
    const result = await mp4.patchBlob(new Blob([file]));
    const out = new Uint8Array(await result.blob.arrayBuffer());
    const changed = diffOffsets(file, out);
    // expected: second trak's tkhd, box offset 52 (v0) or 64 (v1), last byte of the word
    const moovStart = ftyp.length + mdat.length;
    const secondTrak = moovStart + 8 + 108 + trak("soun", version).length;
    const expected = secondTrak + 8 + (version === 1 ? 64 : 52) + 3;
    check(`synthetic tkhd v${version}: video track patched at box offset ${version === 1 ? 64 : 52}`,
      result.status === "patched" && changed.length === 1 && changed[0] === expected, `changed=${changed} expected=${expected}`);
  }

  {
    // 64-bit box size on mdat
    const payload = Buffer.alloc(32);
    const big = Buffer.alloc(16);
    big.writeUInt32BE(1, 0); big.write("mdat", 4, "latin1"); big.writeUInt32BE(0, 8); big.writeUInt32BE(16 + payload.length, 12);
    const file = Buffer.concat([ftyp, big, payload, box("moov", trak("vide", 0))]);
    const result = await mp4.patchBlob(new Blob([file]));
    check("64-bit mdat size: moov still found", result.status === "patched");
  }
  {
    const file = Buffer.concat([ftyp, box("moov", trak("soun", 0))]);
    const result = await mp4.patchBlob(new Blob([file]));
    check("audio-only file: reported, not patched", result.status === "no-video-track");
  }
  {
    const result = await mp4.patchBlob(new Blob([Buffer.alloc(0)]));
    check("empty file: handled", result.status === "not-mp4");
  }
  {
    const f = new File([Buffer.concat([ftyp, box("moov", trak("vide", 0))])], "My Clip.mp4", { type: "video/mp4", lastModified: 1234 });
    const result = await mp4.patchFile(f);
    check("patchFile keeps name, type and date", result.file.name === "My Clip.mp4" && result.file.type === "video/mp4" && result.file.lastModified === 1234 && result.file.size === f.size);
  }
} finally {
  rmSync(dir, { recursive: true, force: true });
}

/* ---- page hooks ---------------------------------------------------------------- */
{
  const listeners = [];
  const posted = [];
  const fakeWindow = {
    location: { pathname: "/tiktokstudio/upload", origin: "https://www.tiktok.com" },
    addEventListener: (type, fn) => type === "message" && listeners.push(fn),
    postMessage: (data) => posted.push(data)
  };
  globalThis.window = fakeWindow;
  const nativeStringify = JSON.stringify;
  const nativeCreate = URL.createObjectURL;
  require(join(ext, "hooks.js"));
  const setState = (enabled, mode) =>
    listeners.forEach((fn) => fn({ source: fakeWindow, data: { source: "rawframe", from: "extension", type: "state", enabled, mode } }));

  // the previous build's rewrite, for comparison
  const legacyRewrite = (n) => {
    const walk = (node) => {
      if (!node || typeof node !== "object") return;
      ["draft", "canvas_config", "vedit_segment_info"].forEach((k) => { if (node.hasOwnProperty(k)) delete node[k]; });
      if (node.cloud_edit_is_use_video_canvas !== undefined && node.cloud_edit_is_use_video_canvas !== false) node.cloud_edit_is_use_video_canvas = false;
      if (node.post_type === 2) node.post_type = 3;
      for (const k in node) if (node[k] && typeof node[k] === "object") walk(node[k]);
    };
    if (n.single_post_req_list || n.vedit_common_info || n.post_common_info) walk(n);
    return nativeStringify(n);
  };
  const payload = () => ({
    post_common_info: { creation_id: "abc", post_type: 2 },
    single_post_req_list: [{
      batch_index: 0,
      video_id: "v123",
      draft: "{...}",
      vedit_common_info: { draft: "x", cloud_edit_is_use_video_canvas: true, vedit_segment_info: [{ a: 1 }] },
      single_post_feature_info: { text: "caption #tag", canvas_config: { w: 1080 }, post_type: 2, nested: [{ post_type: 2 }] }
    }]
  });

  check("hooks: announce themselves to the content script", posted.some((m) => m.type === "hello" && m.from === "page"));

  setState(false, "patch");
  check("hooks off: post request untouched", JSON.stringify(payload()) === nativeStringify(payload()));

  setState(true, "patch");
  const out = JSON.stringify(payload());
  const parsed = JSON.parse(out);
  check("hooks on: identical output to the previous build's rewrite", out === legacyRewrite(payload()));
  check("hooks on: post_type 2 -> 3 everywhere", parsed.post_common_info.post_type === 3 &&
    parsed.single_post_req_list[0].single_post_feature_info.post_type === 3 &&
    parsed.single_post_req_list[0].single_post_feature_info.nested[0].post_type === 3);
  check("hooks on: draft / canvas_config / vedit_segment_info removed", !/draft|canvas_config|vedit_segment_info/.test(out));
  check("hooks on: cloud_edit_is_use_video_canvas forced false", parsed.single_post_req_list[0].vedit_common_info.cloud_edit_is_use_video_canvas === false);
  check("hooks on: caption left exactly as typed", parsed.single_post_req_list[0].single_post_feature_info.text === "caption #tag");
  check("hooks on: reports the rewrite", posted.some((m) => m.type === "rewrote" && m.stats.postType === 3));

  const other = { post_type: 2, draft: "keep me" };
  check("hooks on: unrelated JSON untouched", JSON.stringify(other) === nativeStringify(other));
  check("hooks on: indent/replacer arguments still work", JSON.stringify({ a: [1, 2] }, null, 2) === nativeStringify({ a: [1, 2] }, null, 2));
  const loop = { post_common_info: { post_type: 2 } };
  loop.self = loop;
  let threw = false;
  try { JSON.stringify(loop); } catch (e) { threw = e instanceof TypeError; }
  check("hooks on: circular object fails the normal way, no hang", threw);

  // scope: the upload page and nothing else
  const rewrites = (path) => {
    fakeWindow.location.pathname = path;
    return JSON.stringify(payload()) !== nativeStringify(payload());
  };
  const ON = ["/tiktokstudio/upload", "/tiktokstudio/upload/", "/creator-center/upload"];
  const OFF = ["/", "/upload", "/upload/", "/foryou", "/tiktokstudio", "/tiktokstudio/content", "/tiktokstudio/uploads", "/creator-center",
    "/creator-center/analytics", "/@upload", "/@user/video/123", "/uploader", "/tag/upload", "/en/upload-tips"];
  for (const path of ON) check(`scope: active on ${path}`, rewrites(path));
  for (const path of OFF) check(`scope: does nothing on ${path}`, !rewrites(path));

  // the lock is the same everywhere: manifest, hooks, content script, background, popup
  const manifest = JSON.parse(readFileSync(join(ext, "manifest.json"), "utf8"));
  const STRICT = ["https://www.tiktok.com/tiktokstudio/upload*", "https://www.tiktok.com/creator-center/upload*"];
  check("lock: the manifest loads scripts on the upload page only",
    manifest.content_scripts.length === 2 && manifest.content_scripts.every((entry) => JSON.stringify(entry.matches) === JSON.stringify(STRICT)),
    JSON.stringify(manifest.content_scripts.map((entry) => entry.matches)));
  check("lock: the toolbar icon is the muted one unless a tab says otherwise",
    Object.values(manifest.action.default_icon).every((icon) => /^icons\/muted\d+\.png$/.test(icon)));
  // a script either writes the test out itself (hooks.js, in the page's world) or takes it from contract.js
  const contract = require(join(ext, "contract.js"));
  const lockOf = (file, name) => {
    const source = readFileSync(join(ext, file), "utf8");
    const found = new RegExp(`const ${name} = (/.+/);`).exec(source);
    if (found) return new RegExp(found[1].slice(1, -1));
    const taken = new RegExp(`const ${name} = C\\.(\\w+);`).exec(source);
    return taken && contract[taken[1]] instanceof RegExp ? contract[taken[1]] : null;
  };
  const byPath = [["hooks.js", "UPLOAD_PATH"], ["content.js", "UPLOAD_PATH"]];
  const byUrl = [["background.js", "UPLOAD_TAB"], ["popup.js", "UPLOAD_PAGE"]];
  for (const [file, name] of [...byPath, ...byUrl]) {
    const test = lockOf(file, name);
    const url = byUrl.some(([each]) => each === file);
    const at = (path) => Boolean(test) && test.test(url ? "https://www.tiktok.com" + path : path);
    check(`lock: ${file} agrees with the manifest`, ON.every(at) && !OFF.some(at) && (!url || (at("/tiktokstudio/upload?from=x") &&
      !test.test("https://example.com/tiktokstudio/upload") && !test.test("https://m.tiktok.com/tiktokstudio/upload"))), String(test));
  }
  fakeWindow.location.pathname = "/tiktokstudio/upload";

  // self-test: a probe runs a real post request through the live JSON.stringify
  const probe = (id) => {
    listeners.forEach((fn) => fn({ source: fakeWindow, data: { source: "rawframe", from: "extension", type: "probe", id } }));
    return posted.find((m) => m.type === "probe-result" && m.id === id).result;
  };
  const before = posted.filter((m) => m.type === "rewrote").length;
  const first = probe("p1");
  check("self-test: hooks live and the post rewrite passes", first.stringify && first.objectUrl && first.rewrite && !first.repaired);
  check("self-test: does not count as a real post request", posted.filter((m) => m.type === "rewrote").length === before);
  setState(false, "patch");
  check("self-test: passes while RawFrame is switched off too", probe("p2").rewrite && JSON.stringify(payload()) === nativeStringify(payload()));
  setState(true, "patch");

  // watchdog: the page throws both hooks away, the next check puts them back
  const hooked = JSON.stringify;
  JSON.stringify = nativeStringify;
  URL.createObjectURL = nativeCreate;
  const healed = probe("p3");
  check("watchdog: notices removed hooks and puts them back", healed.repaired && healed.stringify && healed.objectUrl && healed.rewrite && JSON.stringify === hooked);
  check("watchdog: post requests are rewritten again", JSON.parse(JSON.stringify(payload())).post_common_info.post_type === 3);
  // the page wraps the hook with its own function: the hook is still on the path, nothing is replaced
  const pageWrapper = function (...args) { return hooked.apply(this, args); };
  JSON.stringify = pageWrapper;
  const wrapped = probe("p4");
  check("watchdog: leaves a page wrapper around the hook alone", !wrapped.repaired && wrapped.rewrite && JSON.stringify === pageWrapper);
  JSON.stringify = hooked;

  const a = new Blob(["aaaa"]), b = new Blob(["bbbb"]);
  const realA = URL.createObjectURL(a), realB = URL.createObjectURL(b);
  check("Patch mode: object URLs are the real ones", realA !== realB && realA.startsWith("blob:"));
  setState(true, "direct");
  const decoyA = URL.createObjectURL(a), decoyB = URL.createObjectURL(b);
  check("Direct mode: every object URL is the one decoy", decoyA === decoyB && decoyA !== realA);
  const decoyBytes = new Uint8Array(await (await import("node:buffer")).resolveObjectURL(decoyA).arrayBuffer());
  check("Direct mode: decoy is the 8-byte blob 01..08", sameBytes(decoyBytes, new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8])));
  setState(false, "direct");
  check("Direct mode off: real URLs again", URL.createObjectURL(a) !== decoyA);

  JSON.stringify = nativeStringify;
  URL.createObjectURL = nativeCreate;
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);

// The patch proves itself before a patched file is handed on (extension side, extension/mp4.js):
// same size, the four bytes read back as 1, every other byte equal to the original.
//
//   node tests/patch_proof.test.mjs
//
// Real ffmpeg-made files, one large made-up file (so the comparison crosses its chunk borders), and
// copies damaged on purpose. No browser, no port, no internet.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = dirname(fileURLToPath(import.meta.url));
const ext = join(here, "..", "extension");
const mp4 = createRequire(import.meta.url)(join(ext, "mp4.js"));

let passed = 0;
let failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
};
const prove = (...args) => (typeof mp4.prove === "function" ? mp4.prove(...args) : Promise.resolve({ ok: null, reason: "mp4.js has no prove()" }));
const bytesOf = async (blob) => new Uint8Array(await blob.arrayBuffer());
const MB = 1024 * 1024;

const dir = mkdtempSync(join(tmpdir(), "rawframe-proof-"));
try {
  const ff = (args) => execFileSync("ffmpeg", ["-hide_banner", "-loglevel", "error", "-y", ...args]);
  const source = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"];
  ff([...source, "-movflags", "+faststart", join(dir, "faststart.mp4")]);
  ff([...source, join(dir, "moov-at-end.mp4")]);
  ff([...source, join(dir, "clip.mov")]);

  /* ---- real files ------------------------------------------------------------------------- */
  for (const name of ["faststart.mp4", "moov-at-end.mp4", "clip.mov"]) {
    const original = new Blob([readFileSync(join(dir, name))], { type: "video/mp4" });
    const result = await mp4.patchBlob(original);
    const proof = await prove(original, result.blob, result.offset);
    check(`${name}: a patched file is proven (size, four bytes, everything else)`, result.status === "patched" && proof.ok === true, JSON.stringify(proof));
  }

  /* ---- one large file, damaged on purpose --------------------------------------------------- */
  // the faststart clip followed by a 9 MB "free" box full of changing bytes: a valid file, larger than two comparison chunks
  const clip = readFileSync(join(dir, "faststart.mp4"));
  const filler = Buffer.alloc(9 * MB + 123);
  for (let i = 0; i < filler.length; i++) filler[i] = (i * 31 + (i >>> 8)) & 255;
  filler.writeUInt32BE(filler.length, 0);
  filler.write("free", 4, "latin1");
  const large = new Blob([clip, filler], { type: "video/mp4" });
  const done = await mp4.patchBlob(large);
  const good = await bytesOf(done.blob);
  const at = done.offset;
  check("large file: patched and proven", done.status === "patched" && (await prove(large, done.blob, at)).ok === true, `status=${done.status} offset=${at} size=${large.size}`);

  const flip = (position) => { const copy = good.slice(); copy[position] ^= 0x40; return new Blob([copy]); };
  const damaged = {
    "the very first byte": [flip(0), 0],
    "the byte just before the patch": [flip(at - 1), at - 1],
    "the byte just after the patch": [flip(at + 4), at + 4],
    "the last byte of the file": [flip(good.length - 1), good.length - 1],
    "the last byte of the first comparison chunk": [flip(4 * MB - 1), 4 * MB - 1],
    "the first byte of the second chunk": [flip(4 * MB), 4 * MB],
    "the first byte of the third chunk": [flip(8 * MB), 8 * MB]
  };
  for (const [what, [blob, position]] of Object.entries(damaged)) {
    const proof = await prove(large, blob, at);
    check(`large file: a change in ${what} is found, with its position`, proof.ok === false && proof.reason === "bytes" && proof.at === position, JSON.stringify(proof));
  }
  let proof = await prove(large, flip(at + 3), at); // 00 00 00 01 -> 00 00 00 41
  check("large file: patch bytes that are not 00 00 00 01 are refused", proof.ok === false && proof.reason === "value", JSON.stringify(proof));
  proof = await prove(large, large, at);
  check("large file: a file that was never patched is refused", proof.ok === false && proof.reason === "value", JSON.stringify(proof));
  proof = await prove(large, new Blob([good.slice(0, good.length - 1)]), at);
  check("large file: one byte short is refused", proof.ok === false && proof.reason === "size", JSON.stringify(proof));
  proof = await prove(large, new Blob([good, new Uint8Array(1)]), at);
  check("large file: one byte long is refused", proof.ok === false && proof.reason === "size", JSON.stringify(proof));
  proof = await prove(large, done.blob, at + 4);
  check("large file: the right bytes in the wrong place are refused", proof.ok === false, JSON.stringify(proof));
  const odd = [];
  for (const wrong of [undefined, -1, 1.5, good.length - 2, "12"]) odd.push([String(wrong), (await prove(large, done.blob, wrong)).ok]);
  check("large file: a position that cannot be one is refused, not followed", odd.every(([, ok]) => ok === false), JSON.stringify(odd));
  proof = await prove(done.blob, done.blob, at);
  check("large file: an original that already carried the patch is proven against itself", proof.ok === true, JSON.stringify(proof));

  // never held whole: the largest single read while proving
  const realRead = Blob.prototype.arrayBuffer;
  let largest = 0;
  let reads = 0;
  Blob.prototype.arrayBuffer = function () { largest = Math.max(largest, this.size); reads++; return realRead.call(this); };
  proof = await prove(large, done.blob, at);
  Blob.prototype.arrayBuffer = realRead;
  check("large file: it is compared in pieces, never read whole", proof.ok === true && reads >= 6 && largest <= 4 * MB && largest < large.size / 2,
    `largest read ${largest} of ${large.size} bytes, ${reads} reads`);

  /* ---- patchBlob does the proving itself ------------------------------------------------------ */
  // A file whose bytes are not the same when read again (it was changed on disk, or the browser's
  // Blob went wrong). After the patched file is put together, one far byte reads differently.
  const all = await bytesOf(large);
  class Shifty extends Blob {
    constructor(mode) { super([all], { type: "video/mp4" }); this.mode = mode; this.armed = false; }
    slice(start, end, type) {
      const piece = super.slice(start, end, type);
      const hit = this.armed && start <= 6 * MB && 6 * MB < (end === undefined ? this.size : end);
      if (start > 0 && end === undefined) this.armed = true; // the tail after the patch has been taken: the patched file exists now
      if (!hit) return piece;
      if (this.mode === "unreadable") return { size: piece.size, arrayBuffer: () => Promise.reject(new DOMException("The file could not be read", "NotReadableError")) };
      const copy = all.slice(start, end);
      copy[6 * MB - start] ^= 1;
      return new Blob([copy]);
    }
  }
  for (const [mode, what] of [["changed", "changes under the patch"], ["unreadable", "can no longer be read"]]) {
    const shifty = new Shifty(mode);
    let result;
    try {
      result = await mp4.patchBlob(shifty);
    } catch (error) {
      result = { status: `threw ${error.name}` };
    }
    check(`patchBlob: a file that ${what} comes back untouched, marked unproven`, result.status === "unproven" && result.blob === shifty && Boolean(result.reason),
      JSON.stringify({ status: result.status, reason: result.reason, same: result.blob === shifty }));
  }
  const shiftyFile = new Shifty("changed");
  Object.defineProperties(shiftyFile, { name: { value: "clip.mp4" }, lastModified: { value: 1234 } });
  const asFile = await mp4.patchFile(shiftyFile).catch((error) => ({ status: `threw ${error.name}` }));
  check("patchFile: hands on the very file it was given when the patch is unproven", asFile.status === "unproven" && asFile.file === shiftyFile,
    JSON.stringify({ status: asFile.status, same: asFile.file === shiftyFile }));
  const plain = await mp4.patchBlob(large);
  check("patchBlob: a sound file is patched as before, and says where", plain.status === "patched" && plain.offset === at && plain.blob.size === large.size);

  /* ---- the content script knows the new answer -------------------------------------------------- */
  const content = readFileSync(join(ext, "content.js"), "utf8");
  const texts = /const PATCH_TEXT = \{([\s\S]*?)\};/.exec(content);
  check("content.js: an unproven patch has its own words and counts as sent unchanged", Boolean(texts) && /\bunproven: "[^"]*sent unchanged"/.test(texts[1]),
    texts ? texts[1].replace(/\s+/g, " ").slice(0, 200) : "PATCH_TEXT not found");
  check("content.js: only patched and already count as carrying the patch",
    (content.match(/const good = (?:result|last)\.status === "patched" \|\| (?:result|last)\.status === "already";/g) || []).length === 2);
} finally {
  rmSync(dir, { recursive: true, force: true });
}

console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);

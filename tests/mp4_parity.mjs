// One parser behaviour: the extension's MP4 code (extension/mp4.js) and the app's (app/mp4patch.py)
// are given the same files, sound and hostile, and must do the same thing with each: patch the same
// four bytes, or refuse. Neither may throw, and neither may read an oversized moov into memory.
//
//   node tests/mp4_parity.mjs
//
// The files are made here, box by box, so where the patch belongs is known without either parser.
// No browser, no port, no GPU. Needs python on the PATH (it runs the app's code on the same files).
import { execFileSync } from "node:child_process";
import { createHash } from "node:crypto";
import { closeSync, ftruncateSync, mkdirSync, openAsBlob, openSync, rmSync, writeFileSync, writeSync } from "node:fs";
import { join, dirname } from "node:path";
import { fileURLToPath } from "node:url";
import { createRequire } from "node:module";

const here = dirname(fileURLToPath(import.meta.url));
const root = join(here, "..");
const mp4 = createRequire(import.meta.url)(join(root, "extension", "mp4.js"));
const dir = join(here, "tmp", "parity");
const MB = 1024 * 1024;

let passed = 0;
let failed = 0;
const check = (name, ok, extra = "") => {
  if (ok) passed++;
  else failed++;
  console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
};
const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");

/* ---- building blocks ---------------------------------------------------------------------- */
const u32 = (n) => { const b = Buffer.alloc(4); b.writeUInt32BE(n >>> 0); return b; };
const u64 = (n) => { const b = Buffer.alloc(8); b.writeBigUInt64BE(BigInt(n)); return b; };
const box = (type, ...parts) => { const body = Buffer.concat(parts); return Buffer.concat([u32(8 + body.length), Buffer.from(type, "latin1"), body]); };
const wide = (type, ...parts) => { const body = Buffer.concat(parts); return Buffer.concat([u32(1), Buffer.from(type, "latin1"), u64(16 + body.length), body]); };
// matrix element b holds a marker, so the place the patch belongs is found by looking for the marker
const MARK = [0xb0b1b2b3, 0xc0c1c2c3];
const tkhdBody = (version, mark = MARK[0]) => Buffer.concat([
  Buffer.from([version, 0, 0, 3]), Buffer.alloc(version === 1 ? 32 : 20), Buffer.alloc(16),
  u32(0x00010000), u32(mark), Buffer.alloc(28), u32(320 << 16), u32(240 << 16)
]);
const tkhd = (version = 0, mark) => box("tkhd", tkhdBody(version, mark));
const hdlr = (kind) => box("hdlr", Buffer.alloc(8), Buffer.from(kind, "latin1"), Buffer.alloc(12), Buffer.from("Handler\0", "latin1"));
const mdia = (kind) => box("mdia", box("mdhd", Buffer.alloc(24)), hdlr(kind));
const trak = (kind = "vide", version = 0, mark) => box("trak", tkhd(version, mark), mdia(kind));
const ftyp = box("ftyp", Buffer.from("isom\0\0\0\0isom", "latin1"));
const mdat = box("mdat", Buffer.alloc(64, 7));
const moov = (...traks) => box("moov", box("mvhd", Buffer.alloc(100)), ...traks);

/* ---- the files: [bytes, "patch" | "already" | "refuse", which marker the patch replaces] --- */
const patchedTrak = (() => { const t = trak(); const at = t.indexOf(u32(MARK[0])); u32(1).copy(t, at); return t; })();
const files = {
  "plain, moov first": [Buffer.concat([ftyp, moov(trak()), mdat]), "patch"],
  "moov after mdat": [Buffer.concat([ftyp, mdat, moov(trak())]), "patch"],
  "tkhd version 1": [Buffer.concat([ftyp, moov(trak("vide", 1)), mdat]), "patch"],
  "64-bit size on the mdat before moov": [Buffer.concat([ftyp, wide("mdat", Buffer.alloc(40, 9)), moov(trak())]), "patch"],
  "64-bit size on moov itself": [Buffer.concat([ftyp, wide("moov", trak()), mdat]), "patch"],
  "64-bit sizes on trak and tkhd": [Buffer.concat([ftyp, box("moov", wide("trak", wide("tkhd", tkhdBody(0)), mdia("vide"))), mdat]), "patch"],
  "moov with size 0 (runs to the end)": [(() => { const m = moov(trak()); u32(0).copy(m, 0); return Buffer.concat([ftyp, mdat, m]); })(), "patch"],
  "audio track first, video second": [Buffer.concat([ftyp, moov(trak("soun", 0, 0x11111111), trak()), mdat]), "patch"],
  "two video tracks (the first is the one)": [Buffer.concat([ftyp, moov(trak(), trak("vide", 0, MARK[1])), mdat]), "patch"],
  "boxes it does not know before moov": [Buffer.concat([ftyp, box("free", Buffer.alloc(11)), box("uuid", Buffer.alloc(20, 3)), box("wide"), moov(trak()), mdat]), "patch"],
  // patchable, but its sample table ends in an empty stts: the extension's read-only inspect() must cope with it too
  "empty stts as the very last box": [Buffer.concat([ftyp, mdat, box("moov", box("trak", tkhd(), box("mdia",
    box("mdhd", Buffer.alloc(12), u32(30000), Buffer.alloc(8)), hdlr("vide"), box("minf", box("stbl", box("stts"))))))]), "patch"],
  "already patched": [Buffer.concat([ftyp, moov(patchedTrak), mdat]), "already"],

  "empty file": [Buffer.alloc(0), "refuse"],
  "seven bytes": [ftyp.subarray(0, 7), "refuse"],
  "a header and nothing else": [Buffer.concat([u32(8), Buffer.from("free")]), "refuse"],
  "plain text": [Buffer.from("this is not a video file at all, only words\n".repeat(60)), "refuse"],
  "no moov": [Buffer.concat([ftyp, mdat]), "refuse"],
  "audio only": [Buffer.concat([ftyp, moov(trak("soun")), mdat]), "refuse"],
  "mdat with size 0 hides the moov behind it": [(() => { const m = Buffer.from(mdat); u32(0).copy(m, 0); return Buffer.concat([ftyp, m, moov(trak())]); })(), "refuse"],
  "cut off inside a box header": [Buffer.concat([ftyp, mdat, moov(trak()).subarray(0, 5)]), "refuse"],
  "cut off inside a 64-bit size": [Buffer.concat([ftyp, u32(1), Buffer.from("mdat"), Buffer.alloc(4)]), "refuse"],
  "moov cut off after its track header": [(() => { const whole = Buffer.concat([ftyp, moov(trak(), trak("soun"))]); return whole.subarray(0, whole.length - 30); })(), "refuse"],
  "a box smaller than its own header before moov": [Buffer.concat([ftyp, u32(4), Buffer.from("junk"), moov(trak()), mdat]), "refuse"],
  "a box whose type is not text before moov": [Buffer.concat([ftyp, u32(16), Buffer.from([0, 0, 0, 1]), Buffer.alloc(8), moov(trak()), mdat]), "refuse"],
  "short hdlr with 'vide' right behind it": [Buffer.concat([ftyp, moov(box("trak", tkhd(), box("mdia", box("hdlr", Buffer.alloc(8)), Buffer.from("vide"), Buffer.alloc(12)))), mdat]), "refuse"],
  "tkhd version 2": [Buffer.concat([ftyp, moov(trak("vide", 2)), mdat]), "refuse"],
  "tkhd too short for its matrix": [Buffer.concat([ftyp, moov(box("trak", box("tkhd", Buffer.alloc(20)), mdia("vide"))), mdat]), "refuse"],
  "empty tkhd as the very last box": [Buffer.concat([ftyp, mdat, box("moov", box("trak", mdia("vide"), box("tkhd")))]), "refuse"],
  "video track without tkhd, then a complete one": [Buffer.concat([ftyp, moov(box("trak", mdia("vide")), trak()), mdat]), "refuse"],
  "track without mdia": [Buffer.concat([ftyp, moov(box("trak", tkhd())), mdat]), "refuse"],
  "mdia without hdlr": [Buffer.concat([ftyp, moov(box("trak", tkhd(), box("mdia", box("mdhd", Buffer.alloc(24))))), mdat]), "refuse"],
  "track that claims to be larger than moov": [(() => { const m = moov(trak()); m.writeUInt32BE(m.length + 500, 116); return Buffer.concat([ftyp, m, mdat]); })(), "refuse"],
  "100 001 boxes before moov": [Buffer.concat([ftyp, Buffer.concat(Array.from({ length: 100001 }, () => box("free"))), moov(trak())]), "refuse"]
};
// the track's size field in "track that claims to be larger than moov" sits right behind moov's header and its mvhd
if (moov(trak()).subarray(120, 124).toString("latin1") !== "trak") throw new Error("the test's own layout is off: no trak at byte 116 of moov");
// where the patch is in "already patched": the same place as in the plain file, which has the marker there
const ALREADY_AT = files["plain, moov first"][0].indexOf(u32(MARK[0]));
if (files["already patched"][0].readUInt32BE(ALREADY_AT) !== 1) throw new Error("the test's own layout is off: the patched file has no 1 where the marker was");

rmSync(dir, { recursive: true, force: true });
mkdirSync(dir, { recursive: true });
const names = Object.keys(files);
names.forEach((name, index) => writeFileSync(join(dir, `${String(index).padStart(2, "0")}.mp4`), files[name][0]));
// a moov of more than 512 MB with a sound video track at its start: on disk only (the rest is never written)
const HUGE = "a moov larger than 512 MB";
{
  const head = Buffer.concat([ftyp, u32(1), Buffer.from("moov"), u64(513 * MB), box("mvhd", Buffer.alloc(100)), trak()]);
  const fd = openSync(join(dir, "huge.mp4"), "w");
  writeSync(fd, head);
  ftruncateSync(fd, ftyp.length + 513 * MB);
  closeSync(fd);
}

/* ---- the app's side: one python run over the same files -------------------------------------- */
const DRIVER = String.raw`
import hashlib, json, os, shutil, sys, tracemalloc
from pathlib import Path
folder = Path(sys.argv[1])
os.environ["RAWFRAME_PORT"] = "8794"
os.environ["RAWFRAME_OUTPUT_DIR"] = str(folder / "kept")
os.environ["RAWFRAME_SETTINGS"] = str(folder / "settings.json")
sys.path.insert(0, sys.argv[2])
import mp4patch, service
service.log.disabled = True
def attempt(fn, *args):
    try:
        return fn(*args)
    except Exception as e:
        return "raised " + type(e).__name__
out = {}
for path in sorted(folder.glob("*.mp4")):
    huge = path.name == "huge.mp4"
    row = {}
    tracemalloc.start()
    row["position"] = attempt(mp4patch.patch_position, path)
    row["value"] = attempt(mp4patch.tkhd_value, path)
    names = attempt(mp4patch.coremedia_names, path)
    row["names"] = names if isinstance(names, str) else "ok"
    if huge:
        row["patch"] = attempt(mp4patch.patch_tkhd, path)   # in place: it must not get as far as writing
        row["rename"] = attempt(mp4patch.patch_coremedia, path)
        row["size"] = path.stat().st_size
    else:
        copy = folder / ("py-" + path.name)
        shutil.copyfile(path, copy)
        row["patch"] = attempt(mp4patch.patch_tkhd, copy)
        row["sha"] = hashlib.sha256(copy.read_bytes()).hexdigest()
        renamed = folder / ("rn-" + path.name)
        shutil.copyfile(path, renamed)
        row["rename"] = attempt(mp4patch.patch_coremedia, renamed)
        job = service.submit(path, "clip.mp4", {"fps": "patch"})
        service.run_job(job)   # the engine's own Patch job, run here instead of on its worker
        row["job"] = [job.stage, job.code]
    row["peak"] = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    out[path.name] = row
print(json.dumps(out))
`;
let python = {};
try {
  python = JSON.parse(execFileSync("python", ["-c", DRIVER, dir, join(root, "app")], { encoding: "utf8", maxBuffer: 64 * MB, stdio: ["ignore", "pipe", "pipe"] }));
} catch (error) {
  check("the app's code ran over the files", false, String(error.stderr || error.message).trim().split("\n").slice(-3).join(" | "));
}

/* ---- the extension's side, and the comparison -------------------------------------------------- */
const realRead = Blob.prototype.arrayBuffer;
let largest = 0;
Blob.prototype.arrayBuffer = function () { largest = Math.max(largest, this.size); return realRead.call(this); };
const extension = async (blob) => {
  const row = {};
  try {
    const result = await mp4.patchBlob(blob);
    row.status = result.status;
    if (result.status === "patched") {
      row.position = result.offset;
      if (blob.size < 64 * MB) row.sha = sha(Buffer.from(await result.blob.arrayBuffer()));
    } else if (result.status === "already") {
      const at = await mp4.findMoov(blob);
      row.position = at.start + mp4.locateInMoov(new DataView(await blob.slice(at.start, at.start + at.size).arrayBuffer())).offset;
    }
  } catch (error) {
    row.status = `raised ${error.name}`;
  }
  try {
    row.inspect = (await mp4.inspect(blob)).status;
  } catch (error) {
    row.inspect = `raised ${error.name}`;
  }
  return row;
};

const raised = [];
const jobs = [];
for (const [index, name] of names.entries()) {
  const [bytes, expected] = files[name];
  const file = `${String(index).padStart(2, "0")}.mp4`;
  const js = await extension(new Blob([bytes], { type: "video/mp4" }));
  const py = python[file] || {};
  const where = expected === "refuse" ? null : expected === "already" ? ALREADY_AT : bytes.indexOf(u32(MARK[0]));
  const want = expected === "refuse" ? null : (() => { const out = Buffer.from(bytes); u32(1).copy(out, where); return sha(out); })();
  const jsDoes = js.status === "patched" || js.status === "already";
  const pyDoes = py.patch === true && typeof py.position === "number";
  const ok = expected === "refuse"
    ? !jsDoes && !/^raised/.test(js.status) && py.patch === false && py.position === null && py.sha === sha(bytes)
    : jsDoes && js.status === (expected === "already" ? "already" : "patched") && pyDoes && js.position === where && py.position === where &&
      (expected === "already" || js.sha === want) && py.sha === want;
  check(`${name}: ${expected === "refuse" ? "both refuse and leave it alone" : expected === "already" ? "both see the patch at the same place" : "both patch the same four bytes"}`, ok,
    JSON.stringify({ extension: { status: js.status, position: js.position }, app: { patch: py.patch, position: py.position }, expected: where }));
  for (const [side, row] of [["extension", js], ["app", py]]) {
    for (const [what, value] of Object.entries(row)) if (typeof value === "string" && value.startsWith("raised")) raised.push(`${name}: ${side} ${what} ${value}`);
  }
  if (py.job) jobs.push([name, expected, ...py.job]);
}
check("nothing in either parser throws on any of these files (patch, read-back, names, rename, inspect)", raised.length === 0, raised.join(" | "));
// (the files that can be patched are not real videos, so their jobs cannot finish either; only the refused ones are looked at)
const wrongJobs = jobs.filter(([, expected, stage, code]) => expected === "refuse" && !(stage === "error" && code === "INVALID_VIDEO"));
check("app: a Patch job on any of the refused files ends as INVALID_VIDEO, not as an unexpected error", jobs.length === names.length && wrongJobs.length === 0,
  JSON.stringify(wrongJobs));

// the oversized moov: refused by its size alone
largest = 0;
const hugeBlob = await openAsBlob(join(dir, "huge.mp4"));
const hugeJs = await extension(hugeBlob);
const hugePy = python["huge.mp4"] || {};
Blob.prototype.arrayBuffer = realRead;
check(`${HUGE}: both refuse`, hugeJs.status === "not-mp4" && hugeJs.inspect === "not-mp4" && hugePy.patch === false && hugePy.position === null && hugePy.value === null && hugePy.rename === 0,
  JSON.stringify({ extension: hugeJs, app: hugePy }));
check(`${HUGE}: neither reads it into memory`, largest < MB && hugePy.peak < 64 * MB && hugePy.size === hugeBlob.size,
  `extension's largest read ${largest} bytes; app's peak memory ${Math.round((hugePy.peak || 0) / MB)} MB`);

rmSync(dir, { recursive: true, force: true });
console.log(`\n${passed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);

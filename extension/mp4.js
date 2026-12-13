/*
 * RawFrame — MP4 track-header patch.
 *
 * Sets matrix element "b" of the first video track's tkhd box to 0x00000001.
 * The file is never loaded whole: only box headers and the moov box are read,
 * and the result is the original Blob with four bytes swapped in.
 * Before a patched file is handed on it is proven (prove): same size, the four bytes read back,
 * every other byte equal to the original, compared in pieces. A file that fails is not handed on.
 *
 * Works in a content script (global RawFrameMP4) and in Node (module.exports).
 */
(function (root) {
  "use strict";

  const MAX_MOOV_BYTES = 512 * 1024 * 1024;
  const PATCH_VALUE = 1;
  const PROOF_CHUNK = 4 * 1024 * 1024; // bytes of each file held at a time while proving

  const fourcc = (view, offset) =>
    String.fromCharCode(
      view.getUint8(offset),
      view.getUint8(offset + 1),
      view.getUint8(offset + 2),
      view.getUint8(offset + 3)
    );

  /** Parse one box header out of `view` at `offset`; `limit` is the end of the parent. */
  function readHeader(view, offset, limit) {
    if (offset + 8 > limit) return null;
    let size = view.getUint32(offset);
    const type = fourcc(view, offset + 4);
    let header = 8;
    if (size === 1) {
      if (offset + 16 > limit) return null;
      const high = view.getUint32(offset + 8);
      const low = view.getUint32(offset + 12);
      size = high * 4294967296 + low;
      header = 16;
    } else if (size === 0) {
      size = limit - offset;
    }
    if (size < header || offset + size > limit) return null;
    return { type, start: offset, size, header, end: offset + size };
  }

  /** Direct children of the box body [from, to) inside `view`. */
  function children(view, from, to) {
    const out = [];
    let offset = from;
    while (offset + 8 <= to) {
      const box = readHeader(view, offset, to);
      if (!box) break;
      out.push(box);
      offset = box.end;
    }
    return out;
  }

  const child = (view, parent, type) =>
    children(view, parent.start + parent.header, parent.end).find((b) => b.type === type) || null;

  /**
   * Locate the patch position inside a moov box.
   * `view` covers exactly the moov box. Returns an offset relative to the moov start.
   */
  function locateInMoov(view) {
    const moov = readHeader(view, 0, view.byteLength);
    if (!moov || moov.type !== "moov") return { status: "not-mp4" };

    const traks = children(view, moov.header, moov.end).filter((b) => b.type === "trak");
    for (const trak of traks) {
      const mdia = child(view, trak, "mdia");
      const hdlr = mdia && child(view, mdia, "hdlr");
      if (!hdlr || hdlr.size < hdlr.header + 12) continue;
      if (fourcc(view, hdlr.start + hdlr.header + 8) !== "vide") continue;

      const tkhd = child(view, trak, "tkhd");
      if (!tkhd) return { status: "no-video-track" };
      if (tkhd.size < tkhd.header + 4) return { status: "unsupported-tkhd" }; // no room even for version and flags
      const version = view.getUint8(tkhd.start + tkhd.header);
      // body: version/flags(4) + times/id/reserved/duration (20 for v0, 32 for v1)
      //       + reserved(8) + layer(2) + group(2) + volume(2) + reserved(2) -> matrix[0]
      const matrix = tkhd.start + tkhd.header + 4 + (version === 1 ? 32 : 20) + 16;
      const target = matrix + 4;
      if (version > 1 || target + 4 > tkhd.end) return { status: "unsupported-tkhd" };
      return {
        status: view.getUint32(target) === PATCH_VALUE ? "already" : "patched",
        offset: target,
        version
      };
    }
    return { status: "no-video-track" };
  }

  async function sliceView(blob, start, end) {
    return new DataView(await blob.slice(start, end).arrayBuffer());
  }

  /** Walk the top-level boxes of a Blob and return the moov box position. */
  async function findMoov(blob) {
    let offset = 0;
    for (let seen = 0; offset + 8 <= blob.size && seen < 100000; seen++) {
      const view = await sliceView(blob, offset, Math.min(offset + 16, blob.size));
      let size = view.getUint32(0);
      const type = fourcc(view, 4);
      let header = 8;
      if (size === 1) {
        if (view.byteLength < 16) return null;
        size = view.getUint32(8) * 4294967296 + view.getUint32(12);
        header = 16;
      } else if (size === 0) {
        size = blob.size - offset;
      }
      if (size < header || !/^[\x20-\x7e]{4}$/.test(type)) return null;
      if (type === "moov") {
        return { start: offset, size: Math.min(size, blob.size - offset) };
      }
      offset += size;
    }
    return null;
  }

  /**
   * Is `patched` the `original` with the patch's four bytes at `offset`, and nothing else changed?
   * The two are read side by side, PROOF_CHUNK bytes at a time. Resolves { ok: true } or
   * { ok: false, reason }: "position" (offset cannot be right), "size", "value" (the four bytes
   * are not the patch), "bytes" (with `at`, the first other byte that differs) or "read".
   */
  async function prove(original, patched, offset) {
    if (!Number.isInteger(offset) || offset < 0 || offset + 4 > patched.size) return { ok: false, reason: "position" };
    if (original.size !== patched.size) return { ok: false, reason: "size" };
    try {
      const four = await sliceView(patched, offset, offset + 4);
      if (four.byteLength !== 4 || four.getUint32(0) !== PATCH_VALUE) return { ok: false, reason: "value" };
      for (let start = 0; start < original.size; start += PROOF_CHUNK) {
        const end = Math.min(start + PROOF_CHUNK, original.size);
        const [one, two] = await Promise.all([original.slice(start, end).arrayBuffer(), patched.slice(start, end).arrayBuffer()]);
        if (one.byteLength !== end - start || two.byteLength !== end - start) return { ok: false, reason: "read" };
        const before = new Uint8Array(one);
        const after = new Uint8Array(two);
        // four bytes at a time where they line up; a word that differs is then looked at byte by byte
        const words = before.length >>> 2;
        const beforeWords = new Uint32Array(one, 0, words);
        const afterWords = new Uint32Array(two, 0, words);
        for (let word = 0; word <= words; word++) {
          if (word < words && beforeWords[word] === afterWords[word]) continue;
          const stop = word < words ? word * 4 + 4 : before.length; // the last round takes the bytes left over
          for (let i = word * 4; i < stop; i++) {
            const position = start + i;
            if (before[i] !== after[i] && (position < offset || position >= offset + 4)) return { ok: false, reason: "bytes", at: position };
          }
        }
      }
    } catch (_) {
      return { ok: false, reason: "read" };
    }
    return { ok: true };
  }

  /**
   * Patch a video Blob/File.
   * Resolves { blob, status, version } where status is one of:
   *   "patched" | "already" | "not-mp4" | "no-video-track" | "unsupported-tkhd" | "unproven"
   * For every status other than "patched" the returned blob is the input, untouched.
   * "unproven": the patched file did not pass prove() (with `reason`), so it is not handed on.
   */
  async function patchBlob(blob) {
    const moovPos = await findMoov(blob);
    if (!moovPos || moovPos.size > MAX_MOOV_BYTES) return { blob, status: "not-mp4" };

    const moov = await sliceView(blob, moovPos.start, moovPos.start + moovPos.size);
    const found = locateInMoov(moov);
    if (found.status !== "patched") return { blob, status: found.status, version: found.version };

    const at = moovPos.start + found.offset;
    const bytes = new Uint8Array(4);
    new DataView(bytes.buffer).setUint32(0, PATCH_VALUE);
    const patched = new Blob([blob.slice(0, at), bytes, blob.slice(at + 4)], {
      type: blob.type || "video/mp4"
    });
    const proof = await prove(blob, patched, at);
    if (!proof.ok) return { blob, status: "unproven", reason: proof.reason, version: found.version };
    return { blob: patched, status: "patched", version: found.version, offset: at };
  }

  /** Same as patchBlob but keeps the File name and timestamps. */
  async function patchFile(file) {
    const result = await patchBlob(file);
    if (result.status !== "patched") return { ...result, file };
    const out = new File([result.blob], file.name || "video.mp4", {
      type: file.type || "video/mp4",
      lastModified: file.lastModified || Date.now()
    });
    return { ...result, file: out };
  }

  const CODECS = { avc1: "H.264", avc3: "H.264", hvc1: "H.265", hev1: "H.265", av01: "AV1", vp09: "VP9" };

  /**
   * Read what the first video track of a moov box says about itself.
   * `view` covers exactly the moov box. Nothing is changed.
   */
  function describeMoov(view) {
    const moov = readHeader(view, 0, view.byteLength);
    if (!moov || moov.type !== "moov") return { status: "not-mp4" };

    const out = { status: "no-video-track", patched: false, fps: 0, frames: 0, duration: 0, width: 0, height: 0, codec: "", audio: false };
    let seen = false;
    for (const trak of children(view, moov.header, moov.end).filter((b) => b.type === "trak")) {
      const mdia = child(view, trak, "mdia");
      const hdlr = mdia && child(view, mdia, "hdlr");
      if (!hdlr || hdlr.size < hdlr.header + 12) continue;
      const handler = fourcc(view, hdlr.start + hdlr.header + 8);
      if (handler === "soun") out.audio = true;
      if (handler !== "vide" || seen) continue;
      seen = true;

      const tkhd = child(view, trak, "tkhd");
      if (!tkhd || tkhd.size < tkhd.header + 4) continue;
      const version = view.getUint8(tkhd.start + tkhd.header);
      const matrix = tkhd.start + tkhd.header + 4 + (version === 1 ? 32 : 20) + 16;
      if (version > 1 || matrix + 44 > tkhd.end) continue;
      out.status = "ok";
      out.patched = view.getUint32(matrix + 4) === PATCH_VALUE;
      out.width = view.getUint32(matrix + 36) >>> 16;
      out.height = view.getUint32(matrix + 40) >>> 16;

      const mdhd = child(view, mdia, "mdhd");
      let timescale = 0;
      if (mdhd && mdhd.size >= mdhd.header + 24) {
        const body = mdhd.start + mdhd.header;
        timescale = view.getUint32(body + (view.getUint8(body) === 1 ? 20 : 12));
      }
      const minf = child(view, mdia, "minf");
      const stbl = minf && child(view, minf, "stbl");
      const stts = stbl && child(view, stbl, "stts");
      if (stts && stts.size >= stts.header + 8 && timescale) {
        const body = stts.start + stts.header;
        const entries = Math.min(view.getUint32(body + 4), Math.floor((stts.end - body - 8) / 8));
        let frames = 0;
        let ticks = 0;
        for (let i = 0; i < entries; i++) {
          const count = view.getUint32(body + 8 + i * 8);
          frames += count;
          ticks += count * view.getUint32(body + 12 + i * 8);
        }
        out.frames = frames;
        out.duration = ticks / timescale;
        out.fps = ticks ? Math.round(((frames * timescale) / ticks) * 1000) / 1000 : 0;
      }
      const stsd = stbl && child(view, stbl, "stsd");
      if (stsd && stsd.size >= stsd.header + 16) {
        const code = fourcc(view, stsd.start + stsd.header + 12);
        out.codec = CODECS[code] || code;
      }
    }
    return out;
  }

  /**
   * Describe a video Blob/File without changing it. Resolves
   *   { status: "ok" | "not-mp4" | "no-video-track", patched, fps, frames, duration, width, height, codec, audio }
   */
  async function inspect(blob) {
    const moovPos = await findMoov(blob);
    if (!moovPos || moovPos.size > MAX_MOOV_BYTES) return { status: "not-mp4" };
    return describeMoov(await sliceView(blob, moovPos.start, moovPos.start + moovPos.size));
  }

  const api = { patchBlob, patchFile, prove, inspect, describeMoov, locateInMoov, findMoov };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.RawFrameMP4 = api;
})(typeof globalThis !== "undefined" ? globalThis : this);

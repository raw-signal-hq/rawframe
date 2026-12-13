"""A/B the Apple "Core Media" handler rename against the default output.

  python tests/coremedia_ab.py "<a real clip>" [start_seconds] [seconds]

The RawFrame app must be open. The same source is rendered twice over 127.0.0.1:8798: once with the
shipped default (coremedia=0, byte-for-byte the old behaviour) and once with coremedia=1 (handlers
renamed to Apple's CoreMedia names, as the FLOWTIK remux does it). Both results are validated:
names, structure, chunk integrity, playability. Nothing is uploaded; the A/B verdict is the user's.

A rename that changed any picture or sample data would be a bug, so both outputs are also compared
frame by frame and by sample table.
"""
import hashlib
import json
import re
import struct
import subprocess
import sys
import urllib.request
from pathlib import Path

ENGINE = "http://127.0.0.1:8798"
TMP = Path(__file__).resolve().parent / "tmp"
results = []

CORE = {b"vide": "Core Media Video", b"soun": "Core Media Audio"}
PLAIN = {b"vide": "VideoHandler", b"soun": "SoundHandler"}


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  - ' + str(extra) if extra != '' else ''}")


def run(*cmd):
    return subprocess.run([str(c) for c in cmd], capture_output=True, text=True, encoding="utf-8", errors="replace")


def ff(*args):
    r = run("ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args)
    if r.returncode:
        raise SystemExit(f"ffmpeg failed: {r.stderr[-600:]}")


def probe(path):
    r = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
            "stream=codec_name,width,height,pix_fmt,r_frame_rate,avg_frame_rate,nb_read_frames"
            ":format=duration", "-of", "json", path)
    data = json.loads(r.stdout)
    s = data["streams"][0]
    s["duration"] = float(data["format"]["duration"])
    s["frames"] = int(s["nb_read_frames"])
    return s


def boxes(buf, start, end):
    """(kind, box position, header length, body end) for each child of buf[start:end]."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            size, header = struct.unpack_from(">Q", buf, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos, header, pos + size
        pos += size


def walk(buf, start, end, path=""):
    for kind, pos, header, bend in boxes(buf, start, end):
        yield path + kind.decode("latin1"), pos, header, bend
        if kind in (b"moov", b"trak", b"mdia", b"minf", b"stbl"):
            yield from walk(buf, pos + header, bend, path + kind.decode("latin1") + "/")


def handlers(path):
    """{handler type: raw handler name} for every hdlr inside a trak."""
    d = Path(path).read_bytes()
    out = {}
    for name, pos, header, bend in walk(d, 0, len(d)):
        if name.endswith("/mdia/hdlr"):
            body = pos + header
            out[d[body + 8:body + 12]] = d[body + 24:bend]
    return out


def names_of(path):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    import service
    return service.coremedia_names(path)


def chunk_offsets(path):
    """Every stco/co64 entry, plus the mdat data span they must land inside."""
    d = Path(path).read_bytes()
    mdat = d.find(b"mdat")
    size = struct.unpack_from(">I", d, mdat - 4)[0]
    span = (mdat + 4, mdat - 4 + size)
    entries = []
    for name, pos, header, bend in walk(d, 0, len(d)):
        if name.endswith("/stbl/stco") or name.endswith("/stbl/co64"):
            body = pos + header
            width = 4 if name.endswith("stco") else 8
            count = struct.unpack_from(">I", d, body + 4)[0]
            code = ">I" if width == 4 else ">Q"
            for at in range(body + 8, min(body + 8 + count * width, bend), width):
                entries.append((struct.unpack_from(code, d, at)[0], width))
    return entries, span


def sample_sizes(path):
    d = Path(path).read_bytes()
    out = []
    for name, pos, header, bend in walk(d, 0, len(d)):
        if name.endswith("/stbl/stsz"):
            body = pos + header
            const = struct.unpack_from(">I", d, body + 4)[0]
            count = struct.unpack_from(">I", d, body + 8)[0]
            out.append([const] * count if const else list(struct.unpack_from(f">{count}I", d, body + 12)))
    return out


def mdat_md5(path):
    d = Path(path).read_bytes()
    i = d.find(b"mdat")
    size = struct.unpack_from(">I", d, i - 4)[0]
    return hashlib.md5(d[i + 4:i - 4 + size]).hexdigest()


def decodes(path, frames=90):
    r = run("ffmpeg", "-v", "error", "-xerror", "-i", path, "-map", "0:v:0", "-frames:v", frames, "-f", "null", "-")
    return r.returncode == 0, r.stderr.strip()[:200]


def ssim(a, b):
    r = run("ffmpeg", "-hide_banner", "-i", a, "-i", b, "-lavfi", "[0:v][1:v]ssim", "-f", "null", "-")
    m = re.search(r"SSIM.*All:([0-9.]+)", r.stderr)
    return float(m.group(1)) if m else 0.0


def enhance(src, dst, query):
    request = urllib.request.Request(f"{ENGINE}/enhance?{query}", data=src.read_bytes(), method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(request, timeout=900) as response:
        dst.write_bytes(response.read())
        return response.headers


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    clip, start = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "20"
    seconds = sys.argv[3] if len(sys.argv) > 3 else "3"
    TMP.mkdir(parents=True, exist_ok=True)
    try:
        status = json.loads(urllib.request.urlopen(f"{ENGINE}/status", timeout=3).read())
    except OSError:
        print("The RawFrame app is not running.")
        return 2
    print(f"app: {status.get('app')} {status.get('version')} on {status.get('gpu')}\n")

    src = TMP / "ab_source.mp4"
    raw = TMP / "ab_raw.mp4"
    ff("-ss", start, "-t", seconds, "-i", clip, "-r", "30", "-c:v", "libx264", "-crf", "6", "-preset", "fast",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", raw)
    # ffmpeg keeps the input's handler names, and an iPhone clip already carries CoreMedia ones.
    # Stamp plain names through the muxer so A and B differ in the rename and in nothing else.
    ff("-i", raw, "-c", "copy", "-metadata:s:v:0", "handler_name=VideoHandler",
       "-metadata:s:a:0", "handler_name=SoundHandler", src)
    s = probe(src)
    print(f"source: {s['width']}x{s['height']} {s['frames']} frames @ {s['avg_frame_rate']}")
    check("source starts out with plain handler names", names_of(src) == PLAIN, names_of(src))
    print()

    # ---- A: the shipped default ----
    plain = TMP / "ab_plain.mp4"
    head_a = enhance(src, plain, "mode=120")
    a = probe(plain)
    check("A: header says nothing was renamed", head_a.get("X-CoreMedia") == "0", head_a.get("X-CoreMedia"))
    check("A: handlers stay as the source had them", names_of(plain) == names_of(src), names_of(plain))
    check("A: plays", decodes(plain)[0])

    # ---- B: the CoreMedia rename ----
    core = TMP / "ab_core.mp4"
    head_b = enhance(src, core, "mode=120&coremedia=1")
    b = probe(core)
    check("B: header reports the renamed handler count", (head_b.get("X-CoreMedia") or "0").isdigit()
          and int(head_b["X-CoreMedia"]) >= 1, head_b.get("X-CoreMedia"))
    check("B: handlers renamed", names_of(core) == CORE, names_of(core))
    check("B: plays", decodes(core)[0])

    # ---- the rename must touch nothing else ----
    check("B: same frame count as A", b["frames"] == a["frames"], f"{b['frames']} vs {a['frames']}")
    check("B: same frame rate as A", (b["r_frame_rate"], b["avg_frame_rate"]) == (a["r_frame_rate"], a["avg_frame_rate"]))
    check("B: same codec and size as A", (b["codec_name"], b["width"], b["height"], b["pix_fmt"]) ==
          (a["codec_name"], a["width"], a["height"], a["pix_fmt"]))
    check("B: mdat identical to A", mdat_md5(core) == mdat_md5(plain))
    check("B: sample size tables identical to A", sample_sizes(core) == sample_sizes(plain))
    check("B: pictures identical to A", ssim(plain, core) > 0.9999, ssim(plain, core))

    for label, path in (("A", plain), ("B", core)):
        entries, (lo, hi) = chunk_offsets(path)
        outside = [o for o, _ in entries if not lo <= o < hi]
        check(f"{label}: every chunk offset lands inside mdat", entries and not outside,
              f"{len(entries)} offsets, span {lo}..{hi}, {len(outside)} outside")

    check("B: output is faststart (moov before mdat)",
          Path(core).read_bytes().find(b"moov") < Path(core).read_bytes().find(b"mdat"))

    print()
    print(f"{sum(results)}/{len(results)} checks passed")
    print(f"A (default): {plain}\nB (coremedia): {core}")
    if not all(results):
        return 1
    print("\nBoth are valid. Upload one of each and compare the view counts; that is the only verdict.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

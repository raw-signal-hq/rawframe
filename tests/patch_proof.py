"""The patch proves itself before a patched file is kept (app side, app/mp4patch.py and run_job).

  python tests/patch_proof.py

Patch mode copies the source and patches the copy: the copy must be the source with four bytes
changed and nothing else, or it is deleted and the job fails. A render is patched in place: its
size must not change. Real ffmpeg-made clips, one larger made-up file (so the comparison crosses
its chunk borders), copies damaged on purpose, and real jobs on the engine's own worker.
No port, no GPU (the one "render" here is a stand-in that copies its source).
"""
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "tmp" / "patch-proof-out"
WORK = OUT / "work"
shutil.rmtree(OUT, ignore_errors=True)
WORK.mkdir(parents=True)
KEPT = OUT / "kept"  # the engine's output folder for this run
os.environ["RAWFRAME_OUTPUT_DIR"] = str(KEPT)
os.environ["RAWFRAME_SETTINGS"] = str(OUT / "settings.json")
os.environ["RAWFRAME_PORT"] = "8794"  # never bound here; only keeps the app's own port out of this process
sys.path.insert(0, str(ROOT / "app"))
import mp4patch  # noqa: E402
import service  # noqa: E402

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  - ' + str(extra) if extra != '' else ''}")


def ffmpeg(*args):
    made = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True)
    if made.returncode != 0:
        print("ffmpeg could not make a test clip:", made.stderr.strip()[-300:])
        sys.exit(2)


SOURCE = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=30", "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1",
          "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"]
ffmpeg(*SOURCE, "-movflags", "+faststart", str(WORK / "faststart.mp4"))
ffmpeg(*SOURCE, str(WORK / "moov-at-end.mp4"))
ffmpeg(*SOURCE, str(WORK / "clip.mov"))

fault = getattr(mp4patch, "patch_fault", None)
position = getattr(mp4patch, "patch_position", None)
check("the engine has patch_fault() and patch_position()", callable(fault) and callable(position))
if not (callable(fault) and callable(position)):
    print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed (stopped: nothing to test yet)")
    sys.exit(1)

# ---- real files ---------------------------------------------------------------------------
for name in ("faststart.mp4", "moov-at-end.mp4", "clip.mov"):
    source, copy = WORK / name, WORK / ("patched-" + name)
    shutil.copyfile(source, copy)
    patched = mp4patch.patch_tkhd(copy)
    at = position(copy)
    four = copy.read_bytes()[at:at + 4] if at is not None else b""
    check(f"{name}: a patched copy is proven (size, four bytes, everything else)",
          patched and four == b"\x00\x00\x00\x01" and fault(source, copy) is None, (patched, at, four.hex(), fault(source, copy)))

# ---- one larger file, damaged on purpose ------------------------------------------------------
# the faststart clip followed by a 3 MB "free" box full of changing bytes: a valid file of more than three comparison chunks
CHUNK = mp4patch.CHUNK
filler = bytearray((i * 31 + (i >> 8)) & 255 for i in range(3 * CHUNK + 123))
filler[0:8] = struct.pack(">I4s", len(filler), b"free")
large = WORK / "large.mp4"
large.write_bytes((WORK / "faststart.mp4").read_bytes() + bytes(filler))
good = WORK / "large-patched.mp4"
shutil.copyfile(large, good)
mp4patch.patch_tkhd(good)
at, sound = position(good), good.read_bytes()
check("large file: patched and proven", fault(large, good) is None and at is not None, (at, len(sound), fault(large, good)))
bad = WORK / "damaged.mp4"


def damaged(data):
    bad.write_bytes(data)
    return fault(large, bad)


def flipped(where):
    data = bytearray(sound)
    data[where] ^= 0x40
    return damaged(bytes(data))


for what, where in (("the very first byte", 0), ("the byte just before the patch", at - 1), ("the byte just after the patch", at + 4),
                    ("the last byte of the file", len(sound) - 1), ("the last byte of the first comparison chunk", CHUNK - 1),
                    ("the first byte of the second chunk", CHUNK), ("the first byte of the fourth chunk", 3 * CHUNK)):
    reason = flipped(where)
    check(f"large file: a change in {what} is found, with its position", bool(reason) and str(where) in reason, reason)
reason = flipped(at + 3)  # 00 00 00 01 -> 00 00 00 41
check("large file: patch bytes that are not 00 00 00 01 are refused", bool(reason), reason)
check("large file: a copy that was never patched is refused", bool(fault(large, large)), fault(large, large))
check("large file: one byte short is refused", bool(damaged(sound[:-1])), damaged(sound[:-1]))
check("large file: one byte long is refused", bool(damaged(sound + b"\x00")), damaged(sound + b"\x00"))
check("large file: a source that already carried the patch is proven against its copy", fault(good, good) is None, fault(good, good))
text = WORK / "words.mp4"
text.write_bytes(b"not a video at all\n" * 500)
check("a file without a video track is refused, not passed", bool(fault(text, text)), fault(text, text))
check("a file that is not there is refused, not an exception", bool(fault(large, WORK / "nowhere.mp4")), fault(large, WORK / "nowhere.mp4"))

# ---- real jobs on the engine's worker --------------------------------------------------------
service.setup_logging = lambda: None
service.load_options()
threading.Thread(target=service.gpu_worker, daemon=True).start()


def run(spec, name="clip.mp4", source=WORK / "faststart.mp4"):
    job = service.submit(source, name, spec)
    end = time.time() + 60
    while job.stage not in ("done", "error") and time.time() < end:
        time.sleep(0.05)
    return job


def kept():
    return sorted(p.name for p in KEPT.glob("*")) if KEPT.is_dir() else []


compared = []
real_fault = service.patch_fault
service.patch_fault = lambda source, patched: compared.append((Path(source).name, service.coremedia_names(patched).get(b"vide"))) or real_fault(source, patched)
job = run({"fps": "patch"})
check("patch job: the copy is compared with its source, and the job is done", job.stage == "done" and len(compared) == 1, (job.stage, job.detail, compared))
check("patch job: the kept file is the source plus the patch", job.output is not None and fault(WORK / "faststart.mp4", job.output) is None)
check("patch job: what a finished job reports has not changed", sorted(job.result or {}) == ["coremedia", "fps", "frames", "patched", "playable"], job.result)
job = run({"fps": "patch", "coremedia": 1}, "named.mp4")
check("patch job with Apple handler names: compared before the names are written, then renamed",
      job.stage == "done" and len(compared) == 2 and compared[1][1] == "VideoHandler" and (job.result or {}).get("coremedia") == 2
      and service.coremedia_names(job.output).get(b"vide") == "Core Media Video", (job.stage, job.detail, compared, job.result))
service.patch_fault = real_fault

before, real_patch, real_copy = kept(), service.patch_tkhd, shutil.copyfile


def patch_and_damage(path):
    done = real_patch(path)
    with open(path, "r+b") as f:  # one stray byte, far from the patch
        f.seek(-9, os.SEEK_END)
        byte = f.read(1)
        f.seek(-9, os.SEEK_END)
        f.write(bytes([byte[0] ^ 1]))
    return done


service.patch_tkhd = patch_and_damage
job = run({"fps": "patch"}, "stray.mp4")
service.patch_tkhd = real_patch
check("patch job: a copy with one stray byte fails as VERIFY_FAILED and is not kept",
      job.stage == "error" and job.code == "VERIFY_FAILED" and kept() == before, (job.stage, job.code, job.detail, sorted(set(kept()) - set(before))))


def short_copy(src, dst, *args, **kwargs):
    out = real_copy(src, dst, *args, **kwargs)
    with open(dst, "r+b") as f:
        f.truncate(os.path.getsize(dst) - 1)
    return out


shutil.copyfile = short_copy
job = run({"fps": "patch"}, "short.mp4")
shutil.copyfile = real_copy
check("patch job: a copy one byte short fails as VERIFY_FAILED and is not kept",
      job.stage == "error" and job.code == "VERIFY_FAILED" and kept() == before, (job.stage, job.code, job.detail, sorted(set(kept()) - set(before))))

# a render is patched in place. The stand-in "render" copies its source; what follows it is the real code.
facts = service.probe(WORK / "faststart.mp4")
real_enhance = service.enhance


def stand_in(src, dst, mode, job, work, **_):
    real_copy(src, dst)
    return {"fps": facts["rate"], "frames": facts["frames"], "codec": facts["codec"]}


service.enhance = stand_in
job = run({"fps": "60"}, "render.mp4")
check("render job (stand-in render): patched in place, checked and kept", job.stage == "done" and service.tkhd_value(job.output) == 1, (job.stage, job.detail))
before = kept()


def patch_and_grow(path):
    done = real_patch(path)
    with open(path, "ab") as f:
        f.write(b"\x00")
    return done


service.patch_tkhd = patch_and_grow
job = run({"fps": "60"}, "grown.mp4")
service.patch_tkhd, service.enhance = real_patch, real_enhance
check("render job: a patch that changes the file's size fails as VERIFY_FAILED and the render is not kept",
      job.stage == "error" and job.code == "VERIFY_FAILED" and kept() == before, (job.stage, job.code, job.detail, sorted(set(kept()) - set(before))))

print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
sys.exit(0 if all(results) else 1)

"""Measure how clean the RawFrame app's enhancement is, on real footage.

  python tests/quality_test.py "<a real 60 fps clip>" [start_seconds]

The RawFrame app must be open (it is asked over 127.0.0.1:8798, the same way the extension asks).
A 3 s piece of the clip is the ground truth at 60 fps. Every second frame is removed to make a
30 fps source, the app renders it back to 60 (and to 120), and the result is compared with the
ground truth frame by frame. The clip itself is only read.
"""
import hashlib
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

TMP = Path(__file__).resolve().parent / "tmp"
ENGINE = "http://127.0.0.1:8798"
results = []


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
            "stream=codec_name,width,height,pix_fmt,color_range,color_space,color_primaries,color_transfer,"
            "r_frame_rate,avg_frame_rate,nb_read_frames"
            ":stream_side_data=rotation:format=duration", "-of", "json", path)
    data = json.loads(r.stdout)
    s = data["streams"][0]
    s["duration"] = float(data["format"]["duration"])
    s["frames"] = int(s["nb_read_frames"])
    return s


def packet_durations(path):
    r = run("ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=duration_time", "-of", "csv=p=0", path)
    return sorted({line.strip().strip(",") for line in r.stdout.split() if line.strip().strip(",")})


def audio_md5(path):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-c", "copy", "-f", "md5", "-"],
                       capture_output=True, text=True)
    return r.stdout.strip()


def similarity(test, ref, pick_test="1", pick_ref="1"):
    """(SSIM, PSNR dB) between the chosen frames of two files."""
    graph = (f"[0:v]select='{pick_test}',setpts=N/TB,scale=in_range=tv:out_range=tv[a];"
             f"[1:v]select='{pick_ref}',setpts=N/TB,scale=in_range=tv:out_range=tv[b];"
             "[a][b]ssim;[0:v]select='" + pick_test + "',setpts=N/TB[c];[1:v]select='" + pick_ref + "',setpts=N/TB[d];[c][d]psnr")
    r = run("ffmpeg", "-hide_banner", "-i", test, "-i", ref, "-lavfi", graph, "-f", "null", "-")
    ssim = re.search(r"SSIM.*All:([0-9.]+)", r.stderr)
    psnr = re.search(r"PSNR.*average:([0-9.inf]+)", r.stderr)
    return float(ssim.group(1)), float(psnr.group(1)) if psnr.group(1) != "inf" else 99.0


def repeated_frames(path):
    """How many frames are (near) copies of the frame before them."""
    r = run("ffmpeg", "-hide_banner", "-i", path, "-vf",
            "tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-")
    values = [float(v) for v in re.findall(r"YAVG=([0-9.]+)", r.stdout)]
    return sum(v < 0.05 for v in values[1:]), len(values)


def enhance(src, dst, query):
    job = hashlib.md5(query.encode()).hexdigest()[:12]
    request = urllib.request.Request(f"{ENGINE}/enhance?{query}&id={job}", data=src.read_bytes(), method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
    with urllib.request.urlopen(request, timeout=900) as response:
        dst.write_bytes(response.read())
        enhance.cuts = response.headers.get("X-Scene-Cuts")
        return response.headers.get("X-Output-Fps")


def repeats_at(path, index):
    """True when frame `index` is a copy of the frame before it."""
    r = run("ffmpeg", "-hide_banner", "-i", path, "-vf",
            "tblend=all_mode=difference,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-", "-f", "null", "-")
    values = [float(v) for v in re.findall(r"YAVG=([0-9.]+)", r.stdout)]
    return values[index] < 0.05, values[index]


def tkhd_patched(path):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
    import service
    copy = TMP / "patch-check.mp4"
    copy.write_bytes(Path(path).read_bytes())
    before = copy.read_bytes()
    service.patch_tkhd(copy)
    same = copy.read_bytes() == before
    copy.unlink()
    return same


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    clip, start = Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "20"
    TMP.mkdir(parents=True, exist_ok=True)
    try:
        status = json.loads(urllib.request.urlopen(f"{ENGINE}/status", timeout=3).read())
    except OSError:
        print("The RawFrame app is not running.")
        return 2
    print(f"app: {status.get('app')} {status.get('version')} on {status.get('gpu')}\n")

    ref, src = TMP / "truth60.mp4", TMP / "source30.mp4"
    ff("-ss", start, "-t", "3", "-i", clip, "-r", "60", "-c:v", "libx264", "-crf", "6", "-preset", "fast",
       "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", ref)
    ff("-i", ref, "-vf", "select='not(mod(n,2))',setpts=N/30/TB", "-r", "30", "-c:v", "libx264", "-crf", "6",
       "-preset", "fast", "-pix_fmt", "yuv420p", "-c:a", "copy", src)
    r, s = probe(ref), probe(src)
    print(f"ground truth: {r['width']}x{r['height']} {r['frames']} frames @ 60   source: {s['frames']} frames @ 30\n")

    # ---- 60 fps: every second output frame has a real frame to be compared with ----
    out60 = TMP / "app60.mp4"
    fps = enhance(src, out60, "mode=60")
    o = probe(out60)
    check("60: exact frame rate", o["r_frame_rate"] == "60/1" and o["avg_frame_rate"] == "60/1" and fps == "60", o["avg_frame_rate"])
    check("60: exactly twice the frames", o["frames"] == 2 * s["frames"], f"{o['frames']} from {s['frames']}")
    check("60: constant frame timing", len(packet_durations(out60)) == 1, packet_durations(out60)[:3])
    check("60: same length as the source", abs(o["duration"] - s["duration"]) < 0.05, f"{o['duration']:.3f}s vs {s['duration']:.3f}s")
    check("60: audio is the untouched original", audio_md5(out60) == audio_md5(src) != "")
    check("60: format TikTok expects (h264, yuv420p, tv range)", (o["codec_name"], o["pix_fmt"], o.get("color_range")) == ("h264", "yuv420p", "tv"),
          (o["codec_name"], o["pix_fmt"], o.get("color_range")))
    check("60: same picture size", (o["width"], o["height"]) == (s["width"], s["height"]))
    tags = lambda p: (p.get("color_space"), p.get("color_primaries"), p.get("color_transfer"))
    check("60: colour tags are the source's (BT.709), not BT.601", tags(o) == tags(s) == ("bt709", "bt709", "bt709"), tags(o))
    rotation = (o.get("side_data_list") or [{}])[0].get("rotation", 0)
    check("60: patch does not rotate or flip the picture in players", abs(float(rotation)) < 1, f"rotation {rotation}")
    check("60: RawFrame patch is in the file", tkhd_patched(out60))

    kept = similarity(out60, ref, "not(mod(n,2))", "not(mod(n,2))")
    made = similarity(out60, ref, "mod(n,2)", "mod(n,2)")
    # what a viewer gets without the app: each frame shown twice
    dup = TMP / "dup60.mp4"
    ff("-i", src, "-vf", "fps=60", "-c:v", "libx264", "-crf", "6", "-preset", "fast", "-pix_fmt", "yuv420p", "-an", dup)
    held = similarity(dup, ref, "mod(n,2)", "mod(n,2)")
    print(f"\n      original frames after render : SSIM {kept[0]:.4f}  PSNR {kept[1]:.1f} dB")
    print(f"      new in-between frames         : SSIM {made[0]:.4f}  PSNR {made[1]:.1f} dB   (vs the real frames that were removed)")
    print(f"      without the app (frame held)  : SSIM {held[0]:.4f}  PSNR {held[1]:.1f} dB\n")
    check("60: original frames survive the render cleanly (SSIM > 0.97)", kept[0] > 0.97, f"{kept[0]:.4f}")
    check("60: new frames are closer to the truth than a held frame", made[0] > held[0] and made[1] > held[1],
          f"SSIM {made[0]:.4f} vs {held[0]:.4f}")
    check("60: no colour or brightness shift (PSNR of kept frames > 36 dB)", kept[1] > 36, f"{kept[1]:.1f} dB")
    repeats, total = repeated_frames(out60)
    ref_repeats, _ = repeated_frames(ref)
    check("60: no stutter (repeated frames no more than the truth + 1 at the end)", repeats <= ref_repeats + 1,
          f"{repeats} of {total}, truth has {ref_repeats}")

    # ---- 120 fps ----
    out120 = TMP / "app120.mp4"
    fps = enhance(src, out120, "mode=120")
    o = probe(out120)
    check("120: exact frame rate", o["r_frame_rate"] == "120/1" and o["avg_frame_rate"] == "120/1" and fps == "120", o["avg_frame_rate"])
    check("120: exactly four times the frames", o["frames"] == 4 * s["frames"], f"{o['frames']} from {s['frames']}")
    check("120: constant frame timing", len(packet_durations(out120)) == 1)
    check("120: same length as the source", abs(o["duration"] - s["duration"]) < 0.05, f"{o['duration']:.3f}s")
    check("120: audio is the untouched original", audio_md5(out120) == audio_md5(src) != "")
    check("120: RawFrame patch is in the file", tkhd_patched(out120))
    kept = similarity(out120, ref, "not(mod(n,4))", "not(mod(n,2))")
    mid = similarity(out120, ref, "eq(mod(n,4),2)", "mod(n,2)")
    print(f"\n      original frames after render : SSIM {kept[0]:.4f}  PSNR {kept[1]:.1f} dB")
    print(f"      half-way frames vs the truth  : SSIM {mid[0]:.4f}  PSNR {mid[1]:.1f} dB\n")
    check("120: original frames survive cleanly (SSIM > 0.97)", kept[0] > 0.97, f"{kept[0]:.4f}")
    check("120: half-way frames beat a held frame", mid[0] > held[0], f"SSIM {mid[0]:.4f} vs {held[0]:.4f}")
    repeats, total = repeated_frames(out120)
    check("120: no stutter (at most the last 3 frames repeat)", repeats <= 2 * ref_repeats + 3, f"{repeats} of {total}")

    check("120: colour tags are the source's (BT.709)", tags(o) == ("bt709", "bt709", "bt709"), tags(o))
    check("plain clip: no cut detected where there is none", enhance.cuts == "0", f"cuts={enhance.cuts}")

    # ---- a hard cut: one second of the clip, then one second of something that looks nothing like it ----
    cut_src, cut_out = TMP / "cut30.mp4", TMP / "cut60.mp4"
    size = f"{s['width']}x{s['height']}"
    ff("-ss", start, "-t", "1", "-i", clip, "-f", "lavfi", "-t", "1", "-i", f"testsrc2=size={size}:rate=30",
       "-filter_complex", "[0:v]fps=30,setsar=1,format=yuv420p[a];[1:v]setsar=1,format=yuv420p[b];[a][b]concat=n=2:v=1[v]",
       "-map", "[v]", "-an", "-c:v", "libx264", "-crf", "6", "-preset", "fast", "-pix_fmt", "yuv420p",
       "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", cut_src)
    enhance(cut_src, cut_out, "mode=60")
    c = probe(cut_src)["frames"] // 2          # first source frame of the second shot
    held, diff = repeats_at(cut_out, 2 * c - 2)   # tblend's output i compares frames i and i+1 -> frames 2c-2, 2c-1
    check("cut: the app found exactly the one cut", enhance.cuts == "1", f"cuts={enhance.cuts}")
    check("cut: no blended ghost frame, the last frame of the old shot is held", held, f"difference {diff:.3f}")
    moving, diff = repeats_at(cut_out, 2 * c - 4)
    check("cut: frames before the cut are still interpolated", not moving, f"difference {diff:.3f}")
    fresh, diff = repeats_at(cut_out, 2 * c - 1)
    check("cut: the new shot starts on its own first frame", not fresh, f"difference {diff:.3f}")

    print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

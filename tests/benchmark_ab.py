"""Quantitative Before vs After benchmark for RawFrame:
  - Baseline: Disk-based Vulkan RIFE (rife-v4.6 -> JPEG -> classic NVENC)
  - Upgraded: Zero-disk VapourSynth + TensorRT FP16 RIFE (rife-v4.25 -> mastering NVENC)
  - Upgraded + Clarity: Zero-disk TRT + neo_f3kdb deband + CAS sharpening

Measures wall time, speedup, throughput fps, temp disk MB, output size, bitrate, A/V drift,
and (on a real 60 fps clip downsampled to 30 fps) VMAF, PSNR, SSIM, and XPSNR against the
untouched 60 fps ground truth. Also benchmarks real 60 -> 120 fps gameplay rendering.

Source clips in C:\\Users\\vlxr-\\Desktop\\Test Clips\\ are strictly READ-ONLY.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import service
import trt_pipe

TMP_REPORT = ROOT / "tests" / "tmp" / "benchmark_ab_report.md"
TMP_JSON = ROOT / "tests" / "tmp" / "benchmark_ab_report.json"


def find_source_clip():
    candidates = []
    single = Path(r"C:\Users\vlxr-\Desktop\Test Clips\Single clips")
    if single.is_dir():
        candidates.extend(sorted(single.glob("*.mp4")))
    out = ROOT / "output"
    if out.is_dir():
        candidates.extend(sorted(out.glob("*60fps*.mp4")))
    for p in candidates:
        if p.is_file() and p.stat().st_size > 1_000_000:
            return p
    return None


def dir_bytes(folder):
    total = 0
    for root, _, files in os.walk(folder):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return total


def score_metrics(distorted, reference):
    """Run FFmpeg libvmaf + psnr + ssim + xpsnr between distorted and reference."""
    scores = {}
    # PSNR
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(distorted), "-i", str(reference),
         "-lavfi", "[0:v]setpts=PTS-STARTPTS[d];[1:v]setpts=PTS-STARTPTS[r];[d][r]psnr",
         "-f", "null", "-"],
        capture_output=True, text=True, timeout=180,
    )
    m = re.search(r"PSNR .*?average:([0-9.]+)", r.stderr or "")
    if m:
        scores["psnr"] = float(m.group(1))

    # SSIM
    rs = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(distorted), "-i", str(reference),
         "-lavfi", "[0:v]setpts=PTS-STARTPTS[d];[1:v]setpts=PTS-STARTPTS[r];[d][r]ssim",
         "-f", "null", "-"],
        capture_output=True, text=True, timeout=180,
    )
    m = re.search(r"SSIM .*?All:([0-9.]+)", rs.stderr or "")
    if m:
        scores["ssim"] = float(m.group(1))

    # XPSNR
    r2 = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(distorted), "-i", str(reference),
         "-lavfi", "[0:v]setpts=PTS-STARTPTS[d];[1:v]setpts=PTS-STARTPTS[r];[d][r]xpsnr",
         "-f", "null", "-"],
        capture_output=True, text=True, timeout=180,
    )
    m = re.search(r"XPSNR .*?average:\s*([0-9.]+)", r2.stderr or "")
    if m:
        scores["xpsnr"] = float(m.group(1))

    # VMAF
    r3 = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(distorted), "-i", str(reference),
         "-lavfi", "[0:v]setpts=PTS-STARTPTS[d];[1:v]setpts=PTS-STARTPTS[r];"
                   "[d][r]libvmaf=n_threads=6",
         "-f", "null", "-"],
        capture_output=True, text=True, timeout=240,
    )
    out_txt = (r3.stderr or "") + "\n" + (r3.stdout or "")
    m = re.search(r"VMAF score:\s*([0-9.]+)", out_txt)
    if m:
        scores["vmaf"] = float(m.group(1))
    return scores


def run_case(label, src, dst, target_fps, work, *, model, cq, enhance, force_vulkan):
    work.mkdir(parents=True, exist_ok=True)
    job = service.new_job(f"bench_{int(time.time()*1000)}", src.name, "bench")
    peak_temp = [0]
    stop = False

    import threading
    def watcher():
        while not stop:
            sz = dir_bytes(work)
            if sz > peak_temp[0]:
                peak_temp[0] = sz
            time.sleep(0.15)

    wt = threading.Thread(target=watcher, daemon=True)
    wt.start()
    t0 = time.time()
    try:
        res = service.enhance(
            src, dst, target_fps, job, work,
            model=model, encoder="h264_nvenc", cq=cq,
            enhance_clarity=enhance, force_vulkan=force_vulkan,
        )
    finally:
        stop = True
        wt.join(timeout=2)
    wall_s = time.time() - t0
    peak_mb = peak_temp[0] / (1024 * 1024)
    return {
        "label": label,
        "backend": res["backend"],
        "model": model,
        "enhance": enhance,
        "wall_s": round(wall_s, 2),
        "render_fps": round(res["frames"] / wall_s, 1),
        "peak_temp_mb": round(peak_mb, 1),
        "size_mb": round(res["size"] / (1024 * 1024), 2),
        "bitrate_mbps": round((res["bit_rate"] or 0) / 1_000_000, 2),
        "av_offset_ms": res["av_offset_ms"],
        "frames": res["frames"],
        "fps": res["fps"],
        "colour": res["colour"],
    }


def main():
    src_full = find_source_clip()
    if not src_full:
        raise SystemExit("No source clip found for benchmark.")
    print(f"Source (read-only): {src_full}")
    print(f"TRT available: {trt_pipe.trt_probe()}")
    print(f"Detected encoders: {service.detect_encoders()}")

    work_root = Path(tempfile.mkdtemp(prefix="rf_bench_ab_"))
    report = {"source": str(src_full), "encoders": service.detect_encoders(), "trt": trt_pipe.trt_probe()[2], "gt_30to60": [], "real_60to120": []}
    try:
        # Prepare a 4-second 60fps reference clip (1080p) and a 30fps half-rate input
        ref60 = work_root / "ref60.mp4"
        in30 = work_root / "in30.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-ss", "2", "-t", "4", "-i", str(src_full),
             "-vf", "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2,fps=60",
             "-c:v", "libx264", "-preset", "fast", "-crf", "12", "-pix_fmt", "yuv420p",
             "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(ref60)],
            check=True,
        )
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(ref60),
             "-vf", "select='not(mod(n,2))',setpts=N/30/TB", "-r", "30",
             "-c:v", "libx264", "-preset", "fast", "-crf", "12", "-pix_fmt", "yuv420p",
             "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
             "-c:a", "copy", str(in30)],
            check=True,
        )

        # Warm up TensorRT engine once (realistic steady-state user experience, also record cold-compile note)
        print("\n--- Warming TensorRT cache (one-time engine build for 1920x1080) ---")
        warm_dst = work_root / "warm.mp4"
        t_warm = time.time()
        run_case("TRT warmup", in30, warm_dst, 60, work_root / "w_warm", model="rife-v4.25", cq=19, enhance=False, force_vulkan=False)
        report["trt_cold_warmup_s"] = round(time.time() - t_warm, 2)
        print(f"Warmup done in {report['trt_cold_warmup_s']}s")

        # Part A: Ground-truth 30 -> 60 fps comparison (score vs untouched ref60!)
        print("\n--- Part A: Ground-Truth Quality + Speed (30 fps -> 60 fps, 4s 1080p) ---")
        cases_a = [
            ("Baseline (Disk Vulkan v4.6)", "rife-v4.6", 19, False, True),
            ("Upgraded (Zero-Disk TRT v4.25)", "rife-v4.25", 19, False, False),
            ("Upgraded + Clarity (TRT v4.25)", "rife-v4.25", 18, True, False),
        ]
        for idx, (label, model, cq, enh, fvk) in enumerate(cases_a):
            dst = work_root / f"a_{idx}.mp4"
            row = run_case(label, in30, dst, 60, work_root / f"wa_{idx}", model=model, cq=cq, enhance=enh, force_vulkan=fvk)
            row["metrics"] = score_metrics(dst, ref60)
            report["gt_30to60"].append(row)
            print(f"{label}: {row['wall_s']}s ({row['render_fps']} fps) | temp={row['peak_temp_mb']} MB | "
                  f"size={row['size_mb']} MB | metrics={row['metrics']}")

        # Part B: Real 60 -> 120 fps gameplay throughput comparison
        print("\n--- Part B: Real Gameplay 60 fps -> 120 fps (4s 1080p) ---")
        cases_b = [
            ("Baseline (Disk Vulkan v4.6)", "rife-v4.6", 19, False, True),
            ("Upgraded (Zero-Disk TRT v4.25)", "rife-v4.25", 19, False, False),
        ]
        for idx, (label, model, cq, enh, fvk) in enumerate(cases_b):
            dst = work_root / f"b_{idx}.mp4"
            row = run_case(label, ref60, dst, 120, work_root / f"wb_{idx}", model=model, cq=cq, enhance=enh, force_vulkan=fvk)
            report["real_60to120"].append(row)
            print(f"{label}: {row['wall_s']}s ({row['render_fps']} fps) | temp={row['peak_temp_mb']} MB | "
                  f"size={row['size_mb']} MB | av={row['av_offset_ms']}ms")

        # Write JSON & Markdown summary
        TMP_REPORT.parent.mkdir(parents=True, exist_ok=True)
        TMP_JSON.write_text(json.dumps(report, indent=2), encoding="utf-8")

        base_a = report["gt_30to60"][0]
        base_b = report["real_60to120"][0]
        lines = [
            "# RawFrame Before vs After Benchmark Report",
            f"- **Source (read-only):** `{src_full.name}` (4s @ 1080p)",
            f"- **TensorRT Backend:** `{report['trt']}` (one-time cache compile: `{report['trt_cold_warmup_s']}s`)",
            f"- **Detected Encoders:** `{', '.join(report['encoders'])}`",
            "",
            "## Part A — 30 → 60 fps Ground-Truth (vs untouched 60 fps original)",
            "| Pipeline | Time (s) | Speedup | Throughput | Temp Disk (MB) | Size (MB) | VMAF | PSNR (dB) | SSIM | XPSNR (dB) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in report["gt_30to60"]:
            sp = round(base_a["wall_s"] / max(0.01, r["wall_s"]), 2)
            m = r.get("metrics", {})
            lines.append(
                f"| {r['label']} | {r['wall_s']} | **{sp}×** | {r['render_fps']} fps | {r['peak_temp_mb']} | {r['size_mb']} | "
                f"{m.get('vmaf', '—')} | {m.get('psnr', '—')} | {m.get('ssim', '—')} | {m.get('xpsnr', '—')} |"
            )
        lines += [
            "",
            "## Part B — 60 → 120 fps Real Gameplay Throughput",
            "| Pipeline | Time (s) | Speedup | Throughput | Temp Disk (MB) | Size (MB) | Bitrate (Mbps) | A/V Drift (ms) |",
            "|---|---:|---:|---:|---:|---:|---:|---:|",
        ]
        for r in report["real_60to120"]:
            sp = round(base_b["wall_s"] / max(0.01, r["wall_s"]), 2)
            lines.append(
                f"| {r['label']} | {r['wall_s']} | **{sp}×** | {r['render_fps']} fps | {r['peak_temp_mb']} | {r['size_mb']} | "
                f"{r['bitrate_mbps']} | {r['av_offset_ms']} |"
            )
        TMP_REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"\nSaved report: {TMP_REPORT}")
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


if __name__ == "__main__":
    main()

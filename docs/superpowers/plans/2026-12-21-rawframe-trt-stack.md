# RawFrame Zero-Disk TensorRT + Reliability + UX Upgrade Plan

> **For agentic workers:** Implementing inline task-by-task in the current session with real benchmarks and full suite verification after edits.

**Goal:** Add a zero-disk VapourSynth + TensorRT FP16 RIFE streaming backend with optional gameplay deband/CAS sharpening, multi-GPU encoder auto-detect, Phase 3 reliability hardening, synced presets/metrics UI, and real quantitative Before/After benchmark proof.

**Architecture:** `app/trt_pipe.py` runs `vapoursynth-portable\python.exe` to decode (`lsmas`/`ffms2`), run `misc.SCDetect`, interpolate with `vsmlrt.RIFE` (TensorRT FP16), optionally apply `neo_f3kdb` deband + `cas.CAS` sharpening, and stream raw Y4M straight into `ffmpeg` stdin (zero temp PNG/JPEG files). `app/service.py` auto-selects TensorRT when available (falling back cleanly to `rife-ncnn-vulkan`), probes hardware encoders (`nvenc` h264/hevc/av1, `amf`, `qsv`, `libx264`), enforces Phase 3 hardening (`ffprobe` timeout, Windows Job Object, free-disk check, atomic `settings.json`, strict `port_owner`, `SO_EXCLUSIVEADDRUSE`, stall guard), and shares `enhance` + presets via `extension/contract.js`.

**Tech Stack:** Python 3.12, VapourSynth R79, `vsmlrt` + TensorRT (`vstrt.dll`), `rife_v4.25.onnx`/`rife_v4.6.onnx`, `neo_f3kdb`, `cas`, FFmpeg 9.1 (NVENC/AMF/QSV/libvmaf/psnr/ssim/xpsnr), Tkinter, Chrome MV3.

**Spec:** `docs/superpowers/specs/2026-12-21-rawframe-trt-stack-design.md`

## Global Constraints
- Never modify `C:\VideoEngine` or downgrade `torch 2.11.0+cu128`.
- Never write, rename, re-encode, or delete anything in `C:\Users\vlxr-\Desktop\Test Clips\`.
- Never `git commit` or `git push` unless explicitly requested.
- Keep `app/service.py` listening on `127.0.0.1:8798` only, `VERSION = "2.4.1"`, and zero telemetry.
- Store RawFrame's TensorRT engine cache in `%LOCALAPPDATA%\RawFrame\trt_cache` (via `RAWFRAME_TRT_CACHE`).
- Keep extension popup width at `376px` and `popup_views.mjs` passing `<= 580 x 600`.
- Keep Patch-mode `job.result` keys strictly compatible with `app_test.py` and `patch_proof.py` (`coremedia`, `fps`, `frames`, `patched`, `playable`).

## Review Focus
- Variable-frame-rate phone/screen clips piped into VapourSynth must be normalized to CFR before RIFE so motion speed and A/V offset stay <= 45 ms.
- Sources with odd dimensions or non-BT.709 color tags must come out even-sized, `yuv420p`, `bt709`, `tv` range.
- Sources without audio streams must mux cleanly with no `-map 1:a:0?` error.
- Killing/cancelling a mid-render TensorRT job must kill both the VapourSynth Python process and FFmpeg pipe consumer immediately (Windows Job Object + explicit kill).
- Older `settings.json` or mock `/options` payloads lacking `enhance` must default cleanly to `0` without failing validation.

---

### Task 1: Zero-Disk TensorRT Backend (`app/trt_pipe.py`)
- Create `app/trt_pipe.py` with:
  - `find_vs_python()`, `trt_available()`, `trt_cache_dir()`, `SUPPORTED_TRT_MODELS` (`rife-v4.25`, `rife-v4.6`).
  - `build_vs_script(...)` generating a clean, self-contained VapourSynth script (decode via `lsmas`/`ffms2` -> VFR->CFR `std.AssumeFPS` / `fpsnum`/`fpsden` -> `misc.SCDetect` -> `vsmlrt.RIFE` FP16 TRT -> optional `neo_f3kdb` light deband + `cas.CAS` sharpening -> `YUV420P8` BT.709 limited -> `clip.output(sys.stdout.buffer, y4m=True)` with progress printed to stderr).
  - `render_trt(...)` spawning VapourSynth Python stdout -> FFmpeg stdin, parsing progress, honoring cancel/stall timeouts, cleaning up both processes on failure/cancel, and returning probed verification facts.
  - Also attach spawned processes to a callback (`attach_proc`) for Windows Job Object containment.

### Task 2: Phase 3 Hardening + Multi-GPU Encoders + Enhance Wiring (`app/media.py`, `app/service.py`)
- `app/media.py`: add `timeout=60` to `probe()`, catch `TimeoutExpired` -> `EnhanceError("INVALID_VIDEO", ...)`.
- `app/service.py`:
  - Add Windows Job Object (`attach_to_job_object()`), `check_free_space()`, atomic `save_options()`, strict `port_owner()` requiring `app == "RawFrame"`, `SO_EXCLUSIVEADDRUSE` in `Server.server_bind()`, wall-clock stall guard when `total <= 0`, and `expect` passed to `verify_final()` in Patch mode.
  - Add `detect_encoders()` supporting `h264_nvenc`, `hevc_nvenc`, `av1_nvenc`, `h264_amf`, `hevc_amf`, `h264_qsv`, `hevc_qsv`, `libx264` with tuned flags per encoder.
  - Add `enhance` (`0`/`1`, default `0`) and `PRESETS` (`clean`, `sharp`, `fast`, `patch`) to options, `contract()`, `/options`, `/jobs`, and `render_options()`.
  - Add `NO_SPACE` to `ERROR_CODES`.
  - Route `enhance()` to `trt_pipe.render_trt()` when TensorRT is available and the chosen model is supported (`rife-v4.25` / `rife-v4.6`) and `target > info["fps"]`, with automatic fallback to `rife-ncnn-vulkan` (plus FFmpeg `hqdn3d`/`cas` filter when `enhance=1`).
  - Record `backend`, `elapsed_s`, `render_fps`, `enhance`, `temp_mb` on render jobs only (keeping Patch mode's exact 5-key result untouched!).

### Task 3: Desktop App UX (`app/RawFrame.pyw`)
- Show live backend badge (`TRT` / `VK`) beside GPU name in header.
- Add 1-click **Presets** row (`Clean`, `Sharp`, `Fast`, `Patch`) synced to controls.
- Add **Clarity** (`Off` / `On`) toggle synced with shared `enhance` option.
- Populate Encoder selector from `service.DETECTED_ENCODERS` (e.g. `H.264`, `H.265`, `AV1`, `Software`).
- Show real render telemetry on finished job cards (`TRT · 18.4s · 32.6 fps · 41.2 MB`).

### Task 4: Extension Contract, Bridge Abort & UI (`extension/`)
- `extension/contract.js`: add `av1_nvenc`, `h264_amf`, `hevc_amf`, `h264_qsv`, `hevc_qsv`, `gpuEnhance: false`, `NO_SPACE`.
- `extension/bridge.js`: track active `AbortController`s and abort on `{ op: "abort", n }` / port errors / `pagehide` / `beforeunload`.
- `extension/background.js`: include `gpuEnhance` in `SHARED`, `toApp`, `fromApp`, `sameOptions`, and optional `enhance` in `appOptions()`.
- `extension/content.js`: read `gpuEnhance` and forward `enhance=0|1` in `renderParams()`; add friendly `NO_SPACE` error text.
- `extension/popup.html` & `extension/popup.js`: add **Clarity + Deband** toggle inside `Advanced ▾`, show `TRT` / `VK` backend badge when online, update `Advanced` summary, and support `AV1` / `AMF` / `QSV` encoder labels cleanly.

### Task 5: Quantitative A/B Benchmark (`tests/benchmark_ab.py`) & Verification
- Create `tests/benchmark_ab.py` to test **Old Disk-Vulkan (`v4.6` -> JPEG -> old NVENC)** vs **New Zero-Disk TensorRT (`v4.25` FP16 -> mastering NVENC)** vs **TRT + Clean Gameplay (`enhance=1`)** on a real read-only clip slice from `C:\Users\vlxr-\Desktop\Test Clips\Single clips\`.
- Report wall time, speedup ×, throughput fps, temp disk MB, output size MB, bitrate, A/V offset, and **VMAF / PSNR / SSIM / XPSNR** (using real 60 fps clip downsampled to 30 -> 60 fps for ground-truth scoring, plus 60 -> 120 fps speed test).
- Add targeted hardening unit tests (`tests/hardening_test.py`) covering `probe` timeout, atomic `settings.json`, `port_owner` strict check, `NO_SPACE`, encoder detection, and `trt_pipe` script generation.
- Run ALL Python, Node, MP4 parity, and headless Chrome `popup_views.mjs` suites and inspect final `RawFrame.pyw` / popup visually.
- Update `HANDOFF.md` with exact numbers and results.

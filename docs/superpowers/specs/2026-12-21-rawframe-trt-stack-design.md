# RawFrame Zero-Disk TensorRT + Reliability + UX Upgrade — Design Spec

**Date:** 2026-12-21
**Status:** Proposed (awaiting approval before implementation)
**Target repo:** `C:\Users\vlxr-\Desktop\Projects & Extensions\RawFrame`

## Intent & Why

RawFrame currently interpolates videos through a disk-bound Vulkan chain (`ffmpeg -> %08d.png -> rife-ncnn-vulkan -> %08d.jpg -> ffmpeg`), which took **245.3 s (~4.1 min)** for a 53.8 s 1080p60 -> 120 fps clip and introduced an intermediate lossy JPEG pass.

Secondary PC already has **VapourSynth R79 + `vsmlrt` + TensorRT (`vstrt.dll`) + `rife_v4.25.onnx` / `rife_v4.6.onnx` + `libplacebo` / `neo_f3kdb` / `cas`**, plus FFmpeg with `h264_nvenc`, `hevc_nvenc`, `av1_nvenc`, `h264_amf`, `hevc_amf`, `h264_qsv`, `hevc_qsv`, and `libvmaf`/`psnr`/`ssim`/`xpsnr`.

Upgrading RawFrame to a **zero-disk TensorRT streaming pipeline**, closing the remaining Phase 3 reliability gaps, adding multi-GPU encoder auto-detect, and polishing both the desktop console and Chrome extension unlocks major speed, quality, and reliability gains—all proven with hard before/after benchmark numbers.

## Goals, Non-Goals, Anti-Goals

### Goals
1. **Zero-Disk TensorRT Backend (`app/trt_pipe.py` + `app/service.py`):** Stream frames directly in memory/pipe from VapourSynth (`lsmas`/`ffms2`) -> `misc.SCDetect` -> `vsmlrt.RIFE` (TensorRT FP16 on RTX 4060 Tensor Cores, automatic scene-cut holding) -> optional clean gameplay filter (`deband` + `cas` sharpening) -> FFmpeg hardware encoder (`h264_nvenc` / `hevc_nvenc` / `av1_nvenc`). Zero temp PNGs, zero lossy JPEG round-trip.
2. **Automatic Fallback & Multi-GPU Support:** Keep `rife-ncnn-vulkan` as automatic fallback when TensorRT/VapourSynth is unavailable, and auto-detect available hardware encoders (`nvenc`, `amf`, `qsv`, `libx264`).
3. **Phase 3 Reliability Hardening (`ARCHITECTURE_PLAN.md` 3.3–3.6):**
   - `ffprobe` timeouts in `app/media.py`.
   - Windows Job Object in `app/service.py` so killed/crashed app never leaves orphaned `ffmpeg`/`rife`/`python` children.
   - Free-disk-space preflight check (`NO_SPACE` added to contract) before uploads/renders.
   - Atomic writes for `app/settings.json` (`write temp -> os.replace`).
   - Strict `port_owner()` checking `app == "RawFrame"` + `SO_EXCLUSIVEADDRUSE` on Windows.
   - Strong Patch-mode `verify_final()` passing probed `expect` metadata (rate, frames, codec).
   - `extension/bridge.js` aborting active large-file fetches when its `MessagePort` closes.
   - Non-blocking wall-clock stall guard in `run_stage()`.
4. **Desktop App & Extension UX Level-Up:**
   - **One-click Quality Presets** synced via contract (`clean` = Clean Gameplay, `sharp` = Sharp TikTok, `fast` = Fast Draft, `patch` = Patch Only).
   - **Optional `enhance` (Clarity + Deband)** toggle (`off` / `on`): subtle `neo_f3kdb` / `placebo.Deband` + `CAS` sharpening tailored for clean gameplay uploads (prevents dark banding after TikTok re-encode).
   - **Live Backend Badge** (`TRT` / `VK` / `CPU`) and **real render telemetry** on finished job cards (elapsed seconds, speedup FPS, output size, bitrate, backend used).
   - **Zero-regression contract sync:** all new keys (`enhance`, `av1_nvenc`, `h264_amf`, `hevc_amf`, `h264_qsv`, `hevc_qsv`, `NO_SPACE`) live in `extension/contract.js` and `app/service.py:contract()` and are enforced by `tests/contract.test.mjs`.
5. **Hard Before/After Proof (`tests/benchmark_ab.py`):**
   - Run the **baseline Disk-Vulkan pipeline** and **new Zero-Disk TensorRT pipeline** on the exact same real clip slice (read-only source!).
   - Measure and report exact **wall time (s)**, **render speed (fps)**, **speedup factor**, **temp disk written (MB)**, **output size (MB)**, **bitrate**, **A/V offset (ms)**, and FFmpeg **VMAF / PSNR / SSIM / XPSNR** quality metrics (comparing 30 -> 60 fps against real 60 fps ground truth when available, plus 60 -> 120 fps speed/integrity checks).
   - Run all Python, Node, MP4 parity, and headless Chrome UI tests with exact pass/fail counts.

### Non-Goals
- No cloud workflows or external servers (Vercel `/workflow` stays unused; local-first step safety is implemented natively in Python).
- No modification to `C:\VideoEngine` or `torch 2.11.0+cu128`.
- No writes/renames/deletes in `C:\Users\vlxr-\Desktop\Test Clips\`.
- No `git commit` or `git push` unless the user asks.
- No building an Antigravity MCP App server/plugin in this pass (deferred per user choice of Approach 1).

### Anti-Goals
- Breaking existing contract invariants (`127.0.0.1:8798`, Origin allow-list, upload-only extension scope, 4-byte `tkhd` patch proof, single GPU render queue, no telemetry).
- Introducing a TensorRT path that silently drops audio, shifts A/V sync > 45 ms, or corrupts BT.709 color tags.
- Making the extension popup wider than 376 px or breaking `popup_views.mjs` / `contract.test.mjs`.

## Constraints

- Reuse already-installed `C:\Users\vlxr-\Tools\vapoursynth-portable\python.exe` (VapourSynth R79 + `vsmlrt` + `vstrt.dll` + bundled `rife_v4.25.onnx` / `rife_v4.6.onnx`) — zero invasive changes to global Python or `C:\VideoEngine`.
- Store RawFrame's own TensorRT engine cache under `%LOCALAPPDATA%\RawFrame\trt_cache` (configurable via `RAWFRAME_TRT_CACHE`) so it never touches `C:\VideoEngine\trt_cache`.
- Note: `rife_v4.25` TensorRT engine compiles once per resolution/model on first run (~20–45 s), then caches permanently for near-instant startup on every subsequent render.
- Keep `C:\Users\vlxr-\Desktop\Projects & Extensions\RawFrame\output\` gitignored.

## Approaches Considered

1. **Full Zero-Disk TensorRT + Polish Stack (Selected):** Zero-disk VapourSynth -> TensorRT FP16 RIFE -> optional Deband/CAS -> NVENC/AMF/QSV/AV1, plus Phase 3.3–3.6 hardening, presets, live backend/metrics readouts, and full A/B benchmark proof. Best speed and quality jump on Secondary PC's RTX 4060 while keeping full cross-GPU fallback.
2. **Approach 1 + Antigravity Live MCP App:** Same as #1 plus a dedicated MCP App plugin inside Antigravity. Rejected for now as extra scope/plugin overhead not needed to make RawFrame itself better.
3. **Targeted Vulkan Upgrade Only:** Keep disk-based `rife-ncnn-vulkan` and only finish hardening/presets/encoders. Rejected because it leaves the largest RTX 4060 speed and zero-disk lossless quality upgrade unused.

## Design Details

### 1. New Module: `app/trt_pipe.py`
- `trt_available()`: probes `vapoursynth-portable\python.exe` (or `RAWFRAME_VS_PYTHON`) for `vapoursynth`, `vsmlrt`, and `vs.core.trt` once at startup (cached).
- `SUPPORTED_TRT_MODELS`: maps `rife-v4.25` -> `vsmlrt.RIFEModel.v4_25`, `rife-v4.6` -> `vsmlrt.RIFEModel.v4_6`.
- `render_trt(src, dst, target_fps, info, encoder_args, out_colour, job, work, ...)`:
  - Runs a generated `.py` worker inside `vapoursynth-portable\python.exe` that opens `src` via `lsmas.LWLibavSource` (fallback `ffms2.Source`), normalizes VFR via `fpsnum`/`fpsden` when needed, runs `misc.SCDetect(threshold=0.12)` for clean hard-cut protection, converts to RGBS/RGBH for `vsmlrt.RIFE(multi=Fraction(...), model=..., backend=Backend.TRT(fp16=True, output_format=0, device_id=0, ...))`, optionally applies **Clean Gameplay Enhance** (`neo_f3kdb` light 16-bit deband + `cas.CAS(sharpness=0.35)`), converts cleanly to `YUV420P8` (`matrix_s="709"`, `range_s="limited"`), and streams raw Y4M frames directly to `ffmpeg -f yuv4mpegpipe -i -` stdin (mapped with source audio + `OUT_COLOUR` + `-itsoffset` sync fix).
  - Streams progress (`frame=N/total`) back via stderr/stdout to update `job.update("interpolate", ...)`.
  - Sets `engine_dir` to `%LOCALAPPDATA%\RawFrame\trt_cache`.
  - Cleanly kills both subprocesses on cancellation/timeout.
  - Note: for models only present in Vulkan (`rife-v4.26`, `rife-v4.25-lite`) or non-TRT machines, seamlessly routes to the existing `rife-ncnn-vulkan` chain (with optional FFmpeg `cas` / `hqdn3d` clarity when `enhance=1`).

### 2. Multi-GPU & Encoder Auto-Detection (`app/service.py`)
- `detect_encoders()`: probes which of `h264_nvenc`, `hevc_nvenc`, `av1_nvenc`, `h264_amf`, `hevc_amf`, `h264_qsv`, `hevc_qsv` actually initialize on this PC (cached at startup; always includes `libx264`).
- `encoder_args()` supports tuned flags for:
  - NVENC (`h264_nvenc`, `hevc_nvenc`, `av1_nvenc`): `-preset p7 -tune hq -rc vbr -cq <cq> -b:v 0 -multipass fullres -rc-lookahead 32 -bf 3 -b_ref_mode middle -spatial-aq 1 -temporal-aq 1 -aq-strength 8` (plus `-maxrate`/`-bufsize`).
  - AMF (`h264_amf`, `hevc_amf`): `-quality quality -rc vbr_peak -qp_i/-qp_p`.
  - QSV (`h264_qsv`, `hevc_qsv`): `-preset veryslow -global_quality <cq>`.
  - Software (`libx264`): `-preset slow -crf <cq>`.
- `GET /status` adds `backend` (`"trt"` or `"vulkan"`), `encoders` (detected list), and `presets`.
- `job.result` includes `backend` (`"trt"`/`"vulkan"`/`"encode"`), `elapsed_s`, `render_fps`, and `enhance` so finished cards show real numbers. (Checked against `tests/app_test.py` and `tests/patch_proof.py` — Patch-mode result shape stays strictly backward-compatible!)

### 3. Phase 3 Hardening (`app/media.py`, `app/service.py`, `extension/bridge.js`)
- `app/media.py`: `probe()` adds `timeout=60` and catches `subprocess.TimeoutExpired` -> `EnhanceError("INVALID_VIDEO", ...)`.
- `app/service.py`:
  - `win_job_object()` (`CREATE_JOB_OBJECT`, `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) attaches every spawned `ffmpeg` / `rife` / `vapoursynth` process so nothing survives if RawFrame crashes or is killed.
  - `check_free_space(folder, needed_bytes)` raises `EnhanceError("NO_SPACE", ..., 507)` (or `400`/`507` — added to `ERROR_CODES` and `contract.js`).
  - `save_options()` writes to `settings.json.tmp` and swaps via `os.replace()`.
  - `port_owner()` requires `data.get("app") == "RawFrame"`.
  - `Server.server_bind()` sets `SO_EXCLUSIVEADDRUSE` on Windows.
  - `run_job()` Patch mode passes probed `expect` metadata into `verify_final()`.
  - `run_stage()` enforces a wall-clock stall timeout even when `total` is unknown.
- `extension/bridge.js`: keeps an active `Set` of `AbortController`s for in-flight long fetches and aborts them if the message port closes/errors or receives an explicit `{ op: "abort", n }` message.

### 4. Presets, Clarity Toggle & Live Readouts (`app/RawFrame.pyw`, `extension/popup.*`, `extension/contract.js`)
- Shared option `enhance` (`0` / `1`, default `0`) for **Clean Gameplay Enhance** (light 16-bit deband + CAS adaptive sharpening).
- **Presets bar** in both desktop app and extension (`Clean` = 120 fps / `v4.25` / H.264 / CQ 19 / enhance off; `Sharp` = 120 fps / `v4.25` / H.264 / CQ 18 / enhance on; `Fast` = 60 fps / `v4.25` / H.264 / CQ 20 / enhance off; `Patch` = patch only).
- **Live backend pill** (`TRT` / `VK`) in the app header and extension popup.
- **Finished card telemetry** in `RawFrame.pyw`: shows e.g. `TRT · 18.4s · 32.6 fps · 41.2 MB · 120/1`.

### 5. Quantitative Benchmark (`tests/benchmark_ab.py`)
- Uses a short real clip slice (e.g., 4 s from `C:\Users\vlxr-\Desktop\Test Clips\Single clips\` — strictly read-only!).
- Runs:
  1. **Baseline (Old Disk-Vulkan):** `rife-ncnn-vulkan` (`rife-v4.6`) -> JPEG -> `h264_nvenc` (old flags, no enhance).
  2. **Upgraded (Zero-Disk TensorRT):** `vsmlrt.RIFE` (`rife-v4.25`, FP16 TRT) -> `h264_nvenc` mastering flags.
  3. **Upgraded + Clean Gameplay (`enhance=1`):** Zero-disk TRT + light deband + CAS sharpening.
- Computes:
  - Exact render time (s), speedup multiplier (`old_s / new_s`), throughput (fps), temp disk written (MB), output size (MB), bitrate (Mbps), A/V offset (ms).
  - For **30 -> 60 fps ground-truth test** (dropping every 2nd frame of a real 60 fps clip): **VMAF**, **PSNR**, **SSIM**, and **XPSNR** against the original untouched 60 fps frames!
- Saves JSON + readable summary table to `tests/tmp/benchmark_ab_report.md`.

## Decisions Left to the Builder (My Calls)
- Exact `misc.SCDetect` threshold (`0.12` default; tune if benchmark shows false cuts or missed cuts).
- Exact `neo_f3kdb` / `cas` strength (`cas sharpness=0.35`, light deband) tuned by visual + VMAF/PSNR check.
- Keeping `VERSION = "2.4.1"` until the user wants a tagged release.

## Builder Check Notes
- Double-checked `vsmlrt.RIFE` API (`multi`, `model`, `backend=Backend.TRT`), `vs.core.trt.DeviceProperties(0)`, and bundled `rife_v4.25.onnx` / `rife_v4.6.onnx` paths directly on Secondary PC.
- Confirmed `extension/contract.js` and `tests/contract.test.mjs` pin `ENCODERS`, `ERRORS`, `SETTINGS`, and `APP_PORT` — all additions must stay synchronized in both files.
- Confirmed `tests/app_test.py` and `tests/patch_proof.py` assert exact keys for **Patch** jobs (`["coremedia", "fps", "frames", "patched", "playable"]`), so telemetry keys are added to **render** jobs only (or optional/separate fields not breaking Patch mode).
- Confirmed `tests/popup_views.mjs` enforces `<= 580 x 600` with nothing cut, so any new popup controls live neatly inside the existing tall 376 px layout / `Advanced ▾` drawer.

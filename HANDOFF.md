# HANDOFF — RawFrame (2026-12-21, v2.5.0 Release)

## Latest session (2026-12-21, Antigravity — Split Preview, Local Installer & v2.5.0 Release)
- **Files added:** `app/preview.py`
- **Files changed:** `app/RawFrame.pyw`, `app/service.py`, `extension/manifest.json`, `installer/RawFrame.iss`, `installer/build_installer.ps1`, `.github/workflows/ci.yml`, `.github/workflows/release.yml`, `.gitignore`
- **What changed:**
  - **Interactive Before / After Split Preview (`app/preview.py`):** Added `Preview` link on staged clip cards opening a modal frame scrubber with a draggable acid-lime split bar comparing Original vs. `Clarity + Deband` / `TikTok Pro Look` / `2x AI`.
  - **Version bumped to `2.5.0`** across `app/service.py`, `extension/manifest.json`, and `installer/RawFrame.iss`.
  - **Local Windows Installer built:** `dist\RawFrame.exe` (`18.6 MB`) + `dist-installer\RawFrame-Setup-v2.5.0.exe` (`20.9 MB`) via PyInstaller + Inno Setup 6 (`ISCC.exe`, fixed PS 5.1 stderr check in `build_installer.ps1`).
  - **GitHub CI/Release upgraded:** Added `app/preview.py`, `app/trt_pipe.py`, `app/updater.py`, and `hardening_test.py` to `ci.yml`, and bundled `app/assets` into `release.yml`.
- **Verification:**
  - `py_compile` (all 8 `app/*.py(w)` files): **PASS** (`exit 0`).
  - `preview.render_pair()` on `IMG_3402.MOV`: **PASS** (`(880, 491)`, visually inspected split bar).
  - Python **81/81**, Node **5/5 suites**, `mp4_parity` **37/37**.
  - Installer build: **PASS** (`RawFrame-Setup-v2.5.0.exe`, 4.5s compile).
- **Files in progress:** None.

---

# HANDOFF — RawFrame (2026-12-21, All 4 Launch Upgrades)

## Latest session (2026-12-21, Antigravity — AI Upscale, TikTok Pro Look, NVDEC, Launch Polish & Shortcut)
- **Files added:** `app/assets/models/2x-NomosUni_span_multijpg.onnx` (read-only copy; `C:\VideoEngine` untouched), `app/assets/shaders/tiktok_gaming.glsl`, `app/updater.py`, `docs/privacy.html`, `docs/index.html`, `installer/RawFrame.iss`, `installer/build_installer.ps1`.
- **Files changed:** `app/trt_pipe.py`, `app/service.py`, `app/RawFrame.pyw`, `extension/contract.js`, `extension/background.js`, `extension/bridge.js`, `extension/content.js`, `extension/popup.html`, `extension/popup.js`, `Desktop\RawFrame.lnk`, `RawFrame.lnk`.
- **What changed:**
  - **AI Upscaling (`upscale=0|2`):** `2x-NomosUni_span_multijpg.onnx` via `vsmlrt.inference` FP16 TensorRT (auto-tiled above 720p, clamped to 4K max edge) running before RIFE so fewer frames are upscaled.
  - **TikTok Dark-Gaming Look (`look=none|tiktok`):** `libplacebo` GLSL shader (`tiktok_gaming.glsl`: anti-crush black floor lift, local contrast clarity, subtle OLED S-curve, cool shadow separation, gentle red accent pop) + FFmpeg fallback filter.
  - **NVDEC Hardware Decode:** `lsmas.LWLibavSource(..., prefer_hw=3)` with automatic CPU fallback inside VapourSynth, plus `-hwaccel cuda` on FFmpeg NVENC paths.
  - **Launch Polish:** Non-blocking GitHub Releases auto-updater (`app/updater.py`, zero telemetry, subtle clickable banner only when newer release exists), Chrome Web Store `docs/privacy.html`, landing page `docs/index.html`, and Inno Setup 6 installer build (`installer/RawFrame.iss` + `build_installer.ps1`).
  - **Desktop Shortcuts Refreshed:** `C:\Users\vlxr-\Desktop\RawFrame.lnk` and project `RawFrame.lnk`.
- **Verification:**
  - Live GPU smoke test (NVDEC + `2x-NomosUni` TensorRT + `tiktok_gaming.glsl` + `rife-v4.25` 60→120 fps + `patch_tkhd` + `verify_final`): **PASS** (`1280x720`, `120/1`, `backend=trt`, `upscale=2`, `look=tiktok`, `av_ms=0.0`, `playable=True`).
  - `py_compile` (all 7 `app/*.py(w)` files): **PASS** (`exit 0`).
  - Python: `hardening_test.py` (19/19), `engine_api_test.py` (19/19), `options_test.py` (16/16), `patch_proof.py` (27/27) — **81/81 passed**.
  - Node: **5/5 suites**, `mp4_parity.mjs` (**37/37**), headless Chrome `popup_views.mjs` (**22/22**).
- **Files in progress:** None.
- **Next step:** Launch RawFrame from the refreshed Desktop shortcut and reload the unpacked extension in Chrome. (Commit/push only when user asks.)

---

# HANDOFF — RawFrame (2026-12-21)

## Latest session (2026-12-21, Antigravity — Zero-Disk TensorRT + Phase 3 Hardening + Presets/Metrics)
- **Spec & Plan:** `docs/superpowers/specs/2026-12-21-rawframe-trt-stack-design.md`, `docs/superpowers/plans/2026-12-21-rawframe-trt-stack.md`
- **Files added:** `app/trt_pipe.py`, `tests/hardening_test.py`, `tests/benchmark_ab.py`
- **Files changed:** `app/service.py`, `app/media.py`, `app/RawFrame.pyw`, `extension/contract.js`, `extension/bridge.js`, `extension/background.js`, `extension/content.js`, `extension/popup.html`, `extension/popup.css`, `extension/popup.js`
- **What changed:**
  - **Zero-disk VapourSynth + TensorRT FP16 RIFE backend (`app/trt_pipe.py`):** Reuses already-installed `vapoursynth-portable` (R79 + `vsmlrt` + `vstrt.dll` + bundled `rife_v4.25.onnx` / `rife_v4.6.onnx`), isolates TensorRT cache in `%LOCALAPPDATA%\RawFrame\trt_cache` (never touches `C:\VideoEngine`), isolates `lsmas`/`ffms2` index files in `work_dir`, edge-pads non-multiple-of-32 resolutions (e.g. `1920x1080 -> 1088`) and crops back pixel-exact, runs `misc.SCDetect` hard-cut protection, applies optional `neo_f3kdb` 16-bit deband + `cas.CAS(sharpness=0.35)` clarity, and pipes raw Y4M straight into FFmpeg stdin. Automatically falls back to `rife-ncnn-vulkan` on unsupported models or non-NVIDIA PCs.
  - **Multi-GPU encoder auto-detect (`app/service.py`):** Probes `h264_nvenc`, `hevc_nvenc`, `av1_nvenc`, `h264_amf`, `hevc_amf`, `h264_qsv`, `hevc_qsv` (plus `libx264`). On Secondary PC detects `['h264_nvenc', 'hevc_nvenc', 'av1_nvenc', 'libx264']`.
  - **Phase 3 reliability hardening (`app/media.py`, `app/service.py`, `extension/bridge.js`):** 60 s `ffprobe` timeout, Windows Job Object (prevents orphaned child `ffmpeg`/`rife`/`python` processes), free-space check (`NO_SPACE`), atomic `settings.json` writes, strict `port_owner()` checking `app == "RawFrame"`, `SO_EXCLUSIVEADDRUSE` on Windows, wall-clock stall guard when total is unknown, stronger Patch-mode `verify_final(..., expect)`, and `AbortController` cleanup in `bridge.js` on `abort`/`pagehide`/`beforeunload`.
  - **Desktop App & Extension UX:** Synced `enhance` (`Clarity + Deband`) option, 1-click **Presets** (`Clean`, `Sharp`, `Fast`, `Patch`) in `RawFrame.pyw`, live `TRT`/`VK` backend tag in both app and extension popup, dynamic encoder keys, and real render telemetry (`TRT · 11.9s · 40.3 fps · 22.7 MB`) on finished app cards. Patch mode preserves its exact 5-key result contract.
- **Measured Before vs After Benchmark (`tests/benchmark_ab.py`, real 4s 1080p clip from `Test Clips\Single clips\`, read-only):**
  - One-time TensorRT engine compile (`1920x1080` `rife-v4.25` FP16): `113.19s` (now cached).
  - **30 → 60 fps ground-truth (vs untouched 60 fps original):**
    - Baseline (Disk Vulkan `v4.6`): `10.77s`, `22.3 fps`, `501.7 MB` temp disk, `11.80 MB`, VMAF `80.69`, SSIM `0.9613`, PSNR `32.22 dB`
    - Zero-Disk TRT `v4.25`: `7.05s` (**1.53×**), `34.0 fps`, **`0.0 MB`** temp disk, `11.60 MB`, VMAF **`81.68`**, SSIM **`0.9622`**, PSNR `31.95 dB`
    - Zero-Disk TRT `v4.25` + Clarity: `7.04s` (**1.53×**), `34.1 fps`, **`0.0 MB`** temp disk, `11.65 MB`, VMAF **`82.57`** (**+1.88**), SSIM `0.9611`, PSNR `31.84 dB`
  - **60 → 120 fps real gameplay:**
    - Baseline (Disk Vulkan `v4.6`): `20.67s`, `23.2 fps`, `1,005.8 MB` temp disk, `22.68 MB`, `0.0 ms` A/V drift
    - Zero-Disk TRT `v4.25`: **`11.92s`** (**1.73×**), **`40.3 fps`**, **`0.0 MB`** temp disk, `22.66 MB`, `0.0 ms` A/V drift
- **Verification:**
  - `py_compile`: PASS (`0`) on all 6 `app/*.py(w)` files.
  - Python: `hardening_test.py` (19/19), `engine_api_test.py` (19/19), `options_test.py` (16/16), `patch_proof.py` (27/27) — **81/81 passed**.
  - Node: `contract.test.mjs`, `method.test.mjs`, `background.test.mjs`, `patch_proof.test.mjs`, `worker.test.mjs` (**5/5 suites**, incl. `background` 28/28, `worker` 42/42), `mp4_parity.mjs` (**37/37**), headless Chrome `popup_views.mjs` (**22/22**).
- **Files in progress:** None.
- **Next step:** Quit & reopen RawFrame from the tray and click **Reload** on RawFrame in `chrome://extensions`. (Ask user before committing/pushing to GitHub.)

---

# HANDOFF — RawFrame (2026-12-17)

## Latest session (2026-12-17, Antigravity — user-approved direct edits)
- **Files changed:** `app/service.py`, `app/RawFrame.pyw`, `extension/bridge.js`, `extension/content.js`, `extension/popup.js`, `tests/contract.test.mjs`, `.gitignore`
- **Installed tool:** `C:\Users\vlxr-\Tools\rife-ncnn-vulkan-20250112-windows` (2025 Vulkan build with `rife-v4.26`, `rife-v4.25`, `rife-v4.25-lite`, `rife-v4.6`; old `20221029` folder kept intact as fallback).
- **What changed:**
  - **Gameplay RIFE + NVENC pipeline (`app/service.py`, `app/RawFrame.pyw`):**
    - Auto-resolves `RIFE_DIR` (env → bundled `tools/rife` → `20250112` → `20221029`) and defaults to `rife-v4.25`, with curated 4-model selector (`v4.26`, `v4.25`, `v4.25-lite`, `v4.6`) synced between `RawFrame.pyw` and the extension popup.
    - Auto-tunes RIFE threads (`rife_threads()` → `4:2:4` on this 12-thread PC) and enables UHD optical-flow mode (`-u`) automatically for 4K+ clips.
    - Upgraded NVENC (`h264_nvenc` / `hevc_nvenc`) with `-multipass fullres -rc-lookahead 32 -bf 3 -b_ref_mode middle -spatial-aq 1 -temporal-aq 1 -aq-strength 8` and `lanczos` scaling for sharper gameplay edges and cleaner dark textures.
    - Fixed false CoreMedia warning via `_apply_coremedia()` and added 1 MB × 3 `RotatingFileHandler` for `app/rawframe.log`.
    - Styled the Windows 11 title bar in `app/RawFrame.pyw` (`style_titlebar()`): seamless `#1b1b18` matte-dark caption, `#8f8c80` muted title text, dark controls, and subtle `#5d6b1f` acid-lime hairline window border via `DwmSetWindowAttribute`.
    - Staged clip queue + **Run** button in `app/RawFrame.pyw`: dropping/picking clips stages them as `READY` cards with live option previews and a `Remove` link instead of rendering immediately; pressing **Run (`N clips`)** starts all staged clips with the currently chosen options (`tests/options_test.py`, `tests/engine_api_test.py`, `tests/app_test.py` updated).
  - **Extension tall layout, Auto-ON & live hook proof (`extension/contract.js`, `extension/content.js`, `extension/popup.html`, `extension/popup.css`, `extension/popup.js`):**
    - Narrowed popup to a tall 376 px console keeping all original bevelled hardware keycaps & LED bars; moved Mode to a 2×2 grid and tucked secondary/debug controls into a collapsible `Advanced ▾` drawer with live summary (`v4.25 · H.264 · CQ 19`).
    - Auto-enables RawFrame (`enabled: true`) when opening TikTok Studio Upload, while locking it OFF (and hiding options) on every other website.
    - Added live 3-dot hook proof strip (`JSON rewrite · ObjectURL · File input`) inside `This tab`.
  - **Large-file safety (`extension/bridge.js`, `extension/content.js`, `extension/popup.js`, `tests/contract.test.mjs`):**
    - Added 700 MB transfer cap (`MAX_BRIDGE_BYTES`) + streaming 30 s stall timeout (`readBlobSafely`) in `bridge.js` to prevent browser tab OOM/hangs on oversized clips, returning clean `FILE_TOO_LARGE` guidance in both `content.js` and `popup.js`.
    - Added explicit `SERVICE_OFFLINE` message in Account Stats (`extension/popup.js`).
  - **Repo hygiene (`.gitignore`):** Ignored `output/`, `*.log.*`, and `*.bak_*`.
- **Verification:**
  - Python: `engine_api_test.py` (19/19), `options_test.py` (13/13), `patch_proof.py` (27/27) — 59/59 passed.
  - E2E GPU render (1080p60 → 120 fps, `rife-v4.25` + NVENC mastering flags + `patch_tkhd` + `verify_final`): PASS in 7.18s (`120/1`, `h264`, `bt709`, `av_offset_ms=0.0`, `playable=True`).
  - Node: `contract.test.mjs`, `method.test.mjs`, `background.test.mjs`, `patch_proof.test.mjs`, `worker.test.mjs` (5/5 suites, 42/42 in worker), `mp4_parity.mjs` (37/37) — all passed.
  - Skipped: `app_test.py` and `options.test.mjs` (live app currently holds port 8798).
- **Files in progress:** None.
- **Next step:** Restart RawFrame from the tray and reload the unpacked extension in Chrome so the new `rife-v4.25`/`v4.26` models, NVENC mastering pipeline, and large-file bridge protection take effect.

---

# HANDOFF — RawFrame (2026-12-13)

Renamed and redesigned build of the 60 fps upload extension, plus a local Windows desktop app.
Nothing in the old folders was changed (`/` root = untouched original copy, `custom/` = "60fps IG" v1.1.0).

_Layout: this folder is the whole RawFrame product — `extension/` is loadable, `app/` is its engine.
The separate **Velvet** clone lives in `Desktop\Velvet\` with its own `extension/` + `app/`, port 8797
and its own docs; the two trees share no file._

## What exists now

| Path | What |
|---|---|
| `extension/` | Extension **RawFrame 2.4.1** (MV3). Load unpacked from this folder. |
| `app/` | Desktop app **RawFrame 2.4.1** (`RawFrame.pyw` window + `service.py` engine on 127.0.0.1:8798). Shortcut: Desktop `RawFrame.lnk`, and `RawFrame.lnk` here. |
| `tests/` | `method.test.mjs`, `background.test.mjs`, `app_test.py`, `quality_test.py`, `e2e.mjs` (+ `e2e/`), popup shim `chrome-shim.js`. |
| `.claude/launch.json` | Static server on :8811 for the popup test page (its `directory` still names the deleted `60fps-upload-manager-clone`; point it at `tests/`). |

## Method (unchanged in effect, rebuilt)

- `hooks.js` (page world, `document_start`): `JSON.stringify` rewrite (`post_type 2→3`, drops `draft` /
  `canvas_config` / `vedit_segment_info`, `cloud_edit_is_use_video_canvas=false`) and the Direct-mode
  8-byte decoy for `URL.createObjectURL`.
- `mp4.js`: track-header patch (matrix element b = 1), real box walk, tkhd v0 and v1; `inspect()` reads
  fps / frames / size / codec / patch without changing the file.
- `content.js`: Patch / GPU file interception, Direct audience lock, overlay, badge, upload card.
- Modes: `patch` (browser only), `gpu` (desktop app; fps / RIFE model / encoder / CQ, optional fallback
  to Patch), `direct` (old "720"). Settings live in `chrome.storage.local`.

## Changed in 2.1.0 (this session)

Files: `rawframe/manifest.json`, `hooks.js`, `content.js`, `popup.html/.css/.js`, new `bridge.html` +
`bridge.js`; `rawframe-app/service.py`; tests `method.test.mjs`, `quality_test.py`, `chrome-shim.js`, new
`e2e.mjs` + `e2e/`. Removed: `tests/upload/` (replaced by the real-Chrome test).

- **Scope lock.** Content scripts match only `tiktok.com/tiktokstudio/*`, `/creator-center/*`, `/upload*`,
  and act only where the path is `/tiktokstudio/upload`, `/creator-center/upload` or `/upload`. The old
  test was "URL contains /upload", which also matched e.g. `/@upload`. On every other site and every
  other TikTok page the extension is not injected at all. TikTok Studio pages that are not the upload
  page get the scripts (needed so in-app navigation to the upload page works) but they do nothing.
  The HD button on feed videos is **removed** (it ran outside the upload page); "Original HD" download
  is still in the popup. Host permission narrowed from `*.tiktok.com` to `www.tiktok.com`.
- **Injection is proven, not assumed.** `hooks.js` answers a probe by sending a real post request
  through the live `JSON.stringify` and reporting the result; a watchdog puts either hook back within
  1 s if the page replaces it (and leaves a page wrapper around the hook alone). The badge says
  "armed" only after the check passed ("not injected · reload page" otherwise). Popup: "This tab"
  shows the result and the new **INJECTION CHECK / RUN CHECK NOW** cell runs it on demand.
- **Bridge to the app.** TikTok's upload page sends `Cross-Origin-Embedder-Policy: require-corp` and
  `upgrade-insecure-requests`. Requests to 127.0.0.1:8799 now go through a hidden frame of the
  extension's own origin (`bridge.html`, manifest COEP `credentialless`), so Chrome asks for no
  local-network permission on tiktok.com; the page's own fetch remains as fallback.
- **App: colour.** Output was tagged BT.601 (`bt470bg`, no primaries/transfer) for a BT.709 source.
  Now converted to and tagged with the source's own colour (BT.709 for HD), kept frames 45.3 / 45.9 dB.
- **App: scene cuts.** The extract step also scores frame-to-frame change; across a clear hard cut the
  last frame of the old shot is held instead of a RIFE ghost. Deliberately strict (score ≥ 0.28 and
  2.5× its neighbours): measured on real gameplay, at lone motion spikes (score ≤ 0.20) RIFE's frame
  beats a held frame (SSIM 0.90 vs 0.71), so cuts between similar-looking shots stay with RIFE.
- Earlier the same day: `-shortest` removed (audio now md5-identical), app-rendered files accepted as
  they are (patched and ≥ 59.5 fps → never rendered twice), `deliver()` verifies the upload field,
  upload card stays on the page while TikTok uploads.

## Account stats: "No public videos found" (2026-12-13, last)

Files: `rawframe/background.js`, `rawframe/popup.js`, `tests/background.test.mjs`, `tests/chrome-shim.js`.

- Cause is outside the extension: the third-party stats service (`tiktok-api-8czj.onrender.com`) answers
  `{"success":false,"error":"argument of type 'NoneType' is not iterable"}` for that username. It gives
  the identical answer for a name that does not exist, and works for public accounts (`tiktok`,
  `khaby.lame` → 30 videos). So it cannot read that account's video list: private account, no public
  videos, or a different handle. Which of the three could not be checked from here (TikTok and tikwm
  both answer automated requests with a bot challenge, which was left alone).
- Changed: that answer is now `ACCOUNT_UNREADABLE` and the popup says what the service can and cannot
  do instead of "No public videos found"; an empty list is `NO_VIDEOS`.
- `node tests/background.test.mjs` → all passed (new check for the unreadable account); message checked
  in the Browser pane on the shim (`@private.account`).
- Not done: stats for a private account. No source for that without TikTok's signed API.

## Takes over the upload card, bar runs all the way (2026-12-13, last)

Files: `rawframe/content.js`, `tests/e2e.mjs`, `tests/e2e/page.html`, `tests/e2e/site.js`.

- Taken from the original `inject.js` (its `#k-inline-overlay`): the progress panel is no longer a box
  over the page, it is placed **inside TikTok's upload card** (`[data-e2e="select_video_container"]`, or
  the nearest box ≥ 320×250 around the file field; over the page only when neither exists).
- One bar, five steps: Control 2 % → Read → Patch / Render (GPU progress mapped into 10–85 %) →
  Verify 90–95 % → Inject 98 % → "Injected and verified" 100 %. TikTok gets the file only at Inject.
- TikTok swaps the card for its editor once it has the file: the panel then carries on over the page
  until it closes (`hold()`), instead of vanishing with the card.
- After that the docked card follows **TikTok's own upload bar** ("TikTok is uploading · 48 %" with a
  meter → "TikTok finished uploading the file"). Read from the page: a bare `NN%` text, a short
  "upload… NN%" line, or `[role="progressbar"]`. If none shows within 60 s the card says so.
- `rf:ping` / `rf:selftest` now also return `overlay` (`card` | `page` | `""`) and `last.upload`.
- `node tests/method.test.mjs` → 88 passed. `node tests/e2e.mjs` → **35 passed, 0 failed** (5 new:
  panel inside the card while the file is held, TikTok not given the file yet, panel survives the card
  swap, card follows the upload bar, card reports finished). Screenshots viewed:
  `tests/tmp/e2e-in-control.png`, `-in-control-2.png`, `e2e-injected.png`, `e2e-uploading.png`.
- **Not verified on the real page:** that TikTok still uses `select_video_container`, and how its
  upload percentage is written in the DOM. Both have fallbacks; the stand-in page only imitates them.

## Audit against the original extension → 2.2.0 (2026-12-13, last)

Files: `rawframe/manifest.json` (2.2.0, + `declarativeNetRequest`), `background.js`, `content.js`,
`popup.html`, `popup.js`, `tests/e2e.mjs`, `tests/e2e/page.html`, `tests/e2e/site.js`.

Read the original `inject.js`, `content.js`, `background.js` and the mode part of `popup.js` in full.

| Original | RawFrame |
|---|---|
| `JSON.stringify` rewrite, all modes | same, plus self-test and watchdog |
| Mode `720`: decoy object URL + audience held on Friends | Direct mode, same |
| Mode `120`: server tkhd patch, optional H.264 encode | PATCH ONLY (in the browser) / GPU H.264 (local app) |
| Mode `enhanced`: H.265 render + DNR block of `*local-video-sdk*` + one reload + audience on Friends | **was missing, added**: GPU + H.265 = Enhanced |
| File pick / drop interception, in-card overlay, re-injection through `DataTransfer` + `change` | same |

- **Added.** With RawFrame on and GPU + H.265: background installs dynamic rule 8846 (block
  `*local-video-sdk*`, `script|xmlhttprequest|other`, limited to requests from tiktok.com pages); a page
  that had already loaded the SDK reloads once (`sessionStorage.rawframe_sdk_reloaded`), never with a
  video in flight (then the pill says "reload page · Enhanced"); the audience lock runs as in Direct.
  Rule is rebuilt from `chrome.storage` on every change, install and startup. Pill says "Enhanced armed",
  popup shows "ENCODER · ENHANCED MODE" and a note.
- **Improved.** The Friends option was clicked once; a click the page was not ready for was lost
  (found by the test). Now retried up to 5 times, 1.5 s apart.
- **Left out on purpose** (not part of the method): the caption line the original appends to every post
  ("Upload Method @.kuronai", an ad for its author, plus a zero-width space in Enhanced), the remote kill
  switch ("METHOD BLOCKED"), Telegram login, device ban / account shield, usage logging, update check,
  the 60 MB / 1080p limits of the author's server. HD button on feed videos: removed earlier (scope lock).
- `node tests/e2e.mjs` → **45 passed, 0 failed** (10 new: rule installed / removed, page reloaded once,
  SDK script really blocked in Chrome, no second reload, audience held in Enhanced and Direct, H.265
  render through the app). `node tests/method.test.mjs` → 88 passed. Popup checked in the Browser pane.
- **Not verified on the real page:** what blocking `local-video-sdk` does on TikTok today, and the
  audience picker's current markup (both copied from the original as they are).

## Upload button: clips from the app's folder (2026-12-13, last)

Files: `rawframe-app/service.py` (2.2.0), `rawframe-app/RawFrame.pyw`, `rawframe/popup.html/.css/.js`,
`rawframe/bridge.js`, `rawframe/content.js`, `tests/app_test.py`, `tests/e2e.mjs`.

- Popup footer: **Upload an enhanced clip** → lists the app's output folder (`Videos\RawFrame`, newest
  first, name / size / date). Click a clip → it is fetched from the app through the bridge frame and put
  into TikTok's upload field through the normal path (panel in the card, "Already enhanced", verify,
  inject, upload card). **Open folder** opens the folder in Explorer.
- No upload page open: the popup stores `pendingClip {name, at}`, opens the upload page, and that page
  takes the clip over when its upload field exists (ignored after 3 min). An upload page open in
  another tab is used and brought to front.
- App: `OUTPUT_DIR` now lives in `service.py` (`RAWFRAME_OUTPUT_DIR` / `RAWFRAME_PORT` env for tests);
  new `POST /clips`, `POST /clip?name=`, `POST /open-folder`. **POST only and extension only**: Chrome
  sends no `Origin` on an extension page's GET (seen in the test: `origin=None sec-fetch-site=cross-site`),
  so a GET could not be told apart from a web page embedding the clip. A POST always names its caller;
  tiktok.com and every other site get 403. `/clip` takes a bare file name inside the folder only.
  Refusals are logged with the caller's origin.
- Only clips enhanced **in the app window** are in that folder. Renders started from the upload page go
  straight to TikTok and are not saved there.
- `RAWFRAME_PORT=8797 python tests/app_test.py` → **13 passed** (4 new: list, send, path escape refused,
  web pages refused). `node tests/e2e.mjs` → **52 passed, 0 failed** (7 new). The e2e starts its own
  engine on port 8798 with `tests/tmp/clips` and routes only the folder requests to it, so the open app
  and the real folder are untouched. `POST /open-folder` checked once by hand on that test folder
  (Explorer window opened, closed again). `node tests/method.test.mjs` → 88 passed.
- **Not done / not verified:** the app that was open during this work is the user's own instance
  (2.1.0, started 05:59) and was not restarted: until it is closed and reopened the popup says "older
  version". The popup branch that opens a new TikTok tab was not run in the test (it would load the real
  site); only the hand-off it relies on was.

## Real TikTok run, lost-link recovery, bridge key, bitrate ceiling → 2.2.1 (2026-12-13, last)

Asked: enhance `Downloads\20250619_AgitatedHelplessFrog…_source.mp4` in the app, upload it with the
extension, make sure all is optimal, prove the method.

Files changed: `rawframe/content.js`, `rawframe/bridge.js`, `rawframe/background.js`,
`rawframe/manifest.json` (2.2.1), `rawframe-app/service.py` (2.2.1), `rawframe-app/RawFrame.pyw`,
`tests/e2e.mjs`.

- **App**: `RawFrame.pyw` queues videos given on the command line (drop on the shortcut works).
  Output: `Videos\RawFrame\…_source_120fps (3).mp4`, 1920×1080, 120/1, 3600 frames, BT.709, audio
  identical to the source.
- **Bitrate ceiling** (`encoder_args`, `BPP_CEILING = 0.20` bit/pixel/frame, H.264 only): NVENC H.264 at
  CQ 16 was writing ~100 Mbit/s for a 5 Mbit/s source. Measured on a 5 s cut, original frames vs
  source: 62.8 MB / 48.6 dB → 31.3 MB / 46.9 dB (libx264 CRF 19: 14.9 MB / 43.7 dB, unchanged).
  Full clip 391.8 MB → 187.8 MB. H.265 left alone (a `-maxrate` there *raised* its bitrate).
- **Real TikTok Studio page** (user's Chrome, signed in, via Claude in Chrome): picked a 5 s 60 fps cut
  → RawFrame's panel took over TikTok's upload card, TikTok got nothing → app rendered 120 fps →
  injected → TikTok: "Uploaded (14.18MB) 1080P"; card: 120 fps ✓, patch ✓, injected ✓, TikTok finished
  uploading ✓. Screenshot taken. I pressed nothing after that.
- **Why the first two tries hung**: every Claude-in-Chrome tool call on the tab unloads other
  extensions' frames in it (bridge frame got `pagehide`, its fetch died, app logged "client went
  away"). Hands off the tab during a render and it works. Not a user-facing bug, but a dead bridge used
  to hang the flow forever, so:
  - `content.js` `enhance()`: progress polls are the heartbeat; 3 unanswered (4 s each) → bridge is
    rebuilt (`app.reset()`), file sent once more. `ask()` rebuilds once for a silent `status`.
    `watched()` does the same for the Upload button's `clip` request.
- **Bridge key** (hole I had left: tiktok.com may frame `bridge.html` and chose its own "secret"):
  content script registers a one-time 48-hex key with the background (`rf:bridgeKey`, sender must be
  the upload page, stored in `chrome.storage.session`); `bridge.js` serves only a frame whose address
  carries a registered key, claims it once, binds one port.
- **What TikTok serves** (read from the video pages of the account, web player): the 5 s test post
  (posted 9:57 from that tab by the user, "Only me") and the earlier 120 fps posts of today and Dec 7,
  all "Only me": one stream each, `normal_540_0`, 1024×576, **30 fps** (frame cadence measured 33.3 ms).
  A public post from October: three streams, max 720p, all 30 fps. So "Only me" posts get TikTok's
  baseline stream only and cannot show the method's result; nothing on the account shows > 30 fps on web.

## Verified (actual runs, final code)

- `node tests/method.test.mjs` → 88 passed, 0 failed (patch byte-identical to the old build on 5 real
  files, inspect vs ffprobe, scope on 15 paths, self-test, watchdog).
- `node tests/background.test.mjs` → all passed.
- `python tests/app_test.py` → 9 passed (app closed first: it starts its own window on port 8799).
- `python tests/quality_test.py "<60 fps clip>" 20` → 29 passed, 0 failed (exact 60/120 fps, audio
  untouched, BT.709 tags, no false cut on plain footage, hard cut held with no ghost frame).
- `node tests/e2e.mjs` → 30 passed, 0 failed. **Real Chrome 159, the real unpacked extension**, on a
  throw-away profile; `tiktok.com` addresses are answered with a stand-in page carrying TikTok's real
  upload-page security headers (`tests/e2e/tiktok-headers.json`). Covers: hooks in at `document_start`,
  self-test over real messaging, real popup buttons, post rewrite, Patch, app-rendered file
  byte-identical, GPU render by the real app through the bridge, Direct decoy, watchdog, and scope
  (Studio non-upload page idle, in-app navigation re-arms, `/foryou`, `/@upload/video/…`,
  `example.com/tiktokstudio/upload` → not present at all). Needs `tests/tmp/app120.mp4` and
  `source30.mp4` (left by `quality_test.py`) and the app open.
- Popup states checked in the Browser pane on the shim: passed / failed / not injected / not upload /
  not TikTok, and the RUN CHECK NOW button.

## Verified in the last session (final code, 2.2.1)

- `node --check` on every `rawframe/*.js` and `tests/e2e.mjs`; `python -m py_compile rawframe-app/service.py`.
- `node tests/method.test.mjs` → 88 passed, 0 failed.
- `RAWFRAME_PORT=8797 python tests/app_test.py` → 13 passed, 0 failed (run before the version string
  changed to 2.2.1; nothing else changed after).
- `node tests/e2e.mjs` → 55 passed, 0 failed (Chrome 159; new: bridge killed before the render and
  mid-render → rebuilt and delivered; a page-made bridge frame really loads and is served nothing).
- App restarted on 2.2.1 (`/status` says 2.2.1).

## NOT verified

- **That TikTok plays the result above 30 fps.** Not shown by anything so far (see above). Needs a post
  that is not "Only me", looked at after processing, best on the phone app.
- The 188 MB full clip going in through the popup's Upload button on the real page (tool cannot click
  the toolbar popup; file tool is capped at 10 MB). Covered in e2e with a 20 MB file only.
- 2.2.1 content script on the real page (Chrome still runs the old one until the extension is reloaded).
- Enhanced mode (SDK block, Friends lock) on the real page.
- HDR / 10-bit sources: the frame chain is 8-bit.

## Exact next step

1. `chrome://extensions` → reload arrow on RawFrame (must show 2.2.1). **Until then GPU mode in the
   user's Chrome is broken**: old content script, new `bridge.js` refuses its key.
2. Popup → **Upload an enhanced clip** → `…_source_120fps (3).mp4` (188 MB); watch the card.
3. To test the method for real: post with audience Everyone (user's own click), wait for processing,
   then read the streams of the video page (`__UNIVERSAL_DATA_FOR_REHYDRATION__` →
   `webapp.video-detail` → `itemStruct.video.bitrateInfo[].BitrateFPS`) or check on the phone.

To rebuild the popup test page:
`sed -e 's#<link rel="stylesheet" href="popup.css">#<base href="/rawframe/"><link rel="stylesheet" href="popup.css">#' -e 's#<script src="popup.js"></script>#<script src="/tests/chrome-shim.js"></script><script src="popup.js"></script>#' rawframe/popup.html > tests/tmp/popup-harness.html`
then open `http://localhost:8811/tests/tmp/popup-harness.html?tab=upload|sent|broken|stale|feed|other`.

## CoreMedia handler rename, opt-in → 2.3.1 (2026-12-13, last)

FLOWTIK's "120 FPS" is a `-c copy` remux plus a wasm that renames the `hdlr` handler to Apple's
`Core Media Video` / `Core Media Audio`. `tkhd` alone did nothing in the 2026-12-12 A/B, and this was
the one transferable trick left untested. It ships **off by default** (`coremedia=1` to opt in), so the
default output is unchanged byte for byte.

- `service.py`: `patch_coremedia` / `coremedia_names` / `_rebuild_coremedia` / `_shift_chunks` /
  `_copy_span`, called after `patch_tkhd` in both the `patch` and the render path. Only `moov` is held
  in memory; the rename grows `hdlr` by 4 bytes, so ancestors are resized and every `stco`/`co64`
  offset is moved by the same delta when `moov` sits in front of the data. Idempotent (0 when the name
  already matches), a no-op on non-MP4, and it refuses to write a rebuild that lost top-level boxes.
  `coremedia` is a validated option (400 on anything but 0/1), appears in `/options`, and is reported
  in the `X-CoreMedia` header as the number of handlers renamed.
- Extension: `gpuCoreMedia` travels with the other shared options (popup → background → `/options`),
  popup row **APPLE HANDLER NAMES  ·  iPhone-style** (on/off, dimmed when the app is older), and
  `renderParams` sends `coremedia=1` only when it is on.
- `tests/coremedia_ab.py`: renders one source twice (default vs rename) and checks names, `mdat`
  bytes, sample tables, SSIM, chunk offsets inside `mdat`, faststart and playability.

Verified: A/B **16/16**, `app_test.py` **47/47**, `method.test.mjs` **101 passed**, `background.test.mjs`
**28 passed**, `e2e.mjs` **98 passed**. Default output byte-identical to 2.3.0 on the same input
(`sha256` equal), `coremedia=0` == no parameter, and an Apple `.mov` that already carries the names is
left byte-identical.

Quality suite: 26 passed, 3 failed — all three pre-existing and reproduced on `service.py.bak`:
the two "audio is the untouched original" checks (the test clip is 44.1 kHz, the app normalises to
48 kHz, so the audio is re-encoded by design) and one cut-ghost check (0.151 difference, identical on
the old code).

## Performance work (2.3.1)

Measured on a 10 s 1080x1920 30→60 source, RTX 4060: **21.84 s** baseline, flat across runs.

| Change | Time | Disk per 10 s | Kept-frame PSNR |
|---|---|---|---|
| PNG intermediates (2.3.0) | 21.84 s | 476 MB | 47.5 dB |
| JPEG intermediates, `-q:v 2` (2.3.1) | 21.53–22.39 s | 41 MB | 43.6 dB |
| `-q:v 1` | same as q2 | 41 MB | 43.6 dB |

RIFE is the whole cost (~28 s standalone, ~90 % of the job), so encoder settings are irrelevant:
`-rc-lookahead 20 -multipass fullres` on `hevc_nvenc` changed nothing (21.86 s) and measured *worse*,
48.47 dB against 48.96 dB at the same bitrate — not enabled. The upload is also not a bottleneck:
45 MB arrives in 16 ms (2.7 GB/s) over loopback, so `readinto`/bigger receive buffers are noise.
RIFE thread split was swept — the shipped `-j 3:2:2` is already the fastest (`2:2:2` 34.6 s,
`1:2:2` 67.3 s, `4:4:4` 28.7 s, `3:3:3` 28.0 s).

The JPEG switch is a real quality trade (47.5 → 43.6 dB on kept frames, SSIM still 0.9914) taken for
11x less disk — 3 min of 1080x1920 goes from 8.5 GB to 0.74 GB — and it keeps output bytes identical
on smooth footage. To go back to lossless, one line: `-q:v` → `-compression_level 1` and `.jpg` →
`.png` in the extract step, plus the two `count_frames` calls.

## Temp folder leak fixed (2.3.1)

`rawframe_src_*` folders are kept so Retry can re-render an upload, and `drop_source` only fires once a
job ages out of `JOB_TTL`. But `JOBS` is in memory, so every restart orphaned its folders forever: 66
had piled up. `sweep_stale_temp()` now runs in `open_server()`, after the port is confirmed ours and
before serving, and deletes `%TEMP%
awframe_*` older than `JOB_TTL` — so a folder in use by a render on
another port survives. Verified 66 -> 2, recent ones kept.

Also noticed while checking the output: the default already writes `Core Media Audio` on the audio
handler (ffmpeg's own name for AAC), so only the video handler actually differs — one rename, and
`X-CoreMedia` reports 1.

## NOT verified (2.3.1)

- **Whether the rename changes anything on TikTok.** Both variants are structurally valid and
  byte-identical in every sample; the A/B verdict needs two posts.

## Hardening pass → 2.3.0 (2026-12-13, session A, written 13:55)

Written by the session that did the hardening spec (lock, sync, jobs, tray). It worked on
`rawframe/` + `rawframe-app/` and finished its code at about 11:55. **After that another session changed
the same tree** (2.3.1 CoreMedia / JPEG intermediates above, then a rename to `velvet/`, `velvet-app/`,
new `velvet-forge/`, version 2.4.0, at 13:39–13:41). The rename and `velvet-forge/` are not described
anywhere in this file. Session A made no edits after 11:55 except `tests/render_check.py` (new) and this
section. Paths below use today's folder names.

Files changed by session A: `velvet/manifest.json`, `background.js`, `content.js`, `bridge.js`,
`hooks.js` (path test only), `popup.html/.css/.js`, new `icons/muted16|48|128.png`;
`velvet-app/service.py`, `Velvet.pyw`; `tests/method.test.mjs`, `background.test.mjs` (rewritten, offline;
`--live` for the lookup services), `app_test.py`, `e2e.mjs`, new `render_check.py`.
`mp4.js` patch bytes and the `hooks.js` publish hook were not touched.

- **Upload-page-only lock.** Manifest matches only `tiktokstudio/upload*` and `creator-center/upload*`
  (bare `/upload` dropped), new `scripting` permission. TikTok moving to the upload page without a page
  load: background `tabs.onUpdated` → `scripting.executeScript` (hooks in MAIN world, then `mp4.js` +
  `content.js`). Armed state is per tab (`chrome.storage.session` `tab:<id>`), reported by the content
  script (`rf:tabState`), dropped on navigation away or tab close. Toolbar: muted icon by default,
  colour + `ON` when armed, `OFF` on the upload page with the switch off. The background asks the tab
  for its address: `sender.url` stays at the address the document was loaded as (found by the e2e:
  toolbar stayed muted and the bridge key would have been refused after in-app navigation).
- **Popup.** Off the upload page the switch is disabled, reads "Only available on TikTok Studio
  Upload", and the main button opens or focuses the upload tab. One selector `120 FPS | 60 FPS | Patch |
  Direct`. Injection check on a full-width row. Status reads "Rendered in the Velvet app · 60 fps ·
  …" (was "Rendered at 60 fps · 60 fps"). Download / Account stats in a small `MORE` row.
  `popup.html?tab=<id>` names the tab when the popup is opened as a page (tests).
- **One set of options.** `fps / model / encoder / cq` live in the app (`settings.json` with `updated`
  ms). Background `syncOptions()`: `GET /options`, app newer or equal → pull, else `POST /options`
  with `at`. Any shared change in the popup stamps `optionsAt`, which makes the background push at once;
  the open popup syncs every 2.5 s; the content script syncs before each pick. Direct is popup-only, the
  app keeps its target under it.
- **Renders are jobs.** `POST /jobs?id=&name=…` → `GET /jobs/<id>` → `GET /jobs/<id>/file`; the id is made
  by the extension, so a hand-over whose answer was lost is answered `known`, not rendered twice. A dead
  bridge is rebuilt and asks about the same job. The id sits in `sessionStorage` (`rawframe_job`): a
  reloaded tab waits for the job and injects the result. Job state carries `code` (`CANCELLED`, …).
- **No double patch.** `content.js` `patchOnce()`: a file that carries the patch is handed on as the
  same `File`. Engine: patch is the last write, then `verify_final` (header value, ffprobe, decode).
- **Engine output**: `yuv420p`, BT.709 tags, range tv, `+faststart`, bitrate ceiling 0.20 bpp (H.264)
  / 0.10 (H.265), audio copied when AAC 48 kHz else AAC 256k, VFR → CFR before RIFE, no RIFE when the
  source is already at the target rate, stall guard. App window: real names, ETA, Cancel / Retry,
  close-to-tray with Quit.

Session A's own runs:

| When | Tree | Run | Result |
|---|---|---|---|
| ~11:05 | 2.3.0 | `RAWFRAME_PORT=8797 python tests/app_test.py` | 47 passed, 0 failed |
| ~11:55 | 2.3.0 | `node tests/e2e.mjs` (Chrome 159, own engine on 8799) | 98 passed, 0 failed (1st run 94/97: the `sender.url` bug + 2 test-timing misses) |
| 13:48 | 2.4.0 as found | `node tests/method.test.mjs` | 101 passed, 0 failed |
| 13:48 | 2.4.0 as found | `node tests/background.test.mjs` | 28 passed, 0 failed |
| 13:49 | 2.4.0 as found | `python tests/render_check.py tests/tmp/real/src1080.mp4 120 h264_nvenc 16` | below |
| 13:51 | 2.4.0 as found | `VELVET_PORT=8797 python tests/app_test.py` | 47 passed, 0 failed |

`render_check` (8 s of the 1080p60 source, engine on port 8796, own folder): h264 High 1920×1080,
964 frames, `avg_frame_rate 120/1`, `yuv420p`, `bt709` ×3 range tv, **50.46 Mbps video / 50.77 whole
file** (ceiling 49.8, so about 1 % over on this short clip), AAC LC 48 kHz 285 kbps copied untouched,
A/V offset 0.0 ms (source −36.3 ms, lead-in cut), 50,980,395 bytes, faststart, header value 1,
playable. Re-inject: engine `patch_tkhd` → file unchanged; `mp4.js patchFile` → `already`, same File,
bytes unchanged; sent through the app again as PATCH ONLY → byte-identical copy.

Dropped / reloaded tab (in the 11:55 e2e): tab reloaded mid-render → app finished, new page fetched
and injected the file, rendered once; tab closed mid-render → app finished, file kept, patched and
checked, no "client disconnected" in the log.

**Not verified by session A**

- `node tests/e2e.mjs` on the 2.4.0 / Velvet tree: it needs port 8799 free and the Velvet app that is
  open there (PID 17948, started 13:48, not by session A) was left alone.
- The real toolbar popup (active-tab path) and the toolbar icon picture: e2e drives `popup.html?tab=`
  and reads badge text / title only.
- Options sync against the real app window in one run: popup ↔ `/options` is in the e2e, window ↔
  `/options` in `app_test.py`.
- Tray icon seen on screen (only `Shell_NotifyIcon`'s return value).
- Nothing was posted on TikTok; the real upload page was not touched in this pass.

**Exact next step**

1. Decide which session owns the tree. Two sessions edited it today without a commit between them
   (not a git repo); `*.bak` files from the rename are in `velvet/` and `velvet-app/`.
2. Quit the Velvet app (tray → Quit), run `node tests/e2e.mjs`, start it again.
3. `chrome://extensions` → reload the unpacked extension (folder is now `velvet/`; the old
   `rawframe/` path no longer exists, so Chrome may need "Load unpacked" again).

---

## Revert to RawFrame + `velvet-forge/` (2026-12-13 ~14:20–14:40, session B)

Two sessions had renamed this tree to Velvet at 13:39. Session B undid the rename of the **pair**
(extension + its app must stay RawFrame, because that pair belongs to another extension) and kept only
the separately built app, now **Velvet Forge**. Current state, all suites re-run green afterwards:
`app_test.py` 47/47, `background` 28/28, `method` 101/101, `e2e` 98/98, `render_check.py` "no double
patch on any path", `velvet-forge/smoke.py` 21/21, `quality_test.py` 26 pass + the same 3 known
failures.

**Name mapping applied (reverse of the 13:39 rename, pair only):**

| From (13:39) | To (now) |
|---|---|
| `velvet/` | `rawframe/` — extension, `name` RawFrame, title `RawFrame — only on TikTok Studio Upload`, wordmark `R A W F R A M E` |
| `velvet-app/` | `rawframe-app/`, `Velvet.pyw` → `RawFrame.pyw`, `velvet.ico` → `rawframe.ico` |
| `VELVET_*` env | `RAWFRAME_*` (`RAWFRAME_PORT`, `RAWFRAME_SETTINGS`, `RAWFRAME_OUTPUT_DIR`, …) |
| `velvet.log`, `velvet_src_*`, `Videos\Velvet` | `rawframe.log`, `velvet_src_*` → kept only as the Forge prefix, output `Videos\RawFrame` |

The standalone app kept its own names throughout: `velvet-forge/`, `VelvetForge.pyw`, `VELVETFORGE_*`,
`velvetforge.log`, `velvetforge_*` temp prefix, `Videos\Velvet Forge`, AppUserModelID `VelvetForge.App`.

### Velvet Forge — isolation contract (do not let these collapse into RawFrame's)

| Thing | Velvet Forge | RawFrame app | Why |
|---|---|---|---|
| Port | **8797** | 8799 | 8798 is taken by an unrelated node server (`C:\RE\ig its tiktok\app\server.mjs`) |
| Settings | `velvet-forge/settings.json` | `rawframe-app/settings.json` | changing options in one must not move the other |
| Log | `velvetforge.log` | `rawframe.log` | |
| Temp | `%TEMP%\velvetforge_src_*`, `velvetforge_*` | `velvet_src_*`, `velvet_*` | each sweeps only its own |
| Output | `~/Videos/Velvet Forge` | `~/Videos/RawFrame` | |
| Accent | teal `#3ef0d0` | lime | two windows must be tellable apart at a glance |
| Taskbar id | `VelvetForge.App` | `RawFrame.App` | separate taskbar entries/icons |

`allow_reuse_address = False`, loopback bind only, single GPU worker, FIFO queue, `patch_tkhd` on every
returned file — all inherited unchanged from `rawframe-app/service.py`. Velvet Forge sends its output
through the same tkhd patch, so an enhanced file is accepted by the RawFrame extension too.

**Engine hardening in the Forge copy (session B, from a Claude Code audit):** check-and-insert of a job
under one lock with `job_id` reuse instead of a second upload; atomic `settings.json` write via
`os.replace`; stale-writer guard on `set_options`; a running job keeps its queue slot until its
`finally`; `port_owner()` only claims a listener whose `/status` reports `app == "Velvet Forge"` (so a
foreign server on 8797 is no longer taskkilled); uploads capped at 16 GB with a 2 GB free-space
reserve (413 / 507); CORS echoes the approved origin instead of `*`; `do_GET` swallows a body.

**Still open:** the extension has to be re-loaded in `chrome://extensions` (its folder moved twice
today), and the empty `C:\Users\vlxr-\Desktop\60fps-upload-manager-clone` can only be deleted after a
restart (a `claude` host process holds it as its cwd). Shortcuts are correct again: Desktop
`RawFrame.lnk` → `rawframe-app\RawFrame.pyw`, Desktop `Velvet Forge.lnk` and the copy in
`velvet-forge\` → `velvet-forge\VelvetForge.pyw`. Nothing was posted on TikTok.

## Back to RawFrame, new logo → 2.4.1 (2026-12-13, session A, written 14:44)

The user asked session A to take the tree over: name it back to RawFrame, new logo, keep going.
Another chat was still running things here while this was done (see "Open" below).

**Files changed**

- `velvet/` → `rawframe/` (folder), every `Velvet/velvet/VELVET` → `RawFrame/rawframe/RAWFRAME` in
  `rawframe/*` and `tests/*` (wordmark `R A W F R A M E` in popup and overlay). Patch bytes and the
  publish hook are untouched (method suite 101/101).
- `rawframe/manifest.json`, `rawframe-app/service.py`: version **2.4.1** on both.
- Logo: `rawframe/icons/icon|muted 16/48/128.png`, `rawframe-app/rawframe.ico` (7 sizes). Drawn by
  `tests/make_logo.py` (`preview <png>` / `apply <suite root>`). Old pictures in `tests/tmp/bak/`.
- `rawframe-app/service.py`:
  - `source_frames()`: extracted frames are lossless PNG again while they fit (≤ 6 GB and ≤ ⅓ of free
    disk), JPEG q1 only past that. `RAWFRAME_LOSSLESS_MB=0` forces JPEG (tests).
    Measured on the 1080p60 clip, kept frames vs source: PNG path **44.1 dB / SSIM 0.9911**, JPEG path
    39.6 dB / 0.9881.
  - `encoder_args()`: `-maxrate` 0.96 × ceiling, `-bufsize` 1 s. Same clip: 48.52 Mbps whole file
    (ceiling 49.8; was 50.5–50.8).
- `rawframe/content.js`, `rawframe/bridge.js`: the Apple-handler-names choice now travels with each
  job (`coremedia=0|1`, validated in the bridge) instead of relying on the options sync alone.
- `tests/app_test.py`: last check waits up to 5 s for the port to close (it raced once: 46/1, then 47/0).
- Desktop: `Velvet.lnk` → `RawFrame.lnk` → `rawframe-app\RawFrame.pyw`, icon `rawframe.ico`.
- Parked in `tests/tmp/bak/`: the other chat's `*.bak` files, `rawframe-app/Velvet.lnk`, `velvet.log`.
- Not touched: root originals, `custom/`, `velvet-forge/` (the other chat's second app), the folder
  name `velvet-suite` (the other chat's shortcuts and `smoke.py` point into it).

**Runs on the final tree (14:34–14:44)**

| Run | Result |
|---|---|
| `node tests/method.test.mjs` | 101 passed, 0 failed |
| `node tests/background.test.mjs` | 28 passed, 0 failed |
| `RAWFRAME_PORT=8795 python tests/app_test.py` | 47 passed, 0 failed |
| `node tests/e2e.mjs` (Chrome 159, RawFrame 2.4.1) | 98 passed, 0 failed |
| `python tests/render_check.py tests/tmp/real/src1080.mp4 120 h264_nvenc 16` | 41.6 s; 1920×1080 h264 High, 120/1, yuv420p, bt709 tv, 48.22 Mbps video / 48.52 file, AAC 48 kHz copied, A/V 0.0 ms, 48,724,197 bytes, faststart, patched + playable, no double patch on any path |

Screens looked at: `tests/tmp/e2e-popup-armed.png`, `tests/tmp/app-done.png` (name and title-bar icon),
`tests/tmp/logo-preview.png`. App restarted from the Desktop shortcut: 8799 answers RawFrame 2.4.1.

**Open**

- The other chat was still active here at 14:40: `velvet-forge/smoke.py` force-kills whatever listens
  on 8799 (`kill(RAW_PORT)`), which cut one e2e run at 69 passes. It should be stopped, or that line removed.
- `quality_test.py` and `coremedia_ab.py` not rerun on 2.4.1. Toolbar icon not seen in the user's own
  Chrome. TikTok-side fps proof still open (Only-me posts are 540p30). Nothing was posted.

**Exact next step**

1. `chrome://extensions` → remove the old RawFrame/Velvet entry → Load unpacked →
   `C:\Users\vlxr-\Desktop\velvet-suite\rawframe`.
2. Stop the other chat before any further edits here.

## Own folder: `Desktop\RawFrame` (2026-12-13, session A, written 14:59)

The user asked for an optimal path. RawFrame now lives alone in `C:\Users\vlxr-\Desktop\RawFrame`:

| Was (`Desktop\velvet-suite\…`) | Is (`Desktop\RawFrame\…`) |
|---|---|
| `rawframe\` | `extension\`  ← Load unpacked from here |
| `rawframe-app\` | `app\` (`RawFrame.pyw`, `service.py`, `settings.json`, `rawframe.log`) |
| `tests\` | `tests\` (folder names updated in the 8 test files and `make_logo.py`) |
| `HANDOFF.md` | copied; this copy is the live one |

Left in `velvet-suite`: the untouched originals (root files, `custom/`, `analysis/`, docs, `.claude/`),
`velvet-forge/` (the other chat's app) and its `ph_*.mp4`. Nothing there was edited.
Desktop `RawFrame.lnk` → `Desktop\RawFrame\app\RawFrame.pyw`.

Runs from the new folder (14:53–14:57): method 101/0, background 28/0,
`RAWFRAME_PORT=8795 python tests/app_test.py` 47/0, `node tests/e2e.mjs` 98/0 (Chrome 159, RawFrame 2.4.1).
App started from the shortcut: 8799 answers RawFrame 2.4.1 from `Desktop\RawFrame\app`.

**Open**

- `velvet-suite\velvet-forge\smoke.py` still looks for `..\rawframe-app` (gone) and still force-kills
  whatever listens on 8799. Not edited (not session A's file).
- Same as above: `quality_test.py` / `coremedia_ab.py` not rerun on 2.4.1; toolbar icon not seen in the
  user's Chrome; nothing posted.

**Exact next step**

`chrome://extensions` → remove the old RawFrame/Velvet entry → Load unpacked →
`C:\Users\vlxr-\Desktop\RawFrame\extension`.

## Port 8799 → 8798 (2026-12-13, written 15:25)

RawFrame now listens on **127.0.0.1:8798**, so `velvet-suite\velvet-forge\smoke.py` (kills whatever is
on the old port) can no longer stop it. Port number only: no UI, feature or version change (2.4.1).

**Files changed** (26 occurrences, byte-identical otherwise, line endings kept)

`app/service.py` (default `PORT`), `app/RawFrame.pyw` (docstring), `extension/manifest.json`
(`host_permissions`), `extension/background.js`, `bridge.js`, `content.js`, `popup.js`,
`tests/e2e.mjs`, `tests/background.test.mjs`, `tests/quality_test.py`, `tests/coremedia_ab.py`.
Shortcuts (`RawFrame.lnk` here and on the Desktop) carry no port: unchanged. No CSP names the port.

**Passed (15:10–15:20)**

| Run | Result |
|---|---|
| `node tests/method.test.mjs` | 101 passed, 0 failed |
| `node tests/background.test.mjs` | 28 passed, 0 failed |
| `RAWFRAME_PORT=8795 python tests/app_test.py` | 47 passed, 0 failed |
| `node tests/e2e.mjs` (own engine on 8798) | 98 passed, 0 failed |

App restarted from `app\` (old pid 14600, cwd checked, stopped): 8798 answers RawFrame 2.4.1, the old
port has no listener.

**Open**

- Old port number still appears only in history: earlier sections of this file, `app/rawframe.log`,
  and old scratch/backups in `tests/tmp/`. Left as records.
- 8798 was once used by `C:\RE\ig its tiktok\app\server.mjs` (see the port table above). Free at
  15:05; if that server is started again, whichever starts second fails to bind.
- Not a git repo: nothing committed.

**Exact next step**

`chrome://extensions` → RawFrame → Reload (the new `host_permissions` entry only applies after a
reload), then reload the TikTok upload tab.

## Design examples (2026-12-13, written 15:45)

Three static mockups of the desktop app + extension popup in `design-examples/` (new folder, nothing
in `app/` or `extension/` touched): `a-cadence.html` (current look, frame-tick ruler),
`b-lightbox.html` (light, film strips, sentence-style options), `c-switcher.html` (mid-grey hardware
deck, lit keys). Sample data only. Checked by screenshot at 1180 px in the browser pane.
21st AI generation was tried first and is locked on the free plan, so these are hand-built.

**Exact next step**: user picks a direction (or a mix); nothing is applied to the real UI yet.

## Design A "Cadence" applied (2026-12-13, written 15:56)

The mockup `design-examples/a-cadence.html` applied to the real UI, on the existing layout (popup stays
580 px / two columns, app stays 540 px). Version still 2.4.1.

**What changed**

- Progress bars are rulers of frame ticks (app job rows, popup "This tab" / "Desktop app" / stats).
- Cadence ruler: in the app's drop area ("source" above "N fps out", follows Target) and in the popup's
  on/off card (follows Mode; grey when off, darker when locked). Popup card height unchanged (78 px);
  the app's drop area went from 78 to 108 px, so the window is 30 px taller.
- Segmented controls sit in one track (2 px inset) instead of separate blocks.
- Captions in sentence case ("Mode", "RIFE model", "Quality  ·  CQ n", ...). Button labels and the
  strings the tests assert (`PASSED 3/3`, `EXTENSION`, `ONLY ON THE UPLOAD PAGE`) are unchanged.
- Not taken from the mockup: rounded corners, the thin slider, the notched logo mark, comma separators.

**Files**: `extension/popup.css`, `popup.html`, `popup.js`, `app/RawFrame.pyw`. Originals in
`tests/tmp/bak-design-a/`. No test file edited.

**Passed (15:47–15:55)**: method 101/0, background 28/0, `RAWFRAME_PORT=8795` app_test 47/0, e2e 98/0
(run twice; second run after the height fix). Looked at `tests/tmp/app-rendering.png` and
`tests/tmp/e2e-popup-armed.png`. App restarted on 8798.

**Not checked**: popup in Direct / 120 / off / locked states by eye (only Patch + on), the stats and
download views, display scales other than this PC's.

**Exact next step**: `chrome://extensions` → RawFrame → Reload, then reload the TikTok upload tab.

## Three clean design examples (2026-12-13, written 18:20)

`design-examples/clean.html`: one page, three looks on the real controls (Quiet dark, Daylight, Soft
slate), each with the desktop app and the popup side by side. Checked by screenshot at 760 px in the
browser pane and shown inline in chat. Mockup only: nothing in `app/` or `extension/` changed.
The popup mockup folds RIFE model / encoder / quality into one "Render options" row with an Edit
button; that is a proposal, not how the real popup works today. Playwright MCP was not connected.

**Exact next step**: user picks a look; then apply it to `extension/popup.*` and `app/RawFrame.pyw`.

## Three Wix-style design examples (2026-12-13, written 18:23)

`design-examples/wix.html`: looks 4 to 6 (Wix standard, Wix dark, Studio compact) on the same real
controls as `clean.html`. The Wix connector only builds and manages websites, so its Wix Design System
docs were used as the reference (component set confirmed there; the colour values are from memory, not
read from the docs). Loads the "Wix Madefor Text" font from Google Fonts. Checked by screenshot at
760 px and shown inline in chat. Mockup only: nothing in `app/` or `extension/` changed, and no
Wix site was created.

**Exact next step**: user picks one of looks 1 to 6; then apply it to `extension/popup.*` and
`app/RawFrame.pyw`.

## Design round 3: Console, Scope, Numeral (2026-12-13, written 18:30)

User rejected the earlier mockups (`clean.html`, `wix.html`: one layout re-skinned, thumbnail size).
`design-examples/round3.html` has three different layouts, all dark, full width: 7 Console (lit keys,
knob, readouts), 8 Scope (frame display, mono, table queue), 9 Numeral (the frame rate as a huge
numeral). Checked by screenshot in the browser pane; shown inline in chat. Mockup only: nothing in
`app/` or `extension/` changed. Subframe and Figma connectors were suggested (not connected);
the `/impeccable` skill is blocked for model invocation, the user has to type it.

**Exact next step**: user picks a look (or says what is still wrong); then apply it.

## Design 7 "Console" applied (2026-12-13, written 18:56)

User picked look 7. It replaces Cadence in the real app and popup. Version stays 2.4.1.

Files changed:
- `app/RawFrame.pyw`: window rebuilt as a console. Left column: wordmark + GPU lamp, big Target keys
  (120 / 60 / Patch), Quality knob (`Knob`: drag, wheel, arrow keys) with a CQ readout, RIFE model
  and Encoder keys (`Key`, lit lamp bar on the chosen one). Right: recessed bay with the drop slot,
  queue cards with a lamp meter, lime "Open TikTok upload page" key, two plain keys. New palette
  constants and `LEGEND = "Bahnschrift"`. `draw_cadence` and `self.drop` are gone.
- `extension/popup.css`: rewritten in the same look (tally key with a round lamp for the on/off
  switch, keys with lamp bars, readout for the injection check, lamp meters, lime keycap, fader).
  Quality and Apple handler names now share one row; the popup is about 574px tall, under
  Chrome's 600px limit.
- `extension/popup.html`: cadence ruler span removed. `extension/popup.js`: its four lines removed.
- One-off patch script: `tests/tmp/apply_console_app.py`. Pre-Console copies: `tests/tmp/bak-console/`.

Passed: `node tests/method.test.mjs` 101/0, `node tests/background.test.mjs` 28/0,
`RAWFRAME_PORT=8795 python tests/app_test.py` 47/0, `node tests/e2e.mjs` 98/0 (run after the last
CSS change). Screenshots looked at: `tests/tmp/app-rendering.png`, `e2e-popup-armed.png`,
`e2e-popup-locked.png`, `e2e-popup-upload.png`. Not checked by screenshot: the popup's Download and
Account stats views. App restarted from `app/` (pid 2784), answers on 127.0.0.1:8798; nothing on 8799.

**Exact next step**: user reloads the extension at `chrome://extensions` and looks at both; fix
anything they point out. To go back to Cadence, copy the four files from `tests/tmp/bak-console/`.

## Phase 1: git baseline, audit, plan (2026-12-13, written 20:13)

No code in `app/` or `extension/` changed.

- Git: repo initialised here (branch `master`, local only, nothing pushed). `.gitignore` leaves out
  `node_modules/`, `tests/tmp/`, `__pycache__/`, `*.log`, `app/settings.json`, temp outputs.
  `.gitattributes` is `* -text`, so the mixed CRLF / LF files are stored byte for byte.
  Baseline commit `7d99b7a` "chore: baseline Console UI with all 4 suites passing".
  `tests/tmp/bak-console/` is still on disk (untracked).
- Audit and plan: `ARCHITECTURE_PLAN.md` (findings F1 to F8, Phase 2 steps 2.1 to 2.7, Phase 3 steps
  3.1 to 3.6, each with files and checks).
- Found by reading, not reproduced: the popup's "Apple handler names" switch never reaches a render
  (`content.js` `DEFAULTS` has no `gpuCoreMedia`; `RawFrame.pyw` `App.submit` passes none). Plan F1.
- Popup views in real Chrome at 580 x 600 with made-up lookup data (`tests/tmp/views_shot.mjs`,
  screenshots `tests/tmp/popup-download-*.png`, `popup-stats-*.png`): Download fits in all five
  states; Account stats fits when empty, on an error and with 3 videos; with 10 videos it is 904 px
  high and scrolls. Cover thumbnails were not exercised.

Passed after the plan was written: `node tests/method.test.mjs` 101/0, `node tests/background.test.mjs`
28/0, `RAWFRAME_PORT=8795 python tests/app_test.py` 47/0, `node tests/e2e.mjs` 98/0. App restarted
from `app/`, answers on 127.0.0.1:8798.

**Exact next step**: user answers the three questions at the end of `ARCHITECTURE_PLAN.md`, then
Phase 2 starts at step 2.1 (contract module), one step per commit.

## Phase 2 step 2.1: contract module (2026-12-13, written 20:25)

Branch `phase2-contracts` (local, not merged into `master`, nothing pushed).

Files changed:
- new `extension/contract.js`: app address, upload-page tests, encoders, CQ range, settings defaults,
  request patterns, message names, stages, error codes. Frozen; global `RawFrameContract`.
- `extension/manifest.json` (content script list starts with `contract.js`), `popup.html`,
  `bridge.html` (script tag), `background.js` (`importScripts`, injects `contract.js` too),
  `bridge.js`, `content.js`, `popup.js`: literals replaced by the contract. `hooks.js` unchanged.
- `app/service.py`: `DEFAULT_PORT`, `OPTION_DEFAULTS`, `JOB_ID`, `ERROR_CODES`, `contract()`.
  `app/RawFrame.pyw`: docstring only.
- Tests: new `tests/contract.test.mjs`; `background.test.mjs` and `method.test.mjs` harness lines
  adapted (see ARCHITECTURE_PLAN.md section 5). One-off patch script: `tests/tmp/apply_contract.py`.

Passed: `node tests/method.test.mjs` 101/0, `node tests/background.test.mjs` 28/0,
`RAWFRAME_PORT=8795 python tests/app_test.py` 47/0, `node tests/e2e.mjs` 98/0,
`node tests/contract.test.mjs` 37/0. Popup header and the Download / Account stats views looked at
in real Chrome (`tests/tmp/views_shot.mjs`): same as before, stats with 10 videos still 904 px.
App restarted from `app/`, answers on 127.0.0.1:8798. The user has to reload the extension.

Not done: F1 (the "Apple handler names" switch) is still broken on purpose; it is step 2.2 and
changes what a render does, so it waits for the user's yes.

**Exact next step**: user says whether to fix F1 (step 2.2, test first). Then 2.3.

## Phase 2 step 2.2: "Apple handler names" reaches the render (2026-12-13, written 20:36)

Branch `phase2-contracts`. The user said yes to the fix.

- Bug (plan F1): the popup switch changed the shared option, but no render used it. The content
  script never read `gpuCoreMedia` and always sent `coremedia=0`; the app window passed none.
- Files changed: `extension/content.js` (one key added to the settings it reads),
  `app/RawFrame.pyw` (`App.submit` passes the shared `coremedia`).
- New suites, written first and seen failing on the bug:
  `node tests/options.test.mjs` (real Chrome, real popup and upload stand-in page, a stand-in app
  on 127.0.0.1:8798 that records requests; the app must be closed, as for e2e) 12 checks;
  `python tests/options_test.py` (real window code, real Patch jobs, no port, no GPU) 13 checks.

Passed after the fix: method 101/0, background 28/0, app_test 47/0, e2e 98/0, contract 37/0,
options.test.mjs 12/0, options_test.py 13/0. By hand against a test engine on 8795: `coremedia=1`
renamed both handlers, `coremedia=0` left them. Not run: `tests/coremedia_ab.py`; no 60 / 120 fps
render with the rename on.

The user's own setting is ON (`app/settings.json` coremedia 1). So from this step on their renders
get Apple's handler names: jobs from the app window at once, jobs from the extension once it is
reloaded. To keep the old output, switch "Apple handler names" off in the popup. App restarted from `app/`, answers on 127.0.0.1:8798. The extension has
to be reloaded at `chrome://extensions`.

**Exact next step**: step 2.3 (move the MP4 and probing code out of `service.py`, one box walker).

## Phase 2 step 2.3: MP4 and probing code out of `service.py` (2026-12-13, written 20:52)

Branch `phase2-contracts`. No behaviour change intended, none found.

- Files changed: `app/service.py` (1655 -> 1265 lines; the moved code is imported back under the
  same names), `tests/contract.test.mjs` (error codes read from all four engine files, still 37).
- New files: `app/mp4patch.py` (boxes, tkhd patch, handler rename, one top-level box walker
  `_top_boxes`), `app/media.py` (ffprobe, frame rate, colour), `app/errors.py` (`EnhanceError`).
- Stayed in `service.py`: `verify_final`, scene cuts, jobs, options, HTTP, server.

Passed: old-vs-new comparison (one-off `tests/tmp/compare_2_3.py`, old code kept in
`tests/tmp/base-2.3/service_base.py`) on 21 real clips and 15 made-up broken files, 313 comparisons,
0 different; method 101/0, background 28/0, contract 37/0, app_test 47/0, options_test.py 13/0,
e2e 98/0, options.test.mjs 12/0. Failed: nothing. Not run: `tests/coremedia_ab.py`,
`tests/quality_test.py` (as before).

App restarted from `app/` on the new files, answers on 127.0.0.1:8798. Nothing changed in the
extension in this step (the reload asked for after 2.2 is still needed if not done yet).

**Exact next step**: step 2.4 (engine API for the window: `service.snapshot()`, `service.pending()`,
so `RawFrame.pyw` stops reaching into `JOBS` / `TASK_QUEUE`), when the user says to continue.

## Phase 2 step 2.4: engine API for the window (2026-12-13, written 20:59)

Branch `phase2-contracts`. No behaviour change intended, none found.

- Files changed: `app/service.py` (new `snapshot()` and `pending()`; `drop_all_sources` uses the
  first), `app/RawFrame.pyw` (`refresh`, `quit`, `finish` use the two calls; no `JOBS`, `JOBS_LOCK`,
  `TASK_QUEUE` left in it).
- New file: `tests/engine_api_test.py` (19 checks, no port, no GPU; written before the change).
- Left as it was: the window still reads `Job` fields and the `SHOW` / `STOP` / `HAS_WINDOW` flags.

Passed: engine_api_test.py 19/0 (failed before the change, and on the old window), method 101/0,
background 28/0, contract 37/0, app_test 47/0, options_test.py 13/0, e2e 98/0,
options.test.mjs 12/0. Failed: nothing. Not run: `tests/coremedia_ab.py`, `tests/quality_test.py`.

App restarted from `app/` on the new files, answers on 127.0.0.1:8798. Nothing changed in the
extension in this step.

**Exact next step**: step 2.5 (service worker rules, plan F4), when the user says to continue.

## Phase 2 step 2.5: service worker rules (2026-12-13, written 21:17)

Branch `phase2-contracts`. Plan finding F4, all six points.

- Files changed: `extension/background.js` (sender rule per message, `guarded()` listeners, one
  option sync at a time, checked `/options` answers, stale bridge keys swept, stats lookup in
  requests of at most 25 s, 60 s limit on the HD lookup), `tests/background.test.mjs` (harness only:
  default sender is the popup; stand-ins for `runtime.getURL` and `getPlatformInfo`).
- New file: `tests/worker.test.mjs` (42 checks, no browser, no port, no internet; written first,
  26 failed on the old worker).
- One-off, not tracked: `tests/tmp/apply_worker_rules.py`.
- Intended change for callers: only the popup may ask for downloads, lookups and script injection;
  anything else is answered `FORBIDDEN`. RawFrame's own scripts already kept to that.

Passed: worker 42/0, method 101/0, background 28/0, contract 37/0, app_test 47/0,
options_test.py 13/0, engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0;
`tests/tmp/e2e-popup-armed.png` looked at (armed, in sync). Failed: nothing.
Not run: `background.test.mjs --live` (the internet lookups), `tests/coremedia_ab.py`,
`tests/quality_test.py`. Not checked in a real browser: the popup opened from the toolbar, and
Chrome's 30 s fetch rule itself.

App restarted from `app/`, answers on 127.0.0.1:8798. The extension changed: reload it at
`chrome://extensions`, then open the popup once on the upload page (it should say in sync) and try
Account stats.

**Exact next step**: step 2.6 (popup: poll guard, Account stats list within 600 px), when the user
says to continue. Still open for the user: stats list scrolling or fewer rows.

## Phase 2 step 2.6: popup, stats tabs and poll guard (2026-12-13, written 21:29)

Branch `phase2-contracts`. Plan finding F5. The user asked for tabs at the bottom for Account stats.

- Files changed: `extension/popup.js` (`single()`, `statsPages()`, the message), `extension/popup.html`
  (`#stPages` under the list), `extension/popup.css` (lit tab, stats rows a little tighter).
- New file: `tests/popup_views.mjs` (22 checks, real Chrome, needs no app and no internet; written
  first, 9 failed on the old popup). It replaces the one-off `tests/tmp/views_shot.mjs`.
- One-off, not tracked: `tests/tmp/apply_popup_2_6.py`.

Passed: popup_views 22/0, method 101/0, background 28/0, contract 37/0, worker 42/0, app_test 47/0,
options_test.py 13/0, engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0; both stats tab
screenshots looked at. Failed: nothing. Not run: `background.test.mjs --live`,
`tests/coremedia_ab.py`, `tests/quality_test.py`. Not exercised: cover thumbnails, a real stats lookup.

App restarted from `app/`, answers on 127.0.0.1:8798. The extension changed: reload it at
`chrome://extensions`.

**Exact next step**: the user decides on step 2.7 (split `content.js` / `popup.js` into smaller
files; optional). After that Phase 3, step 3.1.

## Phase 3 step 3.1: the patch proves itself (2026-12-13, written 21:51)

Branch `phase2-contracts` (Phase 3 continues on it). Step 2.7 was skipped by the user's choice.

- Files changed: `extension/mp4.js` (`prove()`, run by `patchBlob`; new status `unproven`),
  `extension/content.js` (one line of text for `unproven`), `app/mp4patch.py` (`patch_position()`,
  `patch_fault()`), `app/service.py` (`run_job`: Patch mode compares the copy with its source
  before keeping it; a render's size must not change under the patch).
- New files: `tests/patch_proof.test.mjs` (25 checks), `tests/patch_proof.py` (27 checks; no port,
  no GPU). Both written first and seen failing.
- One-off, not tracked: `tests/tmp/apply_proof_3_1.py`.
- Method invariants unchanged: the patch is the same four bytes; a file is never patched twice and
  never held whole (the proof reads 4 MB / 1 MB at a time).

Passed: patch_proof.test.mjs 25/0, patch_proof.py 27/0, method 101/0, background 28/0,
contract 37/0, worker 42/0, popup_views 22/0, app_test 47/0, options_test.py 13/0,
engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0.
Failed on the way: app_test 46/1 with a first version that added a `proved` key to a job's result
(the suite pins that shape); the key was removed, 47/0.
Not run: `background.test.mjs --live`, `tests/coremedia_ab.py`, `tests/quality_test.py`.
Not measured: how long the proof takes in Chrome on a large real file (300 MB took 0.6 s in Node).

App restarted from `app/`, answers on 127.0.0.1:8798. The extension changed: reload it at
`chrome://extensions`.

**Exact next step**: step 3.2 (one parser behaviour for `mp4.js` and `mp4patch.py` on hostile
inputs; Python gets the 512 MB moov cap), when the user says to continue.

## Phase 3 step 3.2: one parser behaviour on hostile files (2026-12-13, written 22:07)

Branch `phase2-contracts`.

- Files changed: `app/mp4patch.py` (`_read_moov()` with the extension's rules, used by
  `patch_tkhd`, `tkhd_value`, `patch_position`, `patch_coremedia`, `coremedia_names`; cut-off
  headers are a bad box; `hdlr` / `tkhd` length checks; `MAX_MOOV`, `MAX_TOP_BOXES`),
  `extension/mp4.js` (`tkhd` and `stts` length checks).
- New file: `tests/mp4_parity.mjs` (37 checks; makes its files in `tests/tmp/parity`, 513 MB for
  a moment, and removes them; needs python on the PATH). Written first: 10 checks failed on the old code.
- One-off, not tracked: `tests/tmp/apply_parity_3_2.py`.
- Behaviour change, broken files only: the app now refuses what the extension refuses (see the
  plan, 3.2). On sound files nothing changed: old vs new on the 21 real clips, 0 different.

Passed: mp4_parity 37/0, method 101/0, background 28/0, contract 37/0, worker 42/0,
popup_views 22/0, patch_proof.test.mjs 25/0, patch_proof.py 27/0, app_test 47/0,
options_test.py 13/0, engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0. Failed: nothing.
Not run: `background.test.mjs --live`, `tests/coremedia_ab.py`, `tests/quality_test.py`.

App restarted from `app/`, answers on 127.0.0.1:8798. The extension changed: reload it at
`chrome://extensions`.

**Exact next step**: step 3.3 (Patch mode: probe the source first and hold the kept file to the
same rate, frame count and codec, as renders already are), when the user says to continue.

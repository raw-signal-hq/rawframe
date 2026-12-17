# RawFrame

[![CI](https://github.com/raw-signal-hq/rawframe/actions/workflows/ci.yml/badge.svg)](https://github.com/raw-signal-hq/rawframe/actions/workflows/ci.yml)

Local-first GPU frame interpolation (`60` / `120` fps) and TikTok Studio upload extension by **Raw Signal**. Everything runs on your PC — no cloud uploads.

## Structure

- **`app/`** — Windows desktop console (`RawFrame.pyw`) + local HTTP render engine (`service.py` on `127.0.0.1:8798`), RIFE v4.25/v4.26 Vulkan interpolation, NVENC mastering (`p7`, full-res multipass, 32-frame lookahead, B-frame ref pyramid), byte-verified MP4 patching, and CoreMedia handler tagging.
- **`extension/`** — Chrome MV3 extension (tall 376 px hardware console, auto-ON on TikTok Studio Upload, locked OFF everywhere else, live 3-hook verification, 700 MB streaming bridge guard).
- **`tests/`** — Python engine/patch verification + Node extension/contract/MP4-parity + headless Chrome popup tests.

## Quick Start

1. **Desktop App:** Launch `app/RawFrame.pyw` (requires Python 3.12+, `ffmpeg`/`ffprobe` in `PATH`, and `rife-ncnn-vulkan`). Drop clips, tune options, and press **Run**.
2. **Chrome Extension:** Open `chrome://extensions`, enable **Developer mode**, click **Load unpacked**, and select `extension/`.

## Verification

```powershell
python tests/engine_api_test.py
python tests/options_test.py
python tests/patch_proof.py
node --test tests/contract.test.mjs tests/method.test.mjs tests/background.test.mjs tests/patch_proof.test.mjs tests/worker.test.mjs
node tests/mp4_parity.mjs
```

## Releases

Push a version tag (e.g. `git tag v2.4.1 && git push origin v2.4.1`) to automatically build and attach the packaged Chrome extension `.zip` and desktop app `.zip` via GitHub Actions.

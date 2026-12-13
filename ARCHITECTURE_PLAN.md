# RawFrame architecture plan

Written 2026-12-13 against baseline commit `7d99b7a` (RawFrame 2.4.1, Console UI, suites 101 / 28 / 47 / 98).
Phase 1 (this document) changed no code in `app/` or `extension/`. Phases 2 and 3 are proposals.

## 0. What must not change

- The engine listens on `127.0.0.1:8798` only. `RAWFRAME_PORT` is for tests.
- Callers: Host allow-list, Origin allow-list (`https://www.tiktok.com`, `chrome-extension://`), folder
  routes and `POST /options` for the extension or a local program only, `/show` never for a browser.
- The extension acts on the two upload paths only. The bridge frame serves one key, once, for 30 s.
- The patch is four bytes: matrix element b of the first video track's `tkhd` becomes `0x00000001`.
  A file is never patched twice and never loaded whole.
- A render is a job the app owns (it survives a closed tab), one at a time. The kept file is checked
  after the patch (`verify_final`); a file that fails is deleted.
- No telemetry. Outside lookups (tikwm, the stats service) happen only when the user asks in the popup.
- Version stays `2.4.1` in `extension/manifest.json` and `app/service.py` until a release is decided.
- The four suites keep their counts. New checks go into new test files.

## 1. Audit findings

Line numbers are from the baseline commit.

### F1. Bug: "Apple handler names" never reaches a render (found by reading, not reproduced yet)
- `extension/content.js:20-30` `DEFAULTS` has no `gpuCoreMedia`. All three ways settings arrive filter by
  `DEFAULTS` (`:1558` load, `:1567` change listener, `:714` sync), so `settings.gpuCoreMedia` is always
  undefined and `renderParams` (`:704`) always sends `coremedia=0`.
- `app/service.py:1349` takes the request's value over the shared option, so that `0` wins.
- `app/RawFrame.pyw:545` `App.submit` passes no `coremedia`, so the window's own renders use 0 too.
- Result: the popup switch changes `settings.json` and nothing else. No suite mentions `coremedia`
  except one equality check in `tests/app_test.py`. HANDOFF (2.3.1 section) says it should work.

### F2. The same contract is written down many times
| Fact | Copies |
|---|---|
| `127.0.0.1:8798` | `service.py:66-67`, `background.js:224`, `bridge.js:21`, `content.js:19`, `popup.js:9` (+2 texts), `manifest.json` |
| Upload-page test (3 spellings) | `manifest.json` x2, `background.js:136`, `popup.js:13-14`, `content.js:32`, `hooks.js:20` |
| Settings defaults | `content.js:20`, `popup.js:16`, `background.js:225` (they differ: the cause of F1); engine defaults twice, `service.py:527` and `:558` |
| Encoders | `service.py:80`, `RawFrame.pyw:33`, `bridge.js:28`, `content.js:701`, `popup.js:30,55` |
| CQ 14 / 28 / 19 | `service.py:78-79`, `content.js:26,703`, `popup.js:56`, `popup.html:42`, `background.js:225` |
| Job id pattern | `service.py:1382,1471,1487` allow `_`; `bridge.js:26`, `content.js:728` do not |
| Bridge key pattern | `background.js:288`, `bridge.js:24` |
| Error codes, stage names | raised in `service.py`; texts in `content.js:659-678`, `RawFrame.pyw` `STAGES` |
| MP4 box walk | `mp4.js` and four top-level loops in `service.py` (`:820`, `:847`, `:941`, `:991`) |
| Message types `rf:*` | string literals in `background.js`, `content.js`, `popup.js` |

### F3. Coupling
- `app/service.py` (1640 lines): probing, render chain, MP4 patching, jobs, options, HTTP and server in one module.
- `app/RawFrame.pyw` reads engine internals directly: `JOBS`, `JOBS_LOCK`, `TASK_QUEUE.unfinished_tasks`,
  `SHOW`, `STOP`, `HAS_WINDOW`, `Job` fields.
- `extension/content.js` (1577 lines): one closure holding settings, overlay, badge, app link, job
  follow-up, file interception, SDK block and audience lock. `popup.js` (698 lines): four views.

### F4. Service worker
- a. `profileStats` waits up to 70 s on one fetch (`background.js:37`). Chrome's documented rule is that
  a worker whose fetch takes over 30 s to answer may be stopped; the popup would get no reply. To confirm.
- b. `tabs.onUpdated` (`:201-216`) is async with no catch: a storage or tabs failure is an unhandled rejection.
- c. `syncOptions` (`:249`) is not serialized. The popup asks every 2.5 s, `storage.onChanged` asks, and
  content.js asks; a push and a pull can interleave. `answer.current` (`:270`) is used unchecked.
- d. A `bridge:<key>` entry is removed only when claimed. An unclaimed key stays in `storage.session`.
- e. `HANDLERS` (`:297`) does not say who may send what. `rf:download` (any https URL), `rf:ensure` and
  the lookups are accepted from a content script as well as the popup. Page script cannot send them.
- f. `hdVideo` has no overall deadline (worst case about 10 x 21 s).

### F5. Popup
- The 2.5 s poll starts `checkEngine` and `checkTab` again even when the last ones have not finished.
- Account stats with 10 rows is 904 px high (section 2). Its message counts all videos ("12 recent")
  while the list shows 10.

### F6. Errors, timeouts, abort
- `probe()` runs ffprobe with no timeout (`service.py:301`) while holding the one render slot.
- `run_stage` (`:458`) only detects a stall when it knows the frame total.
- `patch_tkhd` (`:814`) lets `struct.error` out on a cut-off header, so the job says "Unexpected error"
  instead of `INVALID_VIDEO`. Python has no moov size cap; `mp4.js` caps at 512 MB.
- No free-space check before frames are extracted or an upload is accepted.
- `bridge.js:77,85,91`: the three long fetches have no abort; they run on after the tab gives up.

### F7. Temp files and logs
- A finished job's kept upload is purged only when the next job is created (`new_job`, `:217`).
- A killed app leaves ffmpeg / rife running and their folders in `%TEMP%` until the next start.
- `sweep_stale_temp` (`:1571`) goes by folder age (30 min). A longer render in another engine (a test
  port) can lose its work folder: the top folder's time does not move while frames are written below it.
- `settings.json` is written in place (`:585`), not replaced atomically.
- `rawframe.log` has no size limit (1.2 MB today).

### F8. Port binding
- `port_owner()` (`:1535`) calls any server whose `/status` has a `busy` key "self". It should require
  `app == "RawFrame"`.
- `allow_reuse_address = False` covers the check-then-bind gap. On Windows another program can still
  bind the same port with `SO_REUSEADDR` unless the listener sets `SO_EXCLUSIVEADDRUSE`. To confirm.
- A non-default `RAWFRAME_PORT` moves the engine silently; the extension stays on 8798.

## 2. Popup view check (real Chrome, 580 x 600, made-up lookup data)

Script: `tests/tmp/views_shot.mjs`. Screenshots: `tests/tmp/popup-download-*.png`, `popup-stats-*.png`.

| View and state | Size | Result |
|---|---|---|
| Download: empty, bad link, not found, found, download started | 580 x 600 | fits, nothing cut |
| Account stats: empty, unreadable account, 3 videos | 580 x 600 | fits, nothing cut |
| Account stats: 10 videos | 580 x 904 | **scrolls** (304 px over) |

Not exercised: cover thumbnails (the stand-in covers were not shown), and real answers from the two services.

## 3. Phase 2: structure and strict contracts

One step is one commit. After each: the four suites at 101 / 28 / 47 / 98, plus the new suites.

| Step | Files | Change | Check |
|---|---|---|---|
| 2.1 Contract module | new `extension/contract.js` (same wrapper as `mp4.js`); `manifest.json` (first in both `js` lists), `background.js` (`importScripts`), `popup.html`, `bridge.html`; `service.py` gains `contract()` | One definition of: app origin, upload patterns, complete settings defaults, encoders, CQ range, id / key / model / name patterns, message types, error codes, stages. The five scripts use it; no literal copies left. | new `tests/contract.test.mjs`: contract.js equals `manifest.json`, `popup.html`, and `python -c` output of `service.contract()`; grep finds one `8798` per side |
| 2.2 Fix F1 | `content.js`, `RawFrame.pyw:545` | Test first, then: content.js takes the complete defaults; the window passes the shared `coremedia`. The one intended behaviour change. | new `tests/options.test.mjs` fails before, passes after; `python tests/coremedia_ab.py` |
| 2.3 Pure parts out of `service.py` | new `app/mp4patch.py`, `app/media.py`; `service.py` imports the names back | Box code and probing move unchanged; one top-level box iterator replaces the four loops. State (`JOBS`, `OPTIONS`, `STOP`) and HTTP stay. | `app_test.py` 47; outputs byte-identical to baseline on `tests/tmp/source30.mp4` (sha256) |
| 2.4 Engine API for the window | `service.py`, `RawFrame.pyw` | `service.snapshot()` and `service.pending()`; the window stops touching `JOBS`, `JOBS_LOCK`, `TASK_QUEUE`. | `app_test.py` 47; grep shows no `service.JOBS` in `RawFrame.pyw` |
| 2.5 Service worker rules | `background.js` | Message table with an allowed sender per type; one catch wrapper for listeners; one `syncOptions` in flight; `/options` answers shape-checked; stale `bridge:*` keys swept; stats lookup under 30 s or moved to the popup; deadline in `hdVideo`. | `background.test.mjs` 28; new `tests/worker.test.mjs` (sender rules, overlap, sweep) |
| 2.6 Popup | `popup.js`, `popup.css` | Poll skips while a check is running; stats list in a scrolling well so the page stays within 600 px; message says how many are shown. | new `tests/popup_views.mjs` (from `views_shot.mjs`): every state at most 580 x 600 |
| 2.7 Split the big scripts (last, optional) | `extension/content/*.js`, `extension/popup/*.js`, `manifest.json`, `background.js` `ensureInjected` | Same code in files by concern, loaded in order, no bundler. | e2e 98; contract test: manifest list equals `ensureInjected` list |

## 4. Phase 3: method hardening (the invariants of section 0 stay)

| Step | Files | Change | Check |
|---|---|---|---|
| 3.1 Prove the patch is four bytes | `mp4.js`, `content.js`, `app/mp4patch.py`, `service.py` `run_job` | After patching: same size, the four bytes read back as 1, every other byte equal to the source (stream compare in Patch mode, where the source is at hand). A file that fails is not delivered. | new `tests/patch_proof.test.mjs` and `tests/patch_proof.py` |
| 3.2 One parser behaviour, hostile inputs | `mp4.js`, `app/mp4patch.py` | Shared fixtures (cut-off header, 64-bit size, size 0, moov after mdat, tkhd v1, no video track, short hdlr, oversized moov) through both; same offset or same refusal. Python gets the 512 MB cap and answers `INVALID_VIDEO`. | new `tests/mp4_parity.mjs` drives both |
| 3.3 Stronger check in Patch mode | `service.py` `run_job`, `verify_final` | Probe the source first and pass it as `expect` (rate, frames, codec), as renders already do. | `app_test.py` 47 plus a new case |
| 3.4 Timeouts and abort | `service.py`, `bridge.js` | ffprobe timeout; wall-clock stall guard when the total is unknown; a Windows job object so ffmpeg / rife end with the app; abort for the bridge's long fetches when its port closes. | new `tests/abort_test.py` (kill the engine mid-render: no child left) |
| 3.5 Temp, disk, logs | `service.py` | Owner file (pid, port) in each `rawframe_*` folder; sweep by dead pid, never a live one; timed purge of finished sources; free-space check before extract and upload (`NO_SPACE`, added to the contract); atomic `settings.json`; rotating log. | new `tests/temp_test.py` |
| 3.6 Port | `service.py` | `port_owner` requires `app == "RawFrame"`; exclusive bind; log a warning when the port is not 8798. | new case: a stand-in server with a `busy` key is "other" |

## 5. Progress

- **2.1 done** (branch `phase2-contracts`). `extension/contract.js` is the one definition; `background.js`,
  `bridge.js`, `content.js` and `popup.js` take everything from it; `service.py` has `DEFAULT_PORT`,
  `OPTION_DEFAULTS`, `JOB_ID`, `ERROR_CODES` and `contract()`. No behaviour change: content.js still
  picks the same nine settings (F1 is untouched, it is step 2.2).
  - Different from the table: `hooks.js` does not load the contract. It runs in the page's own world,
    and a global there would be visible to the page. It keeps its own upload-page test, and
    `tests/contract.test.mjs` requires it to equal the contract's character for character.
  - Two existing test lines were adapted, counts unchanged: `background.test.mjs` (the worker gets
    `importScripts`; the injected file list now starts with `contract.js`) and `method.test.mjs`
    (`lockOf` follows a script to the contract when the test is no longer typed out in it).
  - New suite: `node tests/contract.test.mjs`, 37 checks. Six planted faults (old scripts, changed
    port, misspelt message, undeclared error code, removed encoder, loosened hooks test) were each caught.
- **2.2 done.** F1 reproduced first, then fixed.
  - Before the fix: `node tests/options.test.mjs` 9 passed, 3 failed (switch on in the popup, on after
    a page load, on in the app: the extension still asked for `coremedia=0`); `python
    tests/options_test.py` 10 passed, 3 failed (the window's job carried 0, the file kept ffmpeg's names).
  - Fix: `content.js` reads `gpuCoreMedia` like its other settings; `RawFrame.pyw` `App.submit` passes
    the shared `coremedia`.
  - After: 12/0 and 13/0. Also sent by hand to a test engine on port 8795: `coremedia=1` gave
    `Core Media Video` / `Core Media Audio` and result 2; `coremedia=0` left `VideoHandler` /
    `SoundHandler`; both files carry the patch.
  - Not run: `tests/coremedia_ab.py` (it needs a real clip of the user's and renders into the real
    Videos folder). A 60 / 120 fps render with the rename on was not done through the real engine;
    the rename itself runs after the render on the finished file, the same code as in Patch.
  - The first question below is answered (yes).
- **2.3 done.** No behaviour change.
  - `app/service.py` 1655 -> 1265 lines. New `app/mp4patch.py` (256: boxes, the tkhd patch, the handler
    rename), `app/media.py` (144: ffprobe and frame-rate / colour reading), `app/errors.py` (8:
    `EnhanceError`, so the two new files do not import the engine). `service.py` imports every name
    back, so `service.probe`, `service.patch_tkhd`, ... still work for the window and the tests.
  - One top-level box walker (`_top_boxes`) replaces the copies of that loop; a bad box is one private
    exception that each caller turns into the answer it gave before.
  - `verify_final` and the scene-cut code stayed in `service.py`: they use ffmpeg runs and job state.
  - Check: old code (kept copy of `service.py` from 2.2) against new on 36 files, 21 real clips from
    `tests/tmp` and 15 made up (empty, cut short, text, bad box before / after `moov`, 64-bit sizes,
    size 0, no `moov`, `.mov`): `probe`, `tkhd_value`, `coremedia_names`, `patch_tkhd`,
    `patch_coremedia` (alone, after a patch, twice) with return values, error kinds, sha256 of the
    result and leftover temp files; plus `ratio`, `nominal_rate`, `colour_of`, constants.
    313 comparisons, 0 different.
  - `contract.test.mjs` now reads the error codes from all four engine files (still 37 checks).
  - Suites: method 101/0, background 28/0, contract 37/0, app_test 47/0, options_test.py 13/0,
    e2e 98/0, options.test.mjs 12/0.
- **2.4 done.** No behaviour change.
  - `service.snapshot()` (the jobs as they stand, oldest first) and `service.pending()` (videos the
    render worker has not finished with). `RawFrame.pyw` uses them for its rows and for the question
    before quitting; it no longer names `JOBS`, `JOBS_LOCK` or `TASK_QUEUE`.
  - The jobs in the list are still the engine's own `Job` objects (Cancel and Retry take them, and
    Retry has to keep working after a finished job ages out of the engine's table), so the window
    still reads `Job` fields. `SHOW`, `STOP`, `HAS_WINDOW` are untouched: flags, not tables.
  - New suite, written first: `python tests/engine_api_test.py`, 19 checks (both calls against the
    tables they read; the real window's rows and quit question, each also with a stand-in call).
    Before the change it stopped at check 1; on the old window with the new engine 1 failed.
  - Suites: method 101/0, background 28/0, contract 37/0, app_test 47/0, options_test.py 13/0,
    engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0. Window screenshots from app_test
    (`tests/tmp/app-rendering.png`, `app-done.png`) looked at: rows as before.
- **2.5 done.** `extension/background.js` only (324 -> 415 lines); F4 a-f.
  - e. `RULES`: each message names who may send it. Popup only: `ensure`, `activeUser`,
    `profileStats`, `videoInfo`, `hdVideo`, `download`. Content script: `sdkSync`, `tabState`. Content
    script on the upload page: `bridgeKey`. Both: `syncOptions`. Anyone else gets `FORBIDDEN` and
    nothing is done. This is the one intended change for a caller: a content script can no longer ask
    for downloads, lookups or script injection (RawFrame's own script never did).
  - b. `guarded()`: every listener's failure is caught and noted in the worker's console.
  - c. `syncOptions`: one round at a time; whoever asks meanwhile shares the one round after it.
    `/options` answers (GET and the answer to a push) go through `appOptions()`: five known choices,
    each checked, or `OLD_APP` and nothing stored.
  - d. Registering a bridge key removes keys older than `BRIDGE_KEY_LIFE`.
  - a. Stats lookup: still about 70 s in all, now as requests of at most 25 s, repeated only after a
    timeout, with an extension API call in between. Not moved to the popup.
  - f. `hdVideo`: 60 s for the whole lookup (was up to about 215 s when the service hangs).
  - New suite, written first: `node tests/worker.test.mjs`, 42 checks (worker time is a counter, so
    no real waiting). On the old worker 26 of them failed.
  - `background.test.mjs` harness: its default sender is now the popup, and it stands in for
    `runtime.getURL` / `getPlatformInfo` (still 28).
  - Suites: method 101/0, background 28/0, contract 37/0, worker 42/0, app_test 47/0,
    options_test.py 13/0, engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0.
  - Not checked in a real browser: the 30 s rule itself (F4a is Chrome's documented rule, not
    reproduced), and the popup opened from the toolbar (the browser suites open `popup.html` as a
    page; the rule reads only the sender's address, which is the same in both).
- **2.6 done.** `extension/popup.js`, `popup.html`, `popup.css`; F5.
  - Account stats: the user chose tabs at the bottom instead of a scrolling list. The ten videos are
    shown five at a time, with a row of keys under the list ("Videos 1-5", "Videos 6-10"); five or
    fewer videos need no tabs. Stats rows are 4 px lower and 2 px closer so a full tab fits inside
    580 x 600 (the tabs end at 563 px; the view was 904 px high). The message now reads "10 of 12 recent videos ...
    shown." when the list is cut.
  - Poll: `single()` wraps `checkEngine` and `checkTab`; the 2.5 s poll skips a check that is still
    out, and a call made meanwhile (a click) gets the one run that follows.
  - New suite, written first: `node tests/popup_views.mjs`, 22 checks (real Chrome, no app, no
    internet). On the old popup 9 failed: 3 checks ran at once behind a slow one; 10 videos = 904 px.
  - Suites: method 101/0, background 28/0, contract 37/0, worker 42/0, popup_views 22/0,
    app_test 47/0, options_test.py 13/0, engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0.
  - Screenshots looked at: `tests/tmp/popup-stats-10-videos.png`, `...-tab2.png`. Not exercised:
    cover thumbnails and real answers from the stats service.
- **2.7 skipped** (optional file split; the user chose to go on to Phase 3).
- **3.1 done.** The patch proves itself before a patched file is kept or handed on.
  - Extension, `mp4.js`: new `prove(original, patched, offset)`: same size, the four bytes read back
    as 1, every other byte equal, read side by side 4 MB at a time. `patchBlob` runs it; a file that
    fails comes back untouched with status `unproven` (and a reason). `content.js` has the words for
    it ("Patch could not be confirmed - sent unchanged"), like the other unpatched cases.
  - App, `mp4patch.py`: new `patch_position()` and `patch_fault(source, patched)` (the position is
    read from the source, so damage in the copy cannot move it). `run_job` Patch mode: a copy that is
    not the source plus the patch ends as `VERIFY_FAILED` and is deleted; the comparison runs before
    the handler names are written. Render mode: the file's size must not change under the patch
    (there is no second copy of a render to compare with).
  - A finished job reports what it did before (no new key: `app_test.py` pins that shape, and a
    first version with a `proved` key failed it, 46/1).
  - New suites, written first: `node tests/patch_proof.test.mjs` 25 checks, `python
    tests/patch_proof.py` 27 checks (damaged copies at chunk borders and next to the patch, short and
    long files, a file that changes or becomes unreadable under the patch, real jobs with a damaged
    copy). Before the change: 23 of 25 failed, and the Python one stopped at its first check.
  - Cost: 300 MB proven in about 0.6 s in Node (memory to memory); not timed in Chrome on a real file.
  - Suites: method 101/0, background 28/0, contract 37/0, worker 42/0, popup_views 22/0,
    patch_proof.test.mjs 25/0, patch_proof.py 27/0, app_test 47/0, options_test.py 13/0,
    engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0.
- **3.2 done.** One parser behaviour for `mp4.js` and `mp4patch.py`.
  - New suite, written first: `node tests/mp4_parity.mjs`, 37 checks. 33 files made box by box
    (12 that can be patched, 21 broken or hostile) plus a moov of 513 MB go through both sides; each
    must patch the same four bytes (same sha256) or both refuse, and nothing may throw.
  - What it found (10 checks failed on the old code): the app raised on a cut-off 64-bit size (job
    ended `ENHANCE_FAILED`); the app patched where the extension refused for a cut-off moov, a
    top-level type that is not text, more than 100 000 boxes before moov, and a moov over 512 MB
    (read whole: 2 GB peak, then rewritten by the rename); a short `hdlr` made the app read the next
    box's bytes as the handler; an empty `tkhd` at the very end raised on both sides; an empty `stts`
    at the very end raised in the extension's `inspect`.
  - Fix, app: `_read_moov()` finds moov by the extension's rules (printable types, at most 100 000
    boxes, whole inside the file, at most 512 MB) and is used by every function that needs it;
    `_top_boxes` treats a cut-off header as a bad box; `hdlr` and `tkhd` lengths are checked before
    they are read. A Patch job on any of the refused files ends as `INVALID_VIDEO`.
  - Fix, extension: `tkhd` and `stts` lengths are checked before they are read.
  - Sound files: old code against new on the 21 real clips in `tests/tmp`, 0 different (the only
    difference in that script's 36 files is the cut-off 64-bit one, which no longer raises).
  - Suites: method 101/0, background 28/0, contract 37/0, worker 42/0, popup_views 22/0,
    patch_proof.test.mjs 25/0, mp4_parity 37/0, patch_proof.py 27/0, app_test 47/0,
    options_test.py 13/0, engine_api_test.py 19/0, e2e 98/0, options.test.mjs 12/0.

## 6. Open questions for the user

- F1: confirm the option should work as HANDOFF describes (the fix changes what a render does when it is on).
- 2.7: answered (skipped).
- Account stats: answered (tabs at the bottom, done in 2.6).

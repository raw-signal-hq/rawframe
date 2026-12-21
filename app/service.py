#!/usr/bin/env python3
"""RawFrame local render engine - HTTP front end for the RIFE + NVENC chain.

Listens on 127.0.0.1 only (HOST and DEFAULT_PORT below). Nothing leaves the machine.

Renders are jobs: the video is handed over once, the render then belongs to the app and goes on
whatever happens to the caller (a closed tab, a dropped connection). The finished file is saved
in the output folder under the video's own name.

  POST /jobs?name=<file name>[&id=][&fps=120|60|patch][&model=][&encoder=][&cq=]   body: raw video bytes
        -> 201 {"id": "...", "name": "..."} as soon as the upload is in and the job is queued
        (options left out are the app's current ones)
  GET  /jobs/<id>
        -> {"id", "name", "source", "stage": "queued|upload|extract|interpolate|encode|verify|patch|done|error",
            "percent": 0-100 or null, "overall": 0-100, "eta": seconds or null, "detail", "error",
            "queue_position", "queue_total", "output": {"name", "size"} or null}
  GET  /jobs/<id>/file      -> the finished mp4 (409 until the job is done)
  POST /jobs/<id>/cancel    -> stops a waiting or running job
  GET  /status              -> {"ok": true, "app": "RawFrame", "busy": bool, "gpu", "version", "queue"}
  GET  /options             -> the choices on offer, plus "current" (fps, model, encoder, cq) and
                               "updated" (ms): the one set of options the app and the extension share
  POST /options             -> change them (the extension only); body {"fps","model","encoder","cq","at"}
  POST /clips, /clip?name=, /open-folder   -> the output folder, for the extension only
  POST /show                -> bring the app's window back from the tray (a program on this PC only)
  POST /enhance?mode=120|60, GET /progress?id=   -> the older one-request form, kept working; it is a
                               job like any other, so a caller that goes away no longer stops the render

Run the server:      RawFrame.pyw (the desktop app)  or  python service.py (console, no window)
Run one file (CLI):  python service.py --file in.mp4 [--mode 120] [--out out.mp4]

The chain:
  ffprobe -> ffmpeg PNG extract (variable frame rate made constant first) -> rife-ncnn-vulkan ->
  NVENC (yuv420p, BT.709, faststart, bitrate ceiling; audio copied when AAC 48 kHz) ->
  RawFrame track-header patch as the last write -> check that the patched file still plays.
"""
import argparse
import ctypes
import http.client
import json
import logging
import os
import queue
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# The parts with no state of their own live in their own files. Every name is brought back here,
# used below or not, so service.probe, service.coremedia_names and the rest stay where the window
# and the tests look for them.
from errors import EnhanceError
from media import NO_WINDOW, SD_TAGS, STANDARD_RATES, colour_of, is_vfr, nominal_rate, probe, ratio  # noqa: F401
from mp4patch import (CORE_CONTAINERS, CORE_MEDIA, coremedia_names, patch_coremedia, patch_fault,  # noqa: F401
                      patch_position, patch_tkhd, tkhd_patch_offset, tkhd_value)
import tools_setup
import trt_pipe

# Where rife-ncnn-vulkan lives. Set RAWFRAME_RIFE_DIR to use another copy.
HERE = Path(__file__).resolve().parent
tools_setup.ensure_ffmpeg_on_path(HERE)


def _find_rife_dir():
    found = tools_setup.find_rife_dir(HERE)
    if found is not None:
        return found
    env = os.environ.get("RAWFRAME_RIFE_DIR")
    if env:
        return Path(env)
    return tools_setup.rife_install_dir()


RIFE_DIR = _find_rife_dir()
RIFE = RIFE_DIR / "rife-ncnn-vulkan.exe"
PREFERRED_MODELS = ("rife-v4.26", "rife-v4.25", "rife-v4.25-lite", "rife-v4.6")
DEFAULT_MODEL = "rife-v4.25" if (RIFE_DIR / "rife-v4.25").is_dir() else "rife-v4.6"


def refresh_tools():
    """Re-detect FFmpeg PATH and RIFE directory after first-run setup."""
    global RIFE_DIR, RIFE, DEFAULT_MODEL, _DETECTED_ENCODERS
    tools_setup.ensure_ffmpeg_on_path(HERE)
    RIFE_DIR = _find_rife_dir()
    RIFE = RIFE_DIR / "rife-ncnn-vulkan.exe"
    DEFAULT_MODEL = "rife-v4.25" if (RIFE_DIR / "rife-v4.25").is_dir() else "rife-v4.6"
    _DETECTED_ENCODERS = None

VERSION = "2.5.2"
# Where the app saves what it enhanced; the extension's Upload button lists this folder.
OUTPUT_DIR = Path(os.environ.get("RAWFRAME_OUTPUT_DIR") or Path.home() / "Videos" / "RawFrame")
CLIP_TYPES = {".mp4", ".mov", ".m4v"}
HOST = "127.0.0.1"
DEFAULT_PORT = 8798  # the one port the extension talks to (extension/contract.js: APP_PORT)
PORT = int(os.environ.get("RAWFRAME_PORT") or DEFAULT_PORT)  # another port is for tests only
ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}
ALLOWED_ORIGINS = {"https://www.tiktok.com"}
MODES = (60, 120)
CHUNK = 1024 * 1024
SOCKET_TIMEOUT = 1800  # seconds; a connection stays quiet for the whole of a long render
UPLOAD_IDLE = 60  # seconds without upload data before the job is dropped (it holds the GPU lock)
STALL = 300  # seconds one step may go without a new frame before it is stopped
JOB_TTL = 1800  # seconds a finished job stays known (and its uploaded source kept for Retry)
SETTINGS = Path(os.environ.get("RAWFRAME_SETTINGS") or HERE / "settings.json")  # the shared options
DEFAULT_CQ = 19
MIN_CQ, MAX_CQ = 14, 28
ENCODERS = ("h264_nvenc", "hevc_nvenc", "av1_nvenc", "h264_amf", "hevc_amf", "h264_qsv", "hevc_qsv", "libx264")
PRESETS = {
    "clean": {"fps": "120", "model": "rife-v4.25", "encoder": "h264_nvenc", "cq": 19, "enhance": 0, "upscale": 0, "look": "none"},
    "tiktok": {"fps": "120", "model": "rife-v4.25", "encoder": "h264_nvenc", "cq": 18, "enhance": 1, "upscale": 0, "look": "tiktok"},
    "4k": {"fps": "120", "model": "rife-v4.25", "encoder": "hevc_nvenc", "cq": 18, "enhance": 1, "upscale": 2, "look": "none"},
    "sharp": {"fps": "120", "model": "rife-v4.25", "encoder": "h264_nvenc", "cq": 18, "enhance": 1, "upscale": 0, "look": "none"},
    "fast": {"fps": "60", "model": "rife-v4.25", "encoder": "h264_nvenc", "cq": 20, "enhance": 0, "upscale": 0, "look": "none"},
    "patch": {"fps": "patch", "enhance": 0, "upscale": 0, "look": "none"},
}
LOOKS = ("none", "tiktok")
_DETECTED_ENCODERS = None
_JOB_OBJECT = None
MIN_FREE_BYTES = 512 * 1024 * 1024  # 512 MB safety floor before uploads/renders

log = logging.getLogger("rawframe")


def _init_job_object():
    """Create a Windows Job Object that kills child ffmpeg/rife/vapoursynth procs when this app exits."""
    global _JOB_OBJECT
    if _JOB_OBJECT is not None or os.name != "nt":
        return _JOB_OBJECT
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None

        class _BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class _IoCounters(ctypes.Structure):
            _fields_ = [(n, ctypes.c_uint64) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class _ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimits),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        info = _ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = k32.SetInformationJobObject(ctypes.c_void_p(job), 9, ctypes.byref(info), ctypes.sizeof(info))
        if ok:
            _JOB_OBJECT = job
    except Exception:
        _JOB_OBJECT = None
    return _JOB_OBJECT


def attach_proc(proc):
    """Attach a child Popen process to the Windows Job Object so it cannot survive app termination."""
    if os.name != "nt" or proc is None:
        return
    job = _init_job_object()
    if not job:
        return
    try:
        ctypes.windll.kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(proc._handle)))
    except Exception:
        pass


def check_free_space(folder, needed_bytes=MIN_FREE_BYTES):
    """Raise NO_SPACE if the target volume lacks space for a safe upload or render."""
    try:
        target = Path(folder)
        while not target.exists() and target.parent != target:
            target = target.parent
        free = shutil.disk_usage(target).free
    except OSError:
        return
    if free < needed_bytes:
        mb = free >> 20
        need_mb = needed_bytes >> 20
        raise EnhanceError("NO_SPACE", f"Not enough disk space ({mb} MB free, need at least {need_mb} MB).", 507)


def _probe_encoder(name):
    """Return True if ffmpeg can actually initialize encoder `name` on this PC."""
    if name == "libx264":
        return True
    try:
        r = subprocess.run(
            ["ffmpeg", "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "color=black:s=256x256:r=30:d=0.1",
             "-frames:v", "2", "-c:v", name, "-f", "null", "-"],
            capture_output=True, text=True, timeout=15, creationflags=NO_WINDOW,
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def detect_encoders(force=False):
    """Hardware + software encoders that actually work on this PC (cached)."""
    global _DETECTED_ENCODERS
    if _DETECTED_ENCODERS is not None and not force:
        return list(_DETECTED_ENCODERS)
    found = [enc for enc in ENCODERS if enc != "libx264" and _probe_encoder(enc)]
    found.append("libx264")
    _DETECTED_ENCODERS = tuple(found)
    return list(_DETECTED_ENCODERS)


def active_backend():
    return "trt" if trt_pipe.trt_available() else "vulkan"


def list_clips(limit=100):
    """The enhanced clips in the output folder, newest first."""
    clips = []
    if OUTPUT_DIR.is_dir():
        for path in OUTPUT_DIR.iterdir():
            try:
                if path.is_file() and path.suffix.lower() in CLIP_TYPES:
                    info = path.stat()
                    clips.append({"name": path.name, "size": info.st_size, "modified": int(info.st_mtime)})
            except OSError:
                continue
    clips.sort(key=lambda clip: clip["modified"], reverse=True)
    return clips[:limit]


def clip_path(name):
    """The file `name` directly inside the output folder, or None. Never a path that leads anywhere else."""
    if not name or name in (".", "..") or name != Path(name).name:
        return None
    path = OUTPUT_DIR / name
    try:
        if path.suffix.lower() in CLIP_TYPES and path.is_file() and path.resolve().parent == OUTPUT_DIR.resolve():
            return path
    except OSError:
        pass
    return None


STAGES_KNOWN = ("queued", "upload", "extract", "interpolate", "encode", "verify", "patch", "done", "error")
# Share of the whole job each step takes, for one progress figure and the time left.
SPANS = {"extract": (0, 14), "interpolate": (14, 74), "encode": (74, 97), "verify": (97, 100), "patch": (0, 90)}


class Job:
    def __init__(self, job_id, name="", source="app"):
        self.id = job_id
        self.name = name  # the video's own file name, shown in the app's list
        self.source = source  # "app": added in the window; "extension": sent from the TikTok page
        self.stage = "upload"
        self.percent = 0
        self.detail = "receiving video"
        self.error = ""
        self.code = ""  # the error's code (CANCELLED, INVALID_VIDEO, ENHANCE_FAILED...), for the extension
        self.created = time.time()
        self.started_at = None  # when the render itself began (after any wait in the queue)
        self.finished_at = None
        self.output = None  # Path of the finished file in the output folder
        self.result = None  # what the output check measured
        self.spec = None  # everything needed to run the job again (Retry)
        self.keep = None  # temp folder with an uploaded source; removed with the job
        self.cancel = threading.Event()  # set by Cancel (app or extension)

    def update(self, stage, percent, detail=""):
        self.stage = stage
        self.percent = None if percent is None else max(0, min(100, int(percent)))
        self.detail = detail
        if stage in SPANS and self.started_at is None:
            self.started_at = time.time()
        if stage == "error":
            self.error = detail
        if stage in ("done", "error"):
            self.finished_at = time.time()

    def overall(self):
        """One figure for the whole job, 0-100."""
        if self.stage == "done":
            return 100
        span = SPANS.get(self.stage)
        if not span:
            return 0
        return int(span[0] + (span[1] - span[0]) * (self.percent or 0) / 100)

    def eta(self):
        """Seconds left by the pace so far, or None while that cannot be told."""
        if self.started_at is None or self.stage not in SPANS:
            return None
        done, elapsed = self.overall(), time.time() - self.started_at
        if done < 3 or elapsed < 2:
            return None
        return max(1, int(round(elapsed * (100 - done) / done)))

    def public(self):
        position, total = queue_position(self.id)
        output = None
        if self.output is not None:
            try:
                output = {"name": self.output.name, "size": self.output.stat().st_size}
            except OSError:
                output = None
        return {"id": self.id, "name": self.name, "source": self.source, "stage": self.stage,
                "percent": self.percent, "overall": self.overall(), "eta": self.eta(), "detail": self.detail,
                "error": self.error, "code": self.code, "queue_position": position, "queue_total": total, "output": output,
                "result": self.result}


JOBS = {}
JOBS_LOCK = threading.Lock()
GPU_LOCK = threading.Lock()  # held by the render worker for the whole of one render
GPU_NAME = "unknown"
STOP = threading.Event()  # set when the app window closes: the running step is killed and its temp dir removed
TASK_QUEUE: queue.Queue = queue.Queue()  # (run, done) pairs; FIFO, one render at a time
QUEUE_LOCK = threading.Lock()
QUEUE_ORDER: list[str] = []  # job ids in waiting/running order; index 0 is on the GPU


def queue_position(job_id):
    """(0-based position, queue length); position 0 means rendering right now."""
    with QUEUE_LOCK:
        return (QUEUE_ORDER.index(job_id) if job_id in QUEUE_ORDER else 0, len(QUEUE_ORDER))


def gpu_worker():
    """FIFO render worker: one video on the GPU at a time, the rest wait in QUEUE_ORDER."""
    while True:
        run, done = TASK_QUEUE.get()
        try:
            with GPU_LOCK:  # /status reports this as "busy"
                run()
        except Exception:
            log.exception("render worker: unexpected failure")
        finally:
            done.set()
            TASK_QUEUE.task_done()


def new_job(job_id, name="", source="app"):
    now = time.time()
    with JOBS_LOCK:
        for key in [k for k, j in JOBS.items() if j.finished_at and now - j.finished_at > JOB_TTL]:
            drop_source(JOBS.pop(key))
        job = JOBS[job_id] = Job(job_id, name, source)
    return job


def drop_source(job):
    """Remove the uploaded source a job kept for Retry."""
    if job.keep:
        shutil.rmtree(job.keep, ignore_errors=True)
        job.keep = None


def detect_gpu():
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
                           capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW)
        return r.stdout.strip().splitlines()[0].replace("NVIDIA GeForce ", "")
    except (OSError, subprocess.SubprocessError, IndexError):
        return "unknown"


SCENE_FILTER = "scale=320:-2:flags=fast_bilinear,select='gte(scene,0)',metadata=print:key=lavfi.scene_score:file=-"
# Deliberately strict. Measured on real gameplay: at lone motion spikes (scores up to 0.20) RIFE's
# frame is far closer to the truth than a held frame (SSIM 0.90 against 0.71), so only a change that
# cannot be motion is treated as a cut. A cut between two similar-looking shots stays with RIFE.
CUT_SCORE = 0.28   # a new shot changes at least this much of the picture...
CUT_RATIO = 2.5    # ...and stands out this far from the frames around it (fast motion does not)


def scene_cuts(log_path, frames):
    """Indexes of the frames that start a new shot, from the scores the extract step printed."""
    try:
        scores = [float(v) for v in re.findall(r"lavfi\.scene_score=([0-9.]+)", Path(log_path).read_text(errors="replace"))]
    except (OSError, ValueError):
        return []
    if len(scores) == frames - 1:
        scores.insert(0, 0.0)  # the first frame has nothing before it
    if len(scores) != frames:
        log.warning("scene scores: %d for %d frames, cuts are not handled", len(scores), frames)
        return []
    cuts = []
    for i in range(1, frames):
        around = max(scores[i - 1], scores[i + 1] if i + 1 < frames else 0.0)
        if scores[i] >= CUT_SCORE and scores[i] >= CUT_RATIO * around:
            cuts.append(i)
    return cuts


def hold_across_cuts(dout, cuts, step, ext=".jpg"):
    """RIFE blends the two frames around a cut into a ghost. Put the last frame of the old shot
    there instead, which is exactly what the source showed for that time."""
    first = 0 if (dout / f"{0:08d}{ext}").exists() else 1  # RIFE numbers its frames from 1
    for cut in cuts:
        last = (cut - 1) * step
        for k in range(last + 1, cut * step):
            target = dout / f"{k + first:08d}{ext}"
            if target.exists():
                shutil.copyfile(dout / f"{last + first:08d}{ext}", target)


# The frames handed to RIFE. PNG is lossless and is what a normal clip gets; it costs about 0.8 byte
# per pixel (measured: 476 MB for 300 frames of 1080x1920), so a long clip would fill the disk. Past
# the budget the frames are written as top-quality JPEG instead (11x smaller, ~4 dB lower on kept frames).
PNG_BYTES_PER_PIXEL = 0.8
LOSSLESS_BUDGET = int(os.environ.get("RAWFRAME_LOSSLESS_MB") or 6144) * 1024 * 1024  # 0 = always JPEG (tests)


def source_frames(info, folder):
    """(extension, ffmpeg options) for the extracted frames: lossless while they fit comfortably."""
    count = info["frames"] or int(round(info["duration"] * info["fps"]))
    need = count * info["width"] * info["height"] * PNG_BYTES_PER_PIXEL
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        free = 0
    if 0 < need <= LOSSLESS_BUDGET and need * 3 <= free:  # x3: RIFE's frames and the output land there too
        return ".png", ["-compression_level", "1"]
    return ".jpg", ["-q:v", "1"]


def count_frames(folder, ext):
    with os.scandir(folder) as it:
        return sum(1 for e in it if e.name.endswith(ext))


def ffmpeg_frame(log_path):
    """Last 'frame=' value ffmpeg wrote to its stats line."""
    try:
        with open(log_path, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 4096))
            hits = re.findall(rb"frame=\s*(\d+)", f.read())
        return int(hits[-1]) if hits else 0
    except OSError:
        return 0


def check_cancel(job):
    if STOP.is_set():
        raise EnhanceError("CANCELLED", "The local render server is closing.", 503)
    if job.cancel.is_set():
        raise EnhanceError("CANCELLED", "Cancelled.", 503)


def run_stage(job, stage, cmd, total, measure, log_path, frames_dir=None):
    """Run one step of the chain, publishing coarse progress while it runs.

    A step that exits with an error is run once more; frames_dir is emptied first so the
    progress count starts over.
    """
    argv = [str(c) for c in cmd]
    log.info("[%s] %s: %s", job.id, stage, subprocess.list2cmdline(argv))
    for attempt in (1, 2):
        check_cancel(job)
        job.update(stage, None, "starting" if attempt == 1 else "retrying")
        with open(log_path, "wb") as out:
            proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out,
                                    stderr=subprocess.STDOUT, creationflags=NO_WINDOW, close_fds=False)
            attach_proc(proc)
            seen, moved = -1, time.time()
            try:
                while proc.poll() is None:
                    try:
                        proc.wait(timeout=0.3)
                    except subprocess.TimeoutExpired:
                        pass
                    check_cancel(job)
                    if total > 0:
                        count = measure()
                        done = min(count, total)
                        job.update(stage, min(99, done * 100 // total), f"frame {done}/{total}")
                        if count != seen:
                            seen, moved = count, time.time()
                        elif time.time() - moved > STALL:
                            # a tool that stopped moving would hold the one render slot for ever
                            raise EnhanceError("ENHANCE_FAILED", f"{stage} step stopped making progress.")
                    elif time.time() - moved > STALL:
                        raise EnhanceError("ENHANCE_FAILED", f"{stage} step timed out after {STALL}s.")
            finally:
                if proc.poll() is None:  # cancelled or failed above: never leave the tool running
                    proc.kill()
                    proc.wait()
        if proc.returncode == 0:
            break
        tail = Path(log_path).read_text(errors="replace")[-600:].strip()
        log.error("[%s] %s failed (exit %s, attempt %d): %s", job.id, stage, proc.returncode, attempt, tail)
        if attempt == 2:
            reason = tail.splitlines()[-1][:200] if tail else "no output"
            raise EnhanceError("ENHANCE_FAILED", f"{stage} step failed (exit {proc.returncode}): {reason}")
        if frames_dir:
            for frame in frames_dir.iterdir():
                frame.unlink()
    job.update(stage, 100, f"frame {total}/{total}")


def list_models():
    """Model folders that can render to an exact frame count (the rife-v4 family), best first."""
    try:
        curated = [name for name in PREFERRED_MODELS if (RIFE_DIR / name).is_dir()]
        if curated:
            return curated
        names = sorted((p.name for p in RIFE_DIR.glob("rife-v4*") if p.is_dir()), reverse=True)
    except OSError:
        names = []
    return names or [DEFAULT_MODEL]


def rife_threads():
    """Balanced load:proc:save threads for rife-ncnn-vulkan based on available CPU cores."""
    io = min(4, max(2, (os.cpu_count() or 6) // 3))
    return f"{io}:2:{io}"


def options():
    """Everything a front end needs to offer the same choices as this engine, and the choices in force."""
    current, at = current_options()
    return {"fps": list(MODES), "models": list_models(), "default_model": DEFAULT_MODEL,
            "encoders": detect_encoders(), "default_encoder": OPTION_DEFAULTS["encoder"],
            "cq": {"min": MIN_CQ, "max": MAX_CQ, "default": DEFAULT_CQ},
            "coremedia": {"values": [0, 1], "default": 0},
            "enhance": {"values": [0, 1], "default": 0},
            "upscale": {"values": [0, 2], "default": 0, "available": trt_pipe.find_upscale_model() is not None},
            "looks": list(LOOKS),
            "backend": active_backend(),
            "presets": PRESETS,
            "current": current, "updated": at}


# The one set of options the app's window and the extension's popup both show and change.
OPTIONS_LOCK = threading.Lock()
OPTION_DEFAULTS = {"fps": "120", "model": DEFAULT_MODEL, "encoder": "h264_nvenc", "cq": DEFAULT_CQ,
                   "coremedia": 0, "enhance": 0, "upscale": 0, "look": "none"}
OPTIONS = dict(OPTION_DEFAULTS)
OPTIONS_AT = 0  # when they were last changed, ms since 1970; the newer side wins when two disagree


JOB_ID = r"[A-Za-z0-9_-]{1,64}"  # a job's id; the extension's own ids are a subset (no "_")
ERROR_CODES = ("BAD_REQUEST", "CANCELLED", "ENHANCE_FAILED", "FORBIDDEN", "INVALID_VIDEO", "METHOD_NOT_ALLOWED",
               "NO_SPACE", "NOT_FOUND", "NOT_READY", "UNKNOWN_JOB", "VERIFY_FAILED")  # every "error" / job code this engine answers with


def contract():
    """What the extension has to agree with (its side is extension/contract.js).
    tests/contract.test.mjs holds the two against each other."""
    return {"host": HOST, "port": DEFAULT_PORT, "version": VERSION, "origins": sorted(ALLOWED_ORIGINS),
            "fps": list(MODES), "encoders": list(ENCODERS), "cq": {"min": MIN_CQ, "max": MAX_CQ, "default": DEFAULT_CQ},
            "options": dict(OPTION_DEFAULTS), "stages": list(STAGES_KNOWN), "errors": list(ERROR_CODES), "job_id": JOB_ID}


def clean_options(raw, base):
    """base with every valid choice from raw laid over it; anything unknown is ignored."""
    out, models = dict(base), list_models()
    if str(raw.get("fps")) in ("120", "60", "patch"):
        out["fps"] = str(raw["fps"])
    if raw.get("model") in models:
        out["model"] = raw["model"]
    elif out["model"] not in models:
        out["model"] = DEFAULT_MODEL if DEFAULT_MODEL in models else models[0]
    if raw.get("encoder") in ENCODERS:
        out["encoder"] = raw["encoder"]
    cq = raw.get("cq")
    if isinstance(cq, int) and not isinstance(cq, bool) and MIN_CQ <= cq <= MAX_CQ:
        out["cq"] = cq
    core = raw.get("coremedia")
    if isinstance(core, bool):
        out["coremedia"] = int(core)
    elif core in (0, 1):
        out["coremedia"] = core
    elif str(core) in ("0", "1"):  # a front end may send the choice as a string, like fps
        out["coremedia"] = int(core)
    enh = raw.get("enhance")
    if isinstance(enh, bool):
        out["enhance"] = int(enh)
    elif enh in (0, 1):
        out["enhance"] = enh
    elif str(enh) in ("0", "1"):
        out["enhance"] = int(enh)
    up = raw.get("upscale")
    if isinstance(up, bool):
        out["upscale"] = 2 if up else 0
    elif up in (0, 2):
        out["upscale"] = up
    elif str(up) in ("0", "2"):
        out["upscale"] = int(up)
    if str(raw.get("look")) in LOOKS:
        out["look"] = str(raw["look"])
    return out


def load_options():
    """Read the saved options (settings.json) into OPTIONS."""
    global OPTIONS, OPTIONS_AT
    defaults = dict(OPTION_DEFAULTS)
    try:
        stored = json.loads(SETTINGS.read_text(encoding="utf-8"))
        saved_at = int(stored.get("updated") or SETTINGS.stat().st_mtime * 1000)
    except (OSError, ValueError, TypeError, AttributeError):
        stored, saved_at = {}, 0
    with OPTIONS_LOCK:
        OPTIONS = clean_options(stored if isinstance(stored, dict) else {}, defaults)
        OPTIONS_AT = saved_at
    return dict(OPTIONS)


def current_options():
    with OPTIONS_LOCK:
        return dict(OPTIONS), OPTIONS_AT


def set_options(changes, at=None):
    """Change the shared options and save them. Returns (options, when changed)."""
    global OPTIONS, OPTIONS_AT
    with OPTIONS_LOCK:
        new = clean_options(changes if isinstance(changes, dict) else {}, OPTIONS)
        if new != OPTIONS:
            OPTIONS = new
            now = int(time.time() * 1000)
            OPTIONS_AT = max(min(int(at), now) if at else now, OPTIONS_AT + 1)
            try:
                tmp = SETTINGS.with_name(SETTINGS.name + ".tmp")
                tmp.write_text(json.dumps({**OPTIONS, "updated": OPTIONS_AT}, indent=2), encoding="utf-8")
                os.replace(tmp, SETTINGS)
            except OSError:
                log.warning("could not save %s", SETTINGS)
        return dict(OPTIONS), OPTIONS_AT


def resolve_model(name):
    """A model name from the UI/URL is only honored when it names a real model folder.

    Only the rife-v4 family supports -n (custom output frame count); older models would
    reject it, so anything else silently falls back to the default model.
    """
    if name and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", name) and (RIFE_DIR / name).is_dir() \
            and name.startswith("rife-v4"):
        return RIFE_DIR / name
    return RIFE_DIR / DEFAULT_MODEL


# Ceiling on the output bitrate, in bits per pixel per frame. Constant quality alone lets NVENC
# H.264 spend ~100 Mbit/s on a 1080p120 render of a 5 Mbit/s clip: twice the file, the upload and
# the wait of the capped render, for detail TikTok's own re-encode throws away (measured on a 1080p
# game clip at CQ 16: 100 -> 49 Mbit/s, PSNR against the source 48.6 -> 46.9 dB). Quality below the
# ceiling is untouched. H.265 needs about half the bits of H.264 for the same picture.
BPP_CEILING = {"h264": 0.20, "hevc": 0.10, "av1": 0.08}


def codec_of(encoder, width=1920, height=1080):
    if width < 160 or height < 64 or encoder == "libx264":
        return "h264"
    if encoder.startswith("av1_"):
        return "av1"
    if encoder.startswith("hevc_"):
        return "hevc"
    return "h264"


def bitrate_ceiling(width, height, fps, codec="h264"):
    return max(4_000_000, int(width * height * fps * BPP_CEILING.get(codec, 0.20)))


def encoder_args(width, height, encoder="h264_nvenc", cq=DEFAULT_CQ, fps=60):
    codec = codec_of(encoder, width, height)
    top = bitrate_ceiling(width, height, fps, codec)
    # The encoder may run a little over -maxrate while its buffer drains (measured: 1.4 % over on a
    # busy 8 s clip), so it is told a rate just under the ceiling and given a one-second buffer.
    cap = ["-maxrate", str(int(top * 0.96)), "-bufsize", str(top)]
    # NVENC minimum is 145x49; tiny sources (or the software choice) go through libx264 instead.
    if width < 160 or height < 64 or encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "slow", "-crf", str(cq), *cap]
    if encoder.endswith("_amf"):
        return ["-c:v", encoder, "-quality", "quality", "-rc", "vbr_peak",
                "-qp_i", str(cq), "-qp_p", str(cq), *cap]
    if encoder.endswith("_qsv"):
        return ["-c:v", encoder, "-preset", "veryslow", "-global_quality", str(cq), *cap]
    # Ada/Turing+ NVENC mastering flags: 2-pass full-res VBR, 32-frame lookahead, B-frame
    # reference pyramid, and spatial+temporal AQ keep fast gameplay pans and dark textures clean.
    hq = ["-multipass", "fullres", "-rc-lookahead", "32", "-bf", "3", "-b_ref_mode", "middle",
          "-spatial-aq", "1", "-temporal-aq", "1", "-aq-strength", "8"]
    return ["-c:v", encoder, "-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", str(cq),
            "-b:v", "0", *cap, *hq]


# What every finished file says about its colours, whatever the source said: BT.709, limited range.
OUT_COLOUR = ["-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709",
              "-color_primaries", "bt709", "-color_trc", "bt709", "-movflags", "+faststart"]
OUT_STAMP = "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709"


def audio_args(info):
    """The source's sound goes through untouched when it is already AAC at 48 kHz; anything else
    is encoded once to clean AAC (256 kbit/s, 48 kHz)."""
    if info["audio_codec"] == "aac" and info["audio_rate"] == 48000:
        return ["-c:a", "copy"]
    return ["-c:a", "aac", "-b:a", "256k", "-ar", "48000"]


def enhance(src, dst, mode, job, work, model=None, encoder="h264_nvenc", cq=DEFAULT_CQ,
            enhance_clarity=False, upscale=False, look="none", force_vulkan=False):
    """Run the chain on src (read only) and write dst. Returns the verification facts."""
    src, dst, work = Path(src), Path(dst), Path(work)
    info = probe(src, timing=True)
    target = mode
    colour = info["colour"]
    even = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    sound = audio_args(info) if info["has_audio"] else []
    cuts = []
    backend_used = "encode"
    t_render_start = time.time()
    cas_filter = ",cas=strength=0.35" if enhance_clarity else ""
    look_filter = ",eq=brightness=0.015:contrast=1.06:saturation=1.10" if look == "tiktok" else ""
    nvdec = ["-hwaccel", "cuda"] if encoder.endswith("_nvenc") and info["width"] >= 160 else []
    model_name = resolve_model(model).name
    out_w_est = min(3840, info["width"] * 2) if upscale and max(info["width"], info["height"]) <= 1920 else info["width"]
    out_h_est = min(3840, info["height"] * 2) if upscale and max(info["width"], info["height"]) <= 1920 else info["height"]
    log.info("[%s] source %dx%d @ %.3f fps (r_frame_rate %s, avg %s%s), %d frames, audio=%s %s Hz -> %d fps (model=%s, enc=%s, enhance=%s, upscale=%s, look=%s)",
             job.id, info["width"], info["height"], info["fps"], info["rate"], info["avg_rate"],
             ", variable" if info["vfr"] else "", info["frames"], info["audio_codec"], info["audio_rate"], target,
             model_name, encoder, bool(enhance_clarity), bool(upscale), look)

    if info["fps"] >= target:
        # Already at or above the target rate: no interpolation, HQ re-encode only. Both streams come
        # from the one input, so their timing stays as it is; -r makes a variable rate constant.
        expected = info["duration"]
        vf = (f"{even}:in_color_matrix={colour['matrix']}:out_color_matrix=bt709:out_range=tv"
              f":flags=lanczos+accurate_rnd+full_chroma_int{look_filter}{cas_filter},{OUT_STAMP}")
        cmd = ["ffmpeg", "-y", *nvdec, "-i", src, "-map", "0:v:0", "-map", "0:a:0?", *sound,
               "-vf", vf, "-r", str(target), "-fps_mode", "cfr",
               *encoder_args(info["width"], info["height"], encoder, cq, target),
               *OUT_COLOUR, dst]
        run_stage(job, "encode", cmd, int(round(expected * target)),
                  lambda: ffmpeg_frame(work / "encode.log"), work / "encode.log")
    else:
        expected = info["frames"] / info["fps"]
        use_trt = (not force_vulkan) and trt_pipe.can_use_trt(model_name, info["fps"], target)
        trt_done = False
        if use_trt:
            try:
                trt_pipe.render_trt(
                    src=src, dst=dst, target_fps=target, info=info,
                    encoder_flags=encoder_args(out_w_est, out_h_est, encoder, cq, target),
                    out_colour=OUT_COLOUR, sound=sound, job=job, work=work,
                    model_name=model_name, enhance=bool(enhance_clarity),
                    upscale=bool(upscale), look=look,
                    check_cancel=check_cancel, attach_proc=attach_proc, stall_seconds=STALL,
                )
                backend_used = "trt"
                trt_done = True
            except EnhanceError as e:
                if e.code in ("CANCELLED", "NO_SPACE"):
                    raise
                log.warning("[%s] TRT path failed (%s); falling back to Vulkan RIFE", job.id, e)
                dst.unlink(missing_ok=True)
        if not trt_done:
            backend_used = "vulkan"
            # Disk-based Vulkan fallback: ensure enough scratch space before extracting frames
            est_bytes = max(MIN_FREE_BYTES, int(info["width"] * info["height"] * info["frames"] * 0.35))
            check_free_space(work, est_bytes)
            din, dout = work / "in", work / "out"
            din.mkdir(exist_ok=True)
            dout.mkdir(exist_ok=True)
            # A variable frame rate is made constant before anything else: RIFE doubles frames, not
            # time, so unevenly spaced frames would come out with their motion at the wrong speed.
            to_rgb = f"scale=in_color_matrix={colour['matrix']}:flags=accurate_rnd+full_chroma_int"
            ext, quality = source_frames(info, din)
            log.info("[%s] source frames as %s", job.id, "lossless PNG" if ext == ".png" else "JPEG q1 (long clip)")
            frames_img = ["-fps_mode", "passthrough", "-start_number", "0", *quality, din / f"%08d{ext}"]
            if info["vfr"]:
                extract = ["ffmpeg", "-y", *nvdec, "-i", src, "-filter_complex",
                           f"[0:v:0]fps={info['fps_text']},split[p][s];[p]{to_rgb}[png];[s]{SCENE_FILTER}[scene]",
                           "-map", "[png]", *frames_img, "-map", "[scene]", "-fps_mode", "passthrough", "-f", "null", "-"]
            else:
                extract = ["ffmpeg", "-y", *nvdec, "-i", src, "-map", "0:v:0", "-vf", to_rgb, *frames_img,
                           "-map", "0:v:0", "-vf", SCENE_FILTER, "-fps_mode", "passthrough", "-f", "null", "-"]
            run_stage(job, "extract", extract, info["frames"], lambda: count_frames(din, ext), work / "extract.log", din)
            frames = count_frames(din, ext)  # the real frame count; nb_frames can be missing or stale
            if frames < 2:
                raise EnhanceError("INVALID_VIDEO", "The video has fewer than two frames.", 400)
            n_out = max(2, int(round(frames * target / info["fps"])))
            expected = frames / info["fps"]

            rife_cmd = [RIFE, "-i", din, "-o", dout, "-m", resolve_model(model), "-n", str(n_out),
                        "-f", "%08d.jpg", "-j", rife_threads()]
            if max(info["width"], info["height"]) >= 2160:
                rife_cmd.append("-u")
            run_stage(job, "interpolate", rife_cmd,
                      n_out, lambda: count_frames(dout, ".jpg"), work / "interpolate.log", dout)
            got = count_frames(dout, ".jpg")
            if got < 2:
                raise EnhanceError("ENHANCE_FAILED", "RIFE produced no frames.")
            if n_out % frames == 0:
                cuts = scene_cuts(work / "extract.log", frames)
                hold_across_cuts(dout, cuts, n_out // frames)
                if cuts:
                    log.info("[%s] %d scene cut(s) kept sharp at source frames %s", job.id, len(cuts), cuts[:20])

            cmd = ["ffmpeg", "-y", "-framerate", str(target), "-i", dout / "%08d.jpg"]
            if info["has_audio"]:
                if abs(info["video_start"]) > 0.0005:
                    cmd += ["-itsoffset", f"{-info['video_start']:.6f}"]
                cmd += ["-i", src, "-map", "0:v", "-map", "1:a:0?", *sound]
            vf = (f"{even}:in_color_matrix=bt601:in_range=pc:out_color_matrix=bt709:out_range=tv"
                  f":flags=lanczos+accurate_rnd+full_chroma_int{look_filter}{cas_filter},{OUT_STAMP}")
            cmd += ["-vf", vf, *encoder_args(info["width"], info["height"], encoder, cq, target), *OUT_COLOUR, dst]
            run_stage(job, "encode", cmd, got, lambda: ffmpeg_frame(work / "encode.log"), work / "encode.log")

    elapsed = max(0.01, time.time() - t_render_start)
    out = probe(dst)
    # How far the sound sits from the picture (ms), before and after. Sound that starts after the
    # picture must start just as much after it; sound that started before the picture has that
    # lead-in cut (there is no picture for it), so both then start together.
    gap_in = (info["audio_start"] - info["video_start"]) * 1000 if info["has_audio"] else 0.0
    gap_out = (out["audio_start"] - out["video_start"]) * 1000 if out["has_audio"] else 0.0
    gap_want = max(0.0, gap_in)
    result = {
        "fps": out["rate"], "avg_fps": out["avg_rate"], "codec": out["codec"], "pix_fmt": out["pix_fmt"],
        "width": out["width"], "height": out["height"], "frames": out["frames"],
        "duration": round(out["duration"], 3), "source_duration": round(expected, 3),
        "audio": out["has_audio"], "audio_codec": out["audio_codec"], "audio_rate": out["audio_rate"],
        "audio_copied": bool(sound) and sound[1] == "copy",
        "av_offset_ms": round(gap_out, 1), "expected_av_offset_ms": round(gap_want, 1),
        "source_av_offset_ms": round(gap_in, 1),
        "size": dst.stat().st_size, "bit_rate": out["bit_rate"],
        "colour": out["tags"]["space"], "colour_range": out["tags"]["range"],
        "vfr_source": info["vfr"], "cuts": len(cuts),
        "backend": backend_used, "enhance": bool(enhance_clarity),
        "upscale": 2 if upscale else 0, "look": look,
        "elapsed_s": round(elapsed, 2), "render_fps": round(out["frames"] / elapsed, 1),
    }
    log.info("[%s] output %s", job.id, json.dumps(result))
    want_codec = codec_of(encoder, info["width"], info["height"])
    if out["rate"] != f"{target}/1" or out["avg_rate"] != f"{target}/1" or out["codec"] != want_codec \
            or out["pix_fmt"] != "yuv420p":
        raise EnhanceError("ENHANCE_FAILED",
                           f"Output check failed: {out['rate']} fps (avg {out['avg_rate']}), {out['codec']}, {out['pix_fmt']}.")
    if out["tags"]["space"] != "bt709" or out["tags"]["range"] != "tv":
        raise EnhanceError("ENHANCE_FAILED",
                           f"Output check failed: colour {out['tags']['space']}, range {out['tags']['range']}.")
    if info["has_audio"] and not out["has_audio"]:
        raise EnhanceError("ENHANCE_FAILED", "Output check failed: the sound is missing.")
    if abs(gap_out - gap_want) > 45:  # more than two AAC frames apart: the sound would be visibly off
        raise EnhanceError("ENHANCE_FAILED",
                           f"Output check failed: sound moved by {gap_out - gap_want:.0f} ms against the picture.")
    if abs(out["duration"] - expected) > max(0.25, expected * 0.03):
        log.warning("[%s] duration drift: output %.3fs vs source %.3fs", job.id, out["duration"], expected)
    return result


def verify_final(path, expect=None):
    """The check after the patch, on the very file that is kept: the header carries the patch and
    the file still opens and decodes. expect (the facts measured before the patch) must still hold.
    Raises EnhanceError; returns what was measured."""
    value = tkhd_value(path)
    if value != 1:
        raise EnhanceError("VERIFY_FAILED", "The RawFrame patch is not in the finished file.")
    info = probe(path)  # raises when ffprobe cannot read it
    try:
        played = subprocess.run(
            ["ffmpeg", "-v", "error", "-xerror", "-i", str(path), "-map", "0:v:0", "-frames:v", "48", "-f", "null", "-"],
            capture_output=True, text=True, timeout=180, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as e:
        raise EnhanceError("VERIFY_FAILED", f"The finished file could not be played back: {e}") from None
    if played.returncode != 0:
        raise EnhanceError("VERIFY_FAILED",
                           "The finished file does not decode: " + (played.stderr.strip()[-200:] or "no detail"))
    if expect and (info["rate"] != expect["fps"] or info["frames"] != expect["frames"]
                   or info["codec"] != expect["codec"]):
        raise EnhanceError("VERIFY_FAILED", "The finished file changed after the patch.")
    return {"patched": True, "playable": True, "fps": info["rate"], "frames": info["frames"]}


# ---- jobs ---------------------------------------------------------------------------------
SHOW = threading.Event()  # set by POST /show: the app's window comes back from the tray
HAS_WINDOW = False  # True while the desktop app (not the bare console engine) runs this module


def output_path(stem, label, suffix=".mp4"):
    """A free name in the output folder: <stem>_<label>.mp4, then "(2)", "(3)"..."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    target, counter = OUTPUT_DIR / f"{stem}_{label}{suffix}", 2
    while target.exists():
        target = OUTPUT_DIR / f"{stem}_{label} ({counter}){suffix}"
        counter += 1
    return target


def clean_name(name):
    """A plain file name out of whatever the caller sent."""
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", str(name or "")).strip(" .")[:120]
    return name or "video.mp4"


def submit(src, name, spec, source="app", keep=None, job_id=None):
    """Queue one video and return its Job at once. spec: fps ("120", "60" or "patch"), model,
    encoder, cq. The render belongs to the app from here on: nothing a caller does afterwards
    (closing its tab, losing its connection) stops it. keep: temp folder holding src, if any."""
    job = new_job(job_id or uuid.uuid4().hex, clean_name(name), source)
    job.spec = {"src": str(src), "fps": str(spec["fps"]), "model": spec.get("model"),
                "encoder": spec.get("encoder") or "h264_nvenc", "cq": spec.get("cq", DEFAULT_CQ),
                "coremedia": int(spec.get("coremedia") or 0),
                "enhance": int(spec.get("enhance") or 0),
                "upscale": int(spec.get("upscale") or 0),
                "look": str(spec.get("look") or "none")}
    job.keep = keep
    job.update("queued", None, "waiting" if job.spec["fps"] == "patch" else "waiting for the GPU")
    with QUEUE_LOCK:
        QUEUE_ORDER.append(job.id)
    TASK_QUEUE.put((lambda: run_job(job), threading.Event()))
    return job


def _apply_coremedia(job, target, enabled):
    """Apply Apple CoreMedia handler names when enabled; count tracks that carry them."""
    if not enabled:
        return 0
    renamed = patch_coremedia(target)
    present = sum(1 for k, v in coremedia_names(target).items() if CORE_MEDIA.get(k) == v.encode("latin1"))
    if not renamed and not present:
        log.warning("[%s] CoreMedia names not applied (no video/audio handler found)", job.id)
    return max(renamed, present)


def run_job(job):
    """One job on the render worker, from the source to the checked file in the output folder."""
    spec, src, work, target = job.spec, Path(job.spec["src"]), None, None
    with QUEUE_LOCK:
        if job.id in QUEUE_ORDER:
            QUEUE_ORDER.remove(job.id)
    started = time.time()
    try:
        check_cancel(job)
        if not src.is_file():
            raise EnhanceError("INVALID_VIDEO", "The source video is no longer there.", 400)
        stem = Path(job.name).stem or "video"
        if spec["fps"] == "patch":
            # No render: copy the file and apply only the track-header patch.
            src_expect = None
            try:
                p = probe(src)
                src_expect = {"fps": p["rate"], "frames": p["frames"], "codec": p["codec"]}
            except EnhanceError:
                pass
            job.update("patch", 10, "copying")
            suffix = Path(job.name).suffix.lower()
            target = output_path(stem, "patched", suffix if suffix in CLIP_TYPES else ".mp4")
            check_free_space(OUTPUT_DIR, src.stat().st_size + 64 * 1024 * 1024)
            shutil.copyfile(src, target)
            if not patch_tkhd(target):
                raise EnhanceError("INVALID_VIDEO", "Not an MP4/MOV with a video track; nothing to patch.", 400)
            # The proof: the copy is the source with the patch's four bytes and nothing else.
            # (Before the handler names, which are a change of their own.)
            job.update("patch", 35, "comparing with the source")
            wrong = patch_fault(src, target)
            if wrong:
                raise EnhanceError("VERIFY_FAILED", f"The patched copy is not the source plus the patch: {wrong}.")
            job.update("patch", 60, "checking the patched file")
            renamed = _apply_coremedia(job, target, bool(spec.get("coremedia")))
            # Keep Patch mode's 5-key result contract intact for existing tests
            job.result = {**verify_final(target, src_expect), "coremedia": renamed}
        else:
            work = Path(tempfile.mkdtemp(prefix="rawframe_"))
            check_free_space(OUTPUT_DIR, MIN_FREE_BYTES)
            out = work / "output.mp4"
            result = enhance(src, out, int(spec["fps"]), job, work, model=spec["model"],
                             encoder=spec["encoder"], cq=spec["cq"],
                             enhance_clarity=bool(spec.get("enhance")),
                             upscale=bool(spec.get("upscale")),
                             look=str(spec.get("look") or "none"))
            check_cancel(job)
            job.update("verify", 10, "applying the RawFrame patch")
            target = output_path(stem, f"{spec['fps']}fps")
            shutil.move(out, target)
            # The patch is the last thing written to the file; everything after it only reads.
            size = target.stat().st_size
            if not patch_tkhd(target):
                raise EnhanceError("VERIFY_FAILED", "The RawFrame patch could not be applied to the render.")
            if target.stat().st_size != size:  # four bytes written in place: the size cannot change
                raise EnhanceError("VERIFY_FAILED", "The patch changed the size of the render.")
            renamed = _apply_coremedia(job, target, bool(spec.get("coremedia")))
            job.update("verify", 50, "checking the finished file")
            job.result = {**result, **verify_final(target, result), "coremedia": renamed}
        job.output = target
        log.info("[%s] %s -> %s (%s, %.1fs)", job.id, job.name, target, json.dumps(job.result), time.time() - started)
        job.update("done", 100, str(target))
    except EnhanceError as e:
        if target:
            target.unlink(missing_ok=True)
        log.error("[%s] %s FAILED %s: %s", job.id, job.name, e.code, e)
        job.code = e.code
        job.update("error", job.percent, str(e))
    except Exception:
        if target:
            target.unlink(missing_ok=True)
        log.exception("[%s] %s FAILED unexpectedly", job.id, job.name)
        job.code = "ENHANCE_FAILED"
        job.update("error", job.percent, "Unexpected error; see rawframe.log.")
    finally:
        if work:
            shutil.rmtree(work, ignore_errors=True)


def cancel_job(job):
    """Stop one job: a waiting one is dropped, a running one has its current step killed."""
    if job.stage in ("done", "error"):
        return
    job.cancel.set()
    with QUEUE_LOCK:
        waiting = job.id in QUEUE_ORDER
        if waiting:
            QUEUE_ORDER.remove(job.id)
    if waiting:
        job.code = "CANCELLED"
        job.update("error", None, "Cancelled.")


def retry_job(job):
    """Run a failed or cancelled job again from its source. Returns the new Job, or None when the
    source is gone."""
    if not job.spec or job.stage != "error" or not Path(job.spec["src"]).is_file():
        return None
    keep, job.keep = job.keep, None  # the source folder now belongs to the new job
    return submit(job.spec["src"], job.name, job.spec, job.source, keep)


def find_job(job_id):
    with JOBS_LOCK:
        return JOBS.get(job_id)


def snapshot():
    """The jobs the engine knows right now, oldest first: waiting, rendering and finished ones until
    they age out. The list is the caller's own; the jobs in it are the engine's and go on changing."""
    with JOBS_LOCK:
        return list(JOBS.values())


def pending():
    """How many videos the render worker has not finished with, the one on the GPU included.
    0 means stopping the engine now interrupts nothing."""
    return TASK_QUEUE.unfinished_tasks


def drop_all_sources():
    for job in snapshot():
        drop_source(job)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "rawframe"
    timeout = SOCKET_TIMEOUT
    unread = 0  # Content-Length bytes of the request body not yet consumed

    def log_message(self, format, *args):
        log.info("%s %s", self.address_string(), format % args)

    def log_request(self, code="-", size="-"):
        if not (self.command == "GET" and str(code) == "200"):  # keep the 2-per-second progress polls out of the log
            super().log_request(code, size)

    # -- helpers ---------------------------------------------------------
    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Expose-Headers", "X-Output-Fps, X-Job-Id, X-Scene-Cuts")

    def send_json(self, status, payload, allow=None):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if allow:
            self.send_header("Allow", allow)
        self.cors()
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        # The base class answers malformed requests and unknown methods here; keep them JSON + CORS.
        self.close_connection = True
        if code == 501:
            self.send_json(405, {"error": "METHOD_NOT_ALLOWED", "detail": message or ""}, "GET, POST, OPTIONS")
        else:
            self.send_json(code, {"error": "BAD_REQUEST", "detail": message or ""})

    def swallow(self):
        """Read the rest of a sized upload nobody wants, or the client sees a reset instead of the answer."""
        while self.unread > 0:
            chunk = self.rfile.read(min(CHUNK, self.unread))
            if not chunk:
                break
            self.unread -= len(chunk)
        self.close_connection = True

    def refuse(self, status, code, message, allow=None):
        self.swallow()
        self.send_json(status, {"error": code, "detail": message}, allow)

    def allowed(self):
        """Loopback callers only: reject foreign Host names and web origins."""
        origin = self.headers.get("Origin")
        if self.headers.get("Host", "").lower() not in ALLOWED_HOSTS or (
                origin and origin not in ALLOWED_ORIGINS and not origin.startswith("chrome-extension://")):
            log.warning("refused %s: host=%s origin=%s", self.path.split("?")[0], self.headers.get("Host"), origin)
            self.close_connection = True
            self.send_json(403, {"error": "FORBIDDEN", "detail": "Caller not allowed."})
            return False
        return True

    def own(self):
        """Routes that show what is on this PC: for the extension itself, never for a web page.

        They are POST only: a browser names the caller (Origin) on every POST, but not on a plain GET.
        No Origin and no Sec-Fetch-Site at all is a program on this PC, not a browser."""
        origin = self.headers.get("Origin")
        if origin.startswith("chrome-extension://") if origin else self.headers.get("Sec-Fetch-Site") is None:
            return True
        log.warning("refused %s: origin=%s sec-fetch-site=%s", self.path.split("?")[0], origin, self.headers.get("Sec-Fetch-Site"))
        self.refuse(403, "FORBIDDEN", "Only the RawFrame extension may ask for this.")
        return False

    def body(self, length, chunked):
        """Yield the request body: sized, chunked, or (neither) until the client stops sending."""
        read = self.rfile.read
        if chunked:
            while True:
                try:
                    size = int(self.rfile.readline(64).split(b";")[0].strip(), 16)
                except ValueError:
                    raise EnhanceError("BAD_REQUEST", "Malformed chunked upload.", 400) from None
                if size == 0:
                    while self.rfile.readline(1024).strip():  # trailers
                        pass
                    return
                while size:
                    chunk = read(min(CHUNK, size))
                    if not chunk:
                        raise EnhanceError("BAD_REQUEST", "Upload ended early.", 400)
                    size -= len(chunk)
                    yield chunk
                self.rfile.readline(8)  # CRLF after the chunk
        elif length is None:
            while chunk := read(CHUNK):
                yield chunk
        else:
            while self.unread:
                chunk = read(min(CHUNK, self.unread))
                if not chunk:
                    raise EnhanceError("BAD_REQUEST", "Upload ended early.", 400)
                self.unread -= len(chunk)
                yield chunk

    def receive(self, target, job, length, chunked):
        """Stream the request body to a file without holding it in memory; returns the byte count."""
        got = 0
        self.connection.settimeout(UPLOAD_IDLE)
        try:
            with open(target, "wb") as f:
                for chunk in self.body(length, chunked):
                    f.write(chunk)
                    got += len(chunk)
                    job.update("upload", got * 100 // length if length else None, f"{got >> 20} MB received")
        except TimeoutError:
            raise EnhanceError("BAD_REQUEST", "Upload stalled.", 400) from None
        finally:
            self.connection.settimeout(SOCKET_TIMEOUT)
        if got == 0:
            raise EnhanceError("BAD_REQUEST", "Send the video as the request body.", 400)
        return got

    def folder(self, url, length):
        """The output folder, for the extension's Upload button: list it, send one clip, open it in Explorer."""
        if not self.own():
            return
        if length:
            return self.refuse(400, "BAD_REQUEST", "No body expected.")
        if url.path == "/clips":
            return self.send_json(200, {"folder": str(OUTPUT_DIR), "clips": list_clips()})
        if url.path == "/open-folder":
            OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
            os.startfile(OUTPUT_DIR)
            return self.send_json(200, {"ok": True, "folder": str(OUTPUT_DIR)})
        path = clip_path((parse_qs(url.query).get("name") or [""])[0])
        if not path:
            return self.send_json(404, {"error": "NOT_FOUND", "detail": "No such clip in the RawFrame folder."})
        self.send_file(path)

    def send_file(self, path, headers=()):
        try:
            with open(path, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(os.fstat(f.fileno()).st_size))
                self.send_header("Cache-Control", "no-store")
                for name, value in headers:
                    self.send_header(name, value)
                self.cors()
                self.end_headers()
                shutil.copyfileobj(f, self.wfile, CHUNK)
        except ConnectionError:
            self.close_connection = True  # the caller went away; the file stays in the folder

    def render_options(self, query):
        """The render options of a request: what it names, the shared options for the rest.
        Returns the spec, or None after answering 400."""
        current, _ = current_options()
        fps = (query.get("fps") or query.get("mode") or [current["fps"]])[0]
        if fps not in ("120", "60", "patch"):
            return self.refuse(400, "BAD_REQUEST", "fps must be 120, 60 or patch.")
        encoder = (query.get("encoder") or [current["encoder"]])[0]
        if encoder not in ENCODERS:
            return self.refuse(400, "BAD_REQUEST", "encoder must be one of: " + ", ".join(ENCODERS))
        try:
            cq = int((query.get("cq") or [current["cq"]])[0])
        except ValueError:
            return self.refuse(400, "BAD_REQUEST", "cq must be a whole number.")
        if not MIN_CQ <= cq <= MAX_CQ:
            return self.refuse(400, "BAD_REQUEST", f"cq must be between {MIN_CQ} and {MAX_CQ}.")
        coremedia = (query.get("coremedia") or [str(current.get("coremedia", 0))])[0]
        if coremedia not in ("0", "1"):
            return self.refuse(400, "BAD_REQUEST", "coremedia must be 0 or 1.")
        enhance_flag = (query.get("enhance") or [str(current.get("enhance", 0))])[0]
        if enhance_flag not in ("0", "1"):
            return self.refuse(400, "BAD_REQUEST", "enhance must be 0 or 1.")
        upscale_flag = (query.get("upscale") or [str(current.get("upscale", 0))])[0]
        if upscale_flag not in ("0", "2"):
            return self.refuse(400, "BAD_REQUEST", "upscale must be 0 or 2.")
        look = (query.get("look") or [str(current.get("look", "none"))])[0]
        if look not in LOOKS:
            return self.refuse(400, "BAD_REQUEST", "look must be none or tiktok.")
        return {"fps": fps, "model": (query.get("model") or [current["model"]])[0] or None, "encoder": encoder,
                "cq": cq, "coremedia": int(coremedia), "enhance": int(enhance_flag),
                "upscale": int(upscale_flag), "look": look}

    def take_job(self, query, length, chunked, name, job_id=None):
        """Receive the request body as a new job's source and queue it. Returns the Job, or None after
        answering with the error."""
        spec = self.render_options(query)
        if spec is None:
            return None
        if length == 0:
            return self.refuse(400, "BAD_REQUEST", "Send the video as the request body.")
        keep = Path(tempfile.mkdtemp(prefix="rawframe_src_"))
        name = clean_name(name)
        receiving = Job("upload", name, "extension")
        try:
            check_free_space(keep, (length or 0) + 128 * 1024 * 1024)
            src = keep / ("source" + (Path(name).suffix.lower() or ".mp4"))
            received = self.receive(src, receiving, length, chunked)
        except EnhanceError as e:
            shutil.rmtree(keep, ignore_errors=True)
            log.error("upload of %s FAILED %s: %s", name, e.code, e)
            return self.refuse(e.status, e.code, str(e))
        except (ConnectionError, OSError) as e:
            shutil.rmtree(keep, ignore_errors=True)
            self.close_connection = True
            log.warning("upload of %s stopped: %s", name, e)
            return None
        job = submit(src, name, spec, "extension", keep, job_id)
        log.info("[%s] received %s, %d bytes, %s", job.id, name, received, json.dumps(spec))
        return job

    JOB_PATH = re.compile(r"/jobs/(" + JOB_ID + r")(/file|/cancel)?")

    # -- routes ----------------------------------------------------------
    def do_OPTIONS(self):
        if not self.allowed():
            return
        self.send_response(204)
        self.cors()
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Max-Age", "600")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if not self.allowed():
            return
        url = urlparse(self.path)
        found = self.JOB_PATH.fullmatch(url.path)
        if url.path == "/status":
            with QUEUE_LOCK:
                waiting = len(QUEUE_ORDER)
            self.send_json(200, {"ok": True, "app": "RawFrame", "busy": GPU_LOCK.locked(), "gpu": GPU_NAME,
                                 "backend": active_backend(), "encoders": detect_encoders(),
                                 "version": VERSION, "queue": waiting})
        elif url.path == "/options":
            self.send_json(200, options())
        elif found and found.group(2) != "/cancel":
            job = find_job(found.group(1))
            if not job:
                self.send_json(404, {"error": "UNKNOWN_JOB", "detail": "Unknown job id."})
            elif not found.group(2):
                self.send_json(200, job.public())
            elif job.stage != "done" or not job.output or not job.output.is_file():
                self.send_json(409, {"error": "NOT_READY", "detail": "The job has no finished file."})
            else:
                self.send_file(job.output, (("X-Job-Id", job.id),
                                            ("X-CoreMedia", str((job.result or {}).get("coremedia", 0)))))
        elif url.path == "/progress":
            job = find_job((parse_qs(url.query).get("id") or [""])[0])
            if job:
                position, total = queue_position(job.id)
                self.send_json(200, {"stage": job.stage, "percent": job.percent, "detail": job.detail,
                                     "queue_position": position, "queue_total": total})
            else:
                self.send_json(404, {"error": "UNKNOWN_JOB", "detail": "Unknown job id."})
        elif url.path in ("/enhance", "/jobs", "/clips", "/clip", "/open-folder", "/show") or found:
            self.refuse(405, "METHOD_NOT_ALLOWED", f"Use POST for {url.path}.", "POST, OPTIONS")
        else:
            self.send_json(404, {"error": "NOT_FOUND", "detail": "Not found."})

    def do_POST(self):
        if not self.allowed():
            return
        chunked = "chunked" in self.headers.get("Transfer-Encoding", "").lower()
        sized = self.headers.get("Content-Length")
        try:
            length = None if chunked or sized is None else max(0, int(sized))
        except ValueError:
            return self.refuse(400, "BAD_REQUEST", "Content-Length is not a number.")
        self.unread = length or 0
        if length is None:
            self.close_connection = True  # an unsized body cannot be skipped to reach a next request
        url = urlparse(self.path)
        query = parse_qs(url.query)
        found = self.JOB_PATH.fullmatch(url.path)
        if url.path in ("/status", "/progress"):
            return self.refuse(405, "METHOD_NOT_ALLOWED", f"Use GET for {url.path}.", "GET, OPTIONS")
        if url.path in ("/clips", "/clip", "/open-folder"):
            return self.folder(url, length)
        if url.path == "/options":
            return self.change_options(length)
        if url.path == "/show":
            # a second start of the app asks the running one to show itself; never a browser
            if self.headers.get("Origin") or self.headers.get("Sec-Fetch-Site") is not None:
                return self.refuse(403, "FORBIDDEN", "Only a program on this PC may ask for this.")
            if HAS_WINDOW:
                SHOW.set()
            return self.send_json(200, {"ok": True, "window": HAS_WINDOW})
        if found and found.group(2) == "/cancel":
            job = find_job(found.group(1))
            if not job:
                return self.refuse(404, "UNKNOWN_JOB", "Unknown job id.")
            cancel_job(job)
            return self.send_json(200, job.public())
        if url.path == "/jobs":
            # The caller may name the job itself, so a request whose answer got lost can be asked
            # about (GET /jobs/<id>) instead of being sent a second time.
            job_id = (query.get("id") or [""])[0] or None
            if job_id and not re.fullmatch(JOB_ID, job_id):
                return self.refuse(400, "BAD_REQUEST", "id must be 1-64 characters of A-Z a-z 0-9 _ -.")
            known = find_job(job_id) if job_id else None
            if known:  # already here: the first request arrived, only its answer was lost
                self.swallow()
                return self.send_json(200, {"id": known.id, "name": known.name, "known": True})
            job = self.take_job(query, length, chunked, (query.get("name") or ["video.mp4"])[0], job_id)
            if job:
                self.send_json(201, {"id": job.id, "name": job.name})
            return None
        if url.path != "/enhance":
            return self.refuse(404, "NOT_FOUND", "Not found.")

        # The older form: one request that waits for its render. It is a job like any other, so the
        # render goes on (and the file is kept) when the caller goes away before the answer.
        job_id = (query.get("id") or [""])[0] or uuid.uuid4().hex
        if not re.fullmatch(JOB_ID, job_id):
            return self.refuse(400, "BAD_REQUEST", "id must be 1-64 characters of A-Z a-z 0-9 _ -.")
        if (query.get("mode") or ["120"])[0] not in {str(m) for m in MODES}:
            return self.refuse(400, "BAD_REQUEST", "mode must be 120 or 60.")
        if "mode" not in query:
            query["mode"] = ["120"]
        job = self.take_job(query, length, chunked, (query.get("name") or ["video.mp4"])[0], job_id)
        if not job:
            return None
        deadline = time.time() + SOCKET_TIMEOUT
        while job.stage not in ("done", "error"):
            if time.time() > deadline:
                return self.refuse(503, "ENHANCE_FAILED", "The render took too long; ask /jobs for it later.")
            time.sleep(0.3)
        if job.stage == "error":
            cancelled = job.cancel.is_set() or STOP.is_set()
            return self.refuse(503 if cancelled else 500, "CANCELLED" if cancelled else "ENHANCE_FAILED", job.error)
        self.send_file(job.output, (("X-Output-Fps", job.spec["fps"]), ("X-Job-Id", job.id),
                                    ("X-Scene-Cuts", str((job.result or {}).get("cuts", 0))),
                                    ("X-CoreMedia", str((job.result or {}).get("coremedia", 0)))))

    def change_options(self, length):
        """POST /options: the extension's popup changed an option."""
        if not self.own():
            return None
        if not length or length > 4096:
            return self.refuse(400, "BAD_REQUEST", "Send the options as a small JSON body.")
        try:
            raw = json.loads(self.rfile.read(length))
            self.unread = 0
            if not isinstance(raw, dict):
                raise ValueError
        except (ValueError, OSError):
            return self.refuse(400, "BAD_REQUEST", "The body is not a JSON object.")
        at = raw.get("at")
        set_options(raw, at if isinstance(at, int) and not isinstance(at, bool) and at > 0 else None)
        return self.send_json(200, options())


class Server(ThreadingHTTPServer):
    allow_reuse_address = False  # on Windows SO_REUSEADDR would bind on top of another program's listener
    daemon_threads = True

    def server_bind(self):
        if os.name == "nt" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        super().server_bind()

    def handle_error(self, request, client_address):
        # A request that blows up is logged; the server keeps serving.
        log.exception("request from %s failed", client_address)


def port_owner():
    """None when the port is free, "self" when this server already answers on it, else "other"."""
    with socket.socket() as s:
        s.settimeout(1)
        if s.connect_ex((HOST, PORT)) != 0:
            return None
    try:
        conn = http.client.HTTPConnection(HOST, PORT, timeout=2)
        conn.request("GET", "/status")
        body = json.loads(conn.getresponse().read())
        return "self" if isinstance(body, dict) and body.get("app") == "RawFrame" else "other"
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        return "other"


def open_server():
    """Bind the server. Returns (server, None), or (None, reason) when it cannot start."""
    global GPU_NAME
    tools_setup.ensure_ffmpeg_on_path(HERE)
    if tools_setup.find_ffmpeg(HERE) == (None, None):
        return None, "ffmpeg/ffprobe not found in PATH or RawFrame tools folder"
    if not RIFE.exists():
        return None, f"rife not found at {RIFE}"
    owner = port_owner()
    if owner == "self":
        return None, f"the local render server is already running on port {PORT} - not starting a second one"
    if owner:
        return None, f"port {PORT} is taken by another program - not starting"
    try:
        server = Server((HOST, PORT), Handler)
    except OSError as e:
        return None, f"cannot listen on {HOST}:{PORT} ({e})"
    sweep_stale_temp()  # only now is the port ours, so the folders really are orphans
    threading.Thread(target=gpu_worker, daemon=True).start()
    load_options()
    GPU_NAME = detect_gpu()
    log.info("RawFrame local render engine on http://%s:%d (gpu: %s)", HOST, PORT, GPU_NAME)
    return server, None


def sweep_stale_temp(limit=JOB_TTL):
    """Delete temp folders a previous run left behind. JOBS only lives in memory, so a restart
    orphans every kept upload and work folder; they are only useful to a process that still knows
    the job. Anything touched within `limit` may belong to a render running on another port."""
    cutoff = time.time() - limit
    try:
        for p in Path(tempfile.gettempdir()).glob("rawframe_*"):
            try:
                if p.is_dir() and p.stat().st_mtime < cutoff:
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
    except OSError:
        pass


def setup_logging():
    handlers: list[logging.Handler] = [
        RotatingFileHandler(HERE / "rawframe.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    ]
    if sys.stderr is not None:  # absent under pythonw
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def main():
    ap = argparse.ArgumentParser(description="RawFrame local render engine")
    ap.add_argument("--file", help="enhance one file and exit instead of serving")
    ap.add_argument("--mode", type=int, choices=MODES, default=120)
    ap.add_argument("--out", help="output path for --file (default: <name>_<mode>fps.mp4 beside the source)")
    args = ap.parse_args()
    setup_logging()

    if args.file:
        if not RIFE.exists():
            log.error("rife not found at %s", RIFE)
            return 1
        src = Path(args.file).resolve()
        if not src.is_file():
            log.error("not found: %s", src)
            return 1
        dst = Path(args.out).resolve() if args.out else src.with_name(f"{src.stem}_{args.mode}fps.mp4")
        if dst == src:
            log.error("output would overwrite the source")
            return 1
        work = Path(tempfile.mkdtemp(prefix="rawframe_"))
        try:
            result = enhance(src, dst, args.mode, Job("cli"), work)
        except EnhanceError as e:
            log.error("%s: %s", e.code, e)
            return 1
        finally:
            shutil.rmtree(work, ignore_errors=True)
        print(json.dumps({"output": str(dst), **result}, indent=2))
        return 0

    server, problem = open_server()
    if not server:
        log.error(problem)
        return 1
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        log.info("RawFrame local render engine stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())

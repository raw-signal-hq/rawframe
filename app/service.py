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
import http.client
import json
import logging
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Where rife-ncnn-vulkan lives. Set RAWFRAME_RIFE_DIR to use another copy.
RIFE_DIR = Path(os.environ.get("RAWFRAME_RIFE_DIR") or r"C:\Users\vlxr-\Tools\rife-ncnn-vulkan-20221029-windows")
RIFE = RIFE_DIR / "rife-ncnn-vulkan.exe"
DEFAULT_MODEL = "rife-v4.6"

HERE = Path(__file__).resolve().parent
VERSION = "2.4.1"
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
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashes under pythonw
DEFAULT_CQ = 19
MIN_CQ, MAX_CQ = 14, 28
ENCODERS = ("h264_nvenc", "hevc_nvenc", "libx264")

log = logging.getLogger("rawframe")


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


class EnhanceError(Exception):
    def __init__(self, code, message, status=500):
        super().__init__(message)
        self.code = code
        self.status = status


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


def ratio(text):
    num, _, den = str(text).partition("/")
    try:
        return float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


# Rates a constant-frame-rate copy of a variable-rate video is made at: the nearest of these to the
# video's average rate (phone and screen recordings wander around 30 or 60).
STANDARD_RATES = (("24000/1001", 24000 / 1001), ("24", 24.0), ("25", 25.0), ("30000/1001", 30000 / 1001),
                  ("30", 30.0), ("48", 48.0), ("50", 50.0), ("60000/1001", 60000 / 1001), ("60", 60.0),
                  ("90", 90.0), ("100", 100.0), ("120", 120.0), ("144", 144.0), ("240", 240.0))


def nominal_rate(avg):
    """(text for ffmpeg, value) of the constant rate that stands for an average rate."""
    text, value = min(STANDARD_RATES, key=lambda rate: abs(rate[1] - avg))
    if abs(value - avg) <= avg * 0.03:
        return text, value
    return f"{avg:.3f}", round(avg, 3)


def is_vfr(path):
    """True when the frames of the first 20 seconds are not evenly spaced (variable frame rate)."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+20",
             "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    times = []
    for line in r.stdout.split():
        try:
            times.append(float(line.strip(",")))
        except ValueError:
            pass
    times.sort()  # packets come in decode order
    gaps = [b - a for a, b in zip(times, times[1:]) if b > a]
    if len(gaps) < 8:
        return False
    middle = sorted(gaps)[len(gaps) // 2]
    uneven = sum(1 for gap in gaps if abs(gap - middle) > middle * 0.25)
    return uneven > max(1, len(gaps) // 100)  # one odd gap (a dropped frame, the file's start) is not VFR


def _seconds(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def probe(path, timing=False):
    """Return the facts the chain needs about a video file.

    timing=True also reads frame times to tell a variable frame rate (a second, slower look that
    only the source of a render needs)."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,pix_fmt,r_frame_rate,avg_frame_rate,nb_frames,width,height,"
         "color_space,color_primaries,color_transfer,color_range,sample_rate,start_time,duration,bit_rate"
         ":format=duration,bit_rate",
         "-of", "json", str(path)],
        capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        data = json.loads(r.stdout) if r.returncode == 0 else {}
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    if not video:
        raise EnhanceError("INVALID_VIDEO", "The file is not a readable video.", 400)
    rate = video.get("r_frame_rate", "0/1")
    fps, avg = ratio(rate), ratio(video.get("avg_frame_rate", "0/1"))
    fps_text = rate if rate.endswith("/1") is False else rate[:-2]
    vfr = (avg > 0 and abs(fps - avg) > avg * 0.01) or (timing and is_vfr(path))
    if vfr and avg > 0:
        # Variable-frame-rate files report an inflated r_frame_rate (600/1 on phone and screen
        # recordings); the chain works at the constant rate nearest to frames / duration.
        fps_text, fps = nominal_rate(avg)
    if fps <= 0:
        raise EnhanceError("INVALID_VIDEO", "The video has no usable frame rate.", 400)
    duration = _seconds(data.get("format", {}).get("duration"))
    try:
        frames = int(video.get("nb_frames") or 0)
    except ValueError:
        frames = 0
    if frames <= 0 or vfr:
        frames = int(round(duration * fps))
    try:
        audio_rate = int(audio.get("sample_rate") or 0) if audio else 0
    except ValueError:
        audio_rate = 0
    return {
        "fps": fps, "fps_text": fps_text, "rate": rate, "avg_rate": video.get("avg_frame_rate", "0/1"),
        "vfr": bool(vfr), "frames": frames, "duration": duration,
        "width": int(video["width"]), "height": int(video["height"]),
        "codec": video.get("codec_name"), "pix_fmt": video.get("pix_fmt"),
        "has_audio": audio is not None,
        "audio_codec": audio.get("codec_name") if audio else None, "audio_rate": audio_rate,
        "video_start": _seconds(video.get("start_time")),
        "audio_start": _seconds(audio.get("start_time")) if audio else 0.0,
        "video_duration": _seconds(video.get("duration")) or duration,
        "audio_duration": _seconds(audio.get("duration")) if audio else 0.0,
        "bit_rate": int(_seconds(video.get("bit_rate")) or _seconds(data.get("format", {}).get("bit_rate"))),
        "tags": {"space": video.get("color_space"), "primaries": video.get("color_primaries"),
                 "transfer": video.get("color_transfer"), "range": video.get("color_range")},
        "colour": colour_of(video),
    }


SD_TAGS = ("smpte170m", "bt470bg")


def colour_of(video):
    """How the picture's colours are stored: (matrix name for the scale filter, the three tags).

    The file's own tags are kept. A file without tags gets what every player assumes for its
    size: BT.709 from 720p up, BT.601 below.
    """
    space = video.get("color_space")
    hd = int(video.get("height") or 0) >= 720 or int(video.get("width") or 0) >= 1280
    if space == "bt709" or (space not in SD_TAGS and hd):
        return {"matrix": "bt709", "space": "bt709", "primaries": "bt709", "transfer": "bt709"}
    primaries, transfer = video.get("color_primaries"), video.get("color_transfer")
    return {"matrix": "bt601", "space": space if space in SD_TAGS else "smpte170m",
            "primaries": primaries if primaries in SD_TAGS + ("bt709",) else "smpte170m",
            "transfer": transfer if transfer in ("smpte170m", "bt709") else "smpte170m"}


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
        names = sorted((p.name for p in RIFE_DIR.glob("rife-v4*") if p.is_dir()), reverse=True)
    except OSError:
        names = []
    return names or [DEFAULT_MODEL]


def options():
    """Everything a front end needs to offer the same choices as this engine, and the choices in force."""
    current, at = current_options()
    return {"fps": list(MODES), "models": list_models(), "default_model": DEFAULT_MODEL,
            "encoders": list(ENCODERS), "default_encoder": OPTION_DEFAULTS["encoder"],
            "cq": {"min": MIN_CQ, "max": MAX_CQ, "default": DEFAULT_CQ},
            "coremedia": {"values": [0, 1], "default": 0},
            "current": current, "updated": at}


# The one set of options the app's window and the extension's popup both show and change.
OPTIONS_LOCK = threading.Lock()
OPTION_DEFAULTS = {"fps": "120", "model": DEFAULT_MODEL, "encoder": "h264_nvenc", "cq": DEFAULT_CQ, "coremedia": 0}
OPTIONS = dict(OPTION_DEFAULTS)
OPTIONS_AT = 0  # when they were last changed, ms since 1970; the newer side wins when two disagree


JOB_ID = r"[A-Za-z0-9_-]{1,64}"  # a job's id; the extension's own ids are a subset (no "_")
ERROR_CODES = ("BAD_REQUEST", "CANCELLED", "ENHANCE_FAILED", "FORBIDDEN", "INVALID_VIDEO", "METHOD_NOT_ALLOWED",
               "NOT_FOUND", "NOT_READY", "UNKNOWN_JOB", "VERIFY_FAILED")  # every "error" / job code this engine answers with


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
                SETTINGS.write_text(json.dumps({**OPTIONS, "updated": OPTIONS_AT}, indent=2), encoding="utf-8")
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
BPP_CEILING = {"h264": 0.20, "hevc": 0.10}


def bitrate_ceiling(width, height, fps, codec="h264"):
    return max(4_000_000, int(width * height * fps * BPP_CEILING[codec]))


def encoder_args(width, height, encoder="h264_nvenc", cq=DEFAULT_CQ, fps=60):
    codec = "hevc" if encoder == "hevc_nvenc" and width >= 160 and height >= 64 else "h264"
    top = bitrate_ceiling(width, height, fps, codec)
    # The encoder may run a little over -maxrate while its buffer drains (measured: 1.4 % over on a
    # busy 8 s clip), so it is told a rate just under the ceiling and given a one-second buffer.
    cap = ["-maxrate", str(int(top * 0.96)), "-bufsize", str(top)]
    # NVENC minimum is 145x49; tiny sources (or the software choice) go through libx264 instead.
    if width < 160 or height < 64 or encoder == "libx264":
        return ["-c:v", "libx264", "-preset", "slow", "-crf", str(cq), *cap]
    # Adaptive quantisation costs no measurable time here and buys quality at the same cq.
    aq = ["-spatial-aq", "1", "-temporal-aq", "1"]
    if encoder == "hevc_nvenc":
        return ["-c:v", "hevc_nvenc", "-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", str(cq),
                "-b:v", "0", *cap, *aq]
    return ["-c:v", "h264_nvenc", "-preset", "p7", "-tune", "hq", "-rc", "vbr", "-cq", str(cq),
            "-b:v", "0", *cap, *aq]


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


def enhance(src, dst, mode, job, work, model=None, encoder="h264_nvenc", cq=DEFAULT_CQ):
    """Run the chain on src (read only) and write dst. Returns the verification facts."""
    src, dst, work = Path(src), Path(dst), Path(work)
    info = probe(src, timing=True)
    target = mode
    colour = info["colour"]
    even = "scale=trunc(iw/2)*2:trunc(ih/2)*2"
    sound = audio_args(info) if info["has_audio"] else []
    cuts = []
    log.info("[%s] source %dx%d @ %.3f fps (r_frame_rate %s, avg %s%s), %d frames, audio=%s %s Hz -> %d fps",
             job.id, info["width"], info["height"], info["fps"], info["rate"], info["avg_rate"],
             ", variable" if info["vfr"] else "", info["frames"], info["audio_codec"], info["audio_rate"], target)

    if info["fps"] >= target:
        # Already at or above the target rate: no interpolation, HQ re-encode only. Both streams come
        # from the one input, so their timing stays as it is; -r makes a variable rate constant.
        expected = info["duration"]
        vf = (f"{even}:in_color_matrix={colour['matrix']}:out_color_matrix=bt709:out_range=tv"
              f":flags=bicubic+accurate_rnd+full_chroma_int,{OUT_STAMP}")
        cmd = ["ffmpeg", "-y", "-i", src, "-map", "0:v:0", "-map", "0:a:0?", *sound,
               "-vf", vf, "-r", str(target), "-fps_mode", "cfr",
               *encoder_args(info["width"], info["height"], encoder, cq, target),
               *OUT_COLOUR, dst]
        run_stage(job, "encode", cmd, int(round(expected * target)),
                  lambda: ffmpeg_frame(work / "encode.log"), work / "encode.log")
    else:
        din, dout = work / "in", work / "out"
        din.mkdir()
        dout.mkdir()
        # A variable frame rate is made constant before anything else: RIFE doubles frames, not
        # time, so unevenly spaced frames would come out with their motion at the wrong speed.
        to_rgb = f"scale=in_color_matrix={colour['matrix']}:flags=accurate_rnd+full_chroma_int"
        ext, quality = source_frames(info, din)
        log.info("[%s] source frames as %s", job.id, "lossless PNG" if ext == ".png" else "JPEG q1 (long clip)")
        frames_img = ["-fps_mode", "passthrough", "-start_number", "0", *quality, din / f"%08d{ext}"]
        if info["vfr"]:
            # one filter graph for both outputs: the frames are respaced once, then both get the same ones
            # (two separate graphs with fps in each stall ffmpeg's scheduler)
            extract = ["ffmpeg", "-y", "-i", src, "-filter_complex",
                       f"[0:v:0]fps={info['fps_text']},split[p][s];[p]{to_rgb}[png];[s]{SCENE_FILTER}[scene]",
                       "-map", "[png]", *frames_img, "-map", "[scene]", "-fps_mode", "passthrough", "-f", "null", "-"]
        else:
            extract = ["ffmpeg", "-y", "-i", src, "-map", "0:v:0", "-vf", to_rgb, *frames_img,
                       # second output of the same decode: how much each frame differs from the one before
                       "-map", "0:v:0", "-vf", SCENE_FILTER, "-fps_mode", "passthrough", "-f", "null", "-"]
        run_stage(job, "extract", extract, info["frames"], lambda: count_frames(din, ext), work / "extract.log", din)
        frames = count_frames(din, ext)  # the real frame count; nb_frames can be missing or stale
        if frames < 2:
            raise EnhanceError("INVALID_VIDEO", "The video has fewer than two frames.", 400)
        n_out = max(2, int(round(frames * target / info["fps"])))
        expected = frames / info["fps"]

        # Frames are written as JPEG: RIFE keeps them at ~53 dB, so they are visually lossless next to
        # the PNG source, while load, disk and the final decode are far cheaper than PNG (about 2x overall).
        run_stage(job, "interpolate",
                  [RIFE, "-i", din, "-o", dout, "-m", resolve_model(model), "-n", str(n_out),
                   "-f", "%08d.jpg", "-j", "3:2:2"],
                  n_out, lambda: count_frames(dout, ".jpg"), work / "interpolate.log", dout)
        got = count_frames(dout, ".jpg")
        if got < 2:
            raise EnhanceError("ENHANCE_FAILED", "RIFE produced no frames.")
        if n_out % frames == 0:  # whole steps only: every source frame is one of the output frames
            cuts = scene_cuts(work / "extract.log", frames)
            hold_across_cuts(dout, cuts, n_out // frames)
            if cuts:
                log.info("[%s] %d scene cut(s) kept sharp at source frames %s", job.id, len(cuts), cuts[:20])

        cmd = ["ffmpeg", "-y", "-framerate", str(target), "-i", dout / "%08d.jpg"]
        if info["has_audio"]:
            # The rebuilt picture starts at 0. If the source's picture started later than that, its
            # sound is moved by the same amount, so the two stay exactly as far apart as they were.
            if abs(info["video_start"]) > 0.0005:
                cmd += ["-itsoffset", f"{-info['video_start']:.6f}"]
            cmd += ["-i", src, "-map", "0:v", "-map", "1:a:0?", *sound]
        # No -shortest: it drops the last audio packet (about 20 ms). The source's audio is kept whole.
        # RIFE's frames are full-range JPEG (BT.601 by definition): convert them to BT.709, limited range.
        vf = (f"{even}:in_color_matrix=bt601:in_range=pc:out_color_matrix=bt709:out_range=tv"
              f":flags=bicubic+accurate_rnd+full_chroma_int,{OUT_STAMP}")
        cmd += ["-vf", vf, *encoder_args(info["width"], info["height"], encoder, cq, target), *OUT_COLOUR, dst]
        run_stage(job, "encode", cmd, got, lambda: ffmpeg_frame(work / "encode.log"), work / "encode.log")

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
    }
    log.info("[%s] output %s", job.id, json.dumps(result))
    want_codec = "hevc" if encoder == "hevc_nvenc" and info["width"] >= 160 and info["height"] >= 64 else "h264"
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


def _boxes(buf, start, end):
    """Direct child boxes of buf[start:end] as (type, box_start, header_size, box_end)."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            if pos + 16 > end:
                return
            size, header = struct.unpack_from(">Q", buf, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if size < header or pos + size > end:
            return
        yield kind, pos, header, pos + size
        pos += size


def _child(buf, box, kind):
    return next((b for b in _boxes(buf, box[1] + box[2], box[3]) if b[0] == kind), None)


def tkhd_patch_offset(moov):
    """Offset inside a moov body of matrix element b in the first video track's tkhd, or None.

    The same walk as mp4.js in the extension: moov -> trak whose mdia/hdlr handler is "vide" ->
    tkhd (version 0 or 1). The matrix follows version/flags, the time fields (20 bytes in v0,
    32 in v1) and 16 bytes of reserved/layer/group/volume; element b is its second word.
    """
    for trak in _boxes(moov, 0, len(moov)):
        if trak[0] != b"trak":
            continue
        mdia = _child(moov, trak, b"mdia")
        hdlr = mdia and _child(moov, mdia, b"hdlr")
        if not hdlr or moov[hdlr[1] + hdlr[2] + 8:hdlr[1] + hdlr[2] + 12] != b"vide":
            continue
        tkhd = _child(moov, trak, b"tkhd")
        if not tkhd:
            return None
        body = tkhd[1] + tkhd[2]
        version = moov[body]
        target = body + 4 + (32 if version == 1 else 20) + 16 + 4
        if version > 1 or target + 4 > tkhd[3]:
            return None
        return target
    return None


def patch_tkhd(path):
    """Apply the RawFrame track-header patch to an mp4 in place; True when a track was patched.

    Matrix element b of the first video track's tkhd becomes 0x00000001, big-endian. Only the
    moov box is read into memory.
    """
    with open(path, "r+b") as f:
        total, pos = os.fstat(f.fileno()).st_size, 0
        while pos + 8 <= total:  # top-level boxes
            f.seek(pos)
            size, kind = struct.unpack(">I4s", f.read(8))
            header = 8
            if size == 1:
                size, header = struct.unpack(">Q", f.read(8))[0], 16
            elif size == 0:
                size = total - pos
            if size < header:
                return False
            if kind == b"moov":
                target = tkhd_patch_offset(f.read(size - header))
                if target is None:
                    return False
                f.seek(pos + header + target)
                f.write(struct.pack(">I", 1))
                return True
            pos += size
        return False


def tkhd_value(path):
    """What matrix element b of the first video track's tkhd holds now: 1 once the RawFrame patch is
    in, another number before it, None when the file has no such header. Reads only."""
    try:
        with open(path, "rb") as f:
            total, pos = os.fstat(f.fileno()).st_size, 0
            while pos + 8 <= total:  # top-level boxes
                f.seek(pos)
                size, kind = struct.unpack(">I4s", f.read(8))
                header = 8
                if size == 1:
                    size, header = struct.unpack(">Q", f.read(8))[0], 16
                elif size == 0:
                    size = total - pos
                if size < header:
                    return None
                if kind == b"moov":
                    moov = f.read(size - header)
                    target = tkhd_patch_offset(moov)
                    return None if target is None else struct.unpack_from(">I", moov, target)[0]
                pos += size
    except (OSError, struct.error):
        pass
    return None


# ---- CoreMedia handler names ---------------------------------------------------------------
# A file recorded on an Apple device names its track handlers "Core Media Video" / "Core Media
# Audio"; an ffmpeg mux names them "VideoHandler" / "SoundHandler". The rename is metadata only -
# no sample byte and no timestamp changes - and is believed to make TikTok compress a file less
# because it looks device-recorded. UNVERIFIED from here: only a real upload can measure that.
CORE_MEDIA = {b"vide": b"Core Media Video", b"soun": b"Core Media Audio"}
CORE_CONTAINERS = {b"trak", b"mdia"}  # the only boxes between moov and a handler


def _rebuild_coremedia(buf, start, end, count):
    """buf[start:end] with every video/audio handler name replaced; sizes are recomputed.

    The name is a NUL-terminated C string at body offset 24, the layout Apple itself writes
    (verified against a real iPhone .mov: hdlr size 49 for "Core Media Video\\0").
    """
    out = bytearray()
    for kind, pos, header, bend in _boxes(buf, start, end):
        body = bytes(buf[pos + header:bend])
        if kind == b"hdlr" and len(body) >= 24:
            want = CORE_MEDIA.get(body[8:12])
            if want and body[24:].rstrip(b"\x00") != want:  # untouched when already renamed
                body = body[:24] + want + b"\x00"
                count[0] += 1
        elif kind in CORE_CONTAINERS:
            body = bytes(_rebuild_coremedia(body, 0, len(body), count))
        if header == 16:
            out += struct.pack(">I4sQ", 1, kind, header + len(body))
        else:
            out += struct.pack(">I4s", header + len(body), kind)
        out += body
    return out


def _shift_chunks(buf, start, end, delta):
    """Add delta to every chunk offset in the stco/co64 boxes of buf[start:end].

    Sample sizes and timestamps are not touched; only the pointers into the mdat move.
    """
    for kind, pos, header, bend in _boxes(buf, start, end):
        body = pos + header
        if kind in (b"stco", b"co64"):
            width = 4 if kind == b"stco" else 8
            if body + 8 > bend:  # version/flags, then the entry count
                continue
            entries = struct.unpack_from(">I", buf, body + 4)[0]
            last = min(body + 8 + entries * width, bend)
            code = ">I" if width == 4 else ">Q"
            for at in range(body + 8, last - width + 1, width):
                struct.pack_into(code, buf, at, struct.unpack_from(code, buf, at)[0] + delta)
        elif kind in (b"trak", b"mdia", b"minf", b"stbl"):
            _shift_chunks(buf, body, bend, delta)


def _copy_span(src, dst, start, length):
    src.seek(start)
    while length > 0:
        block = src.read(min(CHUNK, length))
        if not block:
            break
        dst.write(block)
        length -= len(block)


def patch_coremedia(path):
    """Rename the video/audio handlers to Apple's CoreMedia names; returns how many changed.

    Renaming makes the hdlr box 4 bytes longer, so the boxes around it are resized and, when the
    moov sits in front of the sample data (which faststart guarantees), every chunk offset is
    moved by the same amount. Only moov is held in memory; the rest of the file is copied.
    """
    path = Path(path)
    total, pos, moov, data_at = path.stat().st_size, 0, None, None
    with open(path, "rb") as f:
        while pos + 8 <= total:  # top-level boxes
            f.seek(pos)
            size, kind = struct.unpack(">I4s", f.read(8))
            header = 8
            if size == 1:
                size, header = struct.unpack(">Q", f.read(8))[0], 16
            elif size == 0:
                size = total - pos
            if size < header:
                return 0
            if kind == b"moov" and moov is None:
                moov = (pos, header, f.read(size - header))
            elif kind == b"mdat" and data_at is None:
                data_at = pos
            pos += size
    if moov is None:
        return 0
    mpos, mheader, body = moov
    count = [0]
    new_body = _rebuild_coremedia(body, 0, len(body), count)
    if not count[0]:
        return 0
    # Guard against a rebuild that dropped boxes it could not parse: the top level must survive.
    top_before = sum(1 for _ in _boxes(body, 0, len(body)))
    if sum(1 for _ in _boxes(new_body, 0, len(new_body))) != top_before:
        log.warning("CoreMedia rebuild lost boxes (%d -> %d); file left unchanged",
                    top_before, sum(1 for _ in _boxes(new_body, 0, len(new_body))))
        return 0
    delta = len(new_body) - len(body)
    if delta and data_at is not None and mpos < data_at:  # offsets point past the grown moov
        _shift_chunks(new_body, 0, len(new_body), delta)
    new_moov = (struct.pack(">I4s", mheader + len(new_body), b"moov") if mheader == 8
                else struct.pack(">I4sQ", 1, b"moov", mheader + len(new_body))) + bytes(new_body)
    tmp = path.with_name(path.name + ".cmtmp")
    try:
        with open(path, "rb") as src, open(tmp, "wb") as dst:
            _copy_span(src, dst, 0, mpos)
            dst.write(new_moov)
            _copy_span(src, dst, mpos + mheader + len(body), total - (mpos + mheader + len(body)))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    return count[0]


def coremedia_names(path):
    """The handler names of the video and audio tracks, in that order; reads only."""
    found = {}
    try:
        with open(path, "rb") as f:
            total, pos = os.fstat(f.fileno()).st_size, 0
            while pos + 8 <= total:
                f.seek(pos)
                size, kind = struct.unpack(">I4s", f.read(8))
                header = 8
                if size == 1:
                    size, header = struct.unpack(">Q", f.read(8))[0], 16
                elif size == 0:
                    size = total - pos
                if size < header:
                    break
                if kind == b"moov":
                    body = f.read(size - header)
                    for trak in _boxes(body, 0, len(body)):
                        if trak[0] != b"trak":
                            continue
                        mdia = _child(body, trak, b"mdia")
                        hdlr = mdia and _child(body, mdia, b"hdlr")
                        if not hdlr or hdlr[1] + hdlr[2] + 12 > hdlr[3]:
                            continue
                        start = hdlr[1] + hdlr[2]
                        handler = body[start + 8:start + 12]
                        found[handler] = body[start + 24:hdlr[3]].rstrip(b"\x00").decode("latin1")
                    break
                pos += size
    except (OSError, struct.error):
        pass
    return found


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
                "coremedia": int(spec.get("coremedia") or 0)}
    job.keep = keep
    job.update("queued", None, "waiting" if job.spec["fps"] == "patch" else "waiting for the GPU")
    with QUEUE_LOCK:
        QUEUE_ORDER.append(job.id)
    TASK_QUEUE.put((lambda: run_job(job), threading.Event()))
    return job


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
            job.update("patch", 10, "copying")
            suffix = Path(job.name).suffix.lower()
            target = output_path(stem, "patched", suffix if suffix in CLIP_TYPES else ".mp4")
            shutil.copyfile(src, target)
            if not patch_tkhd(target):
                raise EnhanceError("INVALID_VIDEO", "Not an MP4/MOV with a video track; nothing to patch.", 400)
            job.update("patch", 60, "checking the patched file")
            renamed = patch_coremedia(target) if spec.get("coremedia") else 0
            job.result = {**verify_final(target), "coremedia": renamed}
        else:
            work = Path(tempfile.mkdtemp(prefix="rawframe_"))
            out = work / "output.mp4"
            result = enhance(src, out, int(spec["fps"]), job, work, model=spec["model"],
                             encoder=spec["encoder"], cq=spec["cq"])
            check_cancel(job)
            job.update("verify", 10, "applying the RawFrame patch")
            target = output_path(stem, f"{spec['fps']}fps")
            shutil.move(out, target)
            # The patch is the last thing written to the file; everything after it only reads.
            if not patch_tkhd(target):
                raise EnhanceError("VERIFY_FAILED", "The RawFrame patch could not be applied to the render.")
            renamed = patch_coremedia(target) if spec.get("coremedia") else 0
            if spec.get("coremedia") and not renamed:
                log.warning("[%s] CoreMedia names not applied (no video/audio handler found)", job.id)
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


def drop_all_sources():
    with JOBS_LOCK:
        jobs = list(JOBS.values())
    for job in jobs:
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
        return {"fps": fps, "model": (query.get("model") or [current["model"]])[0] or None, "encoder": encoder,
                "cq": cq, "coremedia": int(coremedia)}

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
        return "self" if "busy" in json.loads(conn.getresponse().read()) else "other"
    except (OSError, http.client.HTTPException, ValueError, TypeError):
        return "other"


def open_server():
    """Bind the server. Returns (server, None), or (None, reason) when it cannot start."""
    global GPU_NAME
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
    handlers: list[logging.Handler] = [logging.FileHandler(HERE / "rawframe.log", encoding="utf-8")]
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

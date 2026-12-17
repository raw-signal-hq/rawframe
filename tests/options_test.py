"""The shared "Apple handler names" option must reach the jobs the app's own window starts.

  python tests/options_test.py

Builds the real window (app/RawFrame.pyw) on the real engine code without opening a port, runs
Patch jobs through the same code the window's drop area uses, and reads the handler names out of
the finished files. No GPU and no render: Patch only copies the file and patches it. The clip is
made here with ffmpeg (one second of test picture and tone), so its handlers start with ffmpeg's
plain names. Its options file and output folder are its own (tests/tmp), never the app's.
"""
import importlib.machinery
import importlib.util
import os
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
TMP = ROOT / "tests" / "tmp"
OUT = TMP / "options-out"
SOURCE = OUT / "plain.mp4"

shutil.rmtree(OUT, ignore_errors=True)
OUT.mkdir(parents=True)
made = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30",
                       "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                       "-c:a", "aac", "-movflags", "+faststart", str(SOURCE)], capture_output=True, text=True)
if made.returncode != 0 or not SOURCE.is_file():
    print("ffmpeg could not make the test clip:", made.stderr.strip()[-300:])
    sys.exit(2)
os.environ["RAWFRAME_OUTPUT_DIR"] = str(OUT)
os.environ["RAWFRAME_SETTINGS"] = str(OUT / "settings.json")
os.environ["RAWFRAME_PORT"] = "8794"  # never bound here; only keeps the app's own port out of this process
sys.path.insert(0, str(APP_DIR))

loader = importlib.machinery.SourceFileLoader("rawframe_app", str(APP_DIR / "RawFrame.pyw"))
spec = importlib.util.spec_from_loader("rawframe_app", loader)
app_module = importlib.util.module_from_spec(spec)
loader.exec_module(app_module)
service = app_module.service

results = []


def check(name, ok, extra=""):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  - ' + str(extra) if extra != '' else ''}")


def finished(root, job, seconds=60):
    end = time.time() + seconds
    while job.stage not in ("done", "error") and time.time() < end:
        root.update()
        time.sleep(0.05)
    return job


def newest_job(before):
    with service.JOBS_LOCK:
        return next((job for key, job in service.JOBS.items() if key not in before), None)


def main():
    service.setup_logging = lambda: None
    service.load_options()
    threading.Thread(target=service.gpu_worker, daemon=True).start()
    root = tk.Tk()
    root.withdraw()
    app = app_module.App(root, None)
    app.fps.set("patch")
    root.update()
    plain = service.coremedia_names(SOURCE)
    check("source: the test clip starts with ffmpeg's plain handler names",
          plain == {b"vide": "VideoHandler", b"soun": "SoundHandler"}, plain)

    runs = {}
    for label, value in (("off", 0), ("on", 1), ("off again", 0)):
        service.set_options({"coremedia": value})
        root.update()
        with service.JOBS_LOCK:
            before = set(service.JOBS)
        app.add([str(SOURCE)])  # what a drop on the window does: stages without starting
        check(f"{label}: drop stages the clip until Run is pressed", newest_job(before) is None and len(app.staged) == 1,
              len(app.staged))
        app.run_staged()
        job = newest_job(before)
        runs[label] = finished(root, job) if job else None
        check(f"{label}: the window's job carries the shared choice", bool(job) and job.spec["coremedia"] == value,
              job.spec if job else "no job was queued")
        check(f"{label}: the job finished", bool(job) and job.stage == "done", (job.stage, job.detail) if job else "")

    def names(label):
        job = runs[label]
        return service.coremedia_names(job.output) if job and job.output else {}

    check("off: the finished file keeps the names it came with", names("off") == plain, names("off"))
    check("on: the finished file carries Apple's handler names on both tracks",
          names("on") == {b"vide": "Core Media Video", b"soun": "Core Media Audio"}, names("on"))
    check("on: the job says it renamed both handlers", bool(runs["on"]) and (runs["on"].result or {}).get("coremedia") == 2,
          (runs["on"].result or {}) if runs["on"] else "")
    check("on: the RawFrame patch is still in the file", bool(runs["on"]) and service.tkhd_value(runs["on"].output) == 1)
    check("off again: switching it off is followed too", names("off again") == plain, names("off again"))
    check("the other choices in the window are passed on as before",
          all(job and job.spec["fps"] == "patch" and job.spec["encoder"] == app.encoder.get() and job.spec["cq"] == app.cq.get()
              and job.spec["model"] == app.model.get() for job in runs.values()))

    app.closing = True
    root.destroy()
    print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

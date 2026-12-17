"""The window asks the engine through two calls instead of reading its job tables.

  python tests/engine_api_test.py

service.snapshot() is the list of jobs as it stands now, service.pending() the number of videos
the render worker has not finished with. Both are checked against the tables they read, on the real
engine code, with Patch jobs only (no GPU, no render, no port). Then the real window
(app/RawFrame.pyw) is built on them: its rows and its question before quitting must come from the
two calls. The clip, options file and output folder are this test's own (tests/tmp).
"""
import importlib.machinery
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
OUT = ROOT / "tests" / "tmp" / "engine-api-out"
SOURCE = OUT / "plain.mp4"

shutil.rmtree(OUT, ignore_errors=True)
OUT.mkdir(parents=True)
made = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30",
                       "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(SOURCE)],
                      capture_output=True, text=True)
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


def tables():
    """What the two calls have to agree with, read the way the window used to."""
    with service.JOBS_LOCK:
        return list(service.JOBS.values()), service.TASK_QUEUE.unfinished_tasks


def pump(root, until, seconds=30):
    end = time.time() + seconds
    while not until() and time.time() < end:
        root.update()
        time.sleep(0.05)
    return until()


def main():
    service.setup_logging = lambda: None
    service.load_options()
    have = [name for name in ("snapshot", "pending") if callable(getattr(service, name, None))]
    check("the engine has snapshot() and pending()", have == ["snapshot", "pending"], have)
    if len(have) < 2:
        print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed (stopped: nothing to test yet)")
        return 1

    # -- the engine alone; no render worker yet, so whatever is queued stays queued
    check("nothing queued: no jobs, nothing pending", service.snapshot() == [] and service.pending() == 0,
          (service.snapshot(), service.pending()))
    jobs = [service.submit(SOURCE, f"clip-{n}.mp4", {"fps": "patch"}) for n in (1, 2, 3)]
    check("three queued: listed oldest first", [job.id for job in service.snapshot()] == [job.id for job in jobs])
    check("three queued: they are the engine's own jobs", all(a is b for a, b in zip(service.snapshot(), jobs)))
    check("three queued: three pending", service.pending() == 3, service.pending())
    check("both calls agree with the engine's tables", (service.snapshot(), service.pending()) == tables())
    taken = service.snapshot()
    taken.clear()
    check("the list is the caller's own: emptying it leaves the engine's alone", len(service.snapshot()) == 3)
    service.cancel_job(jobs[1])
    check("a cancelled job stays listed, as failed", service.snapshot()[1].stage == "error" and service.snapshot()[1].code == "CANCELLED",
          (service.snapshot()[1].stage, service.snapshot()[1].code))
    check("after the cancel both calls still agree with the tables", (service.snapshot(), service.pending()) == tables())

    # -- the real window on top
    root = tk.Tk()
    root.withdraw()
    app = app_module.App(root, None)
    app.fps.set("patch")
    check("window: one row per job the engine lists", pump(root, lambda: list(app.cards) == [job.id for job in jobs], 5), list(app.cards))
    asked = []
    app_module.messagebox.askokcancel = lambda *args, **kwargs: asked.append(args) or False
    app.quit()
    check("window: quitting with videos pending asks first, and No keeps it open", len(asked) == 1 and not app.closing,
          (len(asked), app.closing))

    threading.Thread(target=service.gpu_worker, daemon=True).start()
    check("worker running: nothing pending in the end", pump(root, lambda: service.pending() == 0), service.pending())
    check("worker running: the jobs are still listed, finished",
          [job.stage for job in service.snapshot()] == ["done", "error", "done"], [(job.stage, job.detail) for job in service.snapshot()])
    check("finished: both calls agree with the tables", (service.snapshot(), service.pending()) == tables())
    app.add([str(SOURCE)])  # what a drop on the window does (stages until Run)
    app.run_staged()
    check("window: a dropped video gets its row and finishes",
          pump(root, lambda: len(app.cards) == 4 and service.snapshot()[-1].stage == "done" and service.pending() == 0),
          (len(app.cards), service.snapshot()[-1].stage))

    # the window has to go through the two calls, not round them: swap each for a stand-in and look
    real_snapshot, real_pending, calls = service.snapshot, service.pending, []
    service.snapshot = lambda: calls.append("snapshot") or real_snapshot()
    check("window: its rows are read with snapshot()", pump(root, lambda: "snapshot" in calls, 3), calls[:3])
    service.snapshot = real_snapshot
    service.pending = lambda: 1
    asked.clear()
    app.quit()
    check("window: its question before quitting follows pending()", len(asked) == 1 and not app.closing, (len(asked), app.closing))
    service.pending = real_pending

    # nothing pending now: quit must not ask. Its last step (closing the server) is not reached here:
    # the window is told it is already closing as soon as the question would have been put.
    asked.clear()
    stopped = []
    app.finish = lambda deadline: stopped.append(deadline)
    app.quit()
    check("window: quitting with nothing pending does not ask", asked == [] and app.closing and len(stopped) == 1,
          (len(asked), app.closing, len(stopped)))
    service.STOP.clear()

    window = (APP_DIR / "RawFrame.pyw").read_text(encoding="utf-8")
    reached = sorted(set(re.findall(r"\b(JOBS_LOCK|JOBS|TASK_QUEUE|QUEUE_ORDER|QUEUE_LOCK)\b", window)))
    check("RawFrame.pyw names none of the engine's job tables", reached == [], reached)

    root.destroy()
    print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

"""Drive the real RawFrame desktop app window: python tests/app_test.py

Opens the app (engine included), queues one patch-only job and one 60 fps render through the
same code the buttons use, checks the results, saves a picture of the window, then closes it.
Outputs go to tests/tmp/out instead of the Videos folder.
"""
import ctypes
import http.client
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP_DIR = ROOT / "app"
TMP = ROOT / "tests" / "tmp"
OUT = TMP / "out"
sys.path.insert(0, str(APP_DIR))

loader = importlib.machinery.SourceFileLoader("rawframe_app", str(APP_DIR / "RawFrame.pyw"))
spec = importlib.util.spec_from_loader("rawframe_app", loader)
app_module = importlib.util.module_from_spec(spec)
loader.exec_module(app_module)
service = app_module.service

results = []


def check(name, ok, extra=""):
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  - ' + str(extra) if extra else ''}")


def capture(hwnd, path):
    """Picture of one window through PrintWindow, so other windows on top do not matter."""
    from PIL import Image
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    for fn in (user32.GetWindowDC, gdi32.CreateCompatibleDC, gdi32.CreateCompatibleBitmap, gdi32.SelectObject):
        fn.restype = ctypes.c_void_p
    rect = ctypes.wintypes.RECT()
    user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect))
    w, h = rect.right - rect.left, rect.bottom - rect.top
    wdc = user32.GetWindowDC(ctypes.c_void_p(hwnd))
    mdc = gdi32.CreateCompatibleDC(ctypes.c_void_p(wdc))
    bmp = gdi32.CreateCompatibleBitmap(ctypes.c_void_p(wdc), w, h)
    gdi32.SelectObject(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp))
    user32.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(mdc), 2)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                    ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]

    info = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
    buf = ctypes.create_string_buffer(w * h * 4)
    gdi32.GetDIBits(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp), 0, h, buf, ctypes.byref(info), 0)
    Image.frombuffer("RGBA", (w, h), buf, "raw", "BGRA", 0, 1).convert("RGB").save(path)
    gdi32.DeleteObject(ctypes.c_void_p(bmp))
    gdi32.DeleteDC(ctypes.c_void_p(mdc))
    user32.ReleaseDC(ctypes.c_void_p(hwnd), ctypes.c_void_p(wdc))


def texts(widget):
    """Every piece of text shown inside a widget."""
    found = []
    for child in widget.winfo_children():
        try:
            found.append(str(child.cget("text")))
        except tk.TclError:
            pass
        found.extend(texts(child))
    return found


def ffprobe(path, entries, stream="v:0"):
    return subprocess.run(["ffprobe", "-v", "error", "-select_streams", stream, "-show_entries", entries,
                           "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout.strip()


def audio_md5(path):
    """Fingerprint of the audio packets as stored (no decode): equal only when the sound was copied."""
    return subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-c", "copy", "-f", "md5", "-"],
                          capture_output=True, text=True).stdout.strip()


def make(path, *args):
    if not path.exists():
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(path)], check=True)
    return path


def main():
    import ctypes.wintypes  # noqa: F401  (RECT)
    src = TMP / "src30.mp4"
    if not src.exists():
        print("missing tests/tmp/src30.mp4")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    for old in OUT.glob("*"):
        old.unlink()
    service.OUTPUT_DIR = OUT
    settings_file = TMP / "settings.json"
    settings_file.unlink(missing_ok=True)
    service.SETTINGS = settings_file

    # sources for the audio and frame-rate rules, cut from the same clip (2 s each)
    aac48 = make(TMP / "aac48.mp4", "-i", str(src), "-t", "2", "-c:v", "copy", "-c:a", "aac", "-ar", "48000", "-b:a", "160k")
    mp3 = make(TMP / "mp3_44k.mp4", "-i", str(src), "-t", "2", "-c:v", "copy", "-c:a", "libmp3lame", "-ar", "44100")
    vfr = make(TMP / "vfr.mp4", "-i", str(src), "-t", "3", "-vf", "select='mod(n,5)'", "-fps_mode", "vfr",
               "-c:v", "libx264", "-crf", "18", "-c:a", "aac", "-ar", "48000")
    late = make(TMP / "late_video.mkv", "-i", str(src), "-t", "2", "-itsoffset", "0.4", "-i", str(src), "-t", "2.4",
                "-map", "1:v:0", "-map", "0:a:0", "-c:v", "copy", "-c:a", "aac", "-ar", "48000")

    early = make(TMP / "late_audio.mkv", "-i", str(src), "-itsoffset", "0.4", "-i", str(src), "-t", "2",
                 "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-ar", "48000")

    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    service.setup_logging()
    server, problem = service.open_server()
    check("engine starts", server is not None, problem or f"gpu {service.GPU_NAME}")
    if not server:
        return 1
    threading.Thread(target=server.serve_forever, daemon=True).start()

    root = tk.Tk()
    root.title(app_module.TITLE)
    root.iconbitmap(str(APP_DIR / "rawframe.ico"))
    app = app_module.App(root, server)
    service.HAS_WINDOW = True
    root.update()

    def pump(until, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and not until():
            root.update()
            time.sleep(0.05)
        return until()

    def jobs():
        with service.JOBS_LOCK:
            return list(service.JOBS.values())

    def ask(method, path, body=None, **headers):
        box = {}

        def go():
            conn = http.client.HTTPConnection("127.0.0.1", service.PORT, timeout=30)
            sent = dict(headers)
            if method == "POST" and body is None:
                sent["Content-Length"] = "0"
            conn.request(method, path, body=body, headers=sent)
            answer = conn.getresponse()
            box["status"], box["body"] = answer.status, answer.read()
            conn.close()

        worker = threading.Thread(target=go, daemon=True)
        worker.start()
        pump(lambda: not worker.is_alive(), 40)
        return box.get("status"), box.get("body", b"")

    def state(job_id):
        status, body = ask("GET", f"/jobs/{job_id}")
        return json.loads(body) if status == 200 else {"stage": f"HTTP {status}"}

    def wait_job(job_id, timeout=240):
        pump(lambda: state(job_id)["stage"] in ("done", "error") or state(job_id)["stage"].startswith("HTTP"), timeout)
        return state(job_id)

    ext = {"Origin": "chrome-extension://abcdefghijklmnopabcdefghijklmnop"}

    # 1. one set of options: window -> settings.json -> /options, and /options -> window
    app.encoder.set("hevc_nvenc")
    app.cq.set(23)
    root.update()
    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    check("options changed in the window are saved", saved.get("encoder") == "hevc_nvenc" and saved.get("cq") == 23, saved)
    status, body = ask("GET", "/options")
    seen = json.loads(body)
    check("GET /options shows the window's options", status == 200 and seen["current"]["encoder"] == "hevc_nvenc"
          and seen["current"]["cq"] == 23 and seen["updated"] == saved["updated"] and seen["default_encoder"] == "h264_nvenc", seen.get("current"))
    status, body = ask("POST", "/options", body=json.dumps({"fps": "60", "encoder": "h264_nvenc", "cq": 20}), **ext,
                       **{"Content-Type": "application/json"})
    pump(lambda: app.encoder.get() == "h264_nvenc", 3)
    check("POST /options from the extension changes the window's options",
          status == 200 and (app.fps.get(), app.encoder.get(), app.cq.get()) == ("60", "h264_nvenc", 20)
          and json.loads(settings_file.read_text(encoding="utf-8"))["cq"] == 20, (status, app.fps.get(), app.encoder.get(), app.cq.get()))
    refused = [ask("POST", "/options", body=json.dumps({"cq": 14}), Origin="https://www.tiktok.com")[0],
               ask("POST", "/options", body=json.dumps({"cq": 14}), Origin="https://evil.example")[0]]
    check("a web page cannot change the options", refused == [403, 403] and app.cq.get() == 20, refused)
    ask("POST", "/options", body=json.dumps({"encoder": "nonsense", "cq": 99, "fps": "240"}), **ext)
    check("unknown option values are ignored", (app.fps.get(), app.encoder.get(), app.cq.get()) == ("60", "h264_nvenc", 20))
    service.load_options()
    check("saved options load back", service.current_options()[0] == {"fps": "60", "model": app.model.get(), "encoder": "h264_nvenc", "cq": 20, "coremedia": 0})
    app.encoder.set("hevc_nvenc")
    app.cq.set(23)
    root.update()

    # 2. patch-only job
    app.fps.set("patch")
    app.add([str(src)])
    app.run_staged()
    done = pump(lambda: any(j.stage in ("done", "error") for j in jobs()), 30)
    patched = OUT / "src30_patched.mp4"
    check("patch-only job finishes", done and patched.exists(), [(j.stage, j.detail) for j in jobs()])
    if patched.exists():
        a, b = src.read_bytes(), patched.read_bytes()
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        check("patch-only output differs from the source by the one patch byte", len(a) == len(b) and len(diff) == 1 and b[diff[0]] == 1, diff)
        check("source file untouched", src.stat().st_size == len(a) and service.tkhd_value(src) != 1)
        check("patch-only file was checked after the patch (patched, playable)",
              jobs()[0].result == {"patched": True, "playable": True, "fps": jobs()[0].result.get("fps"),
                                 "frames": jobs()[0].result.get("frames"), "coremedia": 0},
              jobs()[0].result)

    # 3. a real render with the chosen options (60 fps, H.265, CQ 23)
    app.fps.set("60")
    app.add([str(src)])
    app.run_staged()
    root.update()
    pump(lambda: False, 1.2)
    capture(ctypes.windll.user32.GetParent(root.winfo_id()), str(TMP / "app-rendering.png"))
    rendered = OUT / "src30_60fps.mp4"
    done = pump(lambda: sum(j.stage in ("done", "error") for j in jobs()) >= 2, 180)
    check("render job finishes", done and rendered.exists(), [(j.stage, j.detail) for j in jobs()])
    if rendered.exists():
        probe = ffprobe(rendered, "stream=codec_name,r_frame_rate,avg_frame_rate,pix_fmt,color_space,color_primaries,color_transfer,color_range")
        check("render: hevc, 60/1 constant, yuv420p, BT.709 limited range", probe == "hevc,yuv420p,tv,bt709,bt709,bt709,60/1,60/1", probe)
        info = service.probe(rendered)
        top = service.bitrate_ceiling(info["width"], info["height"], 60, "hevc")
        check("render: bitrate under the ceiling", 0 < info["bit_rate"] <= top * 1.1, f"{info['bit_rate']} of {top}")
        head = rendered.read_bytes()[:4096]
        check("render: faststart (moov before mdat)", 0 < head.find(b"moov") < (head.find(b"mdat") if b"mdat" in head else 1 << 30))
        copy = TMP / "probe-copy.mp4"
        copy.write_bytes(rendered.read_bytes())
        before = copy.read_bytes()
        service.patch_tkhd(copy)
        check("rendered file already carries the patch (patching again changes nothing)", copy.read_bytes() == before and service.tkhd_value(rendered) == 1)
        copy.unlink()
        result = next(j.result for j in jobs() if j.output == rendered)
        check("render was checked after the patch", result.get("patched") is True and result.get("playable") is True, result)

    # 4. the folder the extension's Upload button lists (asked the way the extension asks)
    status, body = ask("POST", "/clips", **ext)
    listed = json.loads(body) if status == 200 else {}
    names = [clip["name"] for clip in listed.get("clips", [])]
    check("/clips lists the enhanced clips, newest first", names == ["src30_60fps.mp4", "src30_patched.mp4"] and listed.get("folder") == str(OUT), listed)
    status, body = ask("POST", "/clip?name=src30_60fps.mp4", **ext)
    check("/clip sends the file itself", status == 200 and body == rendered.read_bytes(), f"{status}, {len(body)} bytes")
    refused = [ask("POST", "/clip?name=" + name, **ext)[0] for name in ("..%2Fsettings.json", "..%5Csrc30.mp4", "nothing.mp4", "")]
    check("/clip refuses anything outside the folder", refused == [404, 404, 404, 404], refused)
    pages = [ask("POST", "/clips", Origin="https://www.tiktok.com")[0], ask("POST", "/clip?name=src30_60fps.mp4", **{"Sec-Fetch-Site": "cross-site"})[0],
             ask("POST", "/open-folder", Origin="https://evil.example")[0], ask("POST", "/clips", Origin="null")[0],
             ask("GET", "/clips", **ext)[0], ask("GET", "/clip?name=src30_60fps.mp4")[0], ask("GET", "/open-folder", **ext)[0]]
    check("web pages cannot list, read or open the folder (and a plain GET never works)", pages == [403, 403, 403, 403, 405, 405, 405], pages)

    # 5. jobs: the video is handed over once, the render then belongs to the app
    app.encoder.set("h264_nvenc")
    app.cq.set(19)
    root.update()
    status, body = ask("POST", "/jobs?name=my%20clip%20one.mp4&id=picked-by-the-caller-1", body=aac48.read_bytes(), **ext)
    made = json.loads(body) if status == 201 else {}
    check("POST /jobs answers at once with a job id", status == 201 and made.get("id") == "picked-by-the-caller-1" and made.get("name") == "my clip one.mp4",
          (status, body[:120]))
    # the answer got lost and the caller sends the same job again: it is not rendered twice
    count = len(jobs())
    status, body = ask("POST", "/jobs?name=my%20clip%20one.mp4&id=picked-by-the-caller-1", body=aac48.read_bytes(), **ext)
    again = json.loads(body) if status == 200 else {}
    check("the same job sent a second time is answered as known, not queued twice",
          status == 200 and again.get("known") is True and again.get("id") == made.get("id") and len(jobs()) == count, (status, body[:120], len(jobs())))
    check("a job id with characters that do not belong is refused", ask("POST", "/jobs?name=a.mp4&id=..%2Fx", body=b"x", **ext)[0] == 400)
    first = state(made.get("id", "x"))
    check("GET /jobs/<id> reports name, stage, progress and time left", first.get("name") == "my clip one.mp4" and first.get("source") == "extension"
          and first.get("stage") in service.STAGES_KNOWN and "eta" in first and "overall" in first, first)
    pump(lambda: made.get("id") in app.cards, 5)
    shown = texts(app.cards[made["id"]]["frame"]) if made.get("id") in app.cards else []
    check("the app's list shows the real file name, EXTENSION and Cancel", "my clip one.mp4" in shown and "EXTENSION" in shown and "Cancel" in shown, shown)
    check("GET /jobs/<id>/file is refused until the job is done", ask("GET", f"/jobs/{made.get('id')}/file")[0] == 409)
    final = wait_job(made.get("id", "x"))
    out_one = OUT / "my clip one_60fps.mp4"
    check("job finishes with nobody connected, file saved under its own name",
          final.get("stage") == "done" and out_one.exists() and final["output"] == {"name": out_one.name, "size": out_one.stat().st_size}, final)
    status, body = ask("GET", f"/jobs/{made.get('id')}/file")
    check("GET /jobs/<id>/file sends the finished file", status == 200 and out_one.exists() and body == out_one.read_bytes(), f"{status}, {len(body)} bytes")
    if out_one.exists():
        check("job used the shared options (h264, 60/1) and was checked after the patch",
              ffprobe(out_one, "stream=codec_name,r_frame_rate") == "h264,60/1" and final["result"].get("patched") is True, final.get("result"))
        check("audio already AAC 48 kHz: copied untouched", audio_md5(out_one) == audio_md5(aac48) and final["result"]["audio_copied"] is True,
              ffprobe(out_one, "stream=codec_name,sample_rate", "a:0"))
    check("unknown job id", ask("GET", "/jobs/nope")[0] == 404 and ask("POST", "/jobs/nope/cancel")[0] == 404)

    # 6. a caller that goes away in the middle of the older one-request form does not stop the render
    import socket
    blob = mp3.read_bytes()
    sock = socket.create_connection(("127.0.0.1", service.PORT), timeout=10)
    sock.sendall((f"POST /enhance?mode=60&id=dropped-caller&name=gone.mp4 HTTP/1.1\r\nHost: 127.0.0.1:{service.PORT}\r\n"
                  f"Origin: {ext['Origin']}\r\nContent-Type: application/octet-stream\r\nContent-Length: {len(blob)}\r\n\r\n").encode() + blob)
    pump(lambda: state("dropped-caller")["stage"] in ("extract", "interpolate", "encode"), 60)
    during = state("dropped-caller")["stage"]
    sock.close()  # the tab is gone
    final = wait_job("dropped-caller")
    out_gone = OUT / "gone_60fps.mp4"
    check("dropped caller: the render goes on and the file is kept", during in ("extract", "interpolate", "encode")
          and final.get("stage") == "done" and out_gone.exists(), (during, final.get("stage"), final.get("error")))
    if out_gone.exists():
        check("audio that is not AAC 48 kHz: encoded once to AAC 48 kHz", ffprobe(out_gone, "stream=codec_name,sample_rate", "a:0") == "aac,48000"
              and final["result"]["audio_copied"] is False, ffprobe(out_gone, "stream=codec_name,sample_rate,bit_rate", "a:0"))

    # 7. variable frame rate is made constant before RIFE; sound stays where it was against the picture
    status, body = ask("POST", "/jobs?name=wobbly.mp4&fps=60", body=vfr.read_bytes(), **ext)
    final = wait_job(json.loads(body).get("id", "x")) if status == 201 else {}
    out_vfr = OUT / "wobbly_60fps.mp4"
    if out_vfr.exists():
        want, got = float(ffprobe(vfr, "format=duration", "v:0") or 0), service.probe(out_vfr)
        check("variable frame rate source: output is constant 60/1 and as long as the source",
              final["result"]["vfr_source"] is True and (got["rate"], got["avg_rate"]) == ("60/1", "60/1") and abs(got["video_duration"] - want) < 0.12,
              (final["result"]["vfr_source"], got["rate"], got["avg_rate"], round(got["video_duration"], 3), round(want, 3)))
    else:
        check("variable frame rate source: output is constant 60/1 and as long as the source", False, final)
    status, body = ask("POST", "/jobs?name=late.mkv&fps=60", body=late.read_bytes(), **ext)
    final = wait_job(json.loads(body).get("id", "x")) if status == 201 else {}
    result = final.get("result") or {}
    check("picture starts 0.4 s after the sound: the lead-in is cut, both start together (no drift)",
          final.get("stage") == "done" and result.get("source_av_offset_ms", 0) < -300 and abs(result.get("av_offset_ms", 999)) <= 45,
          (final.get("stage"), final.get("error"), result.get("source_av_offset_ms"), result.get("av_offset_ms")))
    status, body = ask("POST", "/jobs?name=early.mkv&fps=60", body=early.read_bytes(), **ext)
    final = wait_job(json.loads(body).get("id", "x")) if status == 201 else {}
    result = final.get("result") or {}
    check("sound starts 0.4 s after the picture: it still starts 0.4 s after it",
          final.get("stage") == "done" and result.get("source_av_offset_ms", 0) > 300 and abs(result["av_offset_ms"] - result["source_av_offset_ms"]) <= 45,
          (final.get("stage"), final.get("error"), result.get("source_av_offset_ms"), result.get("av_offset_ms")))

    # 8. Cancel and Retry
    status, body = ask("POST", "/jobs?name=stop%20me.mp4&fps=120", body=src.read_bytes(), **ext)
    stop_id = json.loads(body).get("id", "x")
    pump(lambda: state(stop_id)["stage"] in ("extract", "interpolate"), 60)
    status, body = ask("POST", f"/jobs/{stop_id}/cancel", **ext)
    final = wait_job(stop_id, 30)
    check("Cancel stops a running job", final.get("stage") == "error" and final.get("code") == "CANCELLED" and "ancel" in final.get("error", "") and not (OUT / "stop me_120fps.mp4").exists(), final)
    pump(lambda: "Retry" in texts(app.cards[stop_id]["frame"]), 3)
    check("the app offers Retry on the cancelled job", "Retry" in texts(app.cards[stop_id]["frame"]), texts(app.cards[stop_id]["frame"]))
    known = {j.id for j in jobs()}
    app.fps.set("60")
    root.update()
    app.retry(service.find_job(stop_id))
    again = next((j for j in jobs() if j.id not in known), None)
    check("Retry queues the same video again", again is not None and again.name == "stop me.mp4" and stop_id not in app.cards, again and again.name)
    if again:
        pump(lambda: again.stage in ("done", "error"), 240)
        check("the retried job finishes (at the fps it was first asked for)", again.stage == "done" and (OUT / "stop me_120fps.mp4").exists(), (again.stage, again.detail))

    # 9. close to the notification area: the X hides the window, the engine keeps answering
    tray = app_module.Tray(APP_DIR / "rawframe.ico", "RawFrame test")
    app.tray = tray
    check("tray icon accepted by Windows", tray.ok is True)
    app.close()
    root.update()
    status, body = ask("GET", "/status")
    check("X with a tray icon: window hidden, engine still running", root.state() == "withdrawn" and status == 200 and json.loads(body)["ok"] is True, (root.state(), status))
    status, body = ask("POST", "/show")
    pump(lambda: root.state() == "normal", 3)
    check("POST /show (a second start of the app) brings the window back", status == 200 and json.loads(body).get("window") is True and root.state() == "normal", (status, body, root.state()))
    check("a web page cannot call /show", ask("POST", "/show", Origin="https://www.tiktok.com")[0] == 403)
    app.close()
    root.update()
    tray.events.append("open")  # what a click on the icon does
    pump(lambda: root.state() == "normal", 3)
    check("click on the tray icon opens the window", root.state() == "normal", root.state())

    pump(lambda: False, 0.8)
    capture(ctypes.windll.user32.GetParent(root.winfo_id()), str(TMP / "app-done.png"))

    tray.events.append("quit")  # the menu's Quit
    pump(lambda: app.closing, 3)
    stopped = app.closing and tray.ok is False
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            root.update()
        except tk.TclError:
            break
        time.sleep(0.05)
    deadline = time.monotonic() + 5  # the listening socket closes a moment after the window is gone
    while service.port_owner() is not None and time.monotonic() < deadline:
        time.sleep(0.1)
    check("tray Quit stops the engine and removes the icon", stopped and service.port_owner() is None, (stopped, service.port_owner()))
    print(f"\n{sum(results)} passed, {len(results) - sum(results)} failed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())

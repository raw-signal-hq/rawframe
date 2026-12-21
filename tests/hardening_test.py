"""Unit tests for RawFrame's Phase 3 hardening, multi-GPU encoder detection, and TensorRT pipe."""
import http.server
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

import media
import service
import trt_pipe
from errors import EnhanceError

passed = 0
failed = 0


def check(name, ok, extra=""):
    global passed, failed
    if ok:
        passed += 1
        print(f"PASS  {name}{('  - ' + str(extra)) if extra != '' else ''}")
    else:
        failed += 1
        print(f"FAIL  {name}{('  - ' + str(extra)) if extra != '' else ''}")


tmp = Path(tempfile.mkdtemp(prefix="rf_hardening_"))
try:
    # 1. trt_pipe discovery & script generation
    avail, py, detail = trt_pipe.trt_probe()
    check("trt_pipe: probe returns tuple", isinstance(avail, bool) and isinstance(detail, str), (avail, detail))
    if avail:
        check("trt_pipe: can_use_trt True for rife-v4.25 60->120", trt_pipe.can_use_trt("rife-v4.25", 60.0, 120))
        check("trt_pipe: can_use_trt False for unsupported model", not trt_pipe.can_use_trt("rife-v4.26", 60.0, 120))
        check("trt_pipe: can_use_trt False when target <= src", not trt_pipe.can_use_trt("rife-v4.25", 60.0, 60))
    script = trt_pipe.build_vs_script(
        src=tmp / "in.mp4", work_dir=tmp, src_fps=59.94, target_fps=120,
        width=1920, height=1079, color_matrix="bt709", model_name="rife-v4.25",
        enhance=True, vfr=True, cache_dir=tmp / "cache",
    )
    check("trt_pipe: script compiles cleanly", compile(script, "trt_render.py", "exec") is not None)
    check("trt_pipe: script forces even dimensions & uses isolated cache",
          'out_h' in script and "1078" in script and "cache" in script and "neo_f3kdb" in script and "cas.CAS" in script)
    check("trt_pipe: script isolates lsmas/ffms2 index files inside work_dir",
          "src.lwi" in script and "src.ffindex" in script)

    # 2. Multi-GPU encoder detection & args
    encs = service.detect_encoders()
    check("service: detect_encoders includes libx264", "libx264" in encs, encs)
    check("service: encoder_args builds AMF flags", "vbr_peak" in service.encoder_args(1920, 1080, "h264_amf", 19, 60))
    check("service: encoder_args builds QSV flags", "-global_quality" in service.encoder_args(1920, 1080, "hevc_qsv", 19, 60))
    check("service: encoder_args builds AV1 NVENC flags", "av1_nvenc" in service.encoder_args(1920, 1080, "av1_nvenc", 19, 120))
    check("service: codec_of maps av1/hevc/h264 correctly",
          service.codec_of("av1_nvenc") == "av1" and service.codec_of("hevc_amf") == "hevc" and service.codec_of("h264_qsv") == "h264")

    # 3. Free space check raises NO_SPACE when asked for absurdly huge bytes
    try:
        service.check_free_space(tmp, 10**16)
        check("service: check_free_space raises NO_SPACE", False, "did not raise")
    except EnhanceError as e:
        check("service: check_free_space raises NO_SPACE", e.code == "NO_SPACE" and e.status == 507, (e.code, e.status))

    # 4. Atomic settings.json save & backward-compatible load (no enhance key)
    orig_settings = service.SETTINGS
    try:
        service.SETTINGS = tmp / "settings.json"
        service.SETTINGS.write_text(json.dumps({"fps": "60", "cq": 21}), encoding="utf-8")
        loaded = service.load_options()
        check("service: old settings.json without enhance defaults to 0", loaded["enhance"] == 0 and loaded["fps"] == "60", loaded)
        opts, _ = service.set_options({"enhance": 1, "fps": "120"})
        saved_disk = json.loads(service.SETTINGS.read_text(encoding="utf-8"))
        check("service: atomic save persists enhance=1 without leftover .tmp",
              opts["enhance"] == 1 and saved_disk["enhance"] == 1 and not (tmp / "settings.json.tmp").exists(), saved_disk)
    finally:
        service.SETTINGS = orig_settings
        service.load_options()

    # 5. probe() timeout turns into EnhanceError INVALID_VIDEO
    orig_run = media.subprocess.run
    try:
        def timeout_run(*args, **kwargs):
            raise subprocess.TimeoutExpired(cmd=args[0], timeout=60)
        media.subprocess.run = timeout_run
        try:
            media.probe(tmp / "missing.mp4")
            check("media: probe timeout raises INVALID_VIDEO", False, "did not raise")
        except EnhanceError as e:
            check("media: probe timeout raises INVALID_VIDEO", e.code == "INVALID_VIDEO", (e.code, str(e)))
    finally:
        media.subprocess.run = orig_run

    # 6. Strict port_owner: fake server with {"busy": false} (no app=="RawFrame") must be "other"
    class FakeHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"ok": true, "busy": false}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), FakeHandler)
    fake_port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    orig_port = service.PORT
    try:
        service.PORT = fake_port
        check("service: port_owner rejects foreign server with busy key", service.port_owner() == "other")
    finally:
        service.PORT = orig_port
        srv.shutdown()
        srv.server_close()

    # 7. Contract keys check
    c = service.contract()
    check("service: contract includes NO_SPACE and enhance default",
          "NO_SPACE" in c["errors"] and c["options"]["enhance"] == 0 and "av1_nvenc" in c["encoders"], c)

    # 8. Job object handle initializes cleanly on Windows
    if os.name == "nt":
        check("service: Windows Job Object initializes", service._init_job_object() is not None)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print(f"\n{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)

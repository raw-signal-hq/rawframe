"""RawFrame engine - zero-disk VapourSynth + TensorRT RIFE streaming pipeline.

Decodes frames straight through VapourSynth (lsmas/ffms2), protects hard cuts with misc.SCDetect,
interpolates in VRAM using vsmlrt.RIFE on NVIDIA TensorRT (FP16), optionally applies light
16-bit deband (neo_f3kdb) + contrast-adaptive sharpening (CAS) for clean gameplay clarity, and
pipes raw Y4M frames directly into ffmpeg stdin (no temp PNGs, no lossy JPEG round-trip).

Never touches C:\\VideoEngine or source directories (index files and TRT cache stay isolated).
"""
import json
import logging
import os
import re
import subprocess
import threading
import time
from fractions import Fraction
from pathlib import Path

from errors import EnhanceError
from media import NO_WINDOW

log = logging.getLogger("rawframe")

SUPPORTED_TRT_MODELS = {
    "rife-v4.25": "v4_25",
    "rife-v4.6": "v4_6",
}

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
UPSCALE_MODEL_NAME = "2x-NomosUni_span_multijpg.onnx"
TIKTOK_SHADER_NAME = "tiktok_gaming.glsl"


def find_upscale_model():
    """Return path to the bundled 2x AI upscale ONNX model, or None."""
    for candidate in (
        ASSETS_DIR / "models" / UPSCALE_MODEL_NAME,
        Path(os.environ.get("LOCALAPPDATA") or "") / "RawFrame" / "models" / UPSCALE_MODEL_NAME,
    ):
        if candidate.is_file():
            return candidate
    return None


def find_tiktok_shader():
    """Return path to the bundled dark-gaming TikTok GLSL shader, or None."""
    p = ASSETS_DIR / "shaders" / TIKTOK_SHADER_NAME
    return p if p.is_file() else None

_TRT_CACHE_LOCK = threading.Lock()
_TRT_STATUS = None  # cached (available: bool, python_path: Path | None, detail: str)


def find_vs_python():
    """Locate the portable VapourSynth Python runtime if installed."""
    env = os.environ.get("RAWFRAME_VS_PYTHON")
    if env:
        p = Path(env)
        return p if p.is_file() else None
    here = Path(__file__).resolve().parent
    home = Path.home()
    for candidate in (
        here / "tools" / "vapoursynth" / "python.exe",
        home / "Tools" / "vapoursynth-portable" / "python.exe",
        Path(r"C:\Tools\vapoursynth-portable\python.exe"),
    ):
        if candidate.is_file():
            return candidate
    return None


def trt_cache_dir():
    """Isolated TensorRT engine cache directory for RawFrame (never touches C:\\VideoEngine)."""
    env = os.environ.get("RAWFRAME_TRT_CACHE")
    if env:
        d = Path(env)
    else:
        local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        d = Path(local) / "RawFrame" / "trt_cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def trt_probe(force=False):
    """Return (available, vs_python_path, detail). Cached unless force=True."""
    global _TRT_STATUS
    with _TRT_CACHE_LOCK:
        if _TRT_STATUS is not None and not force:
            return _TRT_STATUS
        if os.environ.get("RAWFRAME_DISABLE_TRT") == "1":
            _TRT_STATUS = (False, None, "disabled by env")
            return _TRT_STATUS
        py = find_vs_python()
        if not py:
            _TRT_STATUS = (False, None, "vapoursynth-portable not found")
            return _TRT_STATUS
        probe_code = (
            "import vapoursynth as vs, vsmlrt; "
            "assert hasattr(vs.core, 'trt'), 'no trt plugin'; "
            "assert hasattr(vs.core, 'lsmas') or hasattr(vs.core, 'ffms2'), 'no source plugin'; "
            "assert hasattr(vsmlrt.RIFEModel, 'v4_25'), 'no v4_25'; "
            "props = vs.core.trt.DeviceProperties(0); "
            "name = props.get('name', b'CUDA GPU'); "
            "print('TRT_OK:' + (name.decode('utf-8', 'replace') if isinstance(name, (bytes, bytearray)) else str(name)))"
        )
        try:
            r = subprocess.run(
                [str(py), "-c", probe_code],
                capture_output=True, text=True, timeout=20, creationflags=NO_WINDOW,
            )
            for line in (r.stdout or "").splitlines():
                if line.startswith("TRT_OK:"):
                    detail = line.split(":", 1)[1].strip() or "TensorRT GPU"
                    _TRT_STATUS = (True, py, detail)
                    return _TRT_STATUS
            reason = (r.stderr or r.stdout or "probe failed").strip().splitlines()[-1][:160]
            _TRT_STATUS = (False, py, reason)
        except (OSError, subprocess.SubprocessError) as e:
            _TRT_STATUS = (False, py, str(e)[:160])
        return _TRT_STATUS


def trt_available():
    return trt_probe()[0]


def can_use_trt(model_name, src_fps, target_fps):
    """True when TensorRT can handle this model and frame-rate ratio cleanly."""
    if not trt_available():
        return False
    if model_name not in SUPPORTED_TRT_MODELS:
        return False
    if target_fps <= src_fps:
        return False
    # Exact rational ratio check: keep common FPS conversions crisp (e.g. 30->60, 60->120, 30->120, 24->60)
    ratio = target_fps / src_fps
    return 1.01 <= ratio <= 8.0


def build_vs_script(src, work_dir, src_fps, target_fps, width, height, color_matrix,
                    model_name="rife-v4.25", enhance=False, upscale=False, look="none",
                    vfr=False, cache_dir=None, sc_threshold=0.12, num_streams=2, cas_strength=0.35):
    """Build a self-contained VapourSynth Y4M streaming script as Python source."""
    enum_name = SUPPORTED_TRT_MODELS.get(model_name, "v4_25")
    engine_dir = str(cache_dir or trt_cache_dir())
    # Exact integer or simplified fraction multiplier for vsmlrt.RIFE
    fps_in = Fraction(str(round(src_fps, 4))).limit_denominator(1001)
    fps_out = Fraction(int(target_fps), 1)
    multi = fps_out / fps_in
    # Snap near-integer multipliers (e.g. 60 / 59.94 -> 1 or 120 / 59.94 -> 2)
    nearest = round(float(multi))
    if nearest >= 2 and abs(float(multi) - nearest) <= 0.03:
        multi_expr = str(nearest)
    else:
        multi_expr = f"Fraction({multi.numerator}, {multi.denominator})"

    out_w = (width // 2) * 2
    out_h = (height // 2) * 2
    # Scale matrix name for zimg/resize
    matrix_map = {"bt709": "709", "bt601": "170m", "smpte170m": "170m", "bt470bg": "470bg", "bt2020nc": "2020ncl"}
    in_matrix = matrix_map.get(str(color_matrix or "bt709").lower(), "709")
    # Use scale=0.5 for 4K+ UHD optical flow (faster & less ghosting on huge displacements)
    rife_scale = 0.5 if max(out_w, out_h) >= 2160 else 1.0
    upscale_model = find_upscale_model() if upscale else None
    do_upscale = bool(upscale and upscale_model and max(out_w, out_h) <= 1920)
    shader_path = find_tiktok_shader() if look == "tiktok" else None
    do_look = bool(look == "tiktok" and shader_path)
    lwi_path = str(Path(work_dir) / "src.lwi")
    ffindex_path = str(Path(work_dir) / "src.ffindex")

    cfg = {
        "src": str(src),
        "lwi": lwi_path,
        "ffindex": ffindex_path,
        "engine_dir": engine_dir,
        "enum_name": enum_name,
        "out_w": out_w,
        "out_h": out_h,
        "in_matrix": in_matrix,
        "rife_scale": rife_scale,
        "enhance": bool(enhance),
        "upscale": do_upscale,
        "upscale_model": str(upscale_model) if upscale_model else "",
        "look": "tiktok" if do_look else "none",
        "shader_path": str(shader_path) if shader_path else "",
        "cas_strength": float(cas_strength),
        "vfr": bool(vfr),
        "fps_num": fps_in.numerator,
        "fps_den": fps_in.denominator,
        "target_fps": int(target_fps),
        "sc_threshold": float(sc_threshold),
        "num_streams": int(num_streams),
    }

    return f'''import json, os, sys, time
from fractions import Fraction
import vapoursynth as vs
import vsmlrt

CFG = json.loads({json.dumps(json.dumps(cfg))})
core = vs.core
core.max_cache_size = 2048

def open_source(path):
    extra = {{"fpsnum": CFG["fps_num"], "fpsden": CFG["fps_den"]}} if CFG["vfr"] else {{}}
    if hasattr(core, "lsmas"):
        # Prefer NVDEC/CUDA hardware decoding (prefer_hw=3), fall back automatically to CPU
        for hw in (3, 0):
            try:
                return core.lsmas.LWLibavSource(path, cachefile=CFG["lwi"], prefer_hw=hw, **extra)
            except Exception as e:
                if hw == 0:
                    print(f"WARN: lsmas failed ({{e}}), trying ffms2", file=sys.stderr, flush=True)
    if hasattr(core, "ffms2"):
        return core.ffms2.Source(path, cachefile=CFG["ffindex"], **extra)
    raise RuntimeError("No VapourSynth source plugin (lsmas/ffms2) available")

clip = open_source(CFG["src"])
if clip.width % 2 or clip.height % 2:
    clip = core.resize.Bicubic(clip, width=CFG["out_w"], height=CFG["out_h"])

# Ensure deterministic framerate metadata for RIFE
if CFG["vfr"]:
    clip = core.std.AssumeFPS(clip, fpsnum=CFG["fps_num"], fpsden=CFG["fps_den"])

# Detect hard cuts so RIFE holds instead of blending two different shots
if hasattr(core, "misc") and hasattr(core.misc, "SCDetect"):
    sc_src = core.resize.Bilinear(clip, width=320, height=180, format=vs.YUV420P8,
                                  matrix_in_s=CFG["in_matrix"]) if clip.format.color_family != vs.YUV else clip
    try:
        sc = core.misc.SCDetect(clip, threshold=CFG["sc_threshold"])
        clip = sc
    except Exception:
        pass

# Convert cleanly to RGBS (32-bit float RGB) for vsmlrt.RIFE
rgb = core.resize.Lanczos(clip, format=vs.RGBS, matrix_in_s=CFG["in_matrix"], range_in_s="limited")

# Optional 2x AI upscaling (2x-NomosUni SPAN on TensorRT FP16) BEFORE interpolation so we run half as many frames
if CFG["upscale"] and CFG["upscale_model"]:
    sr_backend = vsmlrt.Backend.TRT(
        fp16=True,
        device_id=0,
        num_streams=1,
        engine_folder=CFG["engine_dir"],
        static_shape=True,
        builder_optimization_level=3,
        log=False,
    )
    use_tiles = max(rgb.width, rgb.height) > 720
    rgb = vsmlrt.inference(
        rgb,
        network_path=CFG["upscale_model"],
        tilesize=(640, 640) if use_tiles else None,
        overlap=(16, 16) if use_tiles else (0, 0),
        backend=sr_backend,
    )
    # Clamp maximum output edge to 3840 (4K UHD) while preserving aspect ratio
    if max(rgb.width, rgb.height) > 3840:
        scale_f = 3840.0 / max(rgb.width, rgb.height)
        nw = max(2, int(round(rgb.width * scale_f / 2)) * 2)
        nh = max(2, int(round(rgb.height * scale_f / 2)) * 2)
        rgb = core.resize.Lanczos(rgb, width=nw, height=nh)

# Optional dark-gaming TikTok look shader (lifted blacks + local clarity + OLED contrast)
if CFG["look"] == "tiktok" and CFG["shader_path"] and hasattr(core, "placebo"):
    try:
        sh_in = core.resize.Lanczos(rgb, format=vs.YUV420P16, matrix_s="709", range_s="limited")
        sh_out = core.placebo.Shader(sh_in, shader=CFG["shader_path"])
        rgb = core.resize.Lanczos(sh_out, format=vs.RGBS, matrix_in_s="709", range_in_s="limited")
    except Exception as e:
        print(f"WARN: TikTok shader skipped ({{e}})", file=sys.stderr, flush=True)

# vsmlrt.RIFEMerge requires dimensions divisible by 32 (64 covers scale=0.5 / v4.25 cleanly).
# Pad bottom/right with edge-replicated pixels, then crop back to exact original size after RIFE.
orig_w, orig_h = rgb.width, rgb.height
rife_scale_eff = 0.5 if max(orig_w, orig_h) >= 2160 else CFG["rife_scale"]
pad_align = 64 if rife_scale_eff < 1.0 else 32
pad_r = (pad_align - (orig_w % pad_align)) % pad_align
pad_b = (pad_align - (orig_h % pad_align)) % pad_align
if pad_r or pad_b:
    rgb = core.resize.Point(rgb, width=orig_w + pad_r, height=orig_h + pad_b,
                            src_width=orig_w + pad_r, src_height=orig_h + pad_b,
                            src_left=0, src_top=0)

model_enum = getattr(vsmlrt.RIFEModel, CFG["enum_name"])
os.makedirs(CFG["engine_dir"], exist_ok=True)
backend = vsmlrt.Backend.TRT(
    fp16=True,
    device_id=0,
    num_streams=CFG["num_streams"],
    engine_folder=CFG["engine_dir"],
    static_shape=True,
    builder_optimization_level=3,
    log=False,
)

# Force exact clean frame cadence through RIFE on TensorRT FP16
interp = vsmlrt.RIFE(
    rgb,
    multi={multi_expr},
    scale=rife_scale_eff,
    model=model_enum,
    backend=backend,
    ensemble=False,
)
if pad_r or pad_b:
    interp = core.std.Crop(interp, right=pad_r, bottom=pad_b)

# Back to BT.709 limited range
if CFG["enhance"] and hasattr(core, "neo_f3kdb"):
    # Light 16-bit deband prevents dark shadow banding after TikTok re-compression
    y16 = core.resize.Lanczos(interp, format=vs.YUV420P16, matrix_s="709", range_s="limited")
    y16 = core.neo_f3kdb.Deband(y16, range=15, y=32, cb=24, cr=24, grainy=8, grainc=0, dynamic_grain=False)
    if hasattr(core, "cas"):
        y16 = core.cas.CAS(y16, sharpness=CFG["cas_strength"])
    out = core.resize.Point(y16, format=vs.YUV420P8, dither_type="error_diffusion")
else:
    out = core.resize.Lanczos(interp, format=vs.YUV420P8, matrix_s="709", range_s="limited")
    if CFG["enhance"] and hasattr(core, "cas"):
        out = core.cas.CAS(out, sharpness=CFG["cas_strength"])

out = core.std.AssumeFPS(out, fpsnum=CFG["target_fps"], fpsden=1)
total = out.num_frames
print(f"TOTAL:{{total}}", file=sys.stderr, flush=True)

# Stream Y4M straight to stdout (no temp images on disk!)
out_stream = sys.stdout.buffer
hdr = f"YUV4MPEG2 W{{out.width}} H{{out.height}} F{{CFG['target_fps']}}:1 Ip A0:0 C420mpeg2\\n".encode("ascii")
out_stream.write(hdr)

t0 = time.monotonic()
last_report = 0.0
for idx, frame in enumerate(out.frames(prefetch=4, backlog=8)):
    out_stream.write(b"FRAME\\n")
    for plane in range(3):
        mv = memoryview(frame[plane])
        # Copy row-by-row if stride != width
        row_bytes = frame.width if plane == 0 else frame.width // 2
        if mv.strides[0] == row_bytes:
            out_stream.write(mv.tobytes())
        else:
            for r in range(frame.height if plane == 0 else frame.height // 2):
                out_stream.write(mv[r, :row_bytes])
    now = time.monotonic()
    if idx + 1 == total or now - last_report >= 0.25:
        print(f"FRAME:{{idx + 1}}/{{total}}", file=sys.stderr, flush=True)
        last_report = now
out_stream.flush()
print(f"DONE:{{total}}:{{time.monotonic() - t0:.3f}}", file=sys.stderr, flush=True)
'''


def _kill_proc(proc):
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
            proc.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass


def render_trt(src, dst, target_fps, info, encoder_flags, out_colour, sound, job, work,
               model_name="rife-v4.25", enhance=False, upscale=False, look="none",
               check_cancel=None, attach_proc=None, stall_seconds=300):
    """Run zero-disk VapourSynth TRT -> FFmpeg Y4M pipe. Returns dict with cuts/total/elapsed."""
    avail, vs_py, detail = trt_probe()
    if not avail or not vs_py:
        raise EnhanceError("ENHANCE_FAILED", f"TensorRT backend unavailable: {detail}")

    src, dst, work = Path(src), Path(dst), Path(work)
    script_path = work / "trt_render.py"
    vs_log_path = work / "trt_vs.log"
    ff_log_path = work / "trt_encode.log"

    script = build_vs_script(
        src=src,
        work_dir=work,
        src_fps=info["fps"],
        target_fps=target_fps,
        width=info["width"],
        height=info["height"],
        color_matrix=info["colour"]["matrix"],
        model_name=model_name,
        enhance=enhance,
        upscale=upscale,
        look=look,
        vfr=info["vfr"],
    )
    script_path.write_text(script, encoding="utf-8")

    ff_cmd = ["ffmpeg", "-y", "-f", "yuv4mpegpipe", "-i", "-"]
    if info["has_audio"]:
        if abs(info["video_start"]) > 0.0005:
            ff_cmd += ["-itsoffset", f"{-info['video_start']:.6f}"]
        ff_cmd += ["-i", str(src), "-map", "0:v:0", "-map", "1:a:0?", *sound]
    else:
        ff_cmd += ["-map", "0:v:0"]
    # Input is already BT.709 limited-range YUV420P8 from VapourSynth
    ff_cmd += [
        "-vf", "setparams=range=tv:colorspace=bt709:color_primaries=bt709:color_trc=bt709",
        *encoder_flags,
        *out_colour,
        str(dst),
    ]

    log.info("[%s] TRT pipe (%s, enhance=%s): %s | %s",
             job.id, model_name, enhance, vs_py.name, subprocess.list2cmdline(ff_cmd))
    job.update("interpolate", None, "compiling / starting TensorRT")

    vs_proc = ff_proc = None
    vs_err_lines = []
    progress = {"done": 0, "total": max(2, int(round(info["frames"] * target_fps / info["fps"]))), "moved": time.time()}
    started = time.time()

    with open(ff_log_path, "wb") as ff_log, open(vs_log_path, "w", encoding="utf-8", errors="replace") as vs_log:
        try:
            vs_proc = subprocess.Popen(
                [str(vs_py), str(script_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=NO_WINDOW,
                bufsize=0,
            )
            if attach_proc:
                attach_proc(vs_proc)
            ff_proc = subprocess.Popen(
                ff_cmd,
                stdin=vs_proc.stdout,
                stdout=ff_log,
                stderr=subprocess.STDOUT,
                creationflags=NO_WINDOW,
                bufsize=0,
            )
            if attach_proc:
                attach_proc(ff_proc)
            # Let ff_proc own the pipe reader so SIGPIPE behaves cleanly on early exit
            vs_proc.stdout.close()

            def read_vs_stderr():
                try:
                    for raw in iter(vs_proc.stderr.readline, b""):
                        line = raw.decode("utf-8", errors="replace").strip()
                        if not line:
                            continue
                        vs_log.write(line + "\n")
                        vs_log.flush()
                        if line.startswith("TOTAL:"):
                            try:
                                progress["total"] = max(1, int(line.split(":", 1)[1]))
                                progress["moved"] = time.time()
                            except ValueError:
                                pass
                        elif line.startswith("FRAME:"):
                            m = re.match(r"FRAME:(\d+)/(\d+)", line)
                            if m:
                                done, total = int(m.group(1)), max(1, int(m.group(2)))
                                progress["done"], progress["total"] = done, total
                                progress["moved"] = time.time()
                                pct = min(99, done * 100 // total)
                                job.update("interpolate", pct, f"TRT frame {done}/{total}")
                        else:
                            vs_err_lines.append(line)
                except OSError:
                    pass

            reader = threading.Thread(target=read_vs_stderr, daemon=True)
            reader.start()

            while vs_proc.poll() is None or ff_proc.poll() is None:
                if check_cancel:
                    check_cancel(job)
                if ff_proc.poll() is not None and vs_proc.poll() is None:
                    # ffmpeg exited early — stop producer immediately
                    _kill_proc(vs_proc)
                    break
                if time.time() - progress["moved"] > stall_seconds:
                    raise EnhanceError("ENHANCE_FAILED", "TensorRT pipeline stopped making progress.")
                time.sleep(0.25)

            reader.join(timeout=5)
        finally:
            _kill_proc(vs_proc)
            _kill_proc(ff_proc)

    if vs_proc.returncode != 0:
        reason = vs_err_lines[-1][:200] if vs_err_lines else f"exit {vs_proc.returncode}"
        log.error("[%s] TRT producer failed (exit %s): %s", job.id, vs_proc.returncode, "\n".join(vs_err_lines[-10:]))
        raise EnhanceError("ENHANCE_FAILED", f"TensorRT interpolate failed: {reason}")
    if ff_proc.returncode != 0:
        tail = ff_log_path.read_text(errors="replace")[-400:].strip()
        reason = tail.splitlines()[-1][:200] if tail else f"exit {ff_proc.returncode}"
        log.error("[%s] TRT encoder failed (exit %s): %s", job.id, ff_proc.returncode, tail)
        raise EnhanceError("ENHANCE_FAILED", f"TRT encode failed: {reason}")

    elapsed = time.time() - started
    job.update("encode", 100, f"TRT done ({elapsed:.1f}s)")
    return {"frames_piped": progress["done"], "elapsed_s": round(elapsed, 2), "backend": "trt"}

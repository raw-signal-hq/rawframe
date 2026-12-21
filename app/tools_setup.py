r"""RawFrame - first-run dependency checker and downloader for FFmpeg and rife-ncnn-vulkan.

On a clean Windows PC, RawFrame checks for ffmpeg/ffprobe and rife-ncnn-vulkan.exe before starting
the local engine. If either is missing, this module offers a one-click download into
%LOCALAPPDATA%\RawFrame\tools\ with HTTPS host checks, zip-slip protection, and a matching
matte-dark Tkinter progress dialog.
"""
import ctypes
import os
import shutil
import tempfile
import threading
import tkinter as tk
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent

FFMPEG_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
RIFE_URL = "https://github.com/nihui/rife-ncnn-vulkan/releases/download/20221029/rife-ncnn-vulkan-20221029-windows.zip"

ALLOWED_HOSTS = frozenset({
    "www.gyan.dev",
    "gyan.dev",
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})

BG, WELL, CARD, EDGE, TEXT, SUB, ACCENT, RED = (
    "#1b1b18", "#0c0c0a", "#161613", "#26261f", "#e9e6dc", "#8f8c80", "#d7ff3e", "#ff6b6b",
)
FONT, MONO = "Segoe UI", "Cascadia Mono"


def tools_root():
    env = os.environ.get("RAWFRAME_TOOLS_DIR")
    if env:
        return Path(env)
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "RawFrame" / "tools"


def ffmpeg_dir():
    return tools_root() / "ffmpeg"


def rife_install_dir():
    return tools_root() / "rife"


def ensure_ffmpeg_on_path(here=None):
    """Prepend any bundled or downloaded RawFrame ffmpeg folder to PATH."""
    base = Path(here) if here else HERE
    current = os.environ.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    lower = {os.path.normcase(p) for p in parts}
    added = []
    for candidate in (base / "tools" / "ffmpeg", ffmpeg_dir()):
        if (candidate / "ffmpeg.exe").is_file() and (candidate / "ffprobe.exe").is_file():
            norm = os.path.normcase(str(candidate))
            if norm not in lower:
                added.append(str(candidate))
                lower.add(norm)
    if added:
        os.environ["PATH"] = os.pathsep.join(added + parts)


def find_ffmpeg(here=None):
    """Return (ffmpeg_path, ffprobe_path), or (None, None) if either is missing."""
    ensure_ffmpeg_on_path(here)
    ff = shutil.which("ffmpeg")
    fp = shutil.which("ffprobe")
    return (ff, fp) if (ff and fp) else (None, None)


def find_rife_dir(here=None):
    """Return the directory containing rife-ncnn-vulkan.exe, or None if not installed."""
    env = os.environ.get("RAWFRAME_RIFE_DIR")
    if env:
        p = Path(env)
        return p if (p / "rife-ncnn-vulkan.exe").is_file() else None
    base = Path(here) if here else HERE
    for candidate in (
        base / "tools" / "rife",
        rife_install_dir(),
        Path(r"C:\Users\vlxr-\Tools\rife-ncnn-vulkan-20250112-windows"),
        Path(r"C:\Users\vlxr-\Tools\rife-ncnn-vulkan-20221029-windows"),
    ):
        if (candidate / "rife-ncnn-vulkan.exe").is_file():
            return candidate
    return None


def missing_tools(here=None):
    """Return list of missing required tool names from ['ffmpeg', 'rife']."""
    missing = []
    if find_ffmpeg(here) == (None, None):
        missing.append("ffmpeg")
    if find_rife_dir(here) is None:
        missing.append("rife")
    return missing


def _validate_url(url):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or (parsed.hostname or "").lower() not in ALLOWED_HOSTS:
        raise ValueError(f"Blocked untrusted download URL: {url}")


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _validate_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_file(url, dst, progress_cb=None, cancel_event=None, timeout=60):
    """Download an HTTPS URL to `dst` in chunks, enforcing ALLOWED_HOSTS on redirects."""
    _validate_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(url, headers={"User-Agent": "RawFrame-Setup/2.5"})
    with opener.open(req, timeout=timeout) as resp:  # nosec B310
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(dst, "wb") as out:
            while True:
                if cancel_event and cancel_event.is_set():
                    raise InterruptedError("Download cancelled.")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if progress_cb:
                    progress_cb(done, total)


def _safe_extract_member(zf, info, target_path, dest_root):
    resolved_root = dest_root.resolve()
    resolved_target = target_path.resolve()
    if not resolved_target.is_relative_to(resolved_root):
        raise ValueError(f"Unsafe zip path: {info.filename}")
    resolved_target.parent.mkdir(parents=True, exist_ok=True)
    with zf.open(info, "r") as src, open(resolved_target, "wb") as dst:
        shutil.copyfileobj(src, dst)


def extract_ffmpeg_zip(zip_path, dest_dir=None):
    """Extract only ffmpeg.exe and ffprobe.exe into `dest_dir` atomically."""
    dest = Path(dest_dir) if dest_dir else ffmpeg_dir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="ffmpeg_stage_", dir=dest.parent))
    found = set()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = Path(info.filename).name.lower()
                if name in ("ffmpeg.exe", "ffprobe.exe"):
                    _safe_extract_member(zf, info, stage / name, stage)
                    found.add(name)
        if found != {"ffmpeg.exe", "ffprobe.exe"}:
            raise RuntimeError("Archive did not contain both ffmpeg.exe and ffprobe.exe.")
        if dest.exists():
            shutil.rmtree(dest)
        stage.rename(dest)
        return dest
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def extract_rife_zip(zip_path, dest_dir=None):
    """Extract rife-ncnn-vulkan.exe, DLLs, and v4 models into `dest_dir` atomically."""
    dest = Path(dest_dir) if dest_dir else rife_install_dir()
    dest.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix="rife_stage_", dir=dest.parent))
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members = [i for i in zf.infolist() if not i.is_dir()]
            # Detect common top-level directory (e.g. rife-ncnn-vulkan-20221029-windows/)
            roots = {Path(i.filename).parts[0] for i in members if Path(i.filename).parts}
            strip_prefix = next(iter(roots)) if len(roots) == 1 else None
            rel_items = []
            has_v4 = False
            for info in members:
                parts = Path(info.filename).parts
                if strip_prefix and parts and parts[0] == strip_prefix:
                    parts = parts[1:]
                if not parts:
                    continue
                if parts[0].lower().startswith("rife-v4"):
                    has_v4 = True
                rel_items.append((info, Path(*parts)))

            for info, rel in rel_items:
                top = rel.parts[0].lower()
                if len(rel.parts) == 1:
                    if not (top.endswith(".exe") or top.endswith(".dll")):
                        continue
                elif has_v4 and not top.startswith("rife-v4"):
                    continue
                _safe_extract_member(zf, info, stage / rel, stage)

        if not (stage / "rife-ncnn-vulkan.exe").is_file():
            raise RuntimeError("Archive did not contain rife-ncnn-vulkan.exe.")
        if dest.exists():
            shutil.rmtree(dest)
        stage.rename(dest)
        return dest
    except Exception:
        shutil.rmtree(stage, ignore_errors=True)
        raise


def install_tools(missing, progress_cb=None, cancel_event=None):
    """Download and extract every missing tool in `missing` into tools_root()."""
    root = tools_root()
    root.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix="rawframe_dl_", dir=root))
    try:
        steps = list(missing)
        for idx, tool in enumerate(steps):
            if cancel_event and cancel_event.is_set():
                raise InterruptedError("Setup cancelled.")
            label = "FFmpeg" if tool == "ffmpeg" else "RIFE AI engine"
            url = FFMPEG_URL if tool == "ffmpeg" else RIFE_URL
            zip_path = tmp_dir / f"{tool}.zip"

            def _on_dl(done, total, _idx=idx, _label=label):
                if not progress_cb:
                    return
                frac = (done / total) if total > 0 else 0.0
                overall = (_idx + frac * 0.85) / max(1, len(steps))
                mb_done = done / (1024 * 1024)
                mb_tot = f" / {total / (1024 * 1024):.0f} MB" if total > 0 else " MB"
                progress_cb(overall, f"Downloading {_label}... {mb_done:.1f}{mb_tot}")

            if progress_cb:
                progress_cb(idx / max(1, len(steps)), f"Connecting for {_label}...")
            download_file(url, zip_path, progress_cb=_on_dl, cancel_event=cancel_event)

            if progress_cb:
                progress_cb((idx + 0.9) / max(1, len(steps)), f"Extracting {_label}...")
            if tool == "ffmpeg":
                extract_ffmpeg_zip(zip_path)
                ensure_ffmpeg_on_path()
            else:
                extract_rife_zip(zip_path)
            try:
                zip_path.unlink(missing_ok=True)
            except OSError:
                pass
        if progress_cb:
            progress_cb(1.0, "Setup complete!")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _style_dark_titlebar(win):
    try:
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        dwm = ctypes.windll.dwmapi
        for attr, val in ((20, 1), (19, 1), (35, 0x00181b1b), (36, 0x00808c8f), (34, 0x001f6b5d)):
            v = ctypes.c_int(val)
            dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), ctypes.c_int(attr), ctypes.byref(v), ctypes.sizeof(v))
    except Exception:
        pass


def run_setup_dialog(missing, icon_path=None):
    """Show first-run setup window. Returns True if all missing tools were installed."""
    result = {"ok": False}
    cancel_event = threading.Event()
    running = {"active": False}

    root = tk.Tk()
    root.withdraw()
    root.title("RawFrame — First-Run Setup")
    root.configure(bg=BG)
    root.resizable(False, False)
    if icon_path and Path(icon_path).is_file():
        try:
            root.iconbitmap(str(icon_path))
        except Exception:
            pass

    names = []
    size_mb = 0
    if "ffmpeg" in missing:
        names.append("FFmpeg (~114 MB)")
        size_mb += 114
    if "rife" in missing:
        names.append("RIFE AI Engine (~411 MB)")
        size_mb += 411

    pad = tk.Frame(root, bg=BG, padx=22, pady=18)
    pad.pack(fill="both", expand=True)

    tk.Label(pad, text="FIRST-RUN SETUP", font=(FONT, 11, "bold"), fg=ACCENT, bg=BG, anchor="w").pack(fill="x")
    tk.Label(
        pad,
        text="RawFrame needs the following tools to enhance videos:\n• " + "\n• ".join(names)
        + f"\n\nDownload automatically into your local app folder (~{size_mb} MB)?",
        font=(FONT, 9), fg=TEXT, bg=BG, justify="left", anchor="w", wraplength=400,
    ).pack(fill="x", pady=(8, 12))

    bar_bg = tk.Canvas(pad, width=400, height=10, bg=WELL, highlightthickness=1, highlightbackground=EDGE)
    bar_bg.pack(fill="x", pady=(0, 6))
    bar_fill = bar_bg.create_rectangle(0, 0, 0, 10, fill=ACCENT, width=0)

    status_var = tk.StringVar(value=f"Destination: {tools_root()}")
    status_lbl = tk.Label(pad, textvariable=status_var, font=(MONO, 8), fg=SUB, bg=BG, anchor="w")
    status_lbl.pack(fill="x", pady=(0, 14))

    btns = tk.Frame(pad, bg=BG)
    btns.pack(fill="x")

    def on_cancel():
        if running["active"]:
            cancel_event.set()
            status_var.set("Cancelling...")
            cancel_btn.configure(state="disabled")
        else:
            root.destroy()

    def on_start():
        if running["active"]:
            return
        running["active"] = True
        start_btn.configure(state="disabled", text="Downloading...")

        def progress(frac, msg):
            def _ui():
                bar_bg.coords(bar_fill, 0, 0, max(0, min(400, int(400 * frac))), 10)
                status_var.set(msg)
            root.after(0, _ui)

        def worker():
            try:
                install_tools(missing, progress_cb=progress, cancel_event=cancel_event)
                result["ok"] = True
                root.after(250, root.destroy)
            except InterruptedError:
                root.after(0, root.destroy)
            except Exception as e:
                def _err(msg=str(e)):
                    running["active"] = False
                    status_lbl.configure(fg=RED)
                    status_var.set(f"Error: {msg}")
                    start_btn.configure(state="normal", text="Retry Download")
                    cancel_btn.configure(state="normal")
                root.after(0, _err)

        threading.Thread(target=worker, daemon=True).start()

    start_btn = tk.Button(
        btns, text="Download & Set Up", command=on_start,
        font=(FONT, 9, "bold"), bg=ACCENT, fg="#10120a", activebackground="#e7ff75",
        relief="flat", padx=16, pady=7, cursor="hand2",
    )
    start_btn.pack(side="left")

    cancel_btn = tk.Button(
        btns, text="Cancel", command=on_cancel,
        font=(FONT, 9), bg=CARD, fg=TEXT, activebackground=EDGE, activeforeground=TEXT,
        relief="flat", padx=14, pady=7, cursor="hand2",
    )
    cancel_btn.pack(side="right")

    root.protocol("WM_DELETE_WINDOW", on_cancel)
    root.update_idletasks()
    w, h = root.winfo_reqwidth(), root.winfo_reqheight()
    sx, sy = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"+{(sx - w) // 2}+{(sy - h) // 2}")
    _style_dark_titlebar(root)
    root.deiconify()
    root.update()
    _style_dark_titlebar(root)
    root.mainloop()
    return result["ok"]

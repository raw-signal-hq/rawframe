"""RawFrame - interactive Before / After split-frame preview window.

Extracts a single frame at the chosen timestamp, renders a fast matching preview of the selected
Clarity + Deband, TikTok Pro Look, and 2x AI sharpening settings, and lets the user drag a
vertical acid-lime divider across the frame before committing to a full render.
"""
import io
import subprocess
import tkinter as tk
from pathlib import Path

from PIL import Image, ImageTk

from media import NO_WINDOW, probe

BG, WELL, CARD, EDGE, TEXT, SUB, ACCENT = "#1b1b18", "#0c0c0a", "#161613", "#26261f", "#e9e6dc", "#8f8c80", "#d7ff3e"
FONT, MONO = "Segoe UI", "Cascadia Mono"
MAX_W, MAX_H = 880, 495


def _extract_png(src, timestamp_s, vf):
    cmd = [
        "ffmpeg", "-hide_banner", "-v", "error", "-ss", f"{max(0.0, timestamp_s):.3f}",
        "-i", str(src), "-frames:v", "1", "-vf", vf, "-f", "image2pipe", "-vcodec", "png", "-",
    ]
    r = subprocess.run(cmd, capture_output=True, timeout=20, creationflags=NO_WINDOW)
    if r.returncode != 0 or not r.stdout:
        raise RuntimeError(r.stderr.decode("utf-8", errors="replace")[-200:] or "Could not extract frame")
    return Image.open(io.BytesIO(r.stdout)).convert("RGB")


def render_pair(src, timestamp_s, enhance=False, upscale=False, look="none"):
    """Return (before_pil, after_pil) sized to fit inside MAX_W x MAX_H."""
    base_scale = f"scale='min({MAX_W},iw)':'min({MAX_H},ih)':force_original_aspect_ratio=decrease:flags=lanczos"
    before = _extract_png(src, timestamp_s, base_scale)

    filters = []
    if enhance:
        # Light deband approximation + CAS adaptive sharpening
        filters.append("gradfun=strength=1.2:radius=8")
        filters.append("cas=strength=0.35")
    if look == "tiktok":
        # Matches tiktok_gaming.glsl: anti-crush black lift + OLED contrast + saturation + slight cool shadow
        filters.append("eq=brightness=0.02:contrast=1.08:saturation=1.10:gamma=1.04")
        filters.append("colorbalance=bs=0.04:rs=-0.015")
    if upscale:
        filters.append("unsharp=5:5:0.45:5:5:0.0")
    filters.append(base_scale)
    after = _extract_png(src, timestamp_s, ",".join(filters))
    if after.size != before.size:
        after = after.resize(before.size, Image.Resampling.LANCZOS)
    return before, after


def open_preview(parent, src, *, enhance=False, upscale=False, look="none", style_fn=None):
    """Open a modal Before / After split preview window for `src`."""
    src = Path(src)
    try:
        info = probe(src)
        duration = max(0.1, float(info.get("duration") or 1.0))
    except Exception:
        duration = 1.0

    win = tk.Toplevel(parent)
    win.title(f"RawFrame Preview — {src.name}")
    win.configure(bg=BG, padx=14, pady=12)
    win.resizable(False, False)
    if style_fn:
        win.update_idletasks()
        style_fn(win)

    tags = []
    if enhance:
        tags.append("Clarity + Deband")
    if look == "tiktok":
        tags.append("TikTok Pro Look")
    if upscale:
        tags.append("2x AI (preview sharpen)")
    label_after = " + ".join(tags) if tags else "Unfiltered (no look active)"

    head = tk.Frame(win, bg=BG)
    head.pack(fill="x", pady=(0, 8))
    tk.Label(head, text="BEFORE", font=(MONO, 9, "bold"), fg=SUB, bg=BG).pack(side="left")
    tk.Label(head, text="drag the lime bar to compare", font=(FONT, 8), fg=SUB, bg=BG).pack(side="left", padx=12)
    tk.Label(head, text=f"AFTER: {label_after}", font=(MONO, 9, "bold"), fg=ACCENT, bg=BG).pack(side="right")

    state = {"before": None, "after": None, "photo": None, "split": 0.5, "w": MAX_W, "h": MAX_H}
    canvas = tk.Canvas(win, width=MAX_W, height=MAX_H, bg=WELL, highlightthickness=1, highlightbackground=EDGE,
                       cursor="sb_h_double_arrow")
    canvas.pack()

    def draw_split():
        b, a = state["before"], state["after"]
        if b is None or a is None:
            return
        w, h = b.size
        sx = max(1, min(w - 1, int(round(w * state["split"]))))
        comp = a.copy()
        comp.paste(b.crop((0, 0, sx, h)), (0, 0))
        state["photo"] = ImageTk.PhotoImage(comp)
        canvas.configure(width=w, height=h)
        canvas.delete("all")
        canvas.create_image(0, 0, anchor="nw", image=state["photo"])
        canvas.create_line(sx, 0, sx, h, fill=ACCENT, width=2)
        canvas.create_oval(sx - 9, h // 2 - 9, sx + 9, h // 2 + 9, fill=ACCENT, outline="#0c0c0a", width=2)

    def on_drag(event):
        w = max(1, canvas.winfo_width())
        state["split"] = max(0.02, min(0.98, event.x / w))
        draw_split()

    canvas.bind("<Button-1>", on_drag)
    canvas.bind("<B1-Motion>", on_drag)

    bar = tk.Frame(win, bg=BG)
    bar.pack(fill="x", pady=(8, 0))
    status = tk.Label(bar, text="Loading frame…", font=(MONO, 8), fg=SUB, bg=BG)
    status.pack(side="right", padx=(10, 0))
    ts_var = tk.DoubleVar(value=min(duration * 0.25, duration - 0.05))

    def load_frame(*_):
        ts = float(ts_var.get())
        status.configure(text=f"{ts:.1f}s / {duration:.1f}s  loading…")
        win.update_idletasks()
        try:
            b, a = render_pair(src, ts, enhance=enhance, upscale=upscale, look=look)
            state["before"], state["after"] = b, a
            state["w"], state["h"] = b.size
            draw_split()
            status.configure(text=f"{ts:.1f}s / {duration:.1f}s")
        except Exception as e:
            status.configure(text=f"Error: {str(e)[:60]}")

    scale = tk.Scale(
        bar, from_=0.0, to=max(0.1, round(duration - 0.05, 2)), resolution=0.1,
        orient="horizontal", variable=ts_var, showvalue=False,
        bg=BG, fg=TEXT, troughcolor=WELL, activebackground=ACCENT, highlightthickness=0, bd=0,
    )
    scale.pack(side="left", fill="x", expand=True)
    scale.bind("<ButtonRelease-1>", load_frame)
    win.after(60, load_frame)
    return win

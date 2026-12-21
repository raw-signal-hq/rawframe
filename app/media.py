"""RawFrame engine - what a video file says about itself (ffprobe), nothing is changed.

Moved here unchanged from service.py; service.py imports the names back, so service.probe and the
rest work as before.
"""
import json
import subprocess

from errors import EnhanceError

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console flashes under pythonw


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
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries",
             "stream=codec_type,codec_name,pix_fmt,r_frame_rate,avg_frame_rate,nb_frames,width,height,"
             "color_space,color_primaries,color_transfer,color_range,sample_rate,start_time,duration,bit_rate"
             ":format=duration,bit_rate",
             "-of", "json", str(path)],
            capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        raise EnhanceError("INVALID_VIDEO", "ffprobe timed out reading the video.", 400) from None
    except OSError as e:
        raise EnhanceError("INVALID_VIDEO", f"Could not run ffprobe: {e}", 400) from None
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

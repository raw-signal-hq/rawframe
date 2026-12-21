"""RawFrame - non-blocking GitHub Releases update checker (no telemetry, fails silently)."""
import json
import re
import threading
import urllib.request

REPO = "raw-signal-hq/rawframe"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"


def parse_version(text):
    """Parse 'v2.4.1' or '2.4.1' into a comparable integer tuple (2, 4, 1)."""
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", str(text or ""))
    return tuple(int(p) for p in m.groups()) if m else (0, 0, 0)


def check_latest_release(current_version, timeout=5):
    """Return {'version': '2.5.0', 'url': 'https://...'} if a newer release exists, else None."""
    try:
        req = urllib.request.Request(
            API_URL,
            headers={"Accept": "application/vnd.github+json", "User-Agent": f"RawFrame/{current_version}"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
        tag = str(data.get("tag_name") or "").strip()
        url = str(data.get("html_url") or "").strip()
        if not tag or not url.startswith("https://github.com/"):
            return None
        if parse_version(tag) > parse_version(current_version):
            return {"version": tag.lstrip("v"), "tag": tag, "url": url}
    except Exception:
        return None
    return None


def check_async(current_version, callback):
    """Check GitHub Releases on a daemon thread; calls callback(info) only when an update exists."""
    def worker():
        found = check_latest_release(current_version)
        if found:
            try:
                callback(found)
            except Exception:
                pass

    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return t

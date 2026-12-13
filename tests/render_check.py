"""Render one clip through the RawFrame engine as a job and report what came out.

    python tests/render_check.py <clip> [fps=120] [encoder=h264_nvenc] [cq=16]

Starts the engine from app/service.py on port 8796 with its own output folder
(tests/tmp/report) and options file, so the app that is open and the real Videos\\RawFrame
folder are not touched. Prints the ffprobe facts of the finished file, the audio sync, and
what happens when that file is patched or sent through the app again (it must not change).
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP_DIR = HERE.parent / "app"
OUT = HERE / "tmp" / "report"
PORT = 8796
BASE = f"http://127.0.0.1:{PORT}"


def ask(method, path, body=None):
    request = urllib.request.Request(BASE + path, data=body, method=method)
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.loads(response.read())


def probe(path, entries, stream=None):
    cmd = ["ffprobe", "-v", "error"]
    if stream:
        cmd += ["-select_streams", stream]
    cmd += ["-show_entries", entries, "-of", "json", str(path)]
    return json.loads(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)


def sha(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def wait(job_id):
    while True:
        state = ask("GET", f"/jobs/{job_id}")
        if state["stage"] in ("done", "error"):
            return state
        time.sleep(0.5)


def main():
    src = Path(sys.argv[1])
    fps = sys.argv[2] if len(sys.argv) > 2 else "120"
    encoder = sys.argv[3] if len(sys.argv) > 3 else "h264_nvenc"
    cq = sys.argv[4] if len(sys.argv) > 4 else "16"
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    env = {**os.environ, "RAWFRAME_PORT": str(PORT), "RAWFRAME_OUTPUT_DIR": str(OUT), "RAWFRAME_SETTINGS": str(OUT / "settings.json")}
    engine = subprocess.Popen([sys.executable, str(APP_DIR / "service.py")], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(80):
            try:
                version = ask("GET", "/status")["version"]
                break
            except OSError:
                time.sleep(0.25)
        else:
            raise SystemExit("the engine did not start")

        source = probe(src, "stream=codec_type,codec_name,width,height,avg_frame_rate,sample_rate,start_time:format=duration,size")
        started = time.time()
        made = ask("POST", f"/jobs?name=check1080.mp4&fps={fps}&encoder={encoder}&cq={cq}", src.read_bytes())
        state = wait(made["id"])
        if state["stage"] != "done":
            raise SystemExit(f"render failed: {state['error']}")
        out = OUT / state["output"]["name"]
        took = time.time() - started

        video = probe(out, "stream=codec_name,profile,width,height,pix_fmt,r_frame_rate,avg_frame_rate,nb_frames,bit_rate,"
                           "color_range,color_space,color_primaries,color_transfer,start_time,duration", "v:0")["streams"][0]
        audio = (probe(out, "stream=codec_name,profile,sample_rate,channels,bit_rate,start_time,duration", "a:0")["streams"] or [{}])[0]
        whole = probe(out, "format=size,bit_rate,duration")["format"]
        result = state["result"]
        sys.path.insert(0, str(APP_DIR))
        import service  # noqa: E402  (read-only helpers: the header value, the patch)

        print(f"engine {version}, source {src.name}: " + json.dumps(source["streams"]))
        print(f"rendered in {took:.1f} s -> {out.name}")
        print(f"  video           {video['codec_name']} {video['profile']}, {video['width']}x{video['height']}, {video['nb_frames']} frames")
        print(f"  avg_frame_rate  {video['avg_frame_rate']}   (r_frame_rate {video['r_frame_rate']})")
        print(f"  pix_fmt         {video['pix_fmt']}")
        print(f"  color_space     {video.get('color_space')}   (primaries {video.get('color_primaries')}, transfer {video.get('color_transfer')}, "
              f"range {video.get('color_range')})")
        print(f"  bit_rate        {int(video['bit_rate']) / 1e6:.2f} Mbps video, {int(whole['bit_rate']) / 1e6:.2f} Mbps whole file "
              f"(ceiling {service.bitrate_ceiling(int(video['width']), int(video['height']), int(fps), 'hevc' if 'hevc' in encoder else 'h264') / 1e6:.1f} Mbps)")
        print(f"  audio           {audio.get('codec_name')} {audio.get('profile')}, {audio.get('sample_rate')} Hz, {audio.get('channels')} ch, "
              f"{int(audio.get('bit_rate', 0)) / 1000:.0f} kbps, copied untouched: {result.get('audio_copied')}")
        print(f"  audio sync      video starts {video['start_time']} s, audio starts {audio.get('start_time')} s; "
              f"offset {result.get('av_offset_ms')} ms (source {result.get('source_av_offset_ms')} ms, expected {result.get('expected_av_offset_ms')} ms); "
              f"durations {video['duration']} / {audio.get('duration')} s")
        print(f"  file size       {int(whole['size'])} bytes ({int(whole['size']) / 1048576:.2f} MB), duration {whole['duration']} s")
        head = out.read_bytes()[:4096]
        print(f"  faststart       {'yes' if head.find(b'moov') != -1 and head.find(b'moov') < 4096 else 'no'} (moov at byte {head.find(b'moov') - 4})")
        print(f"  post-patch check  header value {service.tkhd_value(out)}, patched {result.get('patched')}, playable {result.get('playable')}")

        # re-inject: the finished file goes through every patch path again and must stay the same file
        before = sha(out)
        again = service.patch_tkhd(out)
        after_engine = sha(out)
        node = subprocess.run(["node", "-e", """
const mp4 = require(process.argv[1]);
const fs = require("fs");
const crypto = require("crypto");
(async () => {
  const file = new File([fs.readFileSync(process.argv[2])], "x.mp4", { type: "video/mp4" });
  const result = await mp4.patchFile(file);
  const bytes = Buffer.from(await result.file.arrayBuffer());
  console.log(JSON.stringify({ status: result.status, sameObject: result.file === file, sha: crypto.createHash("sha256").update(bytes).digest("hex") }));
})();""", str(HERE.parent / "extension" / "mp4.js"), str(out)], capture_output=True, text=True, check=True)
        extension = json.loads(node.stdout)
        made = ask("POST", "/jobs?name=again.mp4&fps=patch", out.read_bytes())
        second = wait(made["id"])
        resent = OUT / second["output"]["name"] if second.get("output") else None
        print("re-inject (no double patch):")
        print(f"  engine patch_tkhd on the finished file  -> returned {again}, file unchanged: {after_engine == before}")
        print(f"  extension mp4.js patchFile              -> status {extension['status']}, same File object: {extension['sameObject']}, "
              f"bytes unchanged: {extension['sha'] == before}")
        print(f"  sent through the app again (PATCH ONLY) -> {second['stage']}, byte-identical copy: {bool(resent) and sha(resent) == before}, "
              f"header value {service.tkhd_value(resent) if resent else None}")
        ok = after_engine == before and extension["status"] == "already" and extension["sha"] == before and resent and sha(resent) == before
        print("RESULT: " + ("no double patch on any path" if ok else "DOUBLE PATCH OR CHANGE DETECTED"))
        return 0 if ok else 1
    finally:
        engine.terminate()


if __name__ == "__main__":
    sys.exit(main())

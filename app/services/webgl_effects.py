"""Offline Three.js video post-processing via a private, per-render loopback pipe."""

import hashlib
import json
import math
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from fractions import Fraction
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from app.utils import utils

STYLES = ("radial-ripple", "prism-sweep", "angular-halo")


def profile(identity: str, index: int = 0) -> tuple[int, float]:
    digest = hashlib.sha256(identity.encode()).digest()
    return (digest[0] + index) % len(STYLES), (
        int.from_bytes(digest[1:5], "big") / (1 << 32) * math.tau + index * 1.618
    ) % math.tau


def enabled() -> bool:
    return os.getenv("MPT_TYPE_BEAT_WEBGL", "").strip() == "1"


def render(
    source: str, output: str, *, identity: str, index: int = 0, bpm: float = 0
) -> str:
    """Preserve frame order, rate, dimensions and audio; publish no partial file."""
    source_path, destination = Path(source).resolve(strict=True), Path(output)
    if source_path == destination.resolve():
        raise ValueError("WebGL source and output must be different files")
    packages = Path(utils.storage_dir("webgl-runtime")) / "node_modules" / "three"
    chrome = (
        os.getenv("MPT_WEBGL_CHROME")
        or shutil.which("google-chrome")
        or shutil.which("chromium")
    )
    ffprobe = shutil.which("ffprobe")
    if not chrome or not ffprobe or not (packages / "package.json").is_file():
        raise RuntimeError(
            "WebGL setup requires Chrome, ffprobe and three@0.179.1 in storage/webgl-runtime"
        )
    build = packages / "build"
    if (
        json.loads((packages / "package.json").read_text(encoding="utf-8"))["version"]
        != "0.179.1"
    ):
        raise RuntimeError("WebGL setup requires three@0.179.1")
    scripts = {
        "render.js": Path(__file__)
        .with_name("webgl")
        .joinpath("render.js")
        .read_bytes(),
        **{
            name: (build / name).read_bytes()
            for name in ("three.module.js", "three.core.js")
        },
    }
    ffmpeg = utils.get_ffmpeg_binary()
    data = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,avg_frame_rate",
            "-of",
            "json",
            str(source_path),
        ],
        check=True,
        capture_output=True,
        timeout=20,
    )
    stream = json.loads(data.stdout)["streams"][0]
    width, height = stream["width"], stream["height"]
    rate = Fraction(stream["avg_frame_rate"])
    if (
        width % 2
        or height % 2
        or not (0 < width <= 3840 and 0 < height <= 3840 and 0 < rate <= 120)
    ):
        raise ValueError("Unsupported WebGL video dimensions or frame rate")
    style, phase = profile(identity, index)
    settings = json.dumps(
        dict(
            width=width,
            height=height,
            fps=float(rate),
            style=style,
            phase=phase,
            bpm=bpm if math.isfinite(bpm) and 0 < bpm <= 400 else 90,
        )
    ).encode()
    size = width * height * 4
    prefix = f"/{secrets.token_urlsafe(24)}/"
    done = threading.Event()
    state = {"read": 0, "written": 0, "eof": False, "ok": False}

    class Bridge(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        timeout = 30

        def log_message(self, *_args):
            pass

        def reply(self, status, body=b"", kind="application/octet-stream"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.close_connection = True
            self.send_header(
                "Content-Security-Policy", "default-src 'self'; object-src 'none'"
            )
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            resource = (
                self.path.removeprefix(prefix) if self.path.startswith(prefix) else None
            )
            if resource == "":
                self.reply(
                    200,
                    b'<!doctype html><script type="module" src="render.js"></script>',
                    "text/html",
                )
            elif resource in scripts:
                self.reply(200, scripts[resource], "text/javascript")
            elif resource == "settings":
                self.reply(200, settings, "application/json")
            elif resource == "frame" and state["read"] == state["written"]:
                frame = decoder.stdout.read(size)
                if len(frame) == size:
                    state["read"] += 1
                    self.reply(200, frame)
                elif not frame:
                    state["eof"] = True
                    self.reply(204)
                else:
                    done.set()
                    self.reply(500)
            else:
                self.reply(404)

        def do_POST(self):
            if (
                self.path == prefix + "frame"
                and self.headers.get("Content-Length") == str(size)
                and state["read"] == state["written"] + 1
            ):
                data = self.rfile.read(size)
                if len(data) != size:
                    done.set()
                    self.reply(400)
                    return
                encoder.stdin.write(data)
                state["written"] += 1
                self.reply(200)
            elif (
                self.path == prefix + "done"
                and state["eof"]
                and state["read"] == state["written"] > 0
            ):
                self.reply(200)
                state["ok"] = True
                done.set()
            elif self.path == prefix + "error":
                length = self.headers.get("Content-Length", "")
                if length.isdecimal() and 0 < int(length) <= 1024:
                    state["error"] = self.rfile.read(int(length)).decode(
                        errors="replace"
                    )
                self.reply(200)
                done.set()
            else:
                self.close_connection = True
                self.reply(400)

    with tempfile.TemporaryDirectory(
        prefix="mpt-webgl-",
        dir=destination.resolve().parent,
        ignore_cleanup_errors=True,
    ) as tmp:
        work = Path(tmp)
        staged = work / "output.mp4"
        with (
            (work / "errors.log").open("w+b") as errors,
            ThreadingHTTPServer(("127.0.0.1", 0), Bridge) as server,
        ):
            jobs = []
            try:
                decoder = subprocess.Popen(
                    [
                        ffmpeg,
                        "-v",
                        "error",
                        "-nostdin",
                        "-threads",
                        "2",
                        "-i",
                        str(source_path),
                        "-an",
                        "-vf",
                        f"fps={rate}",
                        "-pix_fmt",
                        "rgba",
                        "-threads",
                        "2",
                        "-f",
                        "rawvideo",
                        "pipe:1",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=errors,
                )
                jobs.append(decoder)
                encoder = subprocess.Popen(
                    [
                        ffmpeg,
                        "-v",
                        "error",
                        "-nostdin",
                        "-f",
                        "rawvideo",
                        "-pixel_format",
                        "rgba",
                        "-video_size",
                        f"{width}x{height}",
                        "-framerate",
                        str(rate),
                        "-i",
                        "pipe:0",
                        "-i",
                        str(source_path),
                        "-map",
                        "0:v:0",
                        "-map",
                        "1:a?",
                        "-c:a",
                        "copy",
                        "-vf",
                        "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p",
                        "-colorspace",
                        "bt709",
                        "-color_trc",
                        "iec61966-2-1",
                        "-color_primaries",
                        "bt709",
                        "-c:v",
                        "libx264",
                        "-preset",
                        "veryfast",
                        "-crf",
                        "18",
                        "-threads",
                        "4",
                        "-movflags",
                        "+faststart",
                        str(staged),
                    ],
                    stdin=subprocess.PIPE,
                    stderr=errors,
                )
                jobs.append(encoder)
                browser = subprocess.Popen(
                    [
                        chrome,
                        "--headless",
                        "--ozone-platform=headless",
                        f"--user-data-dir={work / 'chrome'}",
                        "--no-first-run",
                        "--no-proxy-server",
                        "--disable-background-networking",
                        "--use-gl=angle",
                        f"--use-angle={os.environ.get('MPT_WEBGL_ANGLE', 'default')}",
                        f"http://127.0.0.1:{server.server_port}{prefix}",
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=errors,
                    env={
                        key: val
                        for key, val in os.environ.items()
                        if key not in {"WAYLAND_DISPLAY", "XDG_SESSION_TYPE"}
                    },
                )
                jobs.append(browser)

                def serve():
                    while not done.is_set():
                        server.handle_request()

                server.timeout = 0.5
                thread = threading.Thread(target=serve, daemon=True)
                thread.start()
                deadline = time.monotonic() + 1800
                while not done.wait(0.25):
                    if browser.poll() is not None or time.monotonic() >= deadline:
                        break
                if not state["ok"]:
                    errors.seek(0, os.SEEK_END)
                    errors.seek(max(0, errors.tell() - 1800))
                    raise RuntimeError(
                        f"Three.js video render failed: {state.get('error', '')} {errors.read().decode(errors='replace')}"
                    )
                encoder.stdin.close()
                if decoder.wait(timeout=10) or encoder.wait(timeout=60):
                    raise RuntimeError("FFmpeg failed to finish the Three.js video")
                os.replace(staged, destination)
            finally:
                done.set()
                for job in jobs:
                    if job.poll() is None:
                        job.kill()
                    job.wait()
                if "thread" in locals():
                    thread.join(timeout=3)
    return STYLES[style]


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(
        description="Bake Three.js WebGL effects into a local CFR MP4.",
        epilog="Install the pinned runtime with: npm install --prefix storage/webgl-runtime "
        "--ignore-scripts --save-exact three@0.179.1. Set MPT_WEBGL_ANGLE to select a Chrome "
        "ANGLE backend, and MPT_TYPE_BEAT_WEBGL=1 to enable in the MPT type-beat pipeline.",
    )
    parser.add_argument("source")
    parser.add_argument("output")
    parser.add_argument("--seed", required=True)
    parser.add_argument("--index", type=int, default=0)
    parser.add_argument("--bpm", type=float, default=0)
    args = parser.parse_args()
    print(
        render(
            args.source, args.output, identity=args.seed, index=args.index, bpm=args.bpm
        )
    )

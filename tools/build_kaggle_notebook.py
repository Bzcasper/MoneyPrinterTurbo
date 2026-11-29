"""Build the Kaggle notebook and kernel metadata for MoneyPrinterTurbo."""

import json
import sys
from pathlib import Path

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "/tmp/mpt-kaggle")
OUT.mkdir(parents=True, exist_ok=True)

BRANCH = sys.argv[2] if len(sys.argv) > 2 else "codex/kaggle-20261129"
SECRETS_DATASET = "aitoolpool/mpt-kaggle-secrets"


def md(text):
    return {
        "cell_type": "markdown",
        "metadata": {},
        "source": text.splitlines(keepends=True),
    }


def code(text):
    return {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": text.splitlines(keepends=True),
    }


cells = []

cells.append(
    md("""# MoneyPrinterTurbo on Kaggle (GPU)

Runs the customized **MoneyPrinterTurbo** (upstream `harry0703/MoneyPrinterTurbo` rebased onto our
`Bzcasper/MoneyPrinterTurbo` customizations) inside a private Kaggle GPU kernel and exposes the
Streamlit WebUI through an ngrok tunnel.

What this notebook does:

1. Clones the pinned branch of our fork.
2. Installs the project in editable mode plus `pyngrok`.
3. Reads credentials from a private Kaggle dataset (never from the notebook text).
4. Writes a `config.toml` with a working LLM provider and GPU Whisper settings.
5. Downloads `faster-whisper` **large-v3** and benchmarks the batched GPU path.
6. Starts the WebUI and prints the public URL.
7. Keeps the kernel alive so the tunnel stays up.
""")
)

cells.append(md("## 1. Environment check"))
cells.append(
    code("""import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

print("Python:", sys.version.split()[0])
probe = subprocess.run(
    ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader"],
    capture_output=True,
    text=True,
)
print("GPU:", probe.stdout.strip() or probe.stderr.strip() or "none")
print("ffmpeg:", shutil.which("ffmpeg") or "missing")
""")
)

cells.append(md("## 2. Clone our MoneyPrinterTurbo fork"))
cells.append(
    code(f'''# Cloned outside /kaggle/working so the large git pack never ends up in the
# notebook output that `kaggle kernels output` has to download.
REPO_DIR = Path("/kaggle/temp/MoneyPrinterTurbo")
REPO_URL = "https://github.com/Bzcasper/MoneyPrinterTurbo.git"
BRANCH = "{BRANCH}"

if (REPO_DIR / ".git").is_dir():
    subprocess.run(
        ["git", "-C", str(REPO_DIR), "fetch", "--depth", "1", "origin", BRANCH], check=True
    )
    subprocess.run(["git", "-C", str(REPO_DIR), "checkout", "-f", "FETCH_HEAD"], check=True)
else:
    subprocess.run(
        [
            "git",
            "clone",
            "--depth",
            "1",
            "--branch",
            BRANCH,
            "--single-branch",
            REPO_URL,
            str(REPO_DIR),
        ],
        check=True,
    )

head = subprocess.run(
    ["git", "-C", str(REPO_DIR), "log", "-1", "--oneline"], capture_output=True, text=True
).stdout.strip()
print("HEAD:", head)
os.chdir(REPO_DIR)
''')
)

cells.append(
    md("""## 3. Install dependencies

The project is installed in editable mode so the WebUI imports the cloned source. `pyngrok` provides
the tunnel and `tomli-w` lets the next cell rewrite `config.toml` from the shipped example.
""")
)
cells.append(
    code("""subprocess.run(
    [sys.executable, "-m", "pip", "install", "-q", "--upgrade", "pip", "setuptools", "wheel"],
    check=True,
)
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", str(REPO_DIR)], check=True)
subprocess.run(
    [sys.executable, "-m", "pip", "install", "-q", "pyngrok", "tomli-w"], check=True
)

try:
    import faster_whisper

    print("faster-whisper:", faster_whisper.__version__)
except Exception as error:  # pragma: no cover - diagnostic only
    print("faster-whisper import failed:", error)

try:
    import pyngrok

    print("pyngrok:", pyngrok.__version__)
except Exception as error:  # pragma: no cover - diagnostic only
    print("pyngrok import failed:", error)
""")
)

cells.append(
    md(f"""## 4. Load credentials

Credentials come from the private Kaggle dataset `{SECRETS_DATASET}` (`secrets.json`), with a fallback
to Kaggle notebook secrets. Nothing is printed.
""")
)
cells.append(
    code(f"""SECRETS_FILE_CANDIDATES = [
    Path("/kaggle/input/mpt-kaggle-secrets/secrets.json"),
    Path("/kaggle/input/moneyprinterturbo-kaggle-secrets/secrets.json"),
    Path("/kaggle/input/mpt-secrets/secrets.json"),
]

secrets = {{}}
for candidate in SECRETS_FILE_CANDIDATES:
    if candidate.is_file():
        secrets = json.loads(candidate.read_text())
        print("loaded secrets from", candidate)
        break

if not secrets:
    try:
        from kaggle_secrets import UserSecretsClient

        client = UserSecretsClient()
        for name in ("ngrok_authtoken", "llm_api_key", "llm_base_url", "llm_model"):
            try:
                secrets[name] = client.get_secret(name)
            except Exception:
                pass
        print("loaded secrets from Kaggle notebook secrets")
    except Exception as error:
        print("no secrets available:", error)

NGROK_AUTHTOKEN = (secrets.get("ngrok_authtoken") or "").strip()
LLM_API_KEY = (secrets.get("llm_api_key") or "").strip()
LLM_BASE_URL = (secrets.get("llm_base_url") or "").strip()
LLM_MODEL = (secrets.get("llm_model") or "").strip()
print("ngrok token:", "set" if NGROK_AUTHTOKEN else "MISSING")
print("llm key:", "set" if LLM_API_KEY else "MISSING", "| model:", LLM_MODEL or "-")
""")
)

cells.append(
    md("""## 5. Write `config.toml`

Starts from the shipped `config.example.toml`, then sets:

* `llm_provider` with the router credentials from the secrets dataset.
* `subtitle_provider = "whisper"` with **large-v3** on CUDA (`float16`) and batched decoding.
* Pexels/Pixabay stay empty; paste your own material keys in the WebUI when you need stock footage.
""")
)
cells.append(
    code("""import tomllib

import tomli_w

config_path = REPO_DIR / "config.toml"
example_path = REPO_DIR / "config.example.toml"

with example_path.open("rb") as handle:
    settings = tomllib.load(handle)

app = settings.setdefault("app", {})
app["llm_provider"] = "oneapi"
app["oneapi_api_key"] = LLM_API_KEY
app["oneapi_base_url"] = LLM_BASE_URL or "https://router.bynara.id/v1"
app["oneapi_model_name"] = LLM_MODEL or "agnes-2.5-flash"
app["subtitle_provider"] = "whisper"
app["video_source"] = app.get("video_source") or "pexels"
app["enable_redis"] = False
app["endpoint"] = ""

whisper = settings.setdefault("whisper", {})
whisper["model_size"] = "large-v3"
whisper["device"] = "cuda"
whisper["compute_type"] = "float16"
whisper["batch_size"] = 16

with config_path.open("wb") as handle:
    tomli_w.dump(settings, handle)

# The app config is loaded at import time. Patch the in-memory config so later
# cells in this same kernel see the credentials we just wrote.
try:
    from app.config import config as app_cfg

    app_cfg.app.update(
        {
            "llm_provider": app["llm_provider"],
            "oneapi_api_key": app["oneapi_api_key"],
            "oneapi_base_url": app["oneapi_base_url"],
            "oneapi_model_name": app["oneapi_model_name"],
            "subtitle_provider": app["subtitle_provider"],
            "enable_redis": False,
        }
    )
    print("patched in-memory app config")
except Exception as error:  # noqa: BLE001 - diagnostic only
    print("config patch skipped:", error)

print("wrote", config_path)
print(
    "llm:",
    app["llm_provider"],
    app["oneapi_model_name"],
    app["oneapi_base_url"],
    "| key set:",
    bool(app["oneapi_api_key"]),
)
print(
    "whisper:",
    whisper["model_size"],
    whisper["device"],
    whisper["compute_type"],
    "batch",
    whisper["batch_size"],
)
""")
)

cells.append(
    md("""## 6. Whisper large-v3: download and benchmark

The model is pulled once into the Kaggle cache. The batched pipeline decodes several VAD chunks in
parallel, which is what makes large-v3 usable interactively on a single GPU.
""")
)
cells.append(
    code("""import ctypes
import glob
import importlib.util


def preload_cuda_libs():
    '''Preload CUDA libs so ctranslate2 can dlopen them in this process.'''
    patterns = [
        "/usr/local/cuda*/targets/*/lib/libcublas.so.*",
        "/usr/local/cuda*/targets/*/lib/libcublasLt.so.*",
        "/usr/local/cuda*/lib*/libcublas.so.*",
        "/usr/local/cuda*/lib*/libcublasLt.so.*",
        "/usr/lib/*-linux-gnu/libcublas.so.*",
        "/usr/lib/*-linux-gnu/libcublasLt.so.*",
    ]
    for spec_name in (
        "nvidia.cublas.lib",
        "nvidia.cudnn.lib",
        "nvidia.cuda_runtime.lib",
        "nvidia.cuda_nvrtc.lib",
    ):
        spec = importlib.util.find_spec(spec_name)
        if spec and spec.submodule_search_locations:
            for location in spec.submodule_search_locations:
                patterns.append(str(Path(location) / "*.so*"))
    candidates = []
    for pattern in patterns:
        candidates.extend(glob.glob(pattern))
    # Load Lt before base cublas; load any other nvidia .so.12 as best-effort.
    def priority(path):
        name = Path(path).name
        if "cublasLt" in name:
            return (0, name)
        if "libcublas.so" in name:
            return (1, name)
        if ".so.12" in name or ".so.11" in name:
            return (2, name)
        return (3, name)

    loaded = []
    for path in sorted(set(candidates), key=priority):
        name = Path(path).name
        if not any(token in name for token in ("cublas", "cudnn", "nvrtc", "cufft", "curand")):
            continue
        try:
            ctypes.CDLL(path, mode=ctypes.RTLD_GLOBAL)
            loaded.append(name)
        except OSError:
            pass
    return loaded


preloaded = preload_cuda_libs()
print("preloaded cuda libs:", preloaded or "(none found)")

from faster_whisper import BatchedInferencePipeline, WhisperModel

try:
    model = WhisperModel("large-v3", device="cuda", compute_type="float16")
    print("large-v3 loaded on cuda/float16")
except Exception as error:  # noqa: BLE001 - fall back to CPU
    print("cuda load failed, falling back to cpu/int8:", error)
    model = WhisperModel("large-v3", device="cpu", compute_type="int8")
    print("large-v3 loaded on cpu/int8")
""")
)

cells.append(
    md("""## 7. LLM check

Confirms the router credentials work by generating a one-paragraph script. Failure here is reported but
does not stop the notebook: the WebUI still runs, and you can pick a different provider in the sidebar.
""")
)
cells.append(
    code("""try:
    from app.services import llm

    probe = llm.generate_script(
        video_subject="why short videos win on mobile",
        language="en",
        paragraph_number=1,
    )
    if probe and probe.strip():
        print("llm ok:", probe[:300])
    else:
        print("llm returned empty script; check llm_api_key/llm_base_url in the secrets dataset")
except Exception as error:  # noqa: BLE001 - diagnostic only
    print("llm failed:", type(error).__name__, error)
""")
)

cells.append(
    md("""## 8. End-to-end narration + subtitles smoke test

Synthesizes a short narration with edge-tts (free, no key) and transcribes it with large-v3 in
batched mode. A working SRT here proves voice + Whisper are wired correctly before the WebUI opens.

Kaggle executes notebooks with papermill inside a running asyncio loop, so `asyncio.run()` raises
`RuntimeError: asyncio.run() cannot be called from a running event loop`. The coroutine is driven in a
worker thread instead, which works both under papermill and interactively.
""")
)
cells.append(
    code("""import asyncio
import threading

import edge_tts

sample_audio = Path("/kaggle/working/narration-sample.mp3")
TEXT = (
    "MoneyPrinterTurbo turns a single prompt into a short video. "
    "The GPU transcribes this narration with Whisper large version three, "
    "and the whole pipeline runs inside a Kaggle notebook."
)


def run_coroutine(coro):
    \"\"\"Run a coroutine even when the caller already sits inside an event loop.\"\"\"
    outcome = {}

    def runner():
        try:
            outcome["value"] = asyncio.run(coro)
        except BaseException as error:  # noqa: BLE001 - surfaced to the caller
            outcome["error"] = error

    thread = threading.Thread(target=runner, daemon=True)
    thread.start()
    thread.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


run_coroutine(edge_tts.Communicate(TEXT, "en-US-AriaNeural").save(str(sample_audio)))
print("narration:", sample_audio, sample_audio.stat().st_size, "bytes")
""")
)
cells.append(
    code("""from timeit import default_timer as timer

subtitle_file = Path("/kaggle/working/narration-sample.srt")

try:
    pipeline = BatchedInferencePipeline(model=model)
    started = timer()
    segments, info = pipeline.transcribe(
        str(sample_audio),
        batch_size=16,
        word_timestamps=True,
        vad_filter=True,
        vad_parameters=dict(min_silence_duration_ms=500),
    )
    segments = list(segments)
    elapsed = timer() - started

    print(f"language: {info.language} ({info.language_probability:.2f})")
    print(f"transcribed {len(segments)} segment(s) in {elapsed:.2f}s")
    for segment in segments:
        print(f"[{segment.start:6.2f} -> {segment.end:6.2f}] {segment.text.strip()}")

    lines = []
    for index, segment in enumerate(segments, start=1):
        def stamp(value):
            hours, remainder = divmod(value, 3600)
            minutes, seconds = divmod(remainder, 60)
            return f"{int(hours):02d}:{int(minutes):02d}:{int(seconds):02d},{int((seconds % 1) * 1000):03d}"

        lines.append(
            f"{index}\\n{stamp(segment.start)} --> {stamp(segment.end)}\\n{segment.text.strip()}\\n"
        )

    subtitle_file.write_text("\\n".join(lines), encoding="utf-8")
    print("wrote", subtitle_file)
except Exception as error:  # noqa: BLE001 - keep notebook alive
    print("whisper smoke test failed:", type(error).__name__, error)
""")
)

cells.append(
    md("""## 9. Generate a real video, headless

Runs the whole pipeline through the CLI with **no paid material API**: four clips are rendered locally
with ffmpeg, then the script, TTS, Whisper subtitles and final render all run on the GPU. The output is
copied to `/kaggle/working` so it shows up in the notebook output.
""")
)
cells.append(
    code("""demo_dir = Path("/kaggle/working/demo-materials")
demo_dir.mkdir(parents=True, exist_ok=True)

# (name, color pair, hue shift). `gradients` needs ffmpeg >= 5; the fallbacks work on older builds.
CLIPS = [
    ("aurora", "0x1b2a6b", "0x6b1b5a", 0),
    ("sunrise", "0xff7a18", "0x8b1a1a", 30),
    ("ocean", "0x0f5c6b", "0x123f6b", 180),
    ("forest", "0x1d5c2e", "0x0b2f18", 90),
]


def render_clip(target, start, end, hue):
    attempts = [
        [
            "-f", "lavfi",
            "-i", f"gradients=s=1080x1920:c0={start}:c1={end}:d=8:speed=0.05",
            "-vf", "noise=alls=8:allf=t+u,format=yuv420p",
        ],
        [
            "-f", "lavfi",
            "-i", "mandelbrot=s=1080x1920:rate=30",
            "-vf", f"hue=h={hue},gblur=sigma=12,noise=alls=6:allf=t+u,format=yuv420p",
        ],
        [
            "-f", "lavfi",
            "-i", "testsrc2=s=1080x1920:rate=30",
            "-vf", f"hue=h={hue},gblur=sigma=16,format=yuv420p",
        ],
    ]
    last_error = None
    for args in attempts:
        result = subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", *args, "-t", "8", "-r", "30",
             "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(target)],
            capture_output=True,
            text=True,
        )
        if result.returncode == 0 and target.exists() and target.stat().st_size > 1000:
            return args[args.index("-i") + 1].split("=")[0]
        last_error = result.stderr[-300:]
    raise RuntimeError(f"could not render {target}: {last_error}")


clip_paths = []
for index, (name, start, end, hue) in enumerate(CLIPS):
    target = demo_dir / f"{index:02d}-{name}.mp4"
    if not target.exists() or target.stat().st_size < 1000:
        source = render_clip(target, start, end, hue)
        print(f"rendered {target.name} from {source}")
    clip_paths.append(str(target))

print("materials:", len(clip_paths))
""")
)
cells.append(
    code("""DEMO_SCRIPT = (
    "Four colours drift across the frame like weather moving over a city. "
    "A gradient turns into an ocean, then into forest light. "
    "Every frame here was rendered on a free Kaggle GPU, with Whisper writing the subtitles."
)

env = dict(os.environ)
env["PYTHONPATH"] = str(REPO_DIR)
generation = subprocess.run(
    [
        sys.executable, "cli.py",
        "--video-subject", "abstract gradient motion",
        "--video-script", DEMO_SCRIPT,
        "--video-terms", "gradient,abstract,light,color,motion",
        "--video-source", "local",
        "--video-materials", ",".join(clip_paths),
        "--video-aspect", "9:16",
        "--video-clip-duration", "3",
        "--stop-at", "video",
    ],
    cwd=str(REPO_DIR),
    env=env,
    capture_output=True,
    text=True,
)
print(generation.stdout[-3000:])
print(generation.stderr[-2000:])
print("cli exit:", generation.returncode)
""")
)
cells.append(
    code("""produced = sorted(
    (REPO_DIR / "storage" / "tasks").rglob("*.mp4"),
    key=lambda path: path.stat().st_mtime,
    reverse=True,
)
if produced:
    demo_video = Path("/kaggle/working/demo-video.mp4")
    demo_video.write_bytes(produced[0].read_bytes())
    print("demo video:", demo_video, f"{demo_video.stat().st_size / 1e6:.1f} MB")
    print("source:", produced[0])
else:
    print("no mp4 produced; check the CLI output above")
""")
)

cells.append(
    md("""## 10. Start the WebUI and a public tunnel

Streamlit runs on port 8501. The tunnel tries ngrok first (token from the secrets dataset) and falls
back to a Cloudflare quick tunnel, which needs no account. The public URL is printed either way.
""")
)
cells.append(
    code("""PORT = 8501
LOG_PATH = Path("/kaggle/working/webui.log")

previous = globals().get("streamlit_proc")
if previous is not None and previous.poll() is None:
    previous.terminate()
    previous.wait(timeout=30)

env = dict(os.environ, STREAMLIT_SERVER_PORT=str(PORT), STREAMLIT_SERVER_HEADLESS="true")
log_handle = LOG_PATH.open("w")
streamlit_proc = subprocess.Popen(
    [
        sys.executable, "-m", "streamlit", "run", "webui/Main.py",
        "--server.port", str(PORT),
        "--server.address", "0.0.0.0",
        "--server.headless", "true",
        "--browser.gatherUsageStats", "false",
    ],
    cwd=str(REPO_DIR),
    env=env,
    stdout=log_handle,
    stderr=subprocess.STDOUT,
)
print("streamlit pid:", streamlit_proc.pid)
""")
)
cells.append(
    code("""from urllib.error import URLError
from urllib.request import urlopen

deadline = time.time() + 300
ready = False
while time.time() < deadline:
    if streamlit_proc.poll() is not None:
        print(LOG_PATH.read_text()[-4000:])
        raise RuntimeError("streamlit exited during startup")
    try:
        with urlopen(f"http://127.0.0.1:{PORT}/_stcore/health", timeout=5) as response:
            if response.status == 200:
                ready = True
                break
    except (URLError, OSError):
        pass
    time.sleep(2)

if not ready:
    print(LOG_PATH.read_text()[-4000:])
    raise RuntimeError("streamlit did not become healthy in time")
print("streamlit is healthy on port", PORT)
""")
)
cells.append(
    code("""PUBLIC_URL = None

try:
    from pyngrok import ngrok

    if not NGROK_AUTHTOKEN:
        raise RuntimeError("no ngrok authtoken in the secrets dataset")
    ngrok.kill()
    ngrok.set_auth_token(NGROK_AUTHTOKEN)
    tunnel = ngrok.connect(PORT, "http")
    PUBLIC_URL = tunnel.public_url
    print("tunnel: ngrok")
except Exception as error:  # noqa: BLE001 - fall back to Cloudflare
    print("ngrok unavailable:", error)

if not PUBLIC_URL:
    cloudflared = Path("/kaggle/working/cloudflared")
    if not cloudflared.exists():
        subprocess.run(
            [
                "wget", "-q", "-O", str(cloudflared),
                "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64",
            ],
            check=True,
        )
        cloudflared.chmod(0o755)
    cf_log = Path("/kaggle/working/cloudflared.log")
    cf_handle = cf_log.open("w")
    cf_proc = subprocess.Popen(
        [str(cloudflared), "tunnel", "--url", f"http://127.0.0.1:{PORT}", "--no-autoupdate"],
        stdout=cf_handle,
        stderr=subprocess.STDOUT,
    )
    for _ in range(60):
        time.sleep(2)
        match = re.search(r"https://[-a-z0-9]+\\.trycloudflare\\.com", cf_log.read_text())
        if match:
            PUBLIC_URL = match.group(0)
            print("tunnel: cloudflared")
            break
    if not PUBLIC_URL:
        print(cf_log.read_text()[-2000:])

status = {
    "public_url": PUBLIC_URL,
    "local_url": f"http://127.0.0.1:{PORT}",
    "log": str(LOG_PATH),
    "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
}
Path("/kaggle/working/tunnel_status.json").write_text(json.dumps(status, indent=2))
Path("/kaggle/working/tunnel_url.txt").write_text((PUBLIC_URL or "NO_TUNNEL") + "\n")
print("=" * 72)
if PUBLIC_URL:
    print("MoneyPrinterTurbo WebUI:", PUBLIC_URL)
else:
    print("no public tunnel could be opened; use the Kaggle port forward instead")
print("status file:", "/kaggle/working/tunnel_status.json")
print("=" * 72)
""")
)

cells.append(
    md("""## 11. Keep the kernel alive

Kaggle stops the kernel when the notebook finishes, which would kill Streamlit and the tunnel. This
cell heartbeats until the session limit. Interrupt the kernel to shut everything down.
""")
)
cells.append(
    code("""while True:
    if streamlit_proc.poll() is not None:
        print("streamlit stopped; recent log:")
        print(LOG_PATH.read_text()[-2000:])
        break
    print(time.strftime("%H:%M:%S"), "alive |", PUBLIC_URL or "-", flush=True)
    time.sleep(60)
""")
)

notebook = {
    "cells": cells,
    "metadata": {
        "kernelspec": {
            "display_name": "Python 3",
            "language": "python",
            "name": "python3",
        },
        "language_info": {"name": "python", "version": "3.11"},
    },
    "nbformat": 4,
    "nbformat_minor": 5,
}

name = "MoneyPrinterTurbo_Kaggle.ipynb"
(OUT / name).write_text(
    json.dumps(notebook, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
)

metadata = {
    "id": "aitoolpool/moneyprinterturbo-kaggle",
    "title": "MoneyPrinterTurbo Kaggle",
    "code_file": name,
    "language": "python",
    "kernel_type": "notebook",
    "is_private": True,
    "enable_gpu": True,
    "enable_tpu": False,
    "enable_internet": True,
    "keywords": ["moneyprinterturbo", "whisper", "streamlit"],
    "dataset_sources": [SECRETS_DATASET],
    "competition_sources": [],
    "kernel_sources": [],
    "model_sources": [],
}
(OUT / "kernel-metadata.json").write_text(
    json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
)
print("wrote", OUT / name, "and kernel-metadata.json")

"""Build the BATCH (kaggle kernels push) notebook: no browser needed."""
from __future__ import annotations

import json
import pathlib
import textwrap

HERE = pathlib.Path(__file__).parent
JOBS_SRC = (HERE / "gateway_jobs.py").read_text(encoding="utf-8")
API_SRC = (HERE / "koma_api.py").read_text(encoding="utf-8")
CACHE_SRC = (HERE / "model_cache.py").read_text(encoding="utf-8")
LLM_SRC = (HERE / "llm_runtime.py").read_text(encoding="utf-8")
FORMS_SRC = (HERE / "workflow_forms.py").read_text(encoding="utf-8")
MEDIA_SRC = (HERE / "media_runtime.py").read_text(encoding="utf-8")
VIDEO_SRC = (HERE / "video_support.py").read_text(encoding="utf-8")
VIDEO_RULES_SRC = (HERE / "panel/video_constraints.py").read_text(encoding="utf-8")
SECURITY_SRC = (HERE / "koma_security.py").read_text(encoding="utf-8")
WORKFLOW_SRC = (HERE / "workflow_support.py").read_text(encoding="utf-8")
INSTALL_SRC = (HERE / "workflow_install.py").read_text(encoding="utf-8")
CLEANUP_SRC = (HERE / "koma_cleanup_guard.py").read_text(encoding="utf-8")
PROGRESS_SRC = (HERE / "koma_progress.py").read_text(encoding="utf-8")
POWER_SRC = (HERE / "koma_power.py").read_text(encoding="utf-8")
DOWNLOAD_SRC = (HERE / "download_utils.py").read_text(encoding="utf-8")
PUBLIC_MANIFEST = json.loads((HERE / "colab/model-manifest-huggingface.json").read_text(encoding="utf-8"))
OUT = HERE / "batch" / "koma_batch.ipynb"
OUT.parent.mkdir(parents=True, exist_ok=True)

NTFY = ""
DATASET_SLUG = "huggingface"
DATASET_MOUNT = ""


def md(t: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": t.strip("\n").splitlines(keepends=True)}


def code(t: str) -> dict:
    source = t if t.startswith('%%writefile ') else t.strip("\n")
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
            "source": source.splitlines(keepends=True)}


CONFIG = f'''
# ===== 配置 =====
# 默认下载公开模型，也可由面板指定通过 /kaggle/input 挂载的自有数据集。
DATASET_SLUG = "{DATASET_SLUG}"
DATASET_MOUNT = "{DATASET_MOUNT}"
USE_DATASET = DATASET_SLUG != 'huggingface'
PUBLIC_MANIFEST = {PUBLIC_MANIFEST!r}

CLIP_FILE = "qwen3.5_9b_int8_convrot.safetensors"   # 9.08GB，用户工作流指定
UNET_FILE = "Moss-大师pornmasterMoss_v1_int8_convrot.safetensors" if USE_DATASET else "moss_image_sft_int8_convrot.safetensors"
VAE_FILE = "flux2-vae_small.safetensors"           # 用户工作流指定
LORA_FILE = "MOSS-Image-Anime-LoRA-ComfyUI.safetensors" if USE_DATASET else ""
LORA_STRENGTH = 1.0
LORA_CLIP_STRENGTH = 0.0        # >0 时改用 LoraLoader，同时作用于 text encoder
DMD_FILE = "MOSS-Image-SFT-8-steps-dmd.safetensors"
UPSCALE_MODEL = "RealESRGAN_x2plus.pth"
UPSCALE_DEFAULT = USE_DATASET

# 用户工作流 MOSS_6LoRA_8步DMD_推荐组合.json 用到的 6 个 LoRA
# （放在 loras/moss/ 下，这样工作流里的 "moss\\xxx.safetensors" 无需改动）
MOSS_LORAS = [
    "MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors",
    "moss_anima_pure_text_slider_rank16.safetensors",
    "MOSS_35mm_film_style_v2_000000552.safetensors",
    "细节增强.safetensors",
    "moss_age_silder_rank2.safetensors",
    "MOSS_Pretty_AsiaFace_Slider.safetensors",
]

DEFAULT_STEPS = 25
DEFAULT_CFG = 2.5
SAMPLER = "er_sde"
SCHEDULER = "simple"

# Kaggle T4 + dataset-backed int8 ConvRot stalls in DynamicVRAM text encoding.
# Keep safetensors memory mapping: eagerly copying the 9 GB text encoder
# alongside its initialized model can exhaust Kaggle's 30 GB RAM limit.
COMFY_ARGS = ["--listen", "127.0.0.1", "--port", "8188", "--dont-print-server",
              "--disable-dynamic-vram", "--disable-async-offload"]
import os, uuid, time, json, pathlib
STARTUP_STARTED = time.perf_counter()
STARTUP_METRICS = {{}}
def record_startup(**values):
    STARTUP_METRICS.update(values)
    pathlib.Path('/kaggle/working/startup_metrics.json').write_text(json.dumps(STARTUP_METRICS))
KERNEL_ID = "your-username/koma-studio"
INSTANCE_ID = uuid.uuid4().hex
CONTROL_URL = os.environ.get("KOMA_CONTROL_URL", "")
if not CONTROL_URL:
    raise RuntimeError("请先在工作台保存 Kaggle 回连地址并重新生成 Notebook")
# 面板推送时替换为一次性凭证；源码不保存长期网关密钥。
BOOTSTRAP_TICKET = "__KOMA_BOOTSTRAP_TICKET__"
API_KEY = os.environ.get("KOMA_GATEWAY_KEY", "").strip()
if BOOTSTRAP_TICKET != "__KOMA_" + "BOOTSTRAP_TICKET__":
    from koma_power import fetch_bootstrap_key
    API_KEY = fetch_bootstrap_key(CONTROL_URL, KERNEL_ID, BOOTSTRAP_TICKET)
if not API_KEY:
    from kaggle_secrets import UserSecretsClient
    API_KEY = UserSecretsClient().get_secret("KOMA_GATEWAY_KEY").strip()
if not API_KEY:
    raise RuntimeError("Configure KOMA_GATEWAY_KEY in Kaggle Secrets before starting")
NTFY_TOPIC = "{NTFY}"

WORK = "/kaggle/working"
COMFY_DIR = f"{{WORK}}/ComfyUI"
GATEWAY_PORT = 8000
COMFY_PORT = 8188
USE_TURBO = False
from koma_power import start_lifecycle_guard
# 控制台必须先部署支持 /api/power-state 的版本，再启动此 notebook。
_GUARD_INTERVAL = 15 if ".lhr.life" in CONTROL_URL else 5
POWER_GUARD = start_lifecycle_guard(CONTROL_URL, KERNEL_ID, API_KEY,
    f"http://127.0.0.1:{{GATEWAY_PORT}}", interval=_GUARD_INTERVAL)
print("config ok", NTFY_TOPIC, "upscale", UPSCALE_DEFAULT)
'''

SETUP = '''
import os, sys, subprocess, pathlib, time
setup_started = time.perf_counter()
print(subprocess.run(["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv"],
                     capture_output=True, text=True).stdout)
subprocess.run([sys.executable, "-m", "pip", "install", "-q", "fastapi>=0.115,<1", "pydantic>=2,<3", "uvicorn[standard]>=0.30,<1", "httpx>=0.27,<1", "anyio>=4,<5", "websockets>=15,<17", "requests>=2.32,<3", "python-multipart>=0.0.9,<1", "Pillow>=10,<12", "imageio-ffmpeg>=0.6,<1"], check=True)
if not pathlib.Path(f"{COMFY_DIR}/main.py").exists():
    subprocess.run(["git", "clone", "--depth", "1",
                    "https://github.com/comfyanonymous/ComfyUI.git", COMFY_DIR], check=True)
r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-r", f"{COMFY_DIR}/requirements.txt"],
                   capture_output=True, text=True)
print("pip rc", r.returncode, r.stderr[-500:])
r.check_returncode()
import torch
print("torch", torch.__version__, "cuda", torch.cuda.is_available(), "n", torch.cuda.device_count())
if not torch.cuda.is_available():
    raise RuntimeError('Kaggle 未分配可用的 CUDA GPU')
record_startup(environment_seconds=round(time.perf_counter() - setup_started, 3))
'''

DOWNLOAD = '''
import os, shutil, pathlib, time
mount_started = time.perf_counter()

MODELS = pathlib.Path(COMFY_DIR) / "models"
for sub in ("diffusion_models", "text_encoders", "vae", "loras", "loras/moss", "upscale_models"):
    (MODELS / sub).mkdir(parents=True, exist_ok=True)

if not USE_DATASET:
    from download_utils import download, _complete
    SRC = 'huggingface'
    for entry in PUBLIC_MANIFEST:
        destination = MODELS / entry['path']
        if not _complete(destination, entry['bytes'], entry['sha256']):
            print('Downloading', entry['path'], flush=True)
            download(entry['url'], destination, entry['bytes'], entry['sha256'])
        print('Verified', entry['path'], flush=True)
else:
    from koma_power import locate_model_dataset
    SRC = locate_model_dataset('/kaggle/input', DATASET_MOUNT)
    # 只读挂载，用符号链接指进 ComfyUI/models，不占额外磁盘
    # 注意：不要退化成 shutil.copy —— 16GB 会撑爆 /kaggle/working 的 20GB 上限
    LINKED, COPIED, FAILED = 0, 0, []
    for sub in ("diffusion_models", "text_encoders", "vae", "loras"):
        srcdir = SRC / sub
        if not srcdir.is_dir():
            continue
        for f in sorted(srcdir.iterdir()):
            if not f.is_file():
                continue
            dst = MODELS / sub / f.name
            if dst.exists() or dst.is_symlink():
                continue
            try:
                dst.symlink_to(f)
                LINKED += 1
            except OSError as e:
                try:
                    os.link(f, dst)
                    LINKED += 1
                except OSError:
                    raise RuntimeError(f'无法链接数据集文件 {f.name}，停止以避免占满磁盘') from e
            print(f"  link {sub}/{f.name}  {f.stat().st_size/1e9:.2f} GB")
    print(f"linked {LINKED} file(s) from dataset" + (f", copied {COPIED}" if COPIED else ""))
    if COPIED:
        print("WARNING: 有文件被复制，注意 /kaggle/working 只有 20GB 上限")

    # ---------- 1b. 修正被 Kaggle 清洗掉的文件名 ----------
    # Kaggle 网页端上传会剥离中文等字符，实测两个文件被改名：
    #   Moss-大师pornmasterMoss_v1_int8_convrot.safetensors -> Moss-pornmasterMoss_v1_int8_convrot.safetensors
    #   细节增强.safetensors                                -> .safetensors
    # 按"字节大小"匹配来还原正确文件名（比按名字匹配稳，不依赖清洗规则）。
    EXPECT = [
        ("diffusion_models", UNET_FILE, 5413723432),
        ("text_encoders", CLIP_FILE, 9748121532),
        ("vae", VAE_FILE, 249521340),
        ("loras", "MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors", 1585509272),
        ("loras", "moss_anima_pure_text_slider_rank16.safetensors", 74401176),
        ("loras", "MOSS_35mm_film_style_v2_000000552.safetensors", 145157248),
        ("loras", "细节增强.safetensors", 9371960),
        ("loras", "moss_age_silder_rank2.safetensors", 9372000),
        ("loras", "MOSS_Pretty_AsiaFace_Slider.safetensors", 74400928),
    ]
    for sub, want, size in EXPECT:
        dst = MODELS / sub / want
        if dst.exists():
            continue
        srcdir = MODELS / sub
        src = None
        for f in srcdir.iterdir():
            try:
                if f.is_file() and not f.is_dir() and f.stat().st_size == size:
                    src = f
                    break
            except OSError:
                continue
        if src is None:
            print(f"  MISS 找不到 {want}（{size} 字节）")
            continue
        real = src.resolve() if src.is_symlink() else src
        try:
            dst.symlink_to(real)
        except OSError:
            try:
                os.link(real, dst)
            except OSError:
                raise RuntimeError(f'无法建立模型别名 {want}')
        print(f"  fix  {src.name}  ->  {want}")

link_elapsed = time.perf_counter() - mount_started
if USE_DATASET:
    for sub, name in [('diffusion_models', UNET_FILE), ('text_encoders', CLIP_FILE), ('vae', VAE_FILE)]:
        if not (MODELS / sub / name).is_file():
            raise RuntimeError(f'数据集缺少必要大模型 {name}，停止本次开机')
# ---------- 2. 数据集里没有的（如放大模型）才联网下载 ----------
UP_DST = MODELS / "upscale_models" / UPSCALE_MODEL
if UPSCALE_DEFAULT and (not UP_DST.exists() or UP_DST.stat().st_size < 1024):
    import urllib.request
    url = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.1/RealESRGAN_x2plus.pth"
    urllib.request.urlretrieve(url, UP_DST)
if UPSCALE_DEFAULT:
    print("upscaler", UP_DST.name, round(UP_DST.stat().st_size / 1e6, 1), "MB")

# ---------- 3. 兜底：数据集缺文件时才联网补 ----------
# 正常情况 datasets 已提供全部文件，这里不会触发；
# 一旦触发也只是补齐，失败不许中断启动。
NEED = [
    ("Comfy-Org/MOSS-Image", "diffusion_models/moss_image_sft_int8_convrot.safetensors",
     "diffusion_models", UNET_FILE),
    ("Comfy-Org/MOSS-Image", f"text_encoders/{CLIP_FILE}", "text_encoders", CLIP_FILE),
    ("Comfy-Org/MOSS-Image", f"vae/{VAE_FILE}", "vae", VAE_FILE),
    ("axiomofmind/Moss-image-anime-lora", LORA_FILE, "loras", LORA_FILE),
]
todo = [(r, rm, s, n) for (r, rm, s, n) in (NEED if USE_DATASET else [])
        if not (MODELS / s / n).exists() or (MODELS / s / n).stat().st_size < 1024]
if todo:
    print(f"dataset 缺 {len(todo)} 个文件，尝试联网补齐（失败不影响启动）")
    try:
        os.environ["HF_HUB_ENABLE_HF_TRANSFER"] = "1"
        from huggingface_hub import hf_hub_download
    except Exception as e:
        print("  huggingface_hub 不可用，跳过:", e)
        hf_hub_download = None
    for repo, remote, sub, name in (todo if hf_hub_download else []):
        dst = MODELS / sub / name
        t0 = time.time()
        try:
            p = hf_hub_download(repo_id=repo, filename=remote, local_dir=str(MODELS / "_tmp"))
            shutil.move(p, dst)
            print("  ok", sub + "/" + name, round(dst.stat().st_size / 1e9, 2), "GB", int(time.time() - t0), "s")
        except Exception as e:
            print("  FAIL", sub + "/" + name, e)
    shutil.rmtree(MODELS / "_tmp", ignore_errors=True)
else:
    print("no fallback download needed")

# ---------- 4. 用户工作流的 6 个 LoRA 放进 loras/moss/ ----------
lora_link_started = time.perf_counter()
# 工作流里写的是 "moss\\\\xxx.safetensors"，ComfyUI 会把反斜杠当目录分隔符，
# 所以必须落在 loras/moss/ 下，工作流才不用改。
for name in MOSS_LORAS:
    src = MODELS / "loras" / name
    dst = MODELS / "loras" / "moss" / name
    if not src.exists() or dst.exists():
        continue
    try:
        # 跨文件系统使用符号链接，避免将约 1.9GB LoRA 再读写一次。
        real = src.resolve() if src.is_symlink() else src
        try:
            dst.symlink_to(real)
        except OSError:
            os.link(real, dst)
        print("  -> loras/moss/" + name)
    except Exception as e:
        print("  FAIL loras/moss/" + name, e)

link_seconds = link_elapsed + time.perf_counter() - lora_link_started
# Actual bounded sequential reads; file sizes and link creation are not throughput.
read_started = time.perf_counter()
read_bytes = 0
for sub, name in [('diffusion_models', UNET_FILE), ('text_encoders', CLIP_FILE)]:
    with (MODELS / sub / name).open('rb') as model:
        for _ in range(16):
            read_bytes += len(model.read(4 * 1024 * 1024))
read_seconds = time.perf_counter() - read_started
record_startup(dataset=str(SRC), mount_link_seconds=round(link_seconds, 3),
    sample_read_mib=read_bytes // 1048576, sample_read_seconds=round(read_seconds, 3),
    sample_read_mib_s=round(read_bytes / 1048576 / max(read_seconds, .000001), 2))
print('STARTUP_METRICS', json.dumps(STARTUP_METRICS))

print("\\nweights ready:")
for sub in ("diffusion_models", "text_encoders", "vae", "loras", "loras/moss"):
    for f in sorted((MODELS / sub).iterdir()):
        if f.is_file():
            try:
                sz = f.stat().st_size / 1e9
            except OSError:
                sz = 0
            print(f"  {sub}/{f.name}  {sz:.2f} GB")
'''

DMD = '''
import os, json, struct, shutil

LORAS = f"{COMFY_DIR}/models/loras"
dst = f"{LORAS}/{DMD_FILE}"

# 优先用数据集里的 QKV 融合版（专为 int8 checkpoint / Forge Neo 转换，工作流用的就是它）
QKV = f"{LORAS}/MOSS_DMD_8STEP_QKV_FORGE_FIX.safetensors"
try:
    if os.path.exists(QKV) and os.path.getsize(QKV) > 1024:
        dst = QKV
        print("using dataset DMD lora:", os.path.basename(QKV))
    elif not os.path.exists(dst) or os.path.getsize(dst) < 1024:
        from huggingface_hub import hf_hub_download
        p = hf_hub_download(repo_id="lodestones/MOSS-Image-SFT-8-steps-dmd",
                            filename="lora.safetensors", local_dir="/tmp/dmd")
        shutil.move(p, dst)
    with open(dst, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        hdr = json.loads(f.read(min(n, 4_000_000)).decode("utf-8"))
    keys = [k for k in hdr if k != "__metadata__"]
    pref = sorted({k.split(".")[0] for k in keys})
    USE_TURBO = any(k.startswith("diffusion_model") for k in keys)
    DMD_USED = os.path.basename(dst)
    print("dmd file", DMD_USED, "tensors", len(keys), "prefixes", pref[:4], "USE_TURBO", USE_TURBO)
except Exception as e:
    USE_TURBO = False
    DMD_USED = DMD_FILE
    print("dmd failed:", e)

if USE_TURBO:
    DEFAULT_STEPS, DEFAULT_CFG, SAMPLER, SCHEDULER = 8, 1.0, "euler", "simple"
else:
    DEFAULT_STEPS, DEFAULT_CFG = 16, 2.5
print("effective steps", DEFAULT_STEPS, "cfg", DEFAULT_CFG, "sampler", SAMPLER)
'''

START_COMFY = '''
import os, pathlib, subprocess, sys, time, urllib.request

def up(u, t=1.5):
    try:
        with urllib.request.urlopen(u, timeout=t) as r:
            return r.status == 200
    except Exception:
        return False

HEALTH = f"http://127.0.0.1:{COMFY_PORT}/system_stats"
if up(HEALTH):
    print("comfy already running")
else:
    subprocess.run(["bash", "-lc", f"fuser -k {COMFY_PORT}/tcp 2>/dev/null || true"], check=False)
    time.sleep(1)
    log = open(f"{WORK}/comfy.log", "wb")
    process = subprocess.Popen([sys.executable, "main.py", *COMFY_ARGS], cwd=COMFY_DIR,
                     stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    pathlib.Path(f"{WORK}/comfy.pid").write_text(str(process.pid))
    for _ in range(150):
        if up(HEALTH):
            print("ComfyUI is up")
            break
        time.sleep(2)
    else:
        print(open(f"{WORK}/comfy.log", "rb").read().decode("utf-8", "replace")[-2000:])
        raise SystemExit("comfy did not start")
'''

GATEWAY = '''
import os, subprocess, sys, time, urllib.request

env = dict(os.environ)
env.update({
    "KOMA_ENABLE_JOBS": "1",
    "COMFY_URL": f"http://127.0.0.1:{COMFY_PORT}",
    "KOMA_COMFY_ROOT": COMFY_DIR, "KOMA_COMFY_LOG": f"{WORK}/comfy.log",
    "KOMA_COMFY_PID_FILE": f"{WORK}/comfy.pid",
    "KOMA_UNET": UNET_FILE, "KOMA_CLIP": CLIP_FILE, "KOMA_VAE": VAE_FILE,
    "KOMA_LORA": LORA_FILE, "KOMA_LORA_STRENGTH": str(LORA_STRENGTH),
    "KOMA_LORA_CLIP": str(LORA_CLIP_STRENGTH),
    "KOMA_TURBO_LORA": DMD_USED if USE_TURBO else "",
    "KOMA_TURBO_STRENGTH": "1.0",
    "KOMA_UPSCALE_MODEL": UPSCALE_MODEL,
    "KOMA_UPSCALE": "1" if UPSCALE_DEFAULT else "0",
    "KOMA_DEFAULT_STEPS": "8" if USE_TURBO else "16",
    "KOMA_DEFAULT_CFG": "1.0" if USE_TURBO else "2.5",
    "KOMA_SAMPLER": "euler" if USE_TURBO else "er_sde",
    "KOMA_SCHEDULER": "simple",
    "KOMA_API_KEY": API_KEY,
    "KOMA_INSTANCE_ID": INSTANCE_ID, "KOMA_KERNEL": KERNEL_ID,
    "KOMA_OUT_DIR": f"{WORK}/api_out",
})

def up(u, t=2):
    try:
        with urllib.request.urlopen(u, timeout=t) as r:
            return r.status == 200
    except Exception:
        return False

HEALTH = f"http://127.0.0.1:{GATEWAY_PORT}/health"
if up(HEALTH):
    print("gateway already up")
else:
    subprocess.run(["bash", "-lc", f"fuser -k {GATEWAY_PORT}/tcp 2>/dev/null || true"], check=False)
    time.sleep(1)
    log = open(f"{WORK}/gateway.log", "wb")
    subprocess.Popen([sys.executable, "-m", "uvicorn", "koma_api:app", "--host", "0.0.0.0",
                      "--port", str(GATEWAY_PORT), "--log-level", "warning"],
                     cwd=WORK, stdout=log, stderr=subprocess.STDOUT, env=env, start_new_session=True)
    for _ in range(90):
        if up(HEALTH):
            break
        time.sleep(1)
    else:
        print(open(f"{WORK}/gateway.log", "rb").read().decode("utf-8", "replace")[-2000:])
        raise SystemExit("gateway did not start")
print(urllib.request.urlopen(HEALTH).read().decode()[:400])
record_startup(service_ready_seconds=round(time.perf_counter() - STARTUP_STARTED, 3))
'''

SELFTEST = '''
import json, time, urllib.request, base64, pathlib

pathlib.Path(f"{WORK}/api_out").mkdir(parents=True, exist_ok=True)
payload = {"prompt": "an anime key visual, 1girl, long silver hair, amber eyes, white hoodie, "
                      "rooftop at dusk, city skyline, dramatic rim light, cel shaded",
           "size": "1024x1024", "response_format": "b64_json", "seed": 777777}
t0 = time.time()
try:
    req = urllib.request.Request(f"http://127.0.0.1:{GATEWAY_PORT}/v1/images/generations",
                                 data=json.dumps(payload).encode(),
                                 headers={"content-type": "application/json", "Authorization": "Bearer " + API_KEY}, method="POST")
    with urllib.request.urlopen(req, timeout=1800) as r:
        j = json.loads(r.read())
    dt = time.time() - t0
    img = base64.b64decode(j["data"][0]["b64_json"])
    open(f"{WORK}/api_out/selftest.png", "wb").write(img)
    print(f"SELFTEST ok {dt:.0f}s {len(img)//1024}KB")
except Exception as e:
    print("SELFTEST failed:", e)
print("COMFY_TAIL:", open(f"{WORK}/comfy.log", "rb").read().decode("utf-8", "replace")[-800:])
'''

TUNNEL = '''
import os, re, json, subprocess, time, urllib.request, socket

BIN = f"{WORK}/cloudflared"
if not os.path.exists(BIN):
    urllib.request.urlretrieve(
        "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64", BIN)
    os.chmod(BIN, 0o755)

log_path = f"{WORK}/tunnel.log"
if os.path.exists(log_path):
    os.remove(log_path)
log = open(log_path, "wb")
subprocess.Popen([BIN, "tunnel", "--url", f"http://127.0.0.1:{GATEWAY_PORT}", "--no-autoupdate",
                  "--loglevel", "info"], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

url = None
deadline = time.time() + 150
while time.time() < deadline and not url:
    time.sleep(2)
    text = open(log_path, "rb").read().decode("utf-8", "replace")
    m = re.search(r"https://[a-z0-9-]+\\.trycloudflare\\.com", text)
    if m:
        url = m.group(0)

if not url:
    print(open(log_path, "rb").read().decode("utf-8", "replace")[-2000:])
    raise SystemExit("no tunnel url")

print("BASE_URL", url)
open(f"{WORK}/BASE_URL.txt", "w").write(url)

from koma_security import sign_discovery
message = json.dumps(sign_discovery(url, KERNEL_ID, INSTANCE_ID, API_KEY))
def publish(msg):
    for host in [f"https://ntfy.sh/{NTFY_TOPIC}"]:
        try:
            req = urllib.request.Request(host, data=msg.encode(), method="POST",
                                         headers={"Title": "koma-url", "Tags": "rocket"})
            with urllib.request.urlopen(req, timeout=20) as r:
                print("published:", host, r.status, r.read()[:80])
        except Exception as e:
            print("publish failed", host, e)

publish(message)
'''

KEEPALIVE = '''
import os, time, urllib.request, json
STOP = f"{WORK}/STOP"
if os.path.exists(STOP):
    raise SystemExit("STOP 已存在，停止运行以释放 GPU")
print("KEEPALIVE start - service is live, this cell blocks to keep the batch kernel alive")
print("SHUTDOWN by calling POST {BASE}/shutdown, or stop the run from Kaggle UI")
while True:
    time.sleep(15)
    if os.path.exists(STOP):
        print("STOP flag received - exiting so Kaggle frees the GPU", flush=True)
        break
    if int(time.time()) % 300 < 15:
        try:
            s = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{GATEWAY_PORT}/health", timeout=10).read().decode())
            print("alive", time.strftime("%H:%M:%S"), s.get("status"), "steps", s.get("steps"), flush=True)
        except Exception as e:
            print("keepalive check failed", e, flush=True)
print("KEEPALIVE exit - cell done, kernel will stop")
'''

cells = [
    md("# MOSS-Image 生图 · OpenAI/NovelAI 双协议 API\n\n请在工作台保存账号与回连地址后再启动。"),
    code("%%writefile /kaggle/working/koma_power.py\n" + POWER_SRC),
    code(CONFIG),
    md("## 1 环境"),
    code(SETUP),
    md("## 2 权重"),
    code("%%writefile /kaggle/working/download_utils.py\n" + DOWNLOAD_SRC),
    code(DOWNLOAD),
    md("## 3 8 步 DMD 加速"),
    code(DMD),
    md("## 4 启动 ComfyUI"),
    code(START_COMFY),
    md("## 5 写入网关"),
    code("%%writefile /kaggle/working/koma_security.py\n" + SECURITY_SRC),
    code("%%writefile /kaggle/working/workflow_support.py\n" + WORKFLOW_SRC),
    code("%%writefile /kaggle/working/workflow_install.py\n" + INSTALL_SRC),
    code("%%writefile /kaggle/working/koma_cleanup_guard.py\n" + CLEANUP_SRC),
    code("%%writefile /kaggle/working/koma_progress.py\n" + PROGRESS_SRC),
    code("%%writefile /kaggle/working/koma_api.py\n" + API_SRC),
    code("%%writefile /kaggle/working/media_runtime.py\n" + MEDIA_SRC),
    code("%%writefile /kaggle/working/video_support.py\n" + VIDEO_SRC),
    code("%%writefile /kaggle/working/video_constraints.py\n" + VIDEO_RULES_SRC),
    code("%%writefile /kaggle/working/model_cache.py\n" + CACHE_SRC),
    code("%%writefile /kaggle/working/llm_runtime.py\n" + LLM_SRC),
    code("%%writefile /kaggle/working/gateway_jobs.py\n" + JOBS_SRC),
    code("%%writefile /kaggle/working/workflow_forms.py\n" + FORMS_SRC),
    md("## 6 启动网关"),
    code(GATEWAY),
    md("## 7 可选热身自测（默认跳过，首次用户任务再加载模型）"),
    code("if os.environ.get('KOMA_WARMUP', '0') == '1':\n" + textwrap.indent(SELFTEST.strip(), '    ') + "\nelse:\n    print('跳过自动生图热身：首次用户生成时读取模型')\n"),
    md("## 8 公网隧道"),
    code(TUNNEL),
    md("## 9 保活"),
    code(KEEPALIVE),
    md("## License\n\n```text\n" + (HERE / "LICENSE").read_text(encoding="utf-8").rstrip() + "\n```"),
]

nb = {
    "cells": cells,
    "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                 "language_info": {"name": "python", "version": "3.11"}},
    "nbformat": 4, "nbformat_minor": 5,
}
OUT.write_text(json.dumps(nb, ensure_ascii=False, indent=1), encoding="utf-8")

meta = {
    "id": "your-username/koma-studio",
    "title": "koma-studio",
    "code_file": "koma_batch.ipynb",
    "language": "python",
    "kernel_type": "notebook",
    "is_private": True,
    "enable_gpu": True,
    "enable_tpu": False,
    "enable_internet": True,
    "keywords": [],
    "dataset_sources": [],
    "kernel_sources": [],
    "competition_sources": [],
    "model_sources": [],
}
(OUT.parent / "kernel-metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
print("wrote", OUT, len(cells), "cells")

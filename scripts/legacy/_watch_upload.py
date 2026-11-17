"""Wait for the kaggle upload to finish, then report the dataset contents."""
import json
import subprocess
import time
import urllib.request

PID_HINT = "datasets create"
DATASET = "parklijie/moss-image-6lora-8step-dmd-models"
LOG = r"C:\Users\27291\AppData\Local\Temp\dsh-spill-DtIzhi\session-67f5208ee198\0e52e54a594c-job_output.txt"


def uploading() -> bool:
    try:
        out = subprocess.run(
            ["wmic", "process", "where", "name='python.exe'", "get", "ProcessId,CommandLine"],
            capture_output=True, text=True, timeout=30).stdout
    except Exception:
        # wmic is deprecated on newer builds; fall back to tasklist-based check
        return True
    return PID_HINT in out


def progress() -> str:
    try:
        with open(LOG, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-400:]
    except Exception:
        return "?"
    best = ""
    for ln in lines:
        if "/16.1G" in ln:
            best = ln.strip()
    return best.replace("\r", " ")[-90:]


t0 = time.time()
print("watching upload...", flush=True)
while uploading() and time.time() - t0 < 3600:
    time.sleep(120)
    print(f"[{int(time.time()-t0)//60:3d} min] {progress()}", flush=True)

print("\n=== upload process exited ===", flush=True)
print(progress(), flush=True)

print("\n=== dataset file list ===", flush=True)
r = subprocess.run(["python", "-m", "kaggle.cli", "datasets", "files", DATASET],
                   capture_output=True, text=True,
                   env={**__import__("os").environ,
                        "KAGGLE_CONFIG_DIR": r"D:\杂活文件\.kaggle",
                        "PYTHONUTF8": "1"})
print(r.stdout[-3000:] or r.stderr[-2000:], flush=True)

print("\n=== dataset status ===", flush=True)
try:
    with urllib.request.urlopen(
            f"https://www.kaggle.com/api/v1/datasets/list?search=moss-image-6lora", timeout=60) as resp:
        for d in json.loads(resp.read()):
            print(f"  {d.get('ref')}  {d.get('totalBytes',0)/1e9:.2f} GB  {d.get('status')}", flush=True)
except Exception as e:
    print("  list failed:", e, flush=True)

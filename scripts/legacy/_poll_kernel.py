"""Poll the Kaggle kernel until it reaches the mount step, then report the evidence."""
import os
from pathlib import Path
import re
import subprocess
import time

ENV = {**os.environ, "KAGGLE_CONFIG_DIR": r"D:\杂活文件\.kaggle", "PYTHONUTF8": "1"}
KERNEL = "parklijie/moss-anime-api2"
OUT = str(Path(__file__).resolve().parents[2] / "_klog")


def status() -> str:
    r = subprocess.run(["python", "-m", "kaggle.cli", "kernels", "status", KERNEL],
                       capture_output=True, text=True, env=ENV)
    return (r.stdout + r.stderr).strip().splitlines()[-1] if (r.stdout or r.stderr) else "?"


for i in range(40):
    st = status()
    print(f"[{i*30:4d}s] {st}", flush=True)
    if "complete" in st.lower() or "error" in st.lower() or "cancel" in st.lower():
        break
    if i > 2 and "running" in st.lower():
        # once running, try to fetch the log tail
        r = subprocess.run(["python", "-m", "kaggle.cli", "kernels", "output", KERNEL, "-p", OUT],
                           capture_output=True, text=True, env=ENV)
        logs = [p for p in os.listdir(OUT)] if os.path.isdir(OUT) else []
        if logs:
            print("  output files:", logs[:10], flush=True)
            break
    time.sleep(30)

print("\n=== done polling; last status:", status(), flush=True)

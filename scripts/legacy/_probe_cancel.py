import pathlib
import re

ROOT = pathlib.Path(r"C:\Users\27291\AppData\Roaming\Python\Python312\site-packages")
K = ROOT / "kagglesdk" / "kernels" / "types" / "kernels_api_service.py"
src = K.read_text(encoding="utf-8")

print("=== response/other classes that mention session id ===")
for m in re.finditer(r"class (Api\w+)\(KaggleObject\):(.*?)(?=\nclass )", src, re.S):
    cls, body = m.group(1), m.group(2)
    if "session" in cls.lower() or "kernel_session_id" in body:
        fields = re.findall(r"^\s+(\w+) \((\w+)\)", body, re.M)
        ep = re.findall(r"path = '([^']+)'", body)
        print(f"\n{cls}")
        if ep:
            print("   endpoint:", ep[0])
        for f in fields:
            print("     -", f[0], ":", f[1])

print("\n\n=== does 1.8.4 have a logs/stream method? ===")
A = ROOT / "kaggle" / "api" / "kaggle_api_extended.py"
a = A.read_text(encoding="utf-8")
for i, line in enumerate(a.splitlines(), 1):
    if re.search(r"logs_stream|LogsStream|session_logs|get_kernel_session|kernel_session_id", line):
        print(f"  {i}: {line.strip()[:140]}")

print("\n\n=== kernels_*_cli methods present in 1.8.4 ===")
for m in re.finditer(r"def (kernels_\w+)\(", a):
    print("  ", m.group(1))

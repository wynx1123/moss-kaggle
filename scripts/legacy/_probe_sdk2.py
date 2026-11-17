"""Dump EVERY class in the installed kagglesdk kernels schema, to find where kernel_session_id comes from."""
import pathlib
import re

K = pathlib.Path(
    r"C:\Users\27291\AppData\Roaming\Python\Python312\site-packages"
    r"\kagglesdk\kernels\types\kernels_api_service.py"
)
src = K.read_text(encoding="utf-8")

classes = list(re.finditer(r"class (\w+)\(KaggleObject\):(.*?)(?=\nclass |\Z)", src, re.S))
print(f"total classes: {len(classes)}\n")

with_id = []
for m in classes:
    cls, body = m.group(1), m.group(2)
    fields = re.findall(r"^\s+(\w+) \((\w+)\)", body, re.M)
    names = [f[0] for f in fields]
    if any("session" in n for n in names):
        ep = re.findall(r"path = '([^']+)'", body)
        print(f"{cls}")
        if ep:
            print("    endpoint:", ep[0])
        if "Custom endpoint" in body:
            print("    endpoint: (custom)")
        for n, t in fields:
            print(f"      - {n}: {t}")
        print()

print("\n=== any class whose fields include kernel_session_id as OUTPUT ===")
for m in classes:
    cls, body = m.group(1), m.group(2)
    if "kernel_session_id" in body and not cls.endswith("Request"):
        print("  candidate:", cls)

print("\n=== kagglesdk version ===")
import kagglesdk  # noqa

print("  ", getattr(kagglesdk, "__version__", "unknown"), kagglesdk.__file__)

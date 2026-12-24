"""Idempotently configure /koma/ buffering; restore on validation failure."""
from __future__ import annotations

import argparse
import pathlib
import re
import shutil
import subprocess
import time

DIRECTIVES = {
    "proxy_buffering": "on", "proxy_buffers": "16 256k", "proxy_buffer_size": "256k",
    "proxy_busy_buffers_size": "512k", "proxy_max_temp_file_size": "0",
    "proxy_read_timeout": "3700s", "proxy_send_timeout": "3700s",
}


def configure_buffering(text: str) -> str:
    match = re.search(r"location\s+\^~\s+/koma/\s*\{", text)
    if not match:
        raise ValueError("找不到 /koma/ 块")
    start = match.end()
    depth, end = 1, start
    while end < len(text) and depth:
        depth += (text[end] == "{") - (text[end] == "}")
        end += 1
    if depth:
        raise ValueError("/koma/ 块缺少闭合括号")
    end -= 1
    block = text[start:end]
    names = "|".join([*DIRECTIVES, "proxy_cache"])
    block = re.sub(r"(?m)^[ \t]*(?:" + names + r")[ \t]+[^;\n]*;[ \t]*\n?", "", block)
    closing_indent = re.search(r"[ \t]*$", block)[0]
    body = block.rstrip(" \t\r\n")
    added = "".join(f"        {name} {value};\n" for name, value in DIRECTIVES.items())
    return text[:start] + body + "\n" + added + closing_indent + text[end:]


def apply_config(conf: pathlib.Path) -> bool:
    original = conf.read_text(encoding="utf-8")
    updated = configure_buffering(original)
    if original == updated:
        return False
    backup = conf.with_name(conf.name + f".bak-koma-buffering-{time.time_ns()}")
    shutil.copy2(conf, backup)
    try:
        conf.write_text(updated, encoding="utf-8")
        result = subprocess.run(["nginx", "-t"], capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError("nginx 配置校验失败：" + result.stderr[-500:])
        subprocess.run(["systemctl", "reload", "nginx"], check=True)
    except Exception:
        shutil.copy2(backup, conf)
        raise
    return True


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=pathlib.Path, help="Nginx 站点配置文件")
    print("nginx reloaded" if apply_config(parser.parse_args().config) else "already configured")

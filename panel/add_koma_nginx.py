"""把 Koma 控制台挂到 nginx 的 /koma/ 子路径下（幂等，可重复执行）。"""
import argparse
import pathlib
import shutil
import subprocess
import time

MARK = "# ── Koma 生图控制台"

SNIPPET = """
    # ── Koma 生图控制台（子路径 /koma/，面板侧用 <base> + 相对路径适配）
    location = /koma {
        return 301 /koma/;
    }
    location ^~ /koma/ {
        proxy_pass http://127.0.0.1:25678/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $http_cf_connecting_ip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Prefix /koma;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        client_max_body_size 32m;
        proxy_read_timeout 3700s;
        proxy_send_timeout 3700s;
        proxy_connect_timeout 15s;
    }
"""

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=pathlib.Path, help="Nginx 站点配置文件")
    parser.add_argument("domain", help="目标 server_name，例如 studio.example.com")
    args = parser.parse_args()
    conf = args.config
    text = conf.read_text(encoding="utf-8")
    if MARK in text:
        print("already present, nothing to do")
        return
    anchor = f"server_name {args.domain};"
    if text.count(anchor) != 1:
        raise SystemExit(f"需要唯一的 {anchor}")
    start = text.index(anchor)
    position = text.find("\n    location / {", start)
    end = text.find("\n}", start)
    if end < 0 or not start < position < end:
        raise SystemExit("找不到该 server 块内的 location / {，请按部署文档手动配置")
    backup = conf.with_name(conf.name + f".bak-koma.{time.time_ns()}")
    shutil.copy2(conf, backup)
    try:
        conf.write_text(text[:position] + "\n" + SNIPPET + text[position:], encoding="utf-8")
        subprocess.run(["nginx", "-t"], check=True)
        subprocess.run(["systemctl", "reload", "nginx"], check=True)
    except Exception:
        shutil.copy2(backup, conf)
        raise
    print("nginx reloaded, backup:", backup)


if __name__ == "__main__":
    main()

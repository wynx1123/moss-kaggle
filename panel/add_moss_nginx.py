"""把 MOSS 控制台挂到 nginx 的 /moss/ 子路径下（幂等，可重复执行）。"""
import pathlib
import shutil
import subprocess
import time

CONF = pathlib.Path("/etc/nginx/sites-available/wynx1123.conf")
MARK = "# ── MOSS 生图控制台"

SNIPPET = """
    # ── MOSS 生图控制台（子路径 /moss/，面板侧用 <base> + 相对路径适配）
    location = /moss {
        return 301 /moss/;
    }
    location ^~ /moss/ {
        proxy_pass http://127.0.0.1:25678/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $http_cf_connecting_ip;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header X-Forwarded-Prefix /moss;
        proxy_set_header Connection "";
        proxy_buffering off;
        proxy_cache off;
        client_max_body_size 32m;
        proxy_read_timeout 3700s;
        proxy_send_timeout 3700s;
        proxy_connect_timeout 15s;
    }
"""

text = CONF.read_text(encoding="utf-8")
if MARK in text:
    print("already present, nothing to do")
else:
    stamp = time.strftime("%Y%m%d_%H%M%S")
    bak = CONF.with_suffix(f".conf.bak-moss.{stamp}")
    shutil.copy2(CONF, bak)
    print("backup:", bak)

    # 定位 wynx1123.cc.cd 那个 server 块里的第一个 "location / {"
    anchor_server = "server_name wynx1123.cc.cd;"
    i = text.find(anchor_server)
    if i < 0:
        raise SystemExit("找不到 server_name wynx1123.cc.cd")
    j = text.find("\n    location / {", i)
    if j < 0:
        raise SystemExit("找不到该 server 块内的 location / {")
    text = text[:j] + "\n" + SNIPPET + text[j:]
    CONF.write_text(text, encoding="utf-8")
    print("inserted at offset", j)

test = subprocess.run(["nginx", "-t"], capture_output=True, text=True)
print("nginx -t rc:", test.returncode)
print(test.stderr.strip()[-500:])
if test.returncode != 0:
    raise SystemExit("nginx 配置校验失败，未 reload")

subprocess.run(["systemctl", "reload", "nginx"], check=True)
print("nginx reloaded")

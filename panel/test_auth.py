#!/usr/bin/env python3
"""Koma 控制台鉴权 + 管理面板自测。

用法（在仓库根目录执行）：
    python panel/test_auth.py

脚本会在 127.0.0.1:8098（端口被占用时自动顺延）启动一个真实的 uvicorn 实例：
    uvicorn panel.panel:app --host 127.0.0.1 --port 8098
其中 KOMA_FORCE_URL 指向一个不可达的假网关（http://127.0.0.1:9），
所以本地不需要装好 Kaggle 凭据、也不需要真实上游。

覆盖：无密码拒绝启动、未登录跳转/401、错误密码、正确登录、cookie 属性、
      伪造/过期 token、/admin、Bearer 通道、登出、5 次失败锁定。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback

import requests

ROOT = pathlib.Path(__file__).resolve().parent.parent

# 测试用固定凭据（只用于本地测试服务）
PASSWORD = "test-password-123"
SECRET = "unit-test-secret-0123456789abcdef"
API_KEY = "unit-test-api-key-42"
FAKE_UPSTREAM = "http://127.0.0.1:9"
TEST_KERNEL = "test/moss-kernel"

STATUS_KEYS = {"phase", "kaggle", "url", "detail", "since", "push_at",
               "last_error", "steps", "elapsed", "kernel"}

PORT = 0
BASE = ""
SERVER: subprocess.Popen | None = None
SERVER_LOG = None
SERVER_LOG_PATH: pathlib.Path | None = None
TMPDIR: pathlib.Path | None = None
SESSION = requests.Session()


# ---------------------------------------------------------------- helpers

def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def make_token(expiry: int, secret: str = SECRET) -> str:
    ts = str(int(expiry)).encode("ascii")
    sig = hmac.new(secret.encode("utf-8"), ts, hashlib.sha256).digest()
    return f"{b64u(ts)}.{b64u(sig)}"


def eq(actual, expected, label: str) -> None:
    if actual != expected:
        raise AssertionError(f"{label}: 期望 {expected!r}，实际 {actual!r}")


def ok(cond, label: str) -> None:
    if not cond:
        raise AssertionError(label)


def _server_env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("KOMA_")}
    env.update({
        "PYTHONUNBUFFERED": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUTF8": "1",
        "KOMA_PANEL_PASSWORD": PASSWORD,
        "KOMA_SECRET": SECRET,
        "KOMA_API_KEY": API_KEY,
        "KOMA_FORCE_URL": FAKE_UPSTREAM,
        "KOMA_KERNEL": TEST_KERNEL,
        "KOMA_NTFY": "koma-test-topic",
        "KOMA_BATCH_DIR": str(ROOT / "batch"),
        "KAGGLE_CONFIG_DIR": str(TMPDIR / "kaggle-empty") if TMPDIR else "",
        "KOMA_POWER_STATE_FILE": str(TMPDIR / 'power.json'),
    })
    return env


def _free_port(preferred: int = 8098) -> int:
    for port in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise RuntimeError(f"{preferred}..{preferred + 19} 都没有空闲端口")


def start_server() -> None:
    global PORT, BASE, SERVER, SERVER_LOG, SERVER_LOG_PATH, TMPDIR
    TMPDIR = pathlib.Path(tempfile.mkdtemp(prefix="koma-auth-test-"))
    PORT = _free_port(8098)
    BASE = f"http://127.0.0.1:{PORT}"
    SERVER_LOG_PATH = TMPDIR / "server.log"
    SERVER_LOG = open(SERVER_LOG_PATH, "w", encoding="utf-8")
    cmd = [sys.executable, "-m", "uvicorn", "panel.panel:app",
           "--host", "127.0.0.1", "--port", str(PORT), "--log-level", "warning"]
    SERVER = subprocess.Popen(cmd, cwd=str(ROOT), env=_server_env(),
                              stdout=SERVER_LOG, stderr=subprocess.STDOUT)
    deadline = time.time() + 40
    while time.time() < deadline:
        if SERVER.poll() is not None:
            tail = SERVER_LOG_PATH.read_text(encoding="utf-8", errors="replace")[-3000:]
            raise RuntimeError(f"uvicorn 提前退出（exit={SERVER.returncode}）：\n{tail}")
        try:
            r = requests.get(BASE + "/healthz", timeout=2)
            if r.status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(0.25)
    raise RuntimeError("uvicorn 40 秒内没有就绪")


def stop_server() -> None:
    global SERVER, SERVER_LOG
    if SERVER is not None and SERVER.poll() is None:
        SERVER.terminate()
        try:
            SERVER.wait(timeout=10)
        except subprocess.TimeoutExpired:
            SERVER.kill()
            try:
                SERVER.wait(timeout=10)
            except Exception:
                pass
    SERVER = None
    if SERVER_LOG is not None:
        try:
            SERVER_LOG.close()
        except Exception:
            pass
        SERVER_LOG = None


def server_log_tail(lines: int = 40) -> str:
    if SERVER_LOG_PATH is None or not SERVER_LOG_PATH.exists():
        return ""
    try:
        return "\n".join(
            SERVER_LOG_PATH.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:])
    except Exception:
        return ""


# ---------------------------------------------------------------- tests

def test_01_missing_password_exits() -> None:
    """1. 未设置 KOMA_PANEL_PASSWORD 时导入模块必须立即退出（非 0）。"""
    env = {k: v for k, v in os.environ.items() if not k.startswith("KOMA_")}
    env.update({"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    proc = subprocess.run([sys.executable, "-c", "import panel.panel"],
                          cwd=str(ROOT), env=env, capture_output=True, timeout=120)
    out = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace")
    ok(proc.returncode != 0,
       f"未设置密码时应拒绝启动，实际 returncode={proc.returncode}；输出：{out[-600:]}")
    ok("KOMA_PANEL_PASSWORD" in out,
       f"退出前应提示 KOMA_PANEL_PASSWORD，实际输出：{out[-600:]}")


def test_02_healthz_public() -> None:
    """/healthz 不需要登录。"""
    r = requests.get(BASE + "/healthz", timeout=10)
    eq(r.status_code, 200, "未登录 GET /healthz")
    ok(r.json().get("ok") is True, "/healthz 应返回 ok=true")
    ok(r.json().get("version"), "/healthz 应带 version")


def test_03_root_redirects_to_login() -> None:
    """2. 未登录访问 / → 302 到 /login。"""
    r = requests.get(BASE + "/", timeout=10, allow_redirects=False)
    eq(r.status_code, 302, "未登录 GET /")
    eq(r.headers.get("location"), "/login", "未登录 GET / 的 Location")


def test_04_api_and_admin_unauthorized() -> None:
    """3. 未登录访问 /api/* → 401 JSON；/admin 页面 → 302。"""
    for path in ("/api/status", "/api/admin/info"):
        r = requests.get(BASE + path, timeout=10)
        eq(r.status_code, 401, f"未登录 GET {path}")
        eq(r.json().get("error"), "unauthorized", f"未登录 GET {path} 的 JSON")
    r = requests.post(BASE + "/api/power", json={"action": "off"}, timeout=10)
    eq(r.status_code, 401, "未登录 POST /api/power")
    r = requests.post(BASE + "/api/admin/force-power", json={"action": "off"}, timeout=10)
    eq(r.status_code, 401, "未登录 POST /api/admin/force-power")
    r = requests.get(BASE + "/api/up/workflow", timeout=10)
    eq(r.status_code, 401, "未登录 GET /api/up/workflow")
    r = requests.post(BASE + "/api/generate", json={"prompt": "x"}, timeout=10)
    eq(r.status_code, 401, "未登录且无 Bearer POST /api/generate")
    r = requests.get(BASE + "/admin", timeout=10, allow_redirects=False)
    eq(r.status_code, 302, "未登录 GET /admin")
    eq(r.headers.get("location"), "/login", "未登录 GET /admin 的 Location")


def test_05_wrong_password_shows_error() -> None:
    """4. 错误密码 → 重新渲染登录页并显示错误（不是裸 401）。"""
    r = requests.post(BASE + "/login", data={"password": "definitely-wrong"},
                      timeout=10, allow_redirects=False)
    eq(r.status_code, 200, "错误密码的状态码（应为登录页而不是 401）")
    ok("text/html" in r.headers.get("content-type", ""), "错误密码应返回 HTML 登录页")
    body = r.text
    ok('name="password"' in body, "错误密码返回的页面应仍是登录表单")
    ok("密码" in body and ("错误" in body or "不正确" in body), "登录页应显示密码错误提示")
    ok("koma_session" not in r.headers.get("set-cookie", ""), "错误密码不应下发 cookie")


def test_06_login_sets_cookie() -> None:
    """5a. 正确密码 → 302 + Set-Cookie（HttpOnly/Path/Max-Age/SameSite）。"""
    r = requests.post(BASE + "/login", data={"password": PASSWORD},
                      timeout=10, allow_redirects=False)
    eq(r.status_code, 302, "正确密码的状态码")
    eq(r.headers.get("location"), "/", "登录成功后的跳转地址")
    set_cookie = r.headers.get("set-cookie", "")
    low = set_cookie.lower()
    ok("koma_session=" in set_cookie, f"应下发 koma_session，实际 Set-Cookie={set_cookie!r}")
    ok("httponly" in low, "cookie 应带 HttpOnly")
    ok("path=/" in low, "cookie 应带 Path=/")
    ok("max-age=2592000" in low, f"cookie 应带 Max-Age=2592000，实际 {set_cookie!r}")
    ok("samesite=lax" in low, "cookie 应带 SameSite=Lax")

    token = r.cookies.get("koma_session")
    ok(bool(token), "响应里应能取到 koma_session 值")
    assert token is not None
    SESSION.cookies.update(r.cookies)

    parts = token.split(".")
    eq(len(parts), 2, "token 应为 base64url(expiry).base64url(sig) 两段")
    expiry = int(base64.urlsafe_b64decode(parts[0] + "=" * (-len(parts[0]) % 4)).decode("ascii"))
    now = int(time.time())
    ok(now + 2591900 <= expiry <= now + 2592100,
       f"token 过期时间应约为 30 天后，实际还差 {expiry - now}s")
    expected_sig = hmac.new(SECRET.encode("utf-8"), str(expiry).encode("ascii"),
                            hashlib.sha256).digest()
    actual_sig = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
    ok(hmac.compare_digest(expected_sig, actual_sig),
       "token 签名应能用 KOMA_SECRET 按 hmac_sha256(secret, expiry_ts) 复算")


def test_07_cookie_status_ok() -> None:
    """5b. 带 cookie 访问 /api/status → 200，原有返回结构不变。"""
    r = SESSION.get(BASE + "/api/status", timeout=10)
    eq(r.status_code, 200, "带 cookie GET /api/status")
    j = r.json()
    missing = STATUS_KEYS - set(j.keys())
    ok(not missing, f"/api/status 返回结构缺字段：{sorted(missing)}")
    ok(j["phase"] in {"checking", "off", "booting", "deploying", "ready", "stopping", "error"},
       f"phase 应为支持的枚举，实际 {j['phase']!r}")
    ok(j["kernel"] == TEST_KERNEL, "kernel 应来自 KOMA_KERNEL")
    ok(isinstance(j["elapsed"], int), "elapsed 应为整数")
    ok(j["phase"] in {"checking", "off", "error"},
       f"未获取到平台状态时不可误报运行，实际 {j['phase']!r}")


def test_08_admin_page_and_info() -> None:
    """6. 带 cookie 访问 /admin → 200；/api/admin/info 字段齐全（含最近日志）。"""
    r = SESSION.get(BASE + "/admin", timeout=10)
    eq(r.status_code, 200, "带 cookie GET /admin")
    body = r.text
    for token in ("Koma Studio · 管理", "工作流管理", "运行信息", "危险操作",
                  "API 用法", "api/admin/force-power", "api/admin/info", "curl"):
        ok(token in body, f"/admin 页面缺少内容：{token!r}")

    r = SESSION.get(BASE + "/api/admin/info", timeout=10)
    eq(r.status_code, 200, "带 cookie GET /api/admin/info")
    j = r.json()
    for key in ("version", "started_at", "started_at_text", "python", "kernel",
                "upstream_health", "logs"):
        ok(key in j, f"/api/admin/info 缺少字段：{key}")
    eq(j["kernel"], TEST_KERNEL, "/api/admin/info 的 kernel 应来自 KOMA_KERNEL")
    ok(isinstance(j["python"], str) and j["python"], "/api/admin/info 应返回 Python 版本")
    ok(isinstance(j["upstream_health"], dict), "upstream_health 应为对象")
    ok(isinstance(j["logs"], list), "logs 应为列表")
    ok(len(j["logs"]) <= 100, f"logs 最多 100 行，实际 {len(j['logs'])}")
    ok(any("Koma 控制台 v" in line for line in j["logs"]),
       f"启动日志应被环形缓冲收集，实际 logs={j['logs'][:3]}")

    # 首页仍可访问，并且新增了管理入口 / 退出按钮
    r = SESSION.get(BASE + "/", timeout=10)
    eq(r.status_code, 200, "带 cookie GET /")
    ok('href="admin"' in r.text, "首页应有指向 /admin 的管理链接")
    ok("btnLogout" in r.text, "首页应有退出按钮")
    ok('id="prompt"' in r.text and 'id="wfCard"' in r.text,
       "首页原有生图 / 工作流模块应保持存在")

    # 管理面板的强制开关机：非法 action 只返回 400，不触发真实操作
    r = SESSION.post(BASE + "/api/admin/force-power", json={"action": "bogus"}, timeout=10)
    eq(r.status_code, 400, "POST /api/admin/force-power 非法 action")
    # /api/power 行为保持一致
    r = SESSION.post(BASE + "/api/power", json={"action": "bogus"}, timeout=10)
    eq(r.status_code, 400, "POST /api/power 非法 action")

    # 危险操作接口与 /api/power 行为一致：假上游不可达 → 200 且返回结构相同
    r1 = SESSION.post(BASE + "/api/power", json={"action": "off"}, timeout=30)
    r2 = SESSION.post(BASE + "/api/admin/force-power", json={"action": "off"}, timeout=30)
    eq(r1.status_code, 200, "POST /api/power {off} 假上游下仍应返回 200")
    eq(r2.status_code, 200, "POST /api/admin/force-power {off} 假上游下仍应返回 200")
    eq(set(r2.json().keys()), set(r1.json().keys()),
       "/api/admin/force-power 返回结构应与 /api/power 一致")
    eq(r2.json().get("ok"), r1.json().get("ok"),
       "假上游不可达时 /api/admin/force-power 的 ok 应与 /api/power 一致")


def test_09_forged_and_expired_tokens() -> None:
    """7. 伪造 / 过期 / 被篡改 token → 401；自行按规范签发的有效 token → 200。"""
    now = int(time.time())
    valid = make_token(now + 3600)
    tampered = valid[:-3] + ("AAA" if valid[-3:] != "AAA" else "BBB")
    cases = {
        "乱码": "not-a-token",
        "两段乱码": "aaaa.bbbb",
        "错误签名(别的 secret)": make_token(now + 3600, secret="wrong-secret"),
        "已过期": make_token(now - 120),
        "被篡改": tampered,
        "空串": "",
    }
    for label, token in cases.items():
        r = requests.get(BASE + "/api/status", cookies={"koma_session": token}, timeout=10)
        eq(r.status_code, 401, f"{label} token 访问 /api/status")
        eq(r.json().get("error"), "unauthorized", f"{label} token 的 401 JSON")

    # 按规范自行构造的有效 token（直接证明 HMAC 方案与实现一致）
    r = requests.get(BASE + "/api/status", cookies={"koma_session": valid}, timeout=10)
    eq(r.status_code, 200, "按规范自签的有效 token 应能通过鉴权")


def test_10_bearer_channel_only_for_generate() -> None:
    """额外：Bearer 生图通道，不能访问管理接口。"""
    headers = {"Authorization": "Bearer " + API_KEY}
    r = requests.post(BASE + "/api/generate", json={"prompt": "x"},
                      headers={"Authorization": "Bearer wrong-key"}, timeout=10)
    eq(r.status_code, 401, "错误 Bearer 调 /api/generate")
    r = requests.get(BASE + "/api/status", headers=headers, timeout=10)
    eq(r.status_code, 401, "Bearer 不应能访问 /api/status")
    r = requests.get(BASE + "/api/admin/info", headers=headers, timeout=10)
    eq(r.status_code, 401, "Bearer 不应能访问 /api/admin/info")

    # 正确 Bearer 通过鉴权后，会因为假上游不可达而返回 503/502（关键：不是 401）
    r = requests.post(BASE + "/api/generate", json={"prompt": "x"}, headers=headers, timeout=30)
    ok(r.status_code in (502, 503),
       f"正确 Bearer 应通过鉴权（假上游下 502/503），实际 {r.status_code}: {r.text[:200]}")
    ok(r.json().get("error") != "unauthorized", "正确 Bearer 不应被判 unauthorized")

    # 无效 cookie + 正确 Bearer：/api/generate 仍可用
    r = requests.post(BASE + "/api/generate", json={"prompt": "x"}, headers=headers,
                      cookies={"koma_session": "garbage"}, timeout=30)
    ok(r.status_code in (502, 503),
       f"Bearer 应能替代 cookie 调 /api/generate，实际 {r.status_code}")


def test_11_upstream_proxy_with_cookie() -> None:
    """带 cookie 可离线读取持久化工作流库。"""
    r = SESSION.get(BASE + "/api/up/workflow", timeout=40)
    eq(r.status_code, 200, "登录后可离线读取工作流库")
    ok(r.json().get("persistent"), "工作流库应持久化")


def test_12_logout_clears_cookie() -> None:
    """额外：/logout 清 cookie 跳回 /login，之后接口回到 401。"""
    r = SESSION.get(BASE + "/logout", timeout=10, allow_redirects=False)
    eq(r.status_code, 302, "GET /logout")
    eq(r.headers.get("location"), "/login", "GET /logout 的 Location")
    low = r.headers.get("set-cookie", "").lower()
    ok("koma_session" in low, "登出应下发 koma_session 清理 cookie")
    ok("max-age=0" in low or "expires=thu, 01 jan 1970" in low,
       f"登出 cookie 应过期，实际 Set-Cookie={r.headers.get('set-cookie')!r}")
    SESSION.cookies.clear()
    r = SESSION.get(BASE + "/api/status", timeout=10)
    eq(r.status_code, 401, "登出后 GET /api/status")


def test_13_login_rate_limit() -> None:
    """8. 同一 IP 连续 5 次错误密码 → 第 5 次起 429，锁定期内正确密码也 429。"""
    # 先成功登录一次，把失败计数清零，保证本用例从 0 开始
    r = requests.post(BASE + "/login", data={"password": PASSWORD},
                      timeout=10, allow_redirects=False)
    eq(r.status_code, 302, "限流测试前重新登录应成功（重置失败计数）")

    for i in range(4):
        r = requests.post(BASE + "/login", data={"password": f"wrong-{i}"},
                          timeout=10, allow_redirects=False)
        eq(r.status_code, 200, f"第 {i + 1} 次错误密码仍应是登录页")
    r = requests.post(BASE + "/login", data={"password": "wrong-4"},
                      timeout=10, allow_redirects=False)
    eq(r.status_code, 429, "第 5 次错误密码应触发 429 锁定")
    r = requests.post(BASE + "/login", data={"password": PASSWORD},
                      timeout=10, allow_redirects=False)
    eq(r.status_code, 429, "锁定 60 秒内即使密码正确也应返回 429")
    body = r.text
    ok("锁定" in body or "尝试次数" in body, "429 页面应说明被限流的原因")


# ---------------------------------------------------------------- runner

TESTS = [
    test_01_missing_password_exits,      # 不需要服务
    test_02_healthz_public,
    test_03_root_redirects_to_login,
    test_04_api_and_admin_unauthorized,
    test_05_wrong_password_shows_error,
    test_06_login_sets_cookie,
    test_07_cookie_status_ok,
    test_08_admin_page_and_info,
    test_09_forged_and_expired_tokens,
    test_10_bearer_channel_only_for_generate,
    test_11_upstream_proxy_with_cookie,
    test_12_logout_clears_cookie,
    test_13_login_rate_limit,
]


def run_one(fn, results: list) -> None:
    name = fn.__name__
    try:
        fn()
    except AssertionError as e:
        print(f"[FAIL] {name}: {e}")
        results.append((name, False))
    except Exception as e:
        print(f"[ERROR] {name}: {type(e).__name__}: {e}")
        traceback.print_exc(limit=2)
        results.append((name, False))
    else:
        doc = (fn.__doc__ or "").strip().splitlines()[0]
        print(f"[PASS] {name}  —  {doc}")
        results.append((name, True))


def main() -> int:
    print("=" * 66)
    print("Koma 控制台鉴权 + 管理面板自测")
    print(f"Python {sys.version.split()[0]} · requests {requests.__version__}")
    print("=" * 66)

    results: list = []

    # 用例 1 单独跑（导入即退出，不需要服务）
    run_one(TESTS[0], results)

    try:
        start_server()
    except Exception as e:
        print(f"[FAIL] 无法启动测试服务：{e}")
        return 1
    print(f"测试服务：{BASE}  （假上游 KOMA_FORCE_URL={FAKE_UPSTREAM}）")
    print("-" * 66)
    try:
        for fn in TESTS[1:]:
            run_one(fn, results)
    finally:
        stop_server()

    passed = sum(1 for _, good in results if good)
    total = len(results)
    print("-" * 66)
    if passed != total:
        print(f"结果：{passed}/{total} 通过 [FAIL]")
        tail = server_log_tail(40)
        if tail:
            print("---- 服务端日志（末尾 40 行）----")
            print(tail)
        returncode = 1
    else:
        print(f"结果：{passed}/{total} 全部通过 [OK]")
        returncode = 0

    if TMPDIR is not None:
        shutil.rmtree(TMPDIR, ignore_errors=True)
    return returncode


if __name__ == "__main__":
    sys.exit(main())

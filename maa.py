"""MaaXuexi 封装：进程健康检查、初始化、连接设备、跑任务、等结束。

MaaXuexi 是编译好的二进制，只能通过本地 HTTP API 驱动：
    POST /api/settings       初始化 MAA（必须，否则后续接口返回「MAA未初始化」）
    POST /api/connect_device 绑定设备
    POST /api/start          启动任务列表
    POST /api/stop           停止
"""
import json
import os
import subprocess
import time
import urllib.request
from pathlib import Path

import config
import device

MAA_DIR = config.MAA_DIR
MAA_LOG = Path("/tmp/xxqg_maa.log")
MAA_DEBUG_LOG = MAA_DIR / "debug" / "maafw.log"
BASE = "http://127.0.0.1:8000"

API_KEY = config.API_KEY
MODEL = config.MODEL_MAA

SCREENCAP = 18446744073709551559
INPUT = 18446744073709551607


def _post(path, payload=None, timeout=30):
    body = json.dumps(payload or {}).encode()
    req = urllib.request.Request(BASE + path, body, {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.load(resp)
    except Exception as exc:
        return {"status": "failed", "error": str(exc)}


def _get(path, timeout=10):
    try:
        with urllib.request.urlopen(BASE + path, timeout=timeout) as resp:
            return json.load(resp)
    except Exception as exc:
        return {"status": "failed", "error": str(exc)}


def alive() -> bool:
    return _get("/api/status").get("status") == "running"


def ensure_running(wait=40) -> bool:
    if alive():
        return True
    env = dict(os.environ, BROWSER="true")
    subprocess.Popen(
        ["./MaaXuexi"], cwd=str(MAA_DIR), env=env,
        stdout=open(MAA_LOG, "ab"), stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    for _ in range(wait):
        if alive():
            return True
        time.sleep(1)
    return False


def init() -> bool:
    """必须调用，否则 MAA 未初始化，connect/start 都会失败。"""
    return _post("/api/settings", {"api_key": API_KEY, "model": MODEL}).get("status") == "success"


def connect() -> bool:
    payload = {
        "name": "auto",
        "adb_path": "/usr/bin/adb",
        "address": device.serial(),
        "screencap_methods": SCREENCAP,
        "input_methods": INPUT,
        "config": {},
    }
    return _post("/api/connect_device", payload, timeout=60).get("status") == "success"


def start(tasklist) -> bool:
    return _post("/api/start", {
        "tasklist": tasklist, "fast_answer": False, "debug": False,
    }).get("status") == "success"


def stop() -> bool:
    return _post("/api/stop").get("status") == "success"


def _log_mtime() -> float:
    try:
        return MAA_DEBUG_LOG.stat().st_mtime
    except FileNotFoundError:
        return 0


def run(tasklist, max_minutes=30, idle_seconds=180, heartbeat_minutes=6) -> bool:
    """跑一组任务并等它自然结束。

    三重判定：
    - 日志静止 idle_seconds → 正常结束
    - 日志超过 heartbeat_minutes 完全没动 → 任务卡死，提前失败
    - 超过 max_minutes → 硬上限
    """
    if not ensure_running():
        print("    MaaXuexi 启动失败")
        return False
    if not init():
        print("    MAA 初始化失败")
        return False
    if not connect():
        print("    设备连接失败")
        return False

    # 应用可能被上一次任务切到后台/负一屏，MaaXuexi 会在错误页面上盲操作
    device.launch()
    time.sleep(2)

    if not start(tasklist):
        # 常见原因：上一次任务没结束，状态卡在「任务已开始」
        print("    启动被拒绝，尝试 stop 后重试")
        stop()
        time.sleep(3)
        if not init() or not connect() or not start(tasklist):
            print("    重试仍失败")
            return False

    started = time.time()
    deadline = started + max_minutes * 60
    last = _log_mtime()
    last_change = time.time()

    app_pages = ("HomeActivity", "Window2Activity", "CommonWebViewActivity", "FlutterActivity")
    while time.time() < deadline:
        time.sleep(15)
        # MaaXuexi 的返回键可能把应用退出到桌面甚至负一屏，跑丢就拉回来
        act = device.activity()
        if act and not any(k in act for k in app_pages):
            print("    应用被切走，拉回前台")
            device.launch()
        cur = _log_mtime()
        if cur != last:
            last, last_change = cur, time.time()
            continue
        quiet = time.time() - last_change
        if quiet > idle_seconds:
            stop()
            return True
        if quiet > heartbeat_minutes * 60:
            print(f"    日志 {int(quiet)} 秒无变化，判定卡死")
            stop()
            return False

    stop()
    print(f"    超过 {max_minutes} 分钟未结束，强制停止")
    return False

#!/usr/bin/env python3
"""控制台服务：FastAPI + 静态单页 + SSE 日志 + 定时调度。

和 runner 的耦合只有一个点：子进程的 stdout（JSON Lines）。
状态从 data/state.json 读，历史从 SQLite 读。
"""
import asyncio
import datetime
import json
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import config

ROOT = Path(__file__).parent
app = FastAPI(title="学习强国控制台")

app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost", "testserver"])


@app.middleware("http")
async def local_requests(request, call_next):
    if request.method == "POST" and request.headers.get("x-console") != "1":
        return JSONResponse({"detail": "请通过本机控制台操作"}, status_code=403)
    return await call_next(request)


@app.post("/api/check")
def check(restore: bool = False):
    import runner
    import portable
    import device
    lock = runner.acquire_lock()
    if lock is None:
        raise HTTPException(409, "设备正在使用")
    with lock:
        try:
            online = device._serials()
            if restore:
                portable.restore(portable.select(online))
            if not online:
                raise RuntimeError("设备离线。" + device.wireless_status())
            report = portable.inspect(online)
            report["无线发现"] = device.wireless_status()
            return report
        except Exception as exc:
            raise HTTPException(409, str(exc)[:120]) from exc


proc = None                      # 当前 runner 子进程
proc_lock = threading.Lock()
log_buffer = []                  # [{"seq": n, "line": str}]
seq_counter = {"n": 0}
task_state = {}                  # {"每日答题": {"phase": "start", "ok": None}}
last_items = {}                  # {"每日答题": [5, 5], ...}
last_score = {"today": None, "total": None}
scheduled_day = {"date": None}


def push(line: str):
    seq_counter["n"] += 1
    log_buffer.append({"seq": seq_counter["n"], "line": line})
    if len(log_buffer) > 3000:
        del log_buffer[:1500]
    # 同时落盘：容器重启后内存日志全丢，明早排查就只剩这一份
    try:
        with open(config.LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%m-%d %H:%M:%S} {line}\n")
    except Exception:
        pass


def read_state() -> dict:
    try:
        return json.loads(config.STATE_FILE.read_text())
    except Exception:
        return {"phase": "idle"}


def read_history(limit=30):
    if not config.DB_FILE.exists():
        return []
    conn = sqlite3.connect(config.DB_FILE)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            item["results"] = [
                dict(x) for x in conn.execute(
                    "SELECT task,started_at,ended_at,ok,delta,note FROM results WHERE run_id=?",
                    (r["id"],)).fetchall()
            ]
            out.append(item)
        return out
    except Exception:
        return []
    finally:
        conn.close()


class RunReq(BaseModel):
    tasks: list[str] | str = "maximize"
    force: bool = False


def _reader(child):
    """后台线程：把 runner 的 JSON 行转成日志缓冲和任务状态。"""
    pipe = child.stdout
    global proc
    for raw in iter(pipe.readline, b""):
        line = raw.decode("utf-8", "ignore").rstrip()
        if not line:
            continue
        try:
            evt = json.loads(line)
        except Exception:
            push(line)
            continue
        t = evt.get("t")
        if t == "log":
            push(evt.get("msg", ""))
        elif t == "task":
            name = evt.get("task")
            if evt.get("phase") == "start":
                task_state[name] = {"phase": "running"}
                push(f"▶ {name} 开始")
            else:
                task_state[name] = {
                    "phase": "done",
                    "ok": evt.get("ok"),
                    "delta": evt.get("delta"),
                    "note": evt.get("note"),
                }
                mark = f"+{evt.get('delta')}" if evt.get("delta") else "未计分"
                push(f"■ {name} 结束 {mark}  {evt.get('note', '')}")
        elif t == "items":
            for name, pair in (evt.get("items") or {}).items():
                last_items[name] = pair
            summary = "  ".join(f"{k} {v[0]}/{v[1]}" for k, v in last_items.items())
            push(f"[进度] {summary}")
        elif t == "state":
            if evt.get("phase") in ("preflight", "reconnecting"):
                task_state.clear()
                last_items.clear()
                last_score.update(today=None, total=None)
            if evt.get("score") is not None:
                last_score["today"] = evt["score"]
            if evt.get("total") is not None:
                last_score["total"] = evt["total"]
            if evt.get("phase") == "running":
                push(f"[开始] 今日 {evt.get('score')} 分，累计 {evt.get('total')} 分")
        elif t == "done":
            last_score["today"] = evt.get("score")
            last_score["total"] = evt.get("total")
            push(f"[完成] 今日 {evt.get('score')} 分，累计 {evt.get('total')} 分")
        elif t == "error":
            push(f"[错误] {evt.get('msg', '')}")
    pipe.close()
    child.wait()
    with proc_lock:
        if proc is child:
            proc = None
    push("—— 执行器已退出 ——")


def launch(tasks, force=False) -> dict:
    global proc
    with proc_lock:
        if proc and proc.poll() is None:
            raise HTTPException(status_code=409, detail="已有任务在运行")
        if (config.DATA_DIR / "restore.json").exists():
            raise HTTPException(409, "上次设置未恢复，请先连接原手机并恢复设置")
        cmd = [sys.executable, str(ROOT / "runner.py"), "--json",
               "--tasks", tasks if isinstance(tasks, str) else ",".join(tasks)]
        if force:
            cmd.append("--force")
        proc = subprocess.Popen(
            cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        )
        pid = proc.pid
        threading.Thread(target=_reader, args=(proc,), daemon=True).start()
    return {"ok": True, "pid": pid}


@app.post("/api/run")
def api_run(req: RunReq):
    return launch(req.tasks, req.force)


@app.post("/api/stop")
def api_stop():
    with proc_lock:
        if not proc or proc.poll() is not None:
            return {"ok": False, "msg": "没有正在运行的任务"}
        child = proc
        child.terminate()
    # 释放进程锁，让状态查询和日志在恢复设置期间仍能响应。
    try:
        child.wait(timeout=60)
    except subprocess.TimeoutExpired:
        child.kill()
        push("执行器未响应，已强制结束，请确认是否需要恢复设置")
    push("已发送停止信号")
    return {"ok": True}


@app.get("/api/state")
def api_state():
    st = read_state()
    with proc_lock:
        running = bool(proc and proc.poll() is None)
    # 服务重启后内存里没有分数，用 state.json 落盘的值兜底
    if isinstance(st.get("score"), int):
        last_score["today"] = st["score"]
    if isinstance(st.get("total"), int):
        last_score["total"] = st["total"]
    st["running"] = running
    st["pending_restore"] = (config.DATA_DIR / "restore.json").exists() and not running
    st["tasks"] = task_state
    st["items"] = last_items
    if not last_items and (not running or st.get("phase") == "reconnecting"):
        try:
            proof = json.loads((config.DATA_DIR / "coverage.json").read_text())
            if proof["date"] == datetime.date.today().isoformat():
                st["items"] = proof["items"]
                last_score.update(today=proof["today"], total=proof["total"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    st["score"] = last_score
    st["logs"] = seq_counter["n"]
    st["model"] = config.MODEL_FAST
    st["provider"] = getattr(config,"PROVIDER","siliconflow")
    st["schedule_tasks"] = getattr(config,"SCHEDULE_TASKS","maximize")
    st["social"] = getattr(config, "ALLOW_SOCIAL", False)
    st["next_run"] = f"{config.SCHEDULE_HOUR:02d}:{config.SCHEDULE_MINUTE:02d}" if getattr(config, "AUTO_RUN", False) else "关闭"
    return st


@app.get("/api/logs")
async def api_logs(since: int = 0):
    """SSE：从 since 之后逐行推送。"""
    async def gen():
        cursor = since
        while True:
            pending = [x for x in log_buffer if x["seq"] > cursor]
            for item in pending:
                cursor = item["seq"]
                yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
            await asyncio.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.get("/api/shot")
def api_shot():
    shots = sorted(config.SHOT_DIR.glob("*.png"), key=lambda p: p.stat().st_mtime)
    if not shots:
        raise HTTPException(status_code=404, detail="暂无截图")
    return FileResponse(shots[-1], media_type="image/png")


@app.get("/api/history")
def api_history(limit: int = 20):
    return read_history(limit)


@app.get("/api/tasks")
def api_tasks():
    from runner import TASKS, _register
    _register()
    return [{"name": t.name, "cap": t.cap} for t in TASKS.values()]


RETRY_HOURS = (config.SCHEDULE_HOUR,) + tuple(h for h in (8, 12, 18) if h > config.SCHEDULE_HOUR)      # 00:10 主跑，其余零点档失败才补跑
SLOT_FILE = config.DATA_DIR / "slots.json"


def _slots() -> dict:
    try:
        return json.loads(SLOT_FILE.read_text())
    except Exception:
        return {}


def _mark_slot(slot: str):
    data = _slots()
    data[slot] = True
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    # 只留今天的记录，避免文件无限增长
    data = {k: v for k, v in data.items() if k.startswith(today)}
    SLOT_FILE.write_text(json.dumps(data))


def _today_scored() -> bool:
    """今天是否有任意一次运行拿到过分。

    只看最后一条会误判：末尾的失败 run（预检没过，before/after 都是空）
    会让当天看起来一分没得，于是补跑档重复触发。
    """
    if not config.DB_FILE.exists():
        return False
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    try:
        conn = sqlite3.connect(config.DB_FILE)
        row = conn.execute(
            "SELECT MAX(COALESCE(score_after,0) - COALESCE(score_before,0)) "
            "FROM runs WHERE started_at LIKE ?", (today + "%",)
        ).fetchone()
        conn.close()
    except Exception:
        return False
    return bool(row and (row[0] or 0) > 0)


def _covered_today(today, mode="missing"):
    try:
        proof = json.loads((config.DATA_DIR / "coverage.json").read_text())
        if proof["date"] != today:
            return False
        if mode == "maximize":
            from tasks import settled
            return all(proof["items"][task["name"]][1] == task["cap"]
                       and settled(task["name"], proof["items"][task["name"]][0], task["cap"])
                       for task in api_tasks())
        return all(proof["items"][task["name"]][0] > 0 for task in api_tasks())
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return False


def scheduler():
    """按配置运行主档和补跑档。补零分模式按当天项目覆盖情况跳过。"""
    while True:
        now = datetime.datetime.now()
        today = now.strftime("%Y-%m-%d")
        slot = f"{today}-{now.hour}"
        if (now.hour in RETRY_HOURS
                and now.minute >= config.SCHEDULE_MINUTE
                and slot not in _slots()):
            mode = getattr(config, "SCHEDULE_TASKS", "maximize")
            if mode in ("missing", "maximize") and _covered_today(today, mode):
                _mark_slot(slot)
                push("[定时] 今日已达到设定目标，跳过")
            elif mode in ("missing", "maximize") or now.hour == RETRY_HOURS[0] or not _today_scored():
                _mark_slot(slot)
                try:
                    launch(mode)
                    push(f"[定时] {today} {now.hour:02d} 点档自动任务已启动")
                except HTTPException as exc:
                    push(f"[定时] 跳过：{exc.detail}")
            else:
                _mark_slot(slot)
                push("[定时] 今日已有得分，跳过补跑档")
        time.sleep(30)


def watch_wireless():
    """通过 ADB_SERVER_SOCKET 复用宿主机服务。运行期间由持锁的执行器负责重连。"""
    import device
    previous = None
    while True:
        time.sleep(10)
        with proc_lock:
            if proc and proc.poll() is None:
                continue
        if not (config.DATA_DIR / "device.id").is_file() or not device.ADDR_FILE.is_file():
            continue
        selected = getattr(config, "DEVICE_SERIAL", "").strip()
        if selected and not device._endpoint(selected):
            continue
        try:
            if device._serials():
                previous = None
                continue
            # 仅恢复传输连接，地址由下次持锁的执行器在验证身份后写入。
            device._serial(remember=False)
            message = "已自动重连绑定设备"
        except (RuntimeError, OSError) as exc:
            message = str(exc)[:120]
        if previous != message:
            push("[无线调试] " + message)
            previous = message


@app.on_event("startup")
def _startup():
    try:
        if config.LOG_FILE.exists() and config.LOG_FILE.stat().st_size > 5 * 1024 * 1024:
            config.LOG_FILE.replace(config.LOG_FILE.with_suffix(".old"))
    except Exception:
        pass
    threading.Thread(target=watch_wireless, daemon=True).start()
    if getattr(config, "AUTO_RUN", False):
        threading.Thread(target=scheduler, daemon=True).start()


app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=config.BIND_HOST, port=8080, log_level="warning")

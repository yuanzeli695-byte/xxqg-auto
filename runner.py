#!/usr/bin/env python3
"""无界面执行器。

两种用法：
    python3 runner.py --json --tasks all          # 给控制台当子进程
    python3 runner.py --tasks 每日答题,订阅        # 命令行直接用

输出协议（--json 时启用，每行一个 JSON）：
    {"t":"log","msg":"..."}
    {"t":"task","task":"每日答题","phase":"start|end","ok":true,"delta":2}
    {"t":"state","phase":"preflight|running|done|error","score":41}
    {"t":"done","score":41,"ok":true}
"""
import argparse
import datetime
import fcntl
import json
import os
import signal
import sqlite3
import sys
import time
import traceback

import config
import device
import score

TASKS = {}


def _register():
    from tasks.comment import Comment
    from tasks.daily_quiz import DailyQuiz
    from tasks.fun_quiz import FunQuiz
    from tasks.local import LocalChannel
    from tasks.reading import Reading
    from tasks.subscribe import Subscribe
    from tasks.video import Video
    # 顺序即优先级：稳定拿分的排前面。趣味答题依赖模型判断且最容易翻车，
    # 放最后，就算它挂了也不会拖累后面本该稳拿的 25 分。
    for t in (Reading(), Video(), Subscribe(), LocalChannel(),
              Comment(), DailyQuiz(), FunQuiz()):
        TASKS[t.name] = t


JSON_MODE = False
_stop = False


def _clean(o):
    """numpy 标量（bool_/int64/uint8…）不能直接 json 序列化。

    截图取色判断会返回 numpy.bool_，任务把它当返回值传出来，
    emit 时就会 TypeError: Object of type bool is not JSON serializable。
    """
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if hasattr(o, "item"):
        try:
            return o.item()
        except Exception:
            return str(o)
    return o


def emit(obj):
    if JSON_MODE:
        print(json.dumps(_clean(obj), ensure_ascii=False), flush=True)
    elif obj.get("t") == "log":
        print(obj.get("msg", ""), flush=True)
    elif obj.get("t") == "done":
        print(f"[完成] 今日 {obj.get('score')}", flush=True)


def write_state(**kw):
    """原子写状态文件，控制台随时读取。"""
    tmp = config.STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(kw, ensure_ascii=False))
    tmp.replace(config.STATE_FILE)


def db():
    conn = sqlite3.connect(config.DB_FILE)
    conn.execute("""CREATE TABLE IF NOT EXISTS runs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at TEXT, ended_at TEXT, tasks TEXT,
        score_before INTEGER, score_after INTEGER, ok INTEGER, note TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS results(
        id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER,
        task TEXT, started_at TEXT, ended_at TEXT,
        ok INTEGER, delta INTEGER, note TEXT)""")
    conn.commit()
    return conn


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def acquire_lock():
    fh = open(config.LOCK_FILE, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fh
    except BlockingIOError:
        return None


def on_signal(signum, frame):
    global _stop
    _stop = True
    emit({"t": "log", "msg": f"收到信号 {signum}，正在停止…"})
    try:
        import maa
        maa.stop()
    except Exception:
        pass
    # 任务内部不会检查停止标志，给 15 秒收尾后强制退出
    import threading
    threading.Thread(target=lambda: (time.sleep(15), os._exit(3)), daemon=True).start()


def run_one(task, items, before_today, conn, run_id):
    started = now()
    emit({"t": "task", "task": task.name, "phase": "start"})
    write_state(phase="running", task=task.name, score=before_today,
                started_at=started, pid=os.getpid())

    t0 = time.time()
    ok, note, delta = False, "", 0
    # adb 偶发超时不该让整轮崩掉，记录下来继续跑
    try:
        if device.ensure_resolution():
            emit({"t": "log", "msg": "    分辨率覆盖丢失，已重设为 720x1280"})
    except Exception as exc:
        emit({"t": "log", "msg": f"    分辨率检查失败：{str(exc)[:80]}"})

    # 按单项分数算增量：积分有延迟，用今日总分会把上一任务的分数记到这一项
    before_item = score.read_items(force=True).get(task.name, (0, 0))[0]
    try:
        ok = task.run()
    except Exception:
        note = traceback.format_exc(limit=3).strip().splitlines()[-1]
        emit({"t": "log", "msg": f"    异常：{note}"})

    elapsed = int(time.time() - t0)
    if ok:
        items_after = score.read_items(force=True)
        after_item = items_after.get(task.name, (0, 0))[0]
        delta = after_item - before_item
        after = score.read().get("today")
        if after is not None:
            before_today = after
        if delta <= 0:
            note = note or "未计分"
    else:
        note = note or "流程未走完"

    conn.execute(
        "INSERT INTO results(run_id,task,started_at,ended_at,ok,delta,note) VALUES(?,?,?,?,?,?,?)",
        (run_id, task.name, started, now(), int(ok), delta, note or f"{elapsed}s"),
    )
    conn.commit()

    emit({"t": "task", "task": task.name, "phase": "end",
          "ok": ok, "delta": delta, "note": note, "elapsed": elapsed})
    return before_today


def main():
    global JSON_MODE
    parser = argparse.ArgumentParser()
    parser.add_argument("--tasks", default="all")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    JSON_MODE = args.json

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    lock = acquire_lock()
    if lock is None:
        emit({"t": "error", "msg": "已有任务在运行"})
        return 2

    _register()
    conn = db()
    started = now()
    cur = conn.execute(
        "INSERT INTO runs(started_at,tasks,ok) VALUES(?,?,0)", (started, args.tasks))
    run_id = cur.lastrowid
    conn.commit()

    write_state(phase="preflight", pid=os.getpid(), started_at=started)
    emit({"t": "state", "phase": "preflight"})

    # adb 端口可能刚漂移，扫描需要几十秒；单次失败就整天放弃太亏，重试三次。
    # preflight 内部也可能直接抛（设备没连上），这里必须兜住，否则一次异常就崩
    pre_ok = False
    for attempt in range(1, 4):
        try:
            if device.preflight():
                pre_ok = True
                break
        except Exception as exc:
            emit({"t": "log", "msg": f"   预检异常：{str(exc)[:100]}"})
        if attempt < 3 and not _stop:
            emit({"t": "log", "msg": f"   预检未通过，60 秒后重试（{attempt}/3）"})
            time.sleep(60)
    if not pre_ok:
        emit({"t": "error", "msg": "预检未通过"})
        conn.execute("UPDATE runs SET ended_at=?,ok=0,note=? WHERE id=?",
                     (now(), "预检失败", run_id))
        conn.commit()
        write_state(phase="error", msg="预检未通过")
        return 1

    before = score.read(force=True)
    emit({"t": "state", "phase": "running", "score": before.get("today"),
          "total": before.get("total")})
    write_state(phase="running", score=before.get("today"),
                total=before.get("total"), pid=os.getpid())
    items = score.read_items(force=True)
    emit({"t": "items", "items": {k: list(v) for k, v in items.items()}})

    names = list(TASKS) if args.tasks == "all" else [n.strip() for n in args.tasks.split(",")]
    today = before.get("today") or 0
    fails = 0

    for name in names:
        if _stop:
            emit({"t": "log", "msg": "已请求停止，提前结束"})
            break
        task = TASKS.get(name)
        if not task:
            emit({"t": "log", "msg": f"未知任务 {name}"})
            continue
        if not args.force and not task.available(items):
            emit({"t": "log", "msg": f">>> {name} 已满或今日已计分，跳过"})
            continue
        emit({"t": "log", "msg": f">>> {name}"})
        today = run_one(task, items, today, conn, run_id)
        fails = 0 if today > (before.get("today") or 0) else fails + 1
        if fails >= 3:
            emit({"t": "log", "msg": "连续三项未得分，中止"})
            break

    final = score.read(force=True)
    conn.execute("UPDATE runs SET ended_at=?,score_before=?,score_after=?,ok=1 WHERE id=?",
                 (now(), before.get("today"), final.get("today"), run_id))
    conn.commit()

    emit({"t": "done", "score": final.get("today"), "total": final.get("total")})
    write_state(phase="done", score=final.get("today"), total=final.get("total"),
                ended_at=now())
    return 0


if __name__ == "__main__":
    sys.exit(main())

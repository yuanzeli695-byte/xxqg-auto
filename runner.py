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
import portable
import score
from tasks import settled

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
        if isinstance(t, (Comment, Subscribe)) and not getattr(config, "ALLOW_SOCIAL", False):
            continue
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
        fh.close()
        return None


class Cancelled(BaseException):
    pass


def on_signal(signum, frame):
    global _stop
    if not _stop:
        _stop = True
        raise Cancelled()


def save_coverage(day, items, totals):
    """仅保存同一天且与积分总数吻合的完整快照，避免中断后回退到旧进度。"""
    if (day != now()[:10] or set(items) != set(config.CAPS)
            or totals.get("total") is None
            or any(cap != config.CAPS[name] or not 0 <= cur <= cap
                   for name, (cur, cap) in items.items())
            or sum(pair[0] for pair in items.values()) != totals.get("today")):
        return False
    path = config.DATA_DIR / "coverage.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(date=day, items=items, total=totals["total"],
                                   today=totals["today"])))
    tmp.replace(path)
    return True


def run_one(task, items, before_today, conn, run_id):
    started = now()
    emit({"t": "task", "task": task.name, "phase": "start"})
    write_state(phase="running", task=task.name, score=before_today,
                started_at=started, pid=os.getpid())

    t0 = time.time()
    ok, note, delta = False, "", 0
    device.ensure_resolution()

    # 按单项分数算增量：积分有延迟，用今日总分会把上一任务的分数记到这一项
    before_pair = items.get(task.name) or score.read_items(force=True).get(task.name)
    try:
        if task.name == "选读文章" and before_pair:
            # 有阅读记录时从更靠后的信息流开始，避免重复当天首批文章。
            ok = task.run(skip_pages=8 + before_pair[0])
        elif task.name == "视听学习" and before_pair:
            ok = task.run(start_channel=before_pair[0] // 2)
        else:
            ok = task.run()
    except Exception:
        note = traceback.format_exc(limit=3).strip().splitlines()[-1]
        emit({"t": "log", "msg": f"    异常：{note}"})

    elapsed = int(time.time() - t0)
    # 已有效观看的内容在后续切换频道失败时仍可能计分。区分流程状态与实际增量。
    if not ok:
        note = note or "流程未走完"
    items_after = score.read_items(force=True)
    after_pair = items_after.get(task.name)
    if before_pair and after_pair:
        delta = max(0, after_pair[0] - before_pair[0])
        items.update(items_after)
        if not delta:
            note = note or "未计分"
    else:
        note = note or "无法核实单项分数"
    observed = score.read()
    after = observed.get("today")
    if save_coverage(started[:10], items_after, observed):
        emit({"t": "items", "items": items_after})
        emit({"t": "state", "phase": "running", "score": after, "total": observed["total"]})
    if after is not None:
        before_today = after

    conn.execute(
        "INSERT INTO results(run_id,task,started_at,ended_at,ok,delta,note) VALUES(?,?,?,?,?,?,?)",
        (run_id, task.name, started, now(), int(ok), delta, note or f"{elapsed}s"),
    )
    conn.commit()

    emit({"t": "task", "task": task.name, "phase": "end",
          "ok": ok, "delta": delta, "note": note, "elapsed": elapsed})
    return before_today, ok and delta > 0


def finish_settings(result, note):
    """断线重置了设备缓存时，只在已在线的目标上恢复，不主动重新配对。"""
    pending = config.DATA_DIR / "restore.json"
    if not pending.exists():
        return result, note
    try:
        serial = portable.select(device._serials())
        portable.restore(serial)
    except Exception:
        return 1, "设置待恢复，请连接原手机并点击「恢复设置」。" + (note if result else "")
    return result, note


def wait_for_phone(day, deadline):
    """持有原运行锁，退出时仍由 main 负责最后一次设置恢复。"""
    device.reset()
    device.ACTIVE = False
    write_state(phase="reconnecting", pid=os.getpid(), started_at=now())
    emit({"t": "state", "phase": "reconnecting"})
    emit({"t": "log", "msg": "[重连] 暂停任务，正在查找已绑定手机"})
    last = None
    while time.monotonic() < deadline and now()[:10] == day:
        started = time.monotonic()
        try:
            serial = device._serial()
            if portable.identity(serial) != (config.DATA_DIR / "device.id").read_text().strip():
                return False
            portable.restore(serial)
            if not portable.locked(serial):
                return now()[:10] == day
            message = "已连接原手机，请解锁后继续"
        except (RuntimeError, OSError) as exc:
            message = str(exc)[:100] + "。" + device.wireless_status()
        if message != last:
            emit({"t": "log", "msg": "[重连] " + message})
            last = message
        time.sleep(max(0, 10 - (time.monotonic() - started)))
    return False


def run_with_recovery(args, conn, run_id, totals):
    day = now()[:10]
    resume_day = None
    for attempt in range(4):
        portable.on_transport_error = device.check_transport
        try:
            return execute(args, conn, run_id, totals, resume_day)
        except device.Disconnected:
            if attempt == 3 or not (config.DATA_DIR / "device.id").exists():
                return 2, "连接反复中断，请检查无线调试"
        finally:
            portable.on_transport_error = None

        if not wait_for_phone(day, time.monotonic() + 600):
            return 2, "未能在当天恢复连接，请检查手机后补跑"
        if args.force:
            return 2, "已恢复连接，强制任务请核分后手动重启"
        resume_day = day
        score._cache.update(ts=0, data=None, items=None, items_ts=0)
        emit({"t": "log", "msg": "[重连] 身份验证通过，重新核分后按原任务范围和补分策略继续"})


def main():
    global JSON_MODE
    parser = argparse.ArgumentParser()
    parser.add_argument("--tasks", default="maximize")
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

    if (config.DATA_DIR / "restore.json").exists():
        emit({"t": "error", "msg": "请先在控制台恢复上次运行的手机设置"})
        return 1
    _register()
    conn = db()
    started = now()
    cur = conn.execute(
        "INSERT INTO runs(started_at,tasks,ok) VALUES(?,?,0)", (started, args.tasks))
    run_id = cur.lastrowid
    conn.commit()

    write_state(phase="preflight", pid=os.getpid(), started_at=started)
    emit({"t": "state", "phase": "preflight"})

    totals = {}
    try:
        result, note = run_with_recovery(args, conn, run_id, totals)
    except Cancelled:
        result, note = 3, "已取消"
    except Exception as exc:
        result, note = 1, str(exc)[:160] or "执行异常"
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        signal.signal(signal.SIGINT, signal.SIG_IGN)
        result, note = finish_settings(result, note)
    phase = {0: "done", 1: "error", 2: "partial", 3: "cancelled"}[result]
    conn.execute("UPDATE runs SET ended_at=?,ok=?,note=? WHERE id=?",
                 (now(), int(result == 0), note, run_id))
    conn.commit()
    score_end = conn.execute("SELECT score_after FROM runs WHERE id=?", (run_id,)).fetchone()[0]
    write_state(phase=phase, msg=note, score=score_end, total=totals.get("total"), ended_at=now())
    emit({"t": "error" if result else "done", "msg": note, "score": score_end, "total": totals.get("total")})
    return result


def execute(args, conn, run_id, totals, resume_day=None):
    if not config.API_KEY or "REPLACE_WITH" in config.API_KEY:
        return 1, "请先配置视觉模型密钥"
    maximize = args.tasks == "maximize"
    missing = args.tasks == "missing" or (resume_day is not None and not maximize)
    if (missing or maximize) and args.force:
        return 1, "补分模式不能强制重跑"
    names = list(TASKS) if args.tasks in ("all", "missing", "maximize") else [n.strip() for n in args.tasks.split(",")]
    if not names or any(n not in TASKS for n in names):
        return 1, "任务不可用，请检查任务名和评论、订阅开关"
    if not device.preflight():
        return 1, "预检失败"
    scoring_date = resume_day or now()[:10]
    before = score.read(force=True)
    emit({"t": "state", "phase": "running", "score": before.get("today"),
          "total": before.get("total")})
    write_state(phase="running", score=before.get("today"),
                total=before.get("total"), pid=os.getpid())
    items = score.read_items(force=True)
    emit({"t": "items", "items": {k: list(v) for k, v in items.items()}})

    if not items or before.get("today") is None:
        return 1, "无法确认初始积分，停止操作"
    if (resume_day or maximize) and (set(items) != set(config.CAPS)
                       or sum(pair[0] for pair in items.values()) != before["today"]):
        return 2, "明细与总分不一致，暂停操作"
    today = before["today"]
    if maximize:
        save_coverage(scoring_date, items, before)
    conn.execute("UPDATE runs SET score_before=COALESCE(score_before,?) WHERE id=?",
                 (today, run_id))
    conn.commit()
    fails = 0
    partial = False

    queue = list(names)
    retried = set()
    while queue:
        name = queue.pop(0)
        if now()[:10] != scoring_date:
            return 2, "日期已变化，本轮停止，请重新核分"
        if _stop:
            emit({"t": "log", "msg": "已请求停止，提前结束"})
            break
        task = TASKS.get(name)
        if not task:
            partial = True
            emit({"t": "log", "msg": f"未知任务 {name}"})
            continue
        if missing or maximize:
            pair = items.get(name)
            if pair is None:
                partial = True
                emit({"t": "log", "msg": f">>> {name} 无法核实分数，跳过"})
                continue
            if maximize and settled(name, pair[0], config.CAPS[name]):
                status = "已满分" if pair[0] == config.CAPS[name] else "首局已结算 8/10"
                emit({"t": "log", "msg": f">>> {name} {status}，跳过"})
                continue
            if missing and pair[0] != 0:
                emit({"t": "log", "msg": f">>> {name} 今日已有积分，跳过"})
                continue
        if (resume_day or maximize) and name in ("订阅", "发表观点"):
            record = config.DATA_DIR / "social-count.json"
            actions = json.loads(record.read_text()) if record.exists() else {}
            key = "subscribe" if name == "订阅" else "comment"
            if (actions.get("date") == scoring_date and actions.get(key, 0)
                    and (resume_day or actions[key] > pair[0])):
                emit({"t": "log", "msg": f">>> {name} 已有提交记录，等待到账，跳过"})
                continue
        if not args.force and not task.available(items):
            emit({"t": "log", "msg": f">>> {name} 已满或今日已计分，跳过"})
            continue
        emit({"t": "log", "msg": f">>> {name}"})
        today, gained = run_one(task, items, today, conn, run_id)
        partial |= not gained
        fails = 0 if gained else fails + 1
        if maximize:
            # 有实际增量才追加一次，先让其余项目跑完。社交操作不入重试队列。
            if (gained and name in ("选读文章", "视听学习", "每日答题")
                    and name not in retried and items[name][0] < config.CAPS[name]):
                queue.append(name)
                retried.add(name)
        if fails >= 3 and not maximize:
            emit({"t": "log", "msg": "连续三项未得分，中止"})
            break

    final = score.read(force=True)
    totals.update(final)
    conn.execute("UPDATE runs SET score_after=? WHERE id=?", (final.get("today"), run_id))
    conn.commit()
    if missing or maximize:
        checked = score.read_items(force=True)
        verified = save_coverage(scoring_date, checked, final)
        if verified:
            emit({"t": "items", "items": checked})
        if maximize:
            if not verified:
                return 2, "最终明细与总分未能核实"
            gaps = [f"{n} {checked[n][0]}/{config.CAPS[n]}" for n in names
                    if not settled(n, checked[n][0], config.CAPS[n])]
            if gaps:
                return 2, "仍未满分：" + "、".join(gaps)
            if checked.get("趣味答题", (0,))[0] == 8:
                return 0, "趣味答题首局结算 8/10，其余开启项目已满分"
            return 0, "已核实全部开启项目满分"
        unverified = [name for name in names if not checked.get(name, (0,0))[0]]
        if unverified:
            return 2, "仍为零分或无法核实：" + "、".join(unverified)
        if verified:
            return 0, "已核实目标项目全部得分"
    if final.get("today") is None or not items or partial:
        return 2, "部分任务未完成或无法核实得分"
    return 0, "执行完成"


if __name__ == "__main__":
    sys.exit(main())

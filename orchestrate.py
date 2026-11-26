#!/usr/bin/env python3
"""学习强国每日积分调度器。

用法:
    python3 orchestrate.py              # 跑全部未满的任务
    python3 orchestrate.py --check      # 只读分，不执行
    python3 orchestrate.py --force      # 忽略「已满」判断，全部重跑
    python3 orchestrate.py --only 订阅   # 只跑指定任务（可多次指定）
"""
import logging
import sys
import time
import traceback

import config
import device
import score
from tasks.comment import Comment
from tasks.daily_quiz import DailyQuiz
from tasks.fun_quiz import FunQuiz
from tasks.reading import Reading
from tasks.subscribe import Subscribe
from tasks.video import Video

TASKS = [
    FunQuiz(),      # 约 3 分钟，8 分
    DailyQuiz(),    # 约 5 分钟，5 分
    Subscribe(),    # 约 1 分钟，2 分
    Comment(),      # 约 1 分钟，1 分
    Reading(),      # 约 15 分钟，12 分
    Video(),        # 约 20 分钟，12 分
]

MAX_FAILS = 3


def setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.FileHandler(config.LOG_FILE, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )
    return logging.getLogger("xxqg")


def run_task(task, before_today: int, log) -> tuple:
    log.info(f"\n>>> {task.name}")
    started = time.time()
    try:
        ok = task.run()
    except Exception:
        log.error("    异常:\n" + traceback.format_exc(limit=4))
        return before_today, "异常"

    elapsed = int(time.time() - started)
    if not ok:
        return before_today, f"流程未走完（{elapsed}s）"

    after = score.read(force=True).get("today")
    if after is None:
        return before_today, f"读分失败（{elapsed}s）"
    if after > before_today:
        return after, f"得分 +{after - before_today}（{elapsed}s）"
    return after, f"未计分（{elapsed}s）"


def main():
    log = setup_logging()
    args = sys.argv[1:]
    check_only = "--check" in args
    force = "--force" in args
    only = [args[i + 1] for i, a in enumerate(args) if a == "--only" and i + 1 < len(args)]

    log.info("=== 预检 ===")
    if not device.preflight():
        log.error("预检未通过，中止")
        return 1

    level = device.battery_level()
    if level is None:
        log.info("  电量 未知（继续）")
    else:
        log.info(f"  电量 {level}%")
        if level < 20:
            log.error("电量低于 20%，中止")
            return 1

    before = score.read(force=True)
    log.info(f"\n=== 当前得分 ===")
    log.info(f"  成长总积分 {before['total']}，今日 {before['today']}")
    if check_only:
        return 0

    items = score.read_items(force=True)
    log.info("\n=== 各项目进度 ===")
    for name, (cur, cap) in sorted(items.items()):
        log.info(f"  {name:<8} {cur}/{cap} {'满' if cur >= cap else ''}")

    today = before.get("today") or 0
    fails = 0
    skipped = []
    for task in TASKS:
        if only and task.name not in only:
            continue
        if fails >= MAX_FAILS:
            log.error("\n连续失败过多，中止")
            break
        if not force and not task.available(items):
            log.info(f"\n>>> {task.name} —— 已满或今日已计分，跳过")
            skipped.append(task.name)
            continue
        today, result = run_task(task, today, log)
        log.info(f"    → {result}（今日累计 {today}）")
        fails = 0 if result.startswith("得分") else fails + 1

    final = score.read(force=True)
    log.info("\n=== 结束 ===")
    log.info(f"  成长总积分 {final['total']}，今日 {final['today']}")
    if skipped:
        log.info(f"  跳过：{'、'.join(skipped)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""积分中心页面通用操作：回顶部 + 逐屏扫描找模板。

之前每个任务各写一套滑动逻辑，结果 read_items 把页面滚到底后，
任务的三次"回顶"不够，扫描起点落在页面中部，错过了目标板块。
"""
import time

import device
import vision


def scroll_top(times=8):
    """向上滚到顶。次数给足，宁可多滚几下。"""
    for _ in range(times):
        device.swipe(360, 400, 360, 1000, 250)
        time.sleep(0.35)
    time.sleep(1.2)


def scan(template, scans=8, threshold=0.85):
    """回顶后逐屏向下扫描，返回 (截图, (x, y))；找不到返回 (None, (0, 0))。"""
    initial = device.shot("center_start")
    if not vision.find(initial, "积分规则.png", 0.85)[0]:
        scroll_top()
    for i in range(scans):
        shot = device.wait_stable(f"scan{i}")
        hit, loc = vision.find(shot, template, threshold)
        # 屏幕底端可能只露出标题，按钮还在下一屏。
        if hit and loc[1] <= device.from_bottom(160):
            return shot, loc
        device.swipe(360, 1000, 360, 400, 350)
        time.sleep(1.2)
    return None, (0, 0)


def scan_with_button(title, band=220, scans=8):
    """找到板块标题后，在同一板块范围内定位「去看看」按钮。"""
    shot, (x, y) = scan(title, scans)
    if shot is None:
        return None, (0, 0)
    hit, (bx, by) = vision.find_band(shot, "去看看.png", y - 10, y + band)
    if not hit:
        return None, (0, 0)
    return shot, (bx + 45, by + 22)

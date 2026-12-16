"""订阅：订阅两个不同的强国号，各 1 分。

安全约束：只点红色「订阅」按钮。已订阅的按钮是灰色，误点会弹出取消菜单，
所以点之前先采样按钮中心颜色。
"""
import time

import numpy as np
from PIL import Image

import device
import score
from tasks import Task, center


def _red_button_rows(png):
    """找出右侧栏里所有红色「订阅」按钮的 y 中心。

    定坐标采样只能命中一个，改成按列扫描红色像素再做行聚类。

    高度必须卡在 25-60px：订阅按钮本身约 40px 高，而右下角的
    「强国普法」这类红色封面卡片有 100px 以上，不限制就会被误点。
    """
    im = np.asarray(Image.open(png).convert("RGB")).astype(int)
    band = im[:, 610:700]
    red = (band[:, :, 0] > 190) & (band[:, :, 1] < 110) & (band[:, :, 2] < 110)
    rows = red.sum(axis=1)
    hits, start = [], None
    for y, n in enumerate(rows):
        if n >= 20 and start is None:
            start = y
        elif n < 20 and start is not None:
            if 25 <= y - start <= 60:
                hits.append((start + y) // 2)
            start = None
    return hits


class Subscribe(Task):
    name = "订阅"
    cap = 2

    def available(self, items: dict) -> bool:
        return not score.full(items, self.name)

    def run(self) -> bool:
        current = score.read_items(force=True).get(self.name)
        if not current or current[0] >= self.cap:
            print("    订阅已满或无法确认额度，跳过")
            return False
        remaining = self.cap - current[0]
        score.ensure_center()
        if not self._open_page():
            print("    未找到订阅入口")
            return False
        # 切到「待订阅」分类，右侧列出来的全都是还没订的号
        device.tap_control({"待订阅"})
        time.sleep(3)

        tapped = 0
        for _ in range(3):
            shot = device.wait_stable("subpage")
            for y in _red_button_rows(shot):
                if tapped >= remaining:
                    break
                device.tap_control({"订阅", "+订阅"}, row=y)
                tapped += 1
                time.sleep(2)
                device.shot(f"subscription_after_{tapped}")
                break
            if tapped >= remaining:
                break
            device.swipe(360, 1000, 360, 400, 400)
            time.sleep(2)

        print(f"    点击订阅 {tapped} 次")
        device.home()
        return tapped > 0

    def _open_page(self) -> bool:
        shot, (x, y) = center.scan_with_button("订阅.png")
        if shot is None:
            return False
        device.tap(x, y)
        time.sleep(6)
        act = device.activity()
        return ("Flutter" in act) or ("CommonWebView" in act)

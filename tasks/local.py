"""进入本地平台页，不改变订阅状态。"""
import time

from PIL import Image

import device
import vision
from tasks import Task, center

PLATFORM_X = 72              # 本地频道页第一个圆形入口（当前地区的平台）
PLATFORM_Y = 360
class LocalChannel(Task):
    name = "本地频道"
    cap = 1

    def available(self, items: dict) -> bool:
        import score
        return not score.full(items, self.name)

    def run(self) -> bool:
        import score
        device.home()
        score.ensure_center()
        shot, (x, y) = center.scan_with_button("本地频道.png")
        if shot is None:
            print("    未找到本地频道入口")
            return False
        device.tap(x, y)
        time.sleep(6)

        # 定位在别的省市时，进页面会弹「您当前在河北，是否切换到河北？」
        # 弹窗盖住下面所有坐标，之前一直点空、本地频道长期 0 分。
        # 点左侧「取消」保持当前地区页，页面布局才和本文件坐标一致。
        shot = device.wait_stable("local_entry")
        hit, (dx, dy) = vision.find(shot, "地区提示弹窗.png", 0.90)
        if hit:
            with Image.open(vision.LOCAL_TEMPLATE_DIR / "地区提示弹窗.png") as im:
                tw, th = im.size
            # 按钮横向分两半、文字在上半部，0.67 才是「取消」的真实中心
            device.tap(dx + tw * 0.27, dy + th * 0.67)     # 左侧「取消」
            time.sleep(2)
            print("    已关闭地区切换提示")
        device.tap(PLATFORM_X, PLATFORM_Y)
        time.sleep(6)

        # 本地频道不额外订阅账号。
        device.home()

        after = score.read_items(force=True).get(self.name, (0, 0))[0]
        print(f"    本地频道 {after}/1")
        return after > 0

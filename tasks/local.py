"""本地频道：进当前地区的本地学习平台，订阅一下。

规则页原文是「1 分/打开使用本地频道内功能」，读本地文章**不算**——
实测在北京 tab 下读了三篇一分没涨。必须在本地频道里做点什么，
点平台页右上角「+ 订阅」立即计分。
"""
import time

from PIL import Image

import device
import vision
from tasks import Task, center

GO_BUTTON_X = 596            # 积分页「去看看」按钮水平中心
PLATFORM_X = 72              # 本地频道页第一个圆形入口（当前地区的平台）
PLATFORM_Y = 360
SUBSCRIBE_BTN = (596, 214)   # 平台页右上角「+ 订阅」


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
        shot, (x, y) = center.scan("本地频道.png")
        if shot is None:
            print("    未找到本地频道入口")
            return False
        device.tap(GO_BUTTON_X, y + 45)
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

        # 「打开使用本地频道内功能」是进入平台页本身就计分（2026-11-26 实测：
        # 已订阅的平台只要点进去，分就到手）。已订阅时右上角是「已订阅 ⌄」，
        # 再点会弹出取消订阅菜单，反而有误取消的风险，所以只在未订阅时才点。
        if not self._already_subscribed():
            device.tap(*SUBSCRIBE_BTN)
            time.sleep(4)
        device.home()

        after = score.read_items(force=True).get(self.name, (0, 0))[0]
        print(f"    本地频道 {after}/1")
        return after > 0

    @staticmethod
    def _already_subscribed() -> bool:
        """平台页右上角是不是「已订阅」。读不到界面就当未订阅，走原点击。"""
        try:
            device.sh("shell", "uiautomator", "dump", "/sdcard/ui.xml", timeout=40)
            xml = device.sh("shell", "cat", "/sdcard/ui.xml").decode("utf-8", "ignore")
        except Exception:
            return False
        return "已订阅" in xml

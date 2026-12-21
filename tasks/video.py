"""视听学习：不依赖 MaaXuexi，进电视台播视频并停留。

规则：有效收听/观看 1 个 1 分（上限 6）+ 累计 1 分钟 1 分（上限 6）。

坑：电视台首屏的大卡片永远是同一条视频，重复观看不计分。
所以同一屏的两个位置各点一次，再往下拨一屏，换下一批。
"""
import subprocess
import time

import device
from tasks import Task

WATCH_SECONDS = 70
def video_spot(index):
    # 长屏的第二条缩略图在首条的标题和来源下方，旧坐标仍落在第一条。
    if index % 2 == 0:
        return 360, 520
    return (565, 1030) if device.HEIGHT >= 1500 else (360, 878)

# 顶部频道栏。跳过「看电视」——那一栏是直播墙，点「点击播放」直接在页内播，
# 不跳 Window2Activity，下面靠 Activity 判断是否进视频的检测就永远失败。
CHANNELS = ("全部", "视野", "联播频道", "学习新视界", "奋斗新时代")


class Video(Task):
    name = "视听学习"
    cap = 12

    def available(self, items: dict) -> bool:
        import score
        return not score.full(items, self.name)

    def run(self, start_channel=0) -> bool:
        import score
        device.home()

        done = 0
        misses = 0
        # 5 个频道 × 2 段。某个频道点不进去只是少一段，不该让整项停下——
        # 之前连续三次失败就 break，结果凌晨那轮只跑到第 3 个频道就结束了。
        for offset in range(len(CHANNELS) * 2):
            i = (start_channel * 2 + offset) % (len(CHANNELS) * 2)
            try:
                opened = self._open_tv(i // 2)
            except subprocess.TimeoutExpired:
                device.ensure_resolution()
                print("    频道切换超时，重新定位下一条")
                device.home()
                opened = False
            if not opened:
                misses += 1
                if misses >= 4:
                    break
                continue
            try:
                device.tap(*video_spot(i))
            except subprocess.TimeoutExpired:
                device.ensure_resolution()
                print("    视频点击响应超时，核对实际页面")
            time.sleep(6)
            act = device.activity()
            if device.PKG + "/" not in act or not any(k in act for k in ("Window2Activity", "CommonWebViewActivity")):
                # 点了没进视频页：算一次失败，否则会一直空转到循环结束
                misses += 1
                if misses >= 4:
                    print("    连续四次进不去视频页，停止")
                    break
                continue
            misses = 0
            deadline = time.time() + WATCH_SECONDS
            while time.time() < deadline:
                time.sleep(10)
            device.back_to_feed()
            time.sleep(2)
            done += 1
            print(f"    已完成观看 {done} 段")

            if done % 2 == 0:
                pair = score.read_items(force=True).get(self.name)
                if not pair:
                    print("    无法确认视听积分，结束本批并重新核分")
                    break
                print(f"    视听积分 {pair[0]}/{self.cap}")
                if pair[0] >= self.cap:
                    break

        # 视频页开了 FLAG_SECURE，停在上面会让下一个任务截图返回 0 字节
        device.home()
        print(f"    观看 {done} 段")
        return done > 0

    def _open_tv(self, channel: int = 0) -> bool:
        """底部导航进电视台，再切到第 channel 个顶部频道。

        每次都从顶部重新进，位置才是确定的——读分会跳到积分中心，
        靠「当前在哪一页」判断是判断不准的。

        必须用 home() 而不是 launch()：launch() 只是 monkey 拉起，
        应用停在 CommonWebViewActivity 时根本回不到首页，底部导航点不动
        （实测 12 次循环只成功 2 次）。
        """
        if "HomeActivity" not in device.activity():
            try:
                device.home()
            except Exception:
                return False
        device.tap(518, device.from_bottom(43))
        time.sleep(4)
        device.wait_stable("tv")
        label = CHANNELS[channel % len(CHANNELS)]
        # 应用返回时可能保留「联播频道」，子频道只在第一频道里可见。
        if label in ("全部", "学习新视界", "奋斗新时代"):
            device.tap_control({"第一频道"})
            time.sleep(2)
        if label != "全部":
            device.tap_control({label})
            time.sleep(4)
            device.wait_stable("tv")
        return "HomeActivity" in device.activity()

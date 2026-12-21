"""选读文章：不依赖 MaaXuexi，直接打开文章并滚动停留。

MaaXuexi 在新版应用上会反复按返回把应用退出，分数不再增长，
所以这层改用最朴素的 adb 操作：打开一篇 → 滚动几分钟 → 返回 → 下一篇。
"""
import time
import subprocess

import device
from tasks import Task

READ_SECONDS = 75          # 单篇停留时长（规则：有效阅读 1 分/篇 + 1 分/分钟）


class Reading(Task):
    name = "选读文章"
    cap = 12

    def available(self, items: dict) -> bool:
        import score
        return not score.full(items, self.name)

    def run(self, skip_pages=8) -> bool:
        self._position(skip_pages)
        return self._read_batch(skip_pages)

    @staticmethod
    def _position(skip_pages):
        device.home()
        # 首页信息流顺序当天固定，上一轮读过的文章再读一遍不计分。
        # 调用方依据今日积分和已读批次提供起始滚动次数。
        for _ in range(skip_pages):
            device.swipe(360, 950, 360, 500, 400)
            time.sleep(1.2)

    def _read_batch(self, skip_pages):
        import score
        done = 0
        misses = 0
        # 上限 12 分：篇数 6 + 时长 6。留两篇余量应对个别篇目不计分
        for _ in range(14):
            if not self._open_article():
                misses += 1
                if misses >= 3:      # 单篇打不开不该拖垮整项，连失三次才放弃
                    break
                continue
            misses = 0
            deadline = time.time() + READ_SECONDS
            while time.time() < deadline:
                try:
                    device.swipe(360, 900, 360, 420, 500)
                except subprocess.TimeoutExpired:
                    # 触摸可能已经送达，不重发。重新核验原设备和文章页面。
                    device.ensure_resolution()
                    if not any(k in device.activity() for k in ("Window2Activity", "CommonWebViewActivity")):
                        raise RuntimeError("滑动超时后页面已改变，停止阅读") from None
                    print("    滑动超时，已确认仍在文章页")
                time.sleep(8)
            device.back_to_feed()
            time.sleep(2)
            # 返回后把列表往下拨两屏。滑少了会反复点中同一批文章——
            # 同一篇重复阅读不计分（实测第二轮跑 14 篇只涨 2 分）。
            for _ in range(2):
                device.swipe(360, 950, 360, 500, 400)
                time.sleep(1.0)
            time.sleep(0.5)
            done += 1
            print(f"    已完成阅读 {done} 篇")

            # 读分要切走文章页，模型抖动时一次能卡几分钟，别每篇都查
            if done % 3 == 0:
                pair = score.read_items(force=True).get(self.name)
                if not pair:
                    print("    无法确认阅读积分，结束本批并重新核分")
                    break
                print(f"    阅读积分 {pair[0]}/{self.cap}")
                if pair[0] >= self.cap:
                    break
                # 核分会离开信息流，重新定位到已读批次之后，避免反复打开首页文章。
                self._position(skip_pages + 2 * done)

        print(f"    阅读 {done} 篇")
        return done > 0

    def _open_article(self) -> bool:
        """首页信息流里点一条新闻，进到文章页为止。

        新版打开文章走 CommonWebViewActivity，只认 Window2Activity 会漏掉
        大部分文章，表现为「读两篇就中断、只拿到 4 分」。
        """
        # 关键：不能每次都 home()。home() 会 force-stop 重开，信息流回到顶部，
        # 于是每次都点中同一篇文章——同一篇重复阅读不计分（实测 14 篇 0 分）。
        # 只有在确实不在首页时才归位，否则保留列表位置，靠滚动换下一篇。
        act = device.activity()
        if "HomeActivity" not in act:
            try:
                device.home()
            except Exception:
                return False
        device.wait_stable("feed")
        # 只点文字行（y=878/933 一带），不要点顶部大图区：
        # 695/760/640 落在「强国城」「图书商城」横幅上，打开的是专题页不是文章。
        for y in (878, 933, 820, 960, 760):
            device.tap(360, y)
            time.sleep(4)
            act = device.activity()
            if device.PKG + "/" not in act:
                # 专题链接可能打开外部应用，不在其他应用按返回或滑动。
                print("    已离开目标应用，停止本批并重新核分")
                raise RuntimeError("文章入口离开目标应用")
            if any(k in act for k in ("Window2Activity", "CommonWebViewActivity")):
                return True
            if "HomeActivity" in act:
                continue
            device.key(4)
            time.sleep(2)
        return False

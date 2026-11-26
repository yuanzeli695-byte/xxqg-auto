"""发表观点：打开一篇文章，用 ADBKeyboard 输入中文评论并发布。

踩过的坑（都是静默失败，日志显示"已发送"但实际没发出去）：
1. 分辨率覆盖丢失时会打开专题合集页，那里没有评论区 —— 由 device.ensure_resolution 兜底
2. 输入框弹出后「发布」按钮位置随输入法变化：
   ADBKeyboard（无键盘 UI）时在 (658,1242)，切回百度输入法后在 (652,667)
   所以输完文字要切回百度输入法再点发布
3. 发布后必须确认输入框已关闭，否则视为失败
"""
import random
import time

import device
from tasks import Task

COMMENTS = [
    "认真学习，深刻领会，把学习成果转化为工作动力。",
    "内容很有启发，读后受益良多，继续坚持学习。",
    "理论联系实际，学以致用，每天进步一点点。",
    "读完了，收获很大，值得反复学习思考。",
]

INPUT_BAR = (300, 1223)       # 文章页底部固定工具条上的「欢迎发表观点」
INPUT_FOCUS = (300, 1180)     # 切到 ADBKeyboard 后键盘收起、输入条上移，重新聚焦点这里
PUBLISH_BTN = (648, 670)      # 切回百度输入法后键盘弹出，「发布」上移到这个位置


class Comment(Task):
    name = "发表观点"
    cap = 1

    def available(self, items: dict) -> bool:
        import score
        return not score.full(items, self.name)

    def run(self) -> bool:
        import score
        before = score.read_items(force=True).get(self.name, (0, 0))[0]
        device.ensure_resolution()
        device.home()
        if not self._open_article():
            print("    没能打开文章")
            return False

        # 滑 3 屏只是为了避开顶部导语，工具条本身是固定的，滑多了没意义
        for _ in range(3):
            device.swipe(360, 1000, 360, 400, 400)
            time.sleep(0.8)
        time.sleep(1)

        device.tap(*INPUT_BAR)
        time.sleep(3)
        text = random.choice(COMMENTS)
        try:
            # 切 ADBKeyboard 会让输入框失焦，此时广播没人接收——实测文字全部丢失，
            # 「发布」按钮一直是灰色禁用态。切完必须重新点一次输入框拿回焦点。
            device.set_ime("adb")
            time.sleep(1.5)
            device.tap(*INPUT_FOCUS)
            time.sleep(1.5)
            device.text(text, switch_ime=False)
            time.sleep(2)
            # 必须切回百度输入法再点：ADBKeyboard 状态下「发布」落在 (648,1238)，
            # 那个位置实测点不动（点了按钮还是红的、文字还在框里）。
            # 切回来键盘弹出，按钮上移到 (648,670)，这一点就才真正生效。
            device.set_ime("baidu")
            time.sleep(3)
            device.tap(*PUBLISH_BTN)
            time.sleep(4)
        finally:
            device.set_ime("baidu")

        device.shot("cmt_check")
        device.home()

        # 像素校验靠不住（输入条背景和文章白底差不到 8 个色阶），直接读积分看真涨没涨
        import score
        after = score.read_items(force=True).get(self.name, (0, 0))[0]
        ok = after > before
        print(f"    已发布：{text[:12]}… {'计分 ' + str(after) + '/1' if ok else '未计分'}")
        return ok

    def _open_article(self) -> bool:
        """首页信息流里点一条新闻，进到文章页为止。

        新版文章页是 CommonWebViewActivity；专题合集页也是这个 Activity，
        但没有评论区，靠后面的输入框打开校验兜底。
        """
        device.launch()
        device.wait_stable("feed")
        # 只点文字行；顶部大图区是「强国城」「图书商城」横幅，打开的是专题页
        for y in (878, 933, 820, 960, 760):
            device.tap(360, y)
            time.sleep(4)
            act = device.activity()
            if any(k in act for k in ("Window2Activity", "CommonWebViewActivity")):
                return True
            if "HomeActivity" in act:
                continue
            device.key(4)
            time.sleep(2)
        return False

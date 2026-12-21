"""每日答题：整轮 5 题。

三种题型：
- 单选/多选：A-F 模板定位选项 + 模型给字母
- 点选填空：白色词块投票定位 + 模型给编号
- 填空（文本）：点输入框 + ADBKeyboard 输入模型给的答案
"""
import re
import time

import numpy as np
from PIL import Image
from scipy import ndimage

import device
import score
import vision
from tasks import Task, center

CHOICE_PROMPT = (
    "这是一道学习强国答题的截图（若有多张，是同一道题：第一张是题目原貌，"
    "后面的图是向下滚动后的选项部分）。页面左上角写着题型：\n"
    "- 「单选题」「判断题」：只有一个正确选项，只输出一个字母\n"
    "- 「多选题」：可能有多个正确选项，按字母顺序输出全部字母\n"
    "只输出字母，不要解释、不要标点、不要空格。"
)

HINT_CHOICE_PROMPT = (
    "这是同一道学习强国选择题的多张截图：前面是题目与选项，"
    "最后一张是点了「查看提示」后的页面（含提示内容）。\n"
    "请结合提示和题目判断答案：单选题/判断题只输出一个字母；"
    "多选题按字母顺序输出全部正确选项的字母。\n"
    "只输出字母，不要解释、不要标点、不要空格。"
)

FILL_PROMPT = (
    "这是一道点选填空题。下方有若干词块，从左到右依次编号 1,2,3,...\n"
    "请按题目中空格从左到右的填空顺序，输出应点击的词块编号，用逗号分隔。\n"
    "只输出编号，例如 2,1。不要输出任何其他文字。"
)

HINT_FILL_PROMPT = (
    "这是同一道学习强国点选填空题的多张截图：前面是题目与词块，"
    "最后一张是点了「查看提示」后的页面（含提示内容）。\n"
    "请结合提示判断：按题目空格从左到右的填空顺序，输出应点击的词块编号，"
    "用逗号分隔。词块从左到右编号 1,2,3,...。\n"
    "只输出编号，例如 2,1。不要输出任何其他文字。"
)

TEXT_PROMPT = (
    "这是一道填空题。请只输出应填入空格的答案内容，"
    "不要引号、不要解释、不要标点符号。"
)

# 「去答题」按钮的水平中心（720 宽的屏幕，实测 596）
BUTTON_X = 596


class DailyQuiz(Task):
    name = "每日答题"
    cap = 5

    def available(self, items: dict) -> bool:
        return not score.full(items, self.name)

    def run(self) -> bool:
        device.home()      # 可能停在上一个任务的防截屏页面，先归位
        score.ensure_center()
        if not self._enter_quiz():
            print("    未找到每日答题入口")
            return False

        answered = 0
        misses = 0
        for i in range(1, 6):
            shot, post = self._shot_options(i)
            # 2026-11 版把答题页换成了 Window2Activity，按 Activity 名判断会第一题就退出
            if not self._on_quiz_page(shot) and not self._on_quiz_page(post):
                print(f"    第 {i} 题：已离开答题页")
                break

            handled = (
                self._answer_choice(shot, post, i)
                or self._answer_fill(shot, post, i)
                or self._answer_text(shot)
            )
            if not handled:
                misses += 1
                if misses >= 2:
                    print("    连续两题无法识别，可能遇到验证码，停止")
                    break
                continue
            misses = 0
            if not (self._submit(final=True) if i == 5 else self._submit()):
                print("    提交未成功，停止当前轮次")
                break
            answered += 1
            time.sleep(1.5)

        print(f"    完成 {answered} 题")
        return answered > 0

    def _enter_quiz(self) -> bool:
        shot, (x, y) = center.scan("每日答题.png")
        if shot is None:
            # WebView 首次渲染慢，第一轮常常扫空；重新归位再扫一次就正常了。
            # 实测失败过一次（日志「未找到入口」但手动扫立刻命中）。
            print("    第一轮扫空，重新归位再扫")
            device.home()
            time.sleep(2)
            score.ensure_center()
            time.sleep(4)
            shot, (x, y) = center.scan("每日答题.png")
        if shot is None:
            return False
        # 每日答题行的按钮写的是「去答题」，位置在整行右侧，不是标题右边 45px
        device.tap(BUTTON_X, y + 54)
        time.sleep(6)
        # 2026-11 版答题页是 Window2Activity，按 Activity 名判断会把成功当失败
        return self._on_quiz_page(device.shot("quiz_enter"))

    def _hint_shot(self, post, images, i):
        """点「查看提示」并返回 (加了提示图的图像列表, 提示页截图)。

        提示弹窗打开与否用两个信号判断：按钮被遮住，或截图字节数明显变化。
        没打开就返回原列表，也不按返回键——避免把答题页整个退出去。
        """
        hit, (hx, hy) = vision.find(post, "查看提示.png", 0.80)
        if not hit:
            return images, None
        device.tap(hx + 112, hy + 62)       # 模板中心
        time.sleep(3)
        hint_shot = device.wait_stable(f"hint{i}")
        import os
        still, _ = vision.find(hint_shot, "查看提示.png", 0.80)
        opened = (not still) or abs(os.path.getsize(hint_shot)
                                    - os.path.getsize(post)) > 15000
        if not opened:
            print("    提示弹窗未打开，按原图作答")
            return images, None
        return images + [hint_shot], hint_shot

    def _answer_choice(self, shot, post, i) -> bool:
        ok_a, pos_a = vision.find(post, "A.png", 0.80)
        ok_b, pos_b = vision.find(post, "B.png", 0.80)
        # 字母必须贴在屏幕左侧。点选填空题的词块是居中的，词块前的对错图标
        # 也能把 A/B 模板顶到 0.8 以上，不卡位置会把填空当选择答（实测全选错）
        if not (ok_a and ok_b and pos_a[0] < 160 and pos_b[0] < 160):
            return False

        images = [shot] if post == shot else [shot, post]
        images, hint_shot = self._hint_shot(post, images, i)
        prompt = HINT_CHOICE_PROMPT if hint_shot else CHOICE_PROMPT
        raw = vision.ask(images, prompt, vision.MODEL_SMART, tries=2, timeout=60)
        if hint_shot:
            device.key(4)                   # 关掉提示弹窗，回到选项页
            time.sleep(2)
        letters = list(dict.fromkeys(c for c in raw.upper() if c in "ABCDEF"))
        if not letters:
            return False

        step = pos_b[1] - pos_a[1] or 116
        for ch in letters[:6]:
            device.tap(360, pos_a[1] + "ABCDEF".index(ch) * step + 18)
            time.sleep(0.5)
        print(f"    选择题 → {''.join(letters)}")
        return True

    def _answer_fill(self, shot, post, i) -> bool:
        if self._exit_dialog(shot)[0] or self._exit_dialog(post)[0]:
            return False
        centers, y = vision.find_tiles(shot)
        if not centers or y is None:
            centers, y = vision.find_tiles(post)
        if not centers or y is None:
            return False

        images = [shot] if post == shot else [shot, post]
        images, hint_shot = self._hint_shot(post, images, i)
        prompt = HINT_FILL_PROMPT if hint_shot else FILL_PROMPT
        raw = vision.ask(images, prompt, vision.MODEL_SMART, tries=2, timeout=40)
        if hint_shot:
            device.key(4)
            time.sleep(2)
        order = [int(n) for n in re.findall(r"\d+", raw)]
        if not order or max(order) > len(centers):
            return False

        for idx in order:
            device.tap(centers[idx - 1], y)
            time.sleep(0.6)
        print(f"    点选填空 → 词块 {order}")
        return True

    def _text_cells(self, shot):
        """填空题标题 + 题干内浅灰实心方格；仅返回实测格中心，不猜坐标。"""
        hit, (tx, ty) = vision.find(shot, "填空题标题.png", 0.90)
        if not hit:
            return []
        with Image.open(shot) as im:
            rgb = np.asarray(im.convert("RGB")).astype(int)
        height, width = rgb.shape[:2]
        if not (tx < width * 0.35 and height * 0.12 < ty < height * 0.30):
            return []
        tiles, _ = vision.find_tiles(shot)
        if tiles:                          # 同标题的词块题仍交给 _answer_fill
            return []

        lo, hi = rgb.min(axis=2), rgb.max(axis=2)
        mask = (lo >= 230) & (hi <= 248) & (hi - lo <= 6)
        labels, _ = ndimage.label(mask)
        scale = width / 720
        cells = []
        for label, area in enumerate(ndimage.find_objects(labels), 1):
            if area is None:
                continue
            ys, xs = area
            w, h = xs.stop - xs.start, ys.stop - ys.start
            if not (28 * scale <= w <= 60 * scale
                    and 28 * scale <= h <= 60 * scale
                    and 0.85 <= w / h <= 1.15):
                continue
            if not (width * 0.06 < xs.start < xs.stop < width * 0.94
                    and ty + 60 * scale < ys.start < ys.stop < height * 0.90):
                continue
            # 已填字会占掉格内部分浅灰像素；仍保留完整灰边，允许断点重试。
            region = labels[area] == label
            if np.count_nonzero(region) < w * h * 0.70:
                continue
            border = np.concatenate((region[0], region[-1], region[:, 0], region[:, -1]))
            if np.mean(border) < 0.95:
                continue
            cells.append(((xs.start + xs.stop) // 2, (ys.start + ys.stop) // 2))
        return sorted(cells, key=lambda p: (p[1], p[0]))

    def _answer_text(self, shot) -> bool:
        """先切 IME 再逐格聚焦、逐字输入；格数不匹配则不操作手机。"""
        cells = self._text_cells(shot)
        if not cells:
            return False

        answer = vision.ask(shot, TEXT_PROMPT, vision.MODEL_SMART, tries=2, timeout=40)
        answer = answer.strip().strip("。.，,")
        if not answer or len(answer) != len(cells):
            print(f"    文本填空答案长度 {len(answer)} 与格数 {len(cells)} 不符，跳过")
            return False

        try:
            device.set_ime("adb")           # 切换会失焦，必须在点击任何格之前
            time.sleep(0.5)
            for (x, y), char in zip(cells, answer):
                device.tap(x, y)
                time.sleep(0.5)
                device.text(char, switch_ime=False)
                time.sleep(0.5)
        finally:
            # ADBKeyboard 通常没有可见键盘；盲发 Back 会打开退出答题弹窗。
            # 提交按钮位于页顶，不需要用返回键收键盘。
            device.set_ime("restore")
        print(f"    填空题 → {answer}")
        return True

    def _exit_dialog(self, shot):
        """退出弹窗会被白色词块算法误识别，必须先于题型判断处理。"""
        return vision.find(shot, "退出答题弹窗.png", 0.90)

    def _continue_quiz(self, shot):
        hit, (x, y) = self._exit_dialog(shot)
        if not hit:
            return shot
        # 模板完整包含弹窗；右下四分之一区域是「继续」，不是左侧「退出」。
        with Image.open(vision.LOCAL_TEMPLATE_DIR / "退出答题弹窗.png") as im:
            width, height = im.size
        device.tap(x + width * 0.75, y + height * 0.83)
        time.sleep(1)
        shot = device.wait_stable("quiz_resumed")
        if self._exit_dialog(shot)[0]:
            raise RuntimeError("退出答题弹窗未关闭，停止以免误点")
        print("    已关闭退出弹窗，继续答题")
        return shot

    @staticmethod
    def _progress_marker(shot):
        # 只比较右上方当前题号区域；不把选中答案、键盘变化当成翻题。
        with Image.open(shot) as im:
            # 题卡从顶部按宽度排版。长屏按高度换算会截到题干。
            w = im.width
            return np.asarray(im.convert("L").crop((
                int(w * 0.79), int(w * 0.28), int(w * 0.86), int(w * 0.425),
            ))).copy()

    def _submit(self, final=False):
        """仅点页顶按钮，并在题号区域确实变化后计为完成。"""
        shot = self._continue_quiz(device.wait_stable("submit_probe"))
        before = self._progress_marker(shot)
        with Image.open(shot) as im:
            width, height = im.size

        def press_confirm(image) -> bool:
            hit, (x, y) = vision.find(image, "确定.png", 0.90)
            if not hit or x < width * 0.65 or y > height * 0.16:
                return False
            device.tap(x + 60, y + 34)
            time.sleep(2.5)
            return True

        if not press_confirm(shot):
            print("    未找到页顶确定按钮")
            return False
        shot = device.wait_stable("next_probe")

        # 页面可能被「确定要退出答题」弹窗打断（外部返回键/应用切前后台）。
        # 实测点「继续」后选项与确定都还在，补点一次即可，不能当提交失败。
        if self._exit_dialog(shot)[0]:
            shot = self._continue_quiz(shot)
            if not press_confirm(shot):
                print("    弹窗恢复后未找到页顶确定按钮")
                return False
            shot = device.wait_stable("next_probe2")
            if self._exit_dialog(shot)[0]:
                self._continue_quiz(shot)
                print("    再次出现退出弹窗，停止本轮")
                return False

        if final:
            done, (fx, fy) = vision.find(shot, "答题完成.png", 0.94)
            if done and fx >= width * .65 and fy < height * .16:
                device.tap(fx + 73, fy + 36)
                time.sleep(2)
                result = device.wait_stable("quiz_result")
                return not vision.find(result, "答题完成.png", 0.94)[0] and not self._exit_dialog(result)[0]
        hit, (x, y) = vision.find(shot, "下一题.png", 0.90)
        if hit and x >= width * 0.65 and y < height * 0.16:
            device.tap(x + 63, y + 36)
            time.sleep(2)
            shot = device.wait_stable("quiz_after_submit")
        if self._exit_dialog(shot)[0]:
            return False
        after = self._progress_marker(shot)
        advanced = before.shape == after.shape and np.mean(
            np.abs(before.astype(int) - after.astype(int)) > 25
        ) > 0.02
        if not advanced:
            print("    题号区域未变化，不计作完成")
        return bool(advanced)

    def _shot_options(self, i):
        """截答题页，返回 (原始截图, 滚动后截图)。

        长题目/带图题目会把选项顶出屏幕下缘（quiz2 实测 A/B 在 y=1110/1221、
        C/D 已出屏；带油画的单选题连 B 都被截断），模型只看得到 A/B 就作答，
        提交即红叉。滚动判定用字母模板的 y 坐标——find_options 的浅灰边框
        条件对 2026-11 版的米色选项边框失效，返回空列表，滚动条件永远不成立。

        滚动条件：最后一个可见字母太靠下，或者字母不足 4 个且位置偏下
        （可能存在没露出来的 C/D）。
        """
        shot = self._continue_quiz(device.wait_stable(f"quiz{i}"))
        names = [n for n in ("A.png", "B.png", "C.png", "D.png", "E.png", "F.png")
                 if (vision.LOCAL_TEMPLATE_DIR / n).exists()]
        ys = [loc[1] for name in names
              for hit, loc in [vision.find(shot, name, 0.80)] if hit]
        with Image.open(shot) as image:
            height = image.height
        need = ys and (max(ys) > height - 130 or (len(ys) < 4 and max(ys) > height - 280))
        if not need:
            return shot, shot
        device.swipe(360, 1000, 360, 700, 400)
        time.sleep(1)
        post = device.wait_stable(f"quiz{i}b")
        return shot, post

    def _on_quiz_page(self, shot) -> bool:
        """还在答题页吗。

        - 选择/判断题：有选项字母
        - 提交前：右上角「确定」
        - 答案回显页：按钮变成「下一题」，不认会白丢后面几题
        - 点选填空题：没有字母，「确定」要选完词块才亮，只能靠词块本身认
        - 文本填空题：有填空题标题及题干内浅灰方格
        """
        if self._exit_dialog(shot)[0]:
            return False
        for name in ("A.png", "确定.png", "下一题.png"):
            hit, _ = vision.find(shot, name, 0.80)
            if hit:
                return True
        tiles, _ = vision.find_tiles(shot)
        if len(tiles) >= 3:
            # 积分页的白色「去看看」药丸按钮也会被词块检测误认成词块，
            # 用「积分规则」标题排除；答题页没有这个标题
            hit, _ = vision.find(shot, "积分规则.png", 0.85)
            return not hit
        return bool(self._text_cells(shot))

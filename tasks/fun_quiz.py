"""趣味答题：挑战答题 / 双人对战 / 四人赛 三种变体。

挑战答题：入口是分类列表 → 选分类 → 逐题作答（倒计时）→ 答错弹「挑战结束」
          → 每局可复活一次 → 结束本局结算（「完成挑战」页，按钮是「再来一局」）。
双人对战：有「随机匹配」圆形图标，点了就匹配；四人赛：底部粉红「开始比赛」
          → 匹配 → 逐题抢答 → 结算（「继续挑战」按钮）。

选项带 A/B/C/D 字母前缀，用字母模板定位、按字母本身的序号作答（A=第 1 个），
识别不到字母的早期纯文字按钮版本退回边框检测（vision.find_options）。
"""
import datetime
import re
import time

import numpy as np
from PIL import Image

import config
import device
import score
import vision
from tasks import Task, center

SEQ_PROMPT = (
    "这是一道答题界面截图。请判断正确选项，只输出它的序号："
    "从上往下第一个选项为 1，第二个为 2，依次类推。只输出一个数字，不要解释。"
)

MARKER = config.DATA_DIR / ".fun_scored"
OPTION_X = 360
PLAY_SECONDS = 420          # 整局硬上限，防止无限循环
MAX_RESTARTS = 1            # 结算页且一题未答时最多重开一局，防止无限重开

# 严格解析模型输出：只接受「单个序号/字母」本身或极简包装（「答案是C」「第3个」）。
# 带解释的字符串整体拒绝，避免从解释文本里任意提数字点错选项。
_CHOICE_RE = re.compile(
    r"^(?:(?:答案是|答案为|答案[:：]?|选|选择|第)\s*)?([1-6]|[A-Fa-f])\s*(?:个|项)?[。.!！]?$"
)

# 模型有时会把选项文字一起输出：「D. 甘肃」「B：翟志刚」「A）正确」「3、选项」。
# 只接受「字母/序号 + 一个分隔符 + 选项文字」，且分隔符后必须还有文字。
_LABELED_CHOICE_RE = re.compile(
    r"^(?:(?:答案是|答案为|答案[:：]?|选择|选)\s*)?"
    r"([1-6]|[A-Fa-f])\s*[.．、:：)）]\s*(\S.*)$"
)

# 选项文字里出现这些就是解释/推理，不是单纯的选项内容，整体拒绝。
_EXPLANATION_MARKERS = ("因为", "所以", "由于", "因此", "从而", "也就是说", "理由是", "解释")
# 选项文字里又出现第二个选项标记（「B.」「选B」等），说明模型在解释里罗列了多个选项。
_SECOND_LABEL_RE = re.compile(r"(?:^|[\s,，、;；])[A-Fa-f]\s*[.．、:：)）]")
_SECOND_CHOICE_RE = re.compile(
    r"(?:选|选择|答案(?:是|为)?)\s*(?:[A-Fa-f]|[1-6])\s*(?:$|[\s,，。.；;、])"
)
# 多句推理：选项文字内部出现句号/分号/问号/叹号或省略号。
_CLAUSE_BREAK_RE = re.compile(r"[。；;！!？?]|\.{2,}")


def _todays_marker() -> bool:
    return MARKER.exists() and MARKER.read_text().strip() == str(datetime.date.today())


def _mark():
    MARKER.write_text(str(datetime.date.today()))


def _question_identity(path):
    """只比较题目和选项的文字区，忽略上方倒计时和双方头像。"""
    import hashlib
    with Image.open(path) as im:
        crop = im.convert("L").crop((66,round(im.height*.30),654,im.height-110))
        ink = np.asarray(crop) < 155
    if ink.sum() < 250:
        return None
    return hashlib.sha256(np.packbits(ink).tobytes()).digest()


def _px(png, x, y):
    return np.asarray(Image.open(png).convert("RGB"))[int(y), int(x)]


def _race_button(shot):
    """在蓝色四人赛入口定位唯一的宽粉色按钮，避开中间的白色文字。"""
    with Image.open(shot) as image:
        width, height = image.size
        top = int(height * .65)
        rgb = np.asarray(image.convert("RGB"))[top:]
    red, green, blue = rgb.transpose(2, 0, 1)
    pink = (red > 200) & (green < 140) & (blue < 165)
    background = (red < 145) & (blue > 150) & (green < 170)
    wide = (pink.mean(axis=1) > .50) & background[:, :width // 15].all(axis=1)
    edges = np.flatnonzero(np.diff(np.r_[False, wide, False]))
    centers = [top + (start + end) // 2 for start, end in edges.reshape(-1, 2)
               if .075 * width <= end - start <= .21 * width]
    return centers[0] if len(centers) == 1 else None


def _is_brown(px) -> bool:
    """「立即复活」「再来一局」这类主按钮是棕色 (约 180,160,130)。"""
    r, g, b = int(px[0]), int(px[1]), int(px[2])
    return r > 150 and 110 < g < 200 and 80 < b < 175 and r > g > b


def _race_finished(shot):
    # 四人赛的「继续挑战」变成左侧蓝色半宽按钮，只匹配原模板的文字。
    with Image.open(vision.LOCAL_TEMPLATE_DIR / "继续挑战.png") as button:
        label = button.crop((203, 36, 347, 78))
    confidence, (x, y) = vision.ncc(shot, label)
    return confidence >= .90 and x < 300 and y > device.HEIGHT * .55


def _is_result_page(shot):
    """判断结算页，返回命中的按钮模板名，未命中返回 None。

    结算页有两种按钮：挑战答题是「再来一局」，四人赛/双人对战是
    「继续挑战」。以前只认「继续挑战」，挑战答题的「完成挑战」结算页
    认不出来，页面上没有选项、底部又是棕色按钮，被复活分支当成
    「立即复活」误点，点了「再来一局」就重开一局，循环空转。
    """
    for name in ("再来一局.png", "继续挑战.png"):
        hit, _ = vision.find(shot, name, 0.85)
        if hit:
            return name
    return None


def _looks_like_explanation(label: str) -> bool:
    """判断选项文字是否其实是解释/多选项罗列。"""
    if any(marker in label for marker in _EXPLANATION_MARKERS):
        return True
    if _SECOND_LABEL_RE.search(label) or _SECOND_CHOICE_RE.search(label):
        return True
    return bool(_CLAUSE_BREAK_RE.search(label))


def _parse_choice(raw: str):
    """把模型输出严格解析成 1 起的选项序号，解析不出返回 None。

    接受三类：单个序号/字母本身、「答案是C」「选2」「第3个」这类极简包装，
    以及「D. 甘肃」这种「字母/序号 + 分隔符 + 选项文字」的常见输出。
    任何带解释的字符串（“选B，因为A不对”“第2题选2”“D. 甘肃是因为…”）
    整体拒绝，而不是从里面任意提数字/字母。
    """
    text = (raw or "").strip().strip("。.!！，,;；")
    m = _CHOICE_RE.fullmatch(text)
    if m:
        token = m.group(1)
        if token.isdigit():
            return int(token)
        return "ABCDEF".index(token.upper()) + 1

    m = _LABELED_CHOICE_RE.fullmatch(text)
    if not m:
        return None
    token, label = m.group(1), m.group(2).strip()
    if not label:
        return None
    # 「1.2」这类「数字 + 句点 + 数字」是数字串而不是选项，别当成第 1 项。
    if token.isdigit() and label.isdigit():
        return None
    # 「A. B」这种选项文字本身还是单个标号，属于罗列，不是确定选项。
    if len(label) == 1 and label.upper() in "ABCDEF123456":
        return None
    if _looks_like_explanation(label):
        return None
    if token.isdigit():
        return int(token)
    return "ABCDEF".index(token.upper()) + 1


class FunQuiz(Task):
    name = "趣味答题"
    cap = 10

    def available(self, items: dict) -> bool:
        if items.get(self.name, (0,0))[0] > 0 or score.full(items, self.name):
            return False
        if _todays_marker():
            return False          # 今天已经拿到过分，再跑也不计
        return True

    def run(self) -> bool:
        device.home()      # 可能停在上一个任务的防截屏页面，先归位
        before = score.read_items(force=True).get(self.name, (0, 0))[0]

        score.ensure_center()
        if not self._open_entry():
            print("    未找到趣味答题入口")
            return False

        kind = self._start()
        print(f"    变体：{kind}")
        answered = self._play(kind)
        print(f"    作答 {answered} 次")
        device.home()

        after = score.read_items(force=True).get(self.name, (0, 0))[0]
        if after > before:
            _mark()
            print(f"    本项 +{after - before} 分，今天不再重复")
            return True

        # 挑战 0 积分（结算页「积分+0」）不算得分：正常返回 False 交给
        # 主会话决定是否重跑，本任务不自动重试，也不能凭作答次数当成分数
        print("    未计分")
        return False

    # ---------- 入口 ----------

    def _open_entry(self) -> bool:
        shot, (x, y) = center.scan_with_button("趣味答题.png")
        if shot is None:
            return False
        device.tap(x, y)
        time.sleep(6)
        # 2026-11 版答题页是 Window2Activity，按 Activity 名判断会把成功当失败；
        # 改成「还看得到积分规则就说明没进去」
        still_center, _ = vision.find(device.shot("fun_entry_probe"), "积分规则.png", 0.85)
        return not still_center

    def _start(self) -> str:
        """判断变体并开局。

        三种变体入口完全不同：
        - 双人对战：有「随机匹配」白色圆形图标，点了就匹配
        - 四人赛：底部粉红「开始比赛」
        - 挑战答题：分类列表
        以前只认四人赛的粉按钮，双人对战会被当成挑战答题，点空后一直循环。
        """
        shot = device.wait_stable("fun_entry")

        hit, (x, y) = vision.find(shot, "随机匹配.png", 0.85)
        if hit:
            device.tap(x + 56, y + 56)     # 图标中心
            time.sleep(5)
            return "双人对战"

        race_y = _race_button(shot)
        if race_y is not None:
            device.tap(360, race_y)
            time.sleep(6)
            return "四人赛"

        device.tap(178, 529)               # 挑战答题：第一个分类
        time.sleep(4)
        return "挑战答题"

    # ---------- 答题 ----------

    def _play(self, kind: str) -> int:
        """循环答题。顺序：先判结算页 → 再取选项 → 最后才是复活弹窗。

        结算判定必须放在选项/复活之前：结算页上的「再来一局」按钮是棕色，
        若先走复活分支会被当成「立即复活」误点，点了就重开一局，形成
        答错→复活→结算→误点→重开的空转循环。返回作答次数（不代表得分）。
        """
        answered, revived, restarts = 0, False, 0
        deadline = time.time() + PLAY_SECONDS
        last_answered = None
        attempts = {}

        while time.time() < deadline:
            live = kind in ("双人对战", "四人赛") and device.ACTIVE is True
            shot = device.shot("fun_q") if live else device.wait_stable("fun_q")
            rows = vision.option_rows(shot) if live else []

            if live and not rows and answered and kind == "四人赛" and _race_finished(shot):
                print("    四人赛已结算")
                return answered
            if live and not rows and vision.find(shot, "对战状态异常.png", .94)[0]:
                raise RuntimeError("应用提示游戏状态异常，已停止对战")
            revealed = live and vision.choice_revealed(shot)
            tpl = None if rows and not revealed else _is_result_page(shot)
            if tpl:
                if answered == 0 and restarts < MAX_RESTARTS:
                    self._tap_continue(shot, tpl)
                    restarts += 1
                    print("    本局没答上，重新开局")
                    time.sleep(6)
                    continue
                print("    本局结算")
                return answered

            if revealed:
                time.sleep(.25)
                continue
            ys = list(enumerate(rows)) if rows else self._options(shot)
            if not ys:
                # 没有选项、也不是结算页：匹配中或「挑战结束」弹窗
                if _is_brown(_px(shot, 507, 915)) and not revived:
                    device.tap(507, 915)
                    revived = True
                    print("    答错，使用复活")
                    time.sleep(4)
                    continue
                time.sleep(2)
                continue

            if live:
                signature = _question_identity(shot)
                if (len(ys) < 2 or not signature or signature == last_answered
                        or attempts.get(signature, 0) >= 2):
                    time.sleep(.25)
                    continue
                attempts[signature] = attempts.get(signature,0) + 1
                raw = vision.ask(shot, SEQ_PROMPT, model=vision.MODEL_FAST, timeout=6, tries=1, live=True)
            else:
                raw = vision.ask(shot, SEQ_PROMPT, model=vision.MODEL_FAST, timeout=20)
            idx = _parse_choice(raw)        # 1 起的序号，None 表示解析不出
            if idx is None:
                print(f"    [答题] 模型输出无法解析 raw={raw[:40]!r}")
                time.sleep(1)
                continue
            # 只点序号与字母对得上的选项；字母缺失的序号宁可不点，
            # 不把 A/C/D 压缩成第 1/2/3 个，也不凭空推测不可见选项的位置
            hit_y = [y for i, y in ys if i == idx - 1]
            if not hit_y and kind == "挑战答题":
                # 长题目会把 C/D 顶出屏幕下缘（每日答题同款坑）：
                # 字母最靠下还只认出前面几个，先滚一屏再找一次
                letter_ys = [y for _, y in ys]
                if letter_ys and max(letter_ys) > device.from_bottom(180):
                    device.swipe(360, 1000, 360, 700, 400)
                    time.sleep(1.5)
                    hit_y = [y for i, y in self._options(
                        device.wait_stable("fun_q_s")) if i == idx - 1]
                    if hit_y:
                        print(f"    [答题] 滚动后第{idx}个选项可见")
            if not hit_y:
                print(f"    [答题] 第{idx}个选项未识别（识别到 {[i for i, _ in ys]}）")
                time.sleep(1)
                continue

            print(f"    [答题] 共{len(ys)}项 模型={raw[:20]!r} 点第{idx}个")
            if live:
                check = device.shot("fun_verify")
                if signature != _question_identity(check) or vision.choice_revealed(check):
                    print("    题面已变化，跳过过期答案")
                    continue
            device.tap(OPTION_X, hit_y[0])
            if live:
                last_answered = signature
            answered += 1
            time.sleep(.45 if live else 1.2)

        print("    本轮时间已到，停止操作")
        return answered

    def _tap_continue(self, shot, tpl):
        """点结算页的「再来一局 / 继续挑战」，用模板匹配到的真实中心。

        模板都按按钮本身裁剪，中心 = 匹配左上角 + 模板尺寸一半。
        挑战答题结算页两个按钮上下排列（再来一局在上、我要分享在下），
        用真实中心就不会点到分享按钮。
        """
        hit, (x, y) = vision.find(shot, tpl, 0.85)
        if hit:
            with Image.open(vision.LOCAL_TEMPLATE_DIR / tpl) as im:
                w, h = im.size
            device.tap(x + w // 2, y + h // 2)
            return
        # 兜底：四人赛结算页是左蓝右粉两个按钮，继续挑战在左边
        device.tap(193, device.from_bottom(56))

    def _options(self, shot):
        """返回 [(序号, y)] 列表，序号 0/1/2/3 对应 A/B/C/D，y 是按钮中心。

        字母识别缺失时**不压缩序号**：只认出 A、C、D 时 C 仍是第 3 个，
        _play 只点模型指定的序号，认不出的序号宁可不点（绝不把 C 当第 2 个，
        也不凭空按等距推测缺失选项的位置）。两选项题识别出 A、B 两个字母
        也照常作答，不要求至少 3 个。早期纯文字按钮没有字母，退回边框检测，
        此时序号即上下顺序。
        """
        ys = []
        for idx, name in enumerate(("A.png", "B.png", "C.png", "D.png")):
            if not (vision.LOCAL_TEMPLATE_DIR / name).exists():
                continue          # 没裁过的字母跳过，别让 find 每次都报缺模板
            hit, loc = vision.find(shot, name, 0.85)
            if hit:
                ys.append((idx, loc[1] + 18))
        if len(ys) >= 2:
            return ys
        return [(i, y) for i, y in enumerate(vision.find_options(shot))]

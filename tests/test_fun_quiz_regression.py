"""fun_quiz 修复的离线 mock 回归测试（unittest，不依赖 pytest）。

全程 mock device/vision/score，不触发任何 ADB/实机/模型 API 调用。
宿主机 python 没有 scipy 时用空 stub 顶上：测试里 vision.find 一律被
mock，ncc 不会真正执行；容器内 scipy 正常存在，stub 不会插入。

运行：
    python -m unittest discover -s tests -v
或：
    docker cp tasks/fun_quiz.py xxqg:/app/tasks/fun_quiz.py
    docker cp tests xxqg:/app/tests
    docker exec xxqg python -m unittest discover -s tests -v
"""
import io
import sys
import unittest
from PIL import Image, ImageDraw
from pathlib import Path
from unittest import mock

try:
    import scipy.signal  # noqa: F401
except ModuleNotFoundError:  # 宿主机无 scipy：stub 掉，测试不跑真 ncc
    import types

    _scipy = types.ModuleType("scipy")
    _sig = types.ModuleType("scipy.signal")
    _sig.fftconvolve = None
    _scipy.signal = _sig
    sys.modules["scipy"] = _scipy
    sys.modules["scipy.signal"] = _sig

from tasks import fun_quiz as fq


class ParseChoiceTest(unittest.TestCase):
    """模型输出严格解析：只认一个序号/字母，拒绝解释串。"""

    def test_race_button_on_tall_and_standard_screens(self):
        for height, y in ((1600, 1341), (1280, 1142)):
            image = Image.new("RGB", (720, height), (64, 81, 185))
            draw = ImageDraw.Draw(image)
            draw.rounded_rectangle((88, y-53, 632, y+53), radius=52, fill=(244, 77, 111))
            draw.rectangle((305, y-15, 415, y+15), fill="white")
            data = io.BytesIO()
            image.save(data, format="PNG")
            self.assertEqual(fq._race_button(data), y)

    def test_accepts_single_token(self):
        cases = {
            "2": 2, "B": 2, "b": 2, "F": 6, "6": 6,
            "第3个": 3, "答案是C": 3, "选1": 1, "答案：4。": 4,
            "选 2": 2, "A。": 1, " 2 ": 2,
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(fq._parse_choice(raw), want)

    def test_rejects_explanatory_strings(self):
        for raw in [
            "选B，因为A不对", "A明显不对，应该选B", "第2题选2",
            "正确选项是2", "答案是C和D", "2,3", "1.2", "7", "",
            None, "第二个是B", "选2因为1明显错",
        ]:
            with self.subTest(raw=raw):
                self.assertIsNone(fq._parse_choice(raw))


class ResultPageTest(unittest.TestCase):
    def _patch_find(self, mapping):
        def fake_find(screen, name, threshold=0.85):
            return mapping.get(name, (False, (0, 0)))
        return mock.patch.object(fq.vision, "find", side_effect=fake_find)

    def test_new_template_matches(self):
        with self._patch_find({"再来一局.png": (True, (150, 896))}):
            self.assertEqual(fq._is_result_page(Path("x")), "再来一局.png")

    def test_old_template_still_matches(self):
        with self._patch_find({"继续挑战.png": (True, (0, 0))}):
            self.assertEqual(fq._is_result_page(Path("x")), "继续挑战.png")

    def test_none_when_no_button(self):
        with self._patch_find({}):
            self.assertIsNone(fq._is_result_page(Path("x")))


class OptionsTest(unittest.TestCase):
    def _patch_find(self, mapping):
        def fake_find(screen, name, threshold=0.85):
            return mapping.get(name, (False, (0, 0)))
        return mock.patch.object(fq.vision, "find", side_effect=fake_find)

    def test_keeps_letter_index_when_middle_missing(self):
        """A/C/D 命中、B 缺失：C 仍是第 3 个，不压缩成第 2 个。"""
        mapping = {"A.png": (True, (10, 100)), "C.png": (True, (10, 300)),
                   "D.png": (True, (10, 400))}
        with self._patch_find(mapping):
            got = fq.FunQuiz()._options(Path("x"))
        self.assertEqual(got, [(0, 118), (2, 318), (3, 418)])

    def test_two_options_ok(self):
        mapping = {"A.png": (True, (10, 200)), "B.png": (True, (10, 309))}
        with self._patch_find(mapping):
            got = fq.FunQuiz()._options(Path("x"))
        self.assertEqual(got, [(0, 218), (1, 327)])

    def test_fallback_when_no_letters(self):
        with self._patch_find({}), mock.patch.object(
            fq.vision, "find_options", return_value=[500, 700]
        ):
            got = fq.FunQuiz()._options(Path("x"))
        self.assertEqual(got, [(0, 500), (1, 700)])


class TapContinueTest(unittest.TestCase):
    def test_uses_real_center_of_template(self):
        """模板 420x101 匹配到 (150,896) → 点 (360,946)，不点分享。"""
        task = fq.FunQuiz()
        with mock.patch.object(fq.vision, "find", return_value=(True, (150, 896))), \
             mock.patch.object(fq.device, "tap") as tap:
            task._tap_continue(Path("x"), "再来一局.png")
        tap.assert_called_once_with(360, 946)

    def test_fallback_coordinates(self):
        task = fq.FunQuiz()
        with mock.patch.object(fq.vision, "find", return_value=(False, (0, 0))), \
             mock.patch.object(fq.device, "tap") as tap:
            task._tap_continue(Path("x"), "继续挑战.png")
        tap.assert_called_once_with(193, 1224)


class PlayTest(unittest.TestCase):
    S1, S2, S3 = Path("s1.png"), Path("s2.png"), Path("s3.png")

    def _patch_play(self, find_fn, shots, options_fn, ask=None):
        patchers = [
            mock.patch.object(fq.vision, "find", side_effect=find_fn),
            mock.patch.object(fq.device, "wait_stable", side_effect=list(shots)),
            mock.patch.object(fq.device, "tap"),
            mock.patch.object(fq, "_px", return_value=(181, 159, 134)),  # 棕色
            mock.patch("time.sleep"),
        ]
        if options_fn is not None:      # None 表示走真实 _options
            patchers.append(mock.patch.object(fq.FunQuiz, "_options", new=options_fn))
        if ask is not None:
            patchers.append(mock.patch.object(fq.vision, "ask", side_effect=ask))
        else:
            patchers.append(mock.patch.object(fq.vision, "ask"))
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        return fq.device.tap, fq.vision.ask

    @staticmethod
    def _find_result_on(*shots):
        """结算页（再来一局命中）出现在给定帧，其余帧无任何命中。"""
        def fake_find(screen, name, threshold=0.85):
            if name == "再来一局.png" and screen in shots:
                return True, (150, 896)
            return False, (0, 0)
        return fake_find

    def test_result_checked_before_revive(self):
        """结算页上 (507,915) 也是棕色，但必须先判结算：点 (360,946) 重开一局，
        到重开上限后返回 0，绝不点复活坐标。"""
        tap, ask = self._patch_play(
            self._find_result_on(self.S1, self.S2),
            [self.S1, self.S2], options_fn=lambda self_, shot: [],
        )
        got = fq.FunQuiz()._play("四人赛")
        self.assertEqual(got, 0)
        self.assertEqual(tap.call_args_list, [mock.call(360, 946)])
        ask.assert_not_called()

    def test_revive_still_works_on_non_result_page(self):
        """非结算页的棕色像素仍是复活；下一帧结算页即使有棕色也不再误点。"""
        def fake_find(screen, name, threshold=0.85):
            if name == "再来一局.png" and screen in (self.S2, self.S3):
                return True, (150, 896)
            return False, (0, 0)
        tap, _ = self._patch_play(
            fake_find, [self.S1, self.S2, self.S3],
            options_fn=lambda self_, shot: [],
        )
        got = fq.FunQuiz()._play("四人赛")
        self.assertEqual(got, 0)
        self.assertEqual(tap.call_args_list,
                         [mock.call(507, 915), mock.call(360, 946)])

    def test_settle_after_answer_no_restart(self):
        """答过题后进结算页直接返回，不点再来一局。"""
        def fake_find(screen, name, threshold=0.85):
            if name == "再来一局.png":
                return (True, (150, 896)) if screen == self.S2 else (False, (0, 0))
            if screen == self.S1:
                if name == "A.png":
                    return True, (10, 100)
                if name == "B.png":
                    return True, (10, 209)
            return False, (0, 0)
        tap, ask = self._patch_play(
            fake_find, [self.S1, self.S2],
            options_fn=None,  # 走真实 _options：帧1 识别到 A、B
            ask=["1"],
        )
        got = fq.FunQuiz()._play("四人赛")
        self.assertEqual(got, 1)
        self.assertEqual(tap.call_args_list, [mock.call(360, 118)])

    def test_missing_letter_not_misclicked(self):
        """识别到 A/C 缺 B：模型说 2（B）不点任何按钮，说 3 才点 C 的位置。"""
        def fake_find(screen, name, threshold=0.85):
            if name == "再来一局.png" and screen == self.S3:
                return True, (150, 896)
            return False, (0, 0)
        tap, ask = self._patch_play(
            fake_find, [self.S1, self.S2, self.S3],
            options_fn=lambda self_, shot: [(0, 118), (2, 318)],
            ask=["2", "3"],
        )
        got = fq.FunQuiz()._play("四人赛")
        self.assertEqual(got, 1)
        # 只点过一次 (360,318)（C），从未把 C 当第 2 个点 (360,118)
        self.assertEqual(tap.call_args_list, [mock.call(360, 318)])


class RunTest(unittest.TestCase):
    def _patch_run(self, play, read_items):
        patchers = [
            mock.patch.object(fq.FunQuiz, "_open_entry", return_value=True),
            mock.patch.object(fq.FunQuiz, "_start", return_value="挑战答题"),
            mock.patch.object(fq.FunQuiz, "_play", return_value=play),
            mock.patch.object(fq.device, "home"),
            mock.patch.object(fq.score, "ensure_center"),
            mock.patch.object(fq.score, "read_items", side_effect=read_items),
            mock.patch.object(fq, "_mark"),
        ]
        for p in patchers:
            p.start()
            self.addCleanup(p.stop)
        return fq._mark

    def test_zero_score_returns_false_and_never_marks(self):
        """挑战 0 积分：正常返回 False 交给主会话决定重跑，不凭作答次数认为已得分。"""
        mark = self._patch_run(play=1, read_items=[{"趣味答题": (0, 0)}] * 2)
        self.assertFalse(fq.FunQuiz().run())
        mark.assert_not_called()

    def test_scored_returns_true_and_marks(self):
        mark = self._patch_run(
            play=2,
            read_items=[{"趣味答题": (0, 0)}, {"趣味答题": (3, 10)}],
        )
        self.assertTrue(fq.FunQuiz().run())
        mark.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

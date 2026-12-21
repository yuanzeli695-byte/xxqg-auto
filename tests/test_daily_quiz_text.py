"""每日答题离线回归；固定图片不随实机 quiz*.png 覆盖，不连接设备或模型。"""
import importlib.util
import io
import tempfile
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, call, patch

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage, signal

ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / "tasks" / "daily_quiz.py").exists():
    ROOT = Path.cwd()
_fixtures = tempfile.TemporaryDirectory()
SHOTS = Path(_fixtures.name)
TODAY = SHOTS / "regression_daily_text_empty.png"
DIALOG = SHOTS / "regression_daily_exit.png"
CHOICE = SHOTS / "regression_daily_choice.png"
SCORE = SHOTS / "regression_daily_score.png"
CELLS = [(208, 440), (265, 440), (323, 440)]


def make_fixture(path, template, position):
    image = Image.new("RGB", (720, 1280), "white")
    with Image.open(ROOT / "templates" / template) as crop:
        image.paste(crop, position)
    if path == TODAY:
        for x, y in CELLS:
            ImageDraw.Draw(image).rectangle((x-21, y-21, x+20, y+20), (242,243,245))
    image.save(path)


make_fixture(TODAY, "填空题标题.png", (80, 250))
make_fixture(CHOICE, "A.png", (80, 500))
make_fixture(SCORE, "积分规则.png", (300, 90))
make_fixture(DIALOG, "退出答题弹窗.png", (92, 553))


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_subject():
    config = types.ModuleType("config")
    config.API_KEY = "offline-test-only"
    config.MODEL_FAST = config.MODEL_SMART = "offline-test-only"
    config.URL = "offline://unused"
    config.MAA_DIR = ROOT / "__no_external_templates__"
    with patch.dict(sys.modules, {"config": config}), patch("socket.getaddrinfo"):
        vision = load_module("_daily_text_vision", ROOT / "vision.py")
    vision.ask = Mock(side_effect=AssertionError("禁止调用联网模型"))
    tasks = types.ModuleType("tasks")
    tasks.Task = object
    tasks.center = Mock()
    with patch.dict(sys.modules, {
        "device": Mock(), "score": Mock(), "vision": vision, "tasks": tasks,
    }):
        return load_module("_daily_text_subject", ROOT / "tasks" / "daily_quiz.py")


subject = load_subject()


def as_png(image):
    data = io.BytesIO()
    image.save(data, format="PNG")
    data.seek(0)
    return data


def empty_cells_image():
    with Image.open(TODAY) as original:
        image = original.convert("RGB")
    draw = ImageDraw.Draw(image)
    for x, y in CELLS:
        draw.rectangle((x - 21, y - 21, x + 20, y + 20), fill="white")
    return image


class DailyQuizTextTests(unittest.TestCase):
    def setUp(self):
        self.quiz = subject.DailyQuiz()
        self.device = Mock()
        self.ask = Mock(return_value="")
        for patcher in (
            patch.object(subject, "device", self.device),
            patch.object(subject.vision, "ask", self.ask),
            patch.object(subject.time, "sleep"),
            patch("urllib.request.urlopen", side_effect=AssertionError("禁止联网")),
            patch("socket.create_connection", side_effect=AssertionError("禁止联网")),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_title_is_not_constant_and_cells_are_exact(self):
        with Image.open(ROOT / "templates" / "填空题标题.png") as title:
            self.assertGreater(np.asarray(title.convert("L")).var(), 100)
        self.assertEqual(self.quiz._text_cells(TODAY), CELLS)
        self.ask.assert_not_called()
        self.assertEqual(self.device.mock_calls, [])

    def test_cell_positions_come_from_pixels_not_fixed_coordinates(self):
        image = empty_cells_image()
        draw = ImageDraw.Draw(image)
        for x in (300, 357):
            draw.rectangle((x, 650, x + 41, 691), fill=(242, 243, 245))
        self.assertEqual(self.quiz._text_cells(as_png(image)), [(321, 671), (378, 671)])

    def test_text_page_without_legacy_template_is_recognized(self):
        self.assertTrue(self.quiz._on_quiz_page(TODAY))
        self.assertEqual(self.device.mock_calls, [])
        self.ask.assert_not_called()

    def test_score_and_choice_are_not_text_fill(self):
        for shot in (SCORE, CHOICE, DIALOG):
            with self.subTest(image=shot.name):
                self.assertEqual(self.quiz._text_cells(shot), [])
                self.assertFalse(self.quiz._answer_text(shot))
        self.assertFalse(self.quiz._on_quiz_page(SCORE))
        self.ask.assert_not_called()
        self.assertEqual(self.device.mock_calls, [])

    def test_choice_recognition_is_preserved(self):
        self.assertTrue(self.quiz._on_quiz_page(CHOICE))
        self.assertEqual(self.device.mock_calls, [])

    def test_gray_cells_without_title_are_rejected(self):
        with Image.open(TODAY) as original:
            image = original.convert("RGB")
        ImageDraw.Draw(image).rectangle((75, 248, 200, 305), fill="white")
        self.assertEqual(self.quiz._text_cells(as_png(image)), [])

    def test_title_without_cells_is_rejected(self):
        shot = as_png(empty_cells_image())
        self.assertEqual(self.quiz._text_cells(shot), [])
        self.assertFalse(self.quiz._on_quiz_page(shot))

    def test_non_square_and_hollow_regions_are_rejected(self):
        image = empty_cells_image()
        draw = ImageDraw.Draw(image)
        draw.rectangle((100, 650, 199, 691), fill=(242, 243, 245))
        draw.rectangle((300, 650, 341, 691), outline=(242, 243, 245), width=2)
        self.assertEqual(self.quiz._text_cells(as_png(image)), [])

    def test_word_tiles_are_not_handled_as_text(self):
        with patch.object(subject.vision, "find_tiles", return_value=([150, 300, 450], 900)):
            self.assertEqual(self.quiz._text_cells(TODAY), [])
            self.assertFalse(self.quiz._answer_text(TODAY))
            self.assertTrue(self.quiz._on_quiz_page(TODAY))
        self.ask.assert_not_called()
        self.assertEqual(self.device.mock_calls, [])

    def test_switch_ime_before_focus_and_never_blindly_press_back(self):
        self.ask.return_value = "柳宗元"
        self.assertTrue(self.quiz._answer_text(TODAY))
        self.assertEqual(self.device.mock_calls, [
            call.set_ime("adb"),
            call.tap(208, 440), call.text("柳", switch_ime=False),
            call.tap(265, 440), call.text("宗", switch_ime=False),
            call.tap(323, 440), call.text("元", switch_ime=False),
            call.set_ime("restore"),
        ])
        self.ask.assert_called_once_with(
            TODAY, subject.TEXT_PROMPT, subject.vision.MODEL_SMART, tries=2, timeout=40,
        )
        self.device.key.assert_not_called()

    def test_partially_filled_cells_remain_retryable(self):
        with Image.open(TODAY) as original:
            image = original.convert("RGB")
        ImageDraw.Draw(image).rectangle((198, 430, 217, 449), fill="black")
        self.assertEqual(self.quiz._text_cells(as_png(image)), CELLS)
        self.ask.return_value = "柳宗元"
        self.assertTrue(self.quiz._answer_text(as_png(image)))
        self.assertEqual(self.device.text.call_count, 3)

    def test_empty_or_wrong_length_answer_never_touches_device(self):
        with patch.object(self.quiz, "_text_cells", return_value=CELLS):
            for answer in ("", " ", "柳", "柳宗", "柳宗元啊", "柳 宗元"):
                with self.subTest(answer=answer):
                    self.ask.return_value = answer
                    self.assertFalse(self.quiz._answer_text(TODAY))
                    self.assertEqual(self.device.mock_calls, [])

    def test_input_failure_restores_ime_without_back(self):
        self.ask.return_value = "柳宗元"
        self.device.text.side_effect = RuntimeError("mock input failure")
        with self.assertRaisesRegex(RuntimeError, "mock input failure"):
            self.quiz._answer_text(TODAY)
        self.assertEqual(self.device.mock_calls, [
            call.set_ime("adb"), call.tap(208, 440),
            call.text("柳", switch_ime=False), call.set_ime("restore"),
        ])

    def test_restore_failure_does_not_send_navigation_keys(self):
        self.ask.return_value = "柳宗元"
        self.device.set_ime.side_effect = [None, RuntimeError("mock restore failure")]
        with self.assertRaisesRegex(RuntimeError, "mock restore failure"):
            self.quiz._answer_text(TODAY)
        self.device.key.assert_not_called()

    def test_exit_dialog_is_never_treated_as_question_or_tiles(self):
        self.assertTrue(self.quiz._exit_dialog(DIALOG)[0])
        self.assertFalse(self.quiz._on_quiz_page(DIALOG))
        self.assertFalse(self.quiz._answer_fill(DIALOG, DIALOG, 1))
        self.ask.assert_not_called()
        self.assertEqual(self.device.mock_calls, [])

    def test_exit_dialog_continues_on_right_button_then_rechecks(self):
        self.device.wait_stable.return_value = TODAY
        self.assertEqual(self.quiz._continue_quiz(DIALOG), TODAY)
        (x, y), _ = self.device.tap.call_args
        self.assertTrue(360 < x < 629 and 730 < y < 819)
        self.device.wait_stable.assert_called_once_with("quiz_resumed")

    def test_exit_dialog_still_open_stops_instead_of_guessing(self):
        self.device.wait_stable.return_value = DIALOG
        with self.assertRaisesRegex(RuntimeError, "弹窗未关闭"):
            self.quiz._continue_quiz(DIALOG)
        self.device.tap.assert_called_once()

    def test_no_dialog_never_clicks_continue(self):
        self.assertEqual(self.quiz._continue_quiz(TODAY), TODAY)
        self.assertEqual(self.device.mock_calls, [])

    def test_exit_dialog_after_confirm_retries_then_counts(self):
        self.device.wait_stable.return_value = TODAY
        with patch.object(subject.vision, "find", side_effect=[
            (True, (555, 110)), (True, (555, 110)), (False, (0, 0)),
        ]), patch.object(self.quiz, "_exit_dialog", side_effect=[
            (True, (92, 553)), (False, (0, 0)), (False, (0, 0)),
        ]), patch.object(self.quiz, "_continue_quiz", return_value=TODAY), \
                patch.object(self.quiz, "_progress_marker", side_effect=[
                    np.zeros((77, 51), dtype=np.uint8),
                    np.full((77, 51), 255, dtype=np.uint8),
                ]):
            self.assertTrue(self.quiz._submit())
        # 第一次确定被弹窗打断，点「继续」后补点一次，共两次点确定
        self.assertEqual(self.device.tap.mock_calls,
                         [call(615, 144), call(615, 144)])

    def test_exit_dialog_twice_in_one_submit_stops(self):
        self.device.wait_stable.return_value = TODAY
        with patch.object(subject.vision, "find", side_effect=[
            (True, (555, 110)), (True, (555, 110)),
        ]), patch.object(self.quiz, "_exit_dialog", return_value=(True, (92, 553))), \
                patch.object(self.quiz, "_continue_quiz", return_value=TODAY):
            self.assertFalse(self.quiz._submit())
        self.assertEqual(self.device.tap.call_count, 2)

    def test_submit_rejects_determine_text_in_body(self):
        self.device.wait_stable.return_value = TODAY
        with patch.object(subject.vision, "find", return_value=(True, (230, 610))), \
                patch.object(self.quiz, "_exit_dialog", return_value=(False, (0, 0))):
            self.assertFalse(self.quiz._submit())
        self.device.tap.assert_not_called()

    def test_final_confirm_and_finish(self):
        self.device.wait_stable.return_value = TODAY
        with patch.object(subject.vision, "find", side_effect=[
            (True, (555, 110)), (True, (545, 64)), (False, (0,0)),
        ]), patch.object(self.quiz, "_exit_dialog", return_value=(False, (0,0))):
            self.assertTrue(self.quiz._submit(final=True))
        self.assertEqual(self.device.tap.call_args_list,[call(615,144),call(618,100)])

    def test_submit_with_unchanged_question_is_not_completed(self):
        self.device.wait_stable.return_value = TODAY
        with patch.object(subject.vision, "find", side_effect=[
            (True, (555, 110)), (False, (0, 0)),
        ]), patch.object(self.quiz, "_exit_dialog", return_value=(False, (0, 0))):
            self.assertFalse(self.quiz._submit())
        self.device.tap.assert_called_once_with(615, 144)

    def test_submit_counts_changed_progress_region(self):
        self.device.wait_stable.return_value = TODAY
        with patch.object(subject.vision, "find", side_effect=[
            (True, (555, 110)), (False, (0, 0)),
        ]), patch.object(self.quiz, "_exit_dialog", return_value=(False, (0, 0))), \
                patch.object(self.quiz, "_progress_marker", side_effect=[
                    np.zeros((77, 51), dtype=np.uint8),
                    np.full((77, 51), 255, dtype=np.uint8),
                ]):
            self.assertTrue(self.quiz._submit())

    def test_tall_screen_marker_excludes_question_text(self):
        image = Image.new("RGB", (720, 1600), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((590, 218, 599, 266), fill="black")
        first = self.quiz._progress_marker(as_png(image))
        draw.rectangle((568, 350, 620, 380), fill="black")
        np.testing.assert_array_equal(first, self.quiz._progress_marker(as_png(image)))
        draw.rectangle((580, 255, 609, 266), fill="black")
        second = self.quiz._progress_marker(as_png(image))
        self.assertGreater(np.mean(first != second), .02)

    def test_answer_changes_alone_do_not_change_progress_marker(self):
        with Image.open(TODAY) as original:
            image = original.convert("RGB")
        ImageDraw.Draw(image).rectangle((190, 425, 220, 450), fill="black")
        np.testing.assert_array_equal(
            self.quiz._progress_marker(TODAY), self.quiz._progress_marker(as_png(image)),
        )

    def test_failed_submission_is_not_counted_as_completed(self):
        with patch.object(subject, "score", Mock()), \
                patch.object(self.quiz, "_enter_quiz", return_value=True), \
                patch.object(self.quiz, "_shot_options", return_value=(TODAY, TODAY)), \
                patch.object(self.quiz, "_on_quiz_page", return_value=True), \
                patch.object(self.quiz, "_answer_choice", return_value=False), \
                patch.object(self.quiz, "_answer_fill", return_value=False), \
                patch.object(self.quiz, "_answer_text", return_value=True), \
                patch.object(self.quiz, "_submit", return_value=False) as submit:
            self.assertFalse(self.quiz.run())
            submit.assert_called_once_with()


if __name__ == "__main__":
    unittest.main(verbosity=2, buffer=True)

"""离线验证积分中心可访问性数据，不保存实机内容。"""

import unittest
from xml.etree import ElementTree as ET
import config
import score


class CenterTest(unittest.TestCase):
    def fixture(self, values, today):
        root = ET.Element("hierarchy")
        pairs = ["成长总积分", "1234", f"今日已累积{today} 积分"]
        for name, value in values.items():
            title = "我要" + name if name in ("选读文章", "视听学习") else name
            pairs.extend([title, "说明", f"{value}分/{config.CAPS[name]}分"])
        for label in pairs:
            ET.SubElement(root, "node", package=config.PKG, text=label)
        return ET.tostring(root, encoding="unicode") + "UI dump complete"

    def test_complete(self):
        data, items = score._parse_center(
            self.fixture(config.CAPS, sum(config.CAPS.values()))
        )
        self.assertEqual(data["total"], 1234)
        self.assertEqual(items["视听学习"], (12, 12))

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            score._parse_center(self.fixture({"登录": 1}, 1))
        with self.assertRaises(ValueError):
            score._parse_center(self.fixture(config.CAPS, 1))


class LocalEntryTest(unittest.TestCase):
    def test_locate_matching_row(self):
        from PIL import Image, ImageDraw
        from tasks.local import platform_center
        import io

        image = Image.new("RGB", (720, 1600), "white")
        draw = ImageDraw.Draw(image)
        for idx, x in enumerate((108, 267, 427)):
            draw.ellipse((x - 42, 377, x + 42, 461), fill="navy")
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            self.assertEqual(platform_center(buffer), None if idx < 2 else (108, 419))


class RuntimeTest(unittest.TestCase):
    def test_switch_back_to_primary_before_subchannel(self):
        from tasks import video
        from unittest.mock import patch, call

        with patch.object(video, "device") as phone, patch.object(video.time, "sleep"):
            phone.activity.return_value = "HomeActivity"
            self.assertTrue(video.Video()._open_tv(3))
            self.assertEqual(
                phone.tap_control.call_args_list,
                [call({"第一频道"}), call({"学习新视界"})],
            )

    @unittest.skipUnless(__import__("sys").platform == "linux", "Docker runner")
    def test_partial_score_survives_exception(self):
        from unittest.mock import patch, Mock
        import runner

        task = Mock()
        task.name = "视听学习"
        task.run.side_effect = RuntimeError("控件定位失败")
        conn = Mock()
        with (
            patch.object(runner, "write_state"),
            patch.object(runner, "emit"),
            patch.object(runner.device, "ensure_resolution"),
            patch.object(
                runner.score,
                "read_items",
                side_effect=[{task.name: (0, 12)}, {task.name: (9, 12)}],
            ),
            patch.object(runner.score, "read", return_value={"today": 10}),
        ):
            self.assertEqual(runner.run_one(task, {}, 1, conn, 1), (10, False))
            self.assertEqual(conn.execute.call_args.args[1][4:6], (0, 9))


class MatchTest(unittest.TestCase):
    def test_cross_column_edges(self):
        import io
        import vision
        from PIL import Image, ImageDraw

        image = Image.new("RGB", (720, 1600), "white")
        draw = ImageDraw.Draw(image)
        for index in range(4):
            y = 700 + index * 143
            draw.rounded_rectangle(
                (70, y, 650, y + 114), radius=20, outline=(236, 236, 240), width=2
            )
            draw.rectangle((340, y + 40, 400, y + 90), fill="black")
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        self.assertEqual(vision.option_rows(stream), [757, 900, 1043, 1186])


class CombatGuardTest(unittest.TestCase):
    def test_game_error_interrupts_without_tapping(self):
        from tasks import fun_quiz
        from unittest.mock import patch

        with (
            patch.object(fun_quiz.device, "ACTIVE", True),
            patch.object(fun_quiz.device, "shot", return_value="error.png"),
            patch.object(fun_quiz.vision, "option_rows", return_value=[]),
            patch.object(fun_quiz.vision, "find", return_value=(True, (120, 720))),
            patch.object(fun_quiz.device, "tap") as tap,
            patch.object(fun_quiz.vision, "ask") as ask,
        ):
            with self.assertRaisesRegex(RuntimeError, "游戏状态异常"):
                fun_quiz.FunQuiz()._play("双人对战")
            tap.assert_not_called()
            ask.assert_not_called()


class SocialCheckTest(unittest.TestCase):
    def test_unknown_or_full_never_posts(self):
        from tasks import comment, subscribe
        from unittest.mock import patch

        for item in (comment.Comment(), subscribe.Subscribe()):
            for data in ({}, {item.name: (item.cap, item.cap)}):
                with (
                    patch.object(score, "read_items", return_value=data),
                    patch.object(score, "ensure_center") as enter,
                    patch.object(comment.device, "home") as home,
                ):
                    self.assertFalse(item.run())
                    enter.assert_not_called()
                    home.assert_not_called()

    def test_one_remaining_subscription(self):
        from tasks import subscribe
        from unittest.mock import patch, call

        with (
            patch.object(subscribe, "device") as phone,
            patch.object(score, "read_items", return_value={"订阅": (1, 2)}),
            patch.object(score, "ensure_center"),
            patch.object(subscribe.Subscribe, "_open_page", return_value=True),
            patch.object(subscribe.time, "sleep"),
            patch.object(subscribe, "_red_button_rows", return_value=[220, 512]),
        ):
            self.assertTrue(subscribe.Subscribe().run())
            self.assertEqual(
                phone.tap_control.call_args_list,
                [call({"待订阅"}), call({"订阅", "+订阅"}, row=220)],
            )


class LiveQuestionTest(unittest.TestCase):
    def test_filled_answers_and_clock(self):
        import io
        from PIL import Image, ImageDraw
        import vision
        from tasks.fun_quiz import _question_identity

        im = Image.new("RGB", (720, 1600), "white")
        draw = ImageDraw.Draw(im)
        for top in (636, 750, 862, 976):
            draw.rounded_rectangle((70, top, 650, top + 94), 12, fill=(242, 243, 244))
            draw.rectangle((120, top + 26, 256, top + 60), fill="black")

        def save():
            data = io.BytesIO()
            im.save(data, format="PNG")
            return data

        first = save()
        self.assertEqual(vision.option_rows(first), [683, 797, 909, 1023])
        draw.rectangle((200, 240, 420, 360), fill="green")
        self.assertEqual(_question_identity(first), _question_identity(save()))
        draw.rectangle((120, 672, 200, 690), fill="white")
        self.assertNotEqual(_question_identity(first), _question_identity(save()))


class RevealedTest(unittest.TestCase):
    def test_selected_answer_is_not_a_new_question(self):
        from PIL import Image, ImageDraw
        import vision
        import io

        im = Image.new("RGB", (720, 1600), "white")
        draw = ImageDraw.Draw(im)
        for color, expected in [
            ((242, 243, 244), False),
            ((128, 197, 112), True),
            ((228, 90, 88), True),
        ]:
            draw.rectangle((70, 857, 650, 951), fill=color)
            stream = io.BytesIO()
            im.save(stream, format="PNG")
            self.assertEqual(vision.choice_revealed(stream), expected)


class MediaResumeTest(unittest.TestCase):
    def test_second_video_moves_below_first_title_on_long_screen(self):
        from tasks import video
        from unittest.mock import patch
        for height, y in [(1280, 878), (1600, 1030)]:
            with patch.object(video.device, "HEIGHT", height):
                self.assertEqual(video.video_spot(1)[1], y)
                self.assertEqual(video.video_spot(2)[1], 520)

    def test_partial_video_cycles_all_channels_after_timeout(self):
        from tasks import video
        from unittest.mock import patch, call
        import subprocess
        with patch.object(video, "device") as phone, patch.object(
            video.Video, "_open_tv", side_effect=[subprocess.TimeoutExpired("adb", 30), False, False, False]
        ) as opened:
            self.assertFalse(video.Video().run(4))
            self.assertEqual(opened.call_args_list, [call(4), call(4), call(0), call(0)])
            phone.ensure_resolution.assert_called_once()
            phone.tap.assert_not_called()

    def test_external_article_never_receives_back_or_swipe(self):
        from tasks import reading
        from unittest.mock import patch
        with patch.object(reading, "device") as phone, patch.object(reading.time, "sleep"):
            phone.PKG = "test.package"
            phone.activity.side_effect = ["test.package/.HomeActivity", "external/.Window2Activity"]
            with self.assertRaises(RuntimeError):
                reading.Reading()._open_article()
            phone.key.assert_not_called()
            phone.swipe.assert_not_called()

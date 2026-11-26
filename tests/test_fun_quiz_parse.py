"""fun_quiz 选项解析的纯离线测试（unittest）。

只覆盖 _parse_choice 的解析规则；用 importlib 加载 fun_quiz，并 mock 掉
config/device/score/vision/tasks，全程不联网、不连手机、不读真实密钥。

运行（tests 未挂载进容器时，两个文件都先 docker cp 到 /tmp）：
    docker cp tasks/fun_quiz.py xxqg:/tmp/fun_quiz.py
    docker cp tests/test_fun_quiz_parse.py xxqg:/tmp/test_fun_quiz_parse.py
    docker exec -w /app xxqg python /tmp/test_fun_quiz_parse.py -v
"""
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent


def _find_subject():
    """优先用测试文件旁边的 fun_quiz.py（docker cp 到 /tmp 的那份），
    其次找仓库/docker 工作目录下的 tasks/fun_quiz.py。"""
    for path in (
        HERE / "fun_quiz.py",
        ROOT / "tasks" / "fun_quiz.py",
        Path.cwd() / "tasks" / "fun_quiz.py",
    ):
        if path.is_file():
            return path
    raise FileNotFoundError("找不到 fun_quiz.py")


def _load_subject():
    subject_path = _find_subject()

    config = types.ModuleType("config")
    config.DATA_DIR = Path("/tmp/xxqg-fun-quiz-offline")
    config.API_KEY = "offline-test-only"
    config.MODEL_FAST = config.MODEL_SMART = "offline-test-only"
    config.URL = "offline://unused"
    config.MAA_DIR = Path("/tmp/xxqg-fun-quiz-offline-templates")

    vision = types.ModuleType("vision")
    vision.MODEL_FAST = "offline-test-only"
    vision.ask = mock.Mock(side_effect=AssertionError("禁止调用联网模型"))
    vision.find = mock.Mock(side_effect=AssertionError("禁止做模板匹配"))
    vision.find_options = mock.Mock(side_effect=AssertionError("禁止做图片识别"))

    device = types.ModuleType("device")
    for name in ("home", "tap", "shot", "swipe", "wait_stable"):
        setattr(device, name, mock.Mock(side_effect=AssertionError("禁止操作手机")))

    score = types.ModuleType("score")
    for name in ("full", "read_items", "ensure_center"):
        setattr(score, name, mock.Mock(side_effect=AssertionError("禁止读积分")))

    tasks = types.ModuleType("tasks")
    tasks.Task = type("Task", (), {})
    tasks.center = mock.Mock(side_effect=AssertionError("禁止找入口"))

    fake_modules = {
        "config": config,
        "vision": vision,
        "device": device,
        "score": score,
        "tasks": tasks,
    }
    with mock.patch.dict(sys.modules, fake_modules):
        spec = importlib.util.spec_from_file_location("_fun_quiz_parse_subject", subject_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


fq = _load_subject()


class ParseChoiceAcceptsTest(unittest.TestCase):
    def test_labeled_option_text(self):
        cases = {
            "D. 甘肃": 4,
            "B. 翟志刚": 2,
            "A. 正确": 1,
            "D．甘肃": 4,
            "B、翟志刚": 2,
            "C：选项": 3,
            "A）正确": 1,
            "A)正确": 1,
            "3、选项": 3,
            "c. 正确": 3,
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(fq._parse_choice(raw), want)

    def test_original_strict_forms_still_work(self):
        cases = {
            "C": 3,
            "b": 2,
            "F": 6,
            "6": 6,
            "答案是C": 3,
            "答案：4": 4,
            "第3个": 3,
            "选2": 2,
            "选1": 1,
            "A。": 1,
            " 2 ": 2,
        }
        for raw, want in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(fq._parse_choice(raw), want)


class ParseChoiceRejectsTest(unittest.TestCase):
    def test_rejects_explanations(self):
        for raw in [
            "选B，因为A不对",
            "第2题选2",
            "AB",
            "1,2",
            "D. 甘肃是因为...",
            "D. 甘肃是因为它位于西北",
            "D. 甘肃，因为A不对",
            "A. 正确 B. 错误",
            "A. 正确选B",
            "A. 正确；选B",
            "A明显不对，应该选B",
            "答案是C和D",
            "第二个是B",
            "正确选项是2",
            "选1因为1是明显错",
        ]:
            with self.subTest(raw=raw):
                self.assertIsNone(fq._parse_choice(raw))

    def test_rejects_numeric_strings_and_garbage(self):
        for raw in [
            "1.2",
            "2,3",
            "7",
            "",
            None,
            "A. B",
            "1. 2",
        ]:
            with self.subTest(raw=raw):
                self.assertIsNone(fq._parse_choice(raw))


if __name__ == "__main__":
    unittest.main(verbosity=2)
